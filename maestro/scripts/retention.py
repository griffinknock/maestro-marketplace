#!/usr/bin/env python3
"""Retention: the one rule for which Maestro session folders are live, which can
still be resumed, and which of Maestro's files may be deleted.

The rule, for a session folder under <repo>/.claude/maestro/<id>/:
  - live (a running claude process, or a very recent ledger): never touched.
  - the folder `current` names: never touched.
  - not resumable (its Claude transcript is gone): Maestro's own files go.
  - resumable, but not updated for EVENTS_TTL: only the event log goes.
  - anything else: left alone.

It never deletes what Maestro did not write. Only the ten names in
MAESTRO_FILES, only as regular files directly inside a session folder, never
through a symlink; a folder is removed only if that leaves it empty. Only folders named like a
session id whose state.json has a ledger's shape are considered at all. Anything
unclear (an unreadable state.json, an unreadable `current`, a failed stat) is
kept. Standard library only; imports proc, never board or ledger. No output and
no side effects on import.

    retention.py [--apply] ROOT...   report (and with --apply, remove) per repo
"""
import json
import os
import re
import sys
import time
from pathlib import Path

import proc

MAESTRO_FILES = ("events.jsonl", "state.json", "meta.json", "question.json",
                 "recheck.json", "caffeinate.pid", ".llm-last", "verdict.txt",
                 ".lock", ".recheck.lock")
EVENTS_TTL = 7 * 86400
# A Maestro session folder is named for the first 8 characters of a session id
# (or "nosessio" when a hook call had none). Anything else under
# .claude/maestro is the user's own and is never considered.
SESSION_DIR = re.compile(r"^(?:[0-9a-f]{8}|nosessio)$")


def session_live(state, now, is_claude=proc.is_claude):
    """Is this session still running? An ended session is not; one with no
    session id is not (a hook call without one writes a ghost ledger); one with
    a recorded pid is live while that pid is still a claude process; an older
    ledger with no pid counts as live for a day after its last event. A
    hand-edited pid that is not an integer is not live."""
    sid = state.get("session_id")
    if not isinstance(sid, str) or not sid:
        return False
    root = (state.get("nodes") or {}).get("root")
    if isinstance(root, dict) and root.get("status") == "done":
        return False
    pid = state.get("pid")
    if pid is not None:
        if not isinstance(pid, int) or isinstance(pid, bool):
            return False
        return bool(is_claude(pid))
    updated = state.get("updated")
    return isinstance(updated, (int, float)) and now - updated <= 86400


def transcript_path(state, home=None):
    """Where Claude Code keeps this session's transcript: the recorded path,
    else the one derived from cwd and session id; None if neither is known."""
    t = state.get("transcript")
    if isinstance(t, str) and t:
        return Path(t)
    sid, cwd = state.get("session_id"), state.get("cwd")
    if isinstance(sid, str) and sid and isinstance(cwd, str) and cwd:
        home = Path(home) if home is not None else Path.home()
        return home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{sid}.jsonl"
    return None


def _is_file(p):
    """A regular file, not a symlink and not followed through one."""
    try:
        return os.path.isfile(p) and not os.path.islink(p)
    except (OSError, ValueError):
        return False


def _is_dir(p):
    try:
        return os.path.isdir(p) and not os.path.islink(p)
    except (OSError, ValueError):
        return False


def resumable(state, home=None):
    p = transcript_path(state, home)
    return p is not None and _is_file(p)


def last_update(state, d):
    """state["updated"] when it is a real number, else state.json's mtime. When
    neither can be read, infinity: that is never old, so the folder is kept."""
    u = state.get("updated")
    if isinstance(u, (int, float)) and not isinstance(u, bool) and u == u:
        return float(u)
    try:
        return os.lstat(Path(d) / "state.json").st_mtime
    except OSError:
        return float("inf")


def _read_state(d):
    """state.json parsed to a ledger-shaped dict (its "nodes" a dict holding
    "root"), or None for anything else."""
    f = Path(d) / "state.json"
    if not _is_file(f):
        return None
    try:
        s = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    if isinstance(s, dict) and isinstance(s.get("nodes"), dict) and "root" in s["nodes"]:
        return s
    return None


def _current(maestro):
    """The resolved folder `current` names, or None."""
    try:
        txt = (Path(maestro) / "current").read_text().strip()
        return Path(txt).resolve() if txt else None
    except (OSError, ValueError, RuntimeError):
        return None


def _size(f):
    try:
        return os.lstat(f).st_size
    except OSError:
        return 0


def plan(repo, now, is_claude=proc.is_claude, home=None):
    """One entry per session folder under <repo>/.claude/maestro that will
    change: {"dir", "action": "delete" | "trim", "files", "bytes"}. Deletes
    nothing."""
    maestro = Path(repo) / ".claude" / "maestro"
    if not _is_dir(maestro):
        return []
    cur = _current(maestro)
    out = []
    try:
        names = sorted(os.listdir(maestro))
    except OSError:
        return []
    for name in names:
        d = maestro / name
        if not SESSION_DIR.match(name) or not _is_dir(d):
            continue
        state = _read_state(d)
        if state is None:
            continue
        try:
            if cur is not None and d.resolve() == cur:
                continue
            if session_live(state, now, is_claude):
                continue
            if not resumable(state, home):
                action, names_ = "delete", MAESTRO_FILES
            elif (now - last_update(state, d) > EVENTS_TTL
                  and _is_file(d / "events.jsonl")):
                action, names_ = "trim", ("events.jsonl",)
            else:
                continue
        except (OSError, ValueError, RuntimeError, TypeError):
            continue                # in doubt, keep
        files = [d / n for n in names_ if _is_file(d / n)]
        if files:
            out.append({"dir": d, "action": action, "files": files,
                        "bytes": sum(_size(f) for f in files)})
    return out


def apply(entries):
    """Remove what plan() listed. Each file is re-checked as a regular file,
    named one of MAESTRO_FILES, directly in its entry's folder; a failure
    skips that file. A "delete" entry's folder goes only if now empty. Returns
    what was actually removed."""
    sessions = trimmed = nbytes = 0
    for e in entries:
        d = Path(e["dir"])
        removed = 0
        for f in e["files"]:
            f = Path(f)
            if f.name not in MAESTRO_FILES or f.parent != d or not _is_file(f):
                continue
            size = _size(f)
            try:
                os.unlink(f)
            except OSError:
                continue
            removed += 1
            nbytes += size
        if removed:
            if e["action"] == "delete":
                sessions += 1
            elif e["action"] == "trim":
                trimmed += 1
        if e["action"] == "delete" and _is_dir(d):
            try:
                os.rmdir(d)         # fails, harmlessly, if anything is left
            except OSError:
                pass
    return {"sessions": sessions, "trimmed": trimmed, "bytes": nbytes}


def repos_under(root):
    """`root` if it has .claude/maestro, plus each immediate non-hidden child
    directory that has one; sorted."""
    root = Path(root)
    found = []
    if _is_dir(root / ".claude" / "maestro"):
        found.append(root)
    try:
        kids = sorted(os.listdir(root))
    except OSError:
        kids = []
    for k in kids:
        c = root / k
        if k.startswith(".") or not _is_dir(c):
            continue
        if _is_dir(c / ".claude" / "maestro"):
            found.append(c)
    return sorted(found)


def _mb(n):
    return f"{n / (1024 * 1024):.1f} MB"


def main(argv):
    do_apply = "--apply" in argv
    roots = [a for a in argv if a != "--apply"]
    if not do_apply:
        print("DRY RUN — nothing deleted")
    now = time.time()
    tot_s = tot_t = tot_b = 0
    for r in roots:
        root = Path(r).expanduser()
        if not root.is_dir():
            print(f"{r}: no such folder, skipped", file=sys.stderr)
            continue
        for repo in repos_under(root):
            entries = plan(repo, now)
            s = sum(1 for e in entries if e["action"] == "delete")
            t = sum(1 for e in entries if e["action"] == "trim")
            b = sum(e["bytes"] for e in entries)
            print(f"{repo}: {s} session(s) to remove, {t} log(s) to trim, {_mb(b)}")
            tot_s, tot_t, tot_b = tot_s + s, tot_t + t, tot_b + b
            if do_apply:
                apply(entries)
    print(f"total: {tot_s} session(s) to remove, {tot_t} log(s) to trim, {_mb(tot_b)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
