#!/usr/bin/env python3
"""Retention: the one rule for which Maestro session folders are live, which can
still be resumed, and which of Maestro's files may be deleted.

The rule, for a session folder under <repo>/.claude/maestro/<id>/:
  - live (a running claude process, or a very recent ledger): never touched.
  - the folder `current` names: never touched.
  - written on another machine (its recorded `machine` id is not this
    machine's, or this machine's id cannot be read): never touched.
  - not resumable (its Claude transcript is certainly gone from this
    machine's own projects folder), and not updated for DELETE_GRACE:
    Maestro's own files go.
  - resumable, but not updated for EVENTS_TTL: only the event log goes.
  - anything else: left alone.

It never deletes what Maestro did not write. Only the ten names in
MAESTRO_FILES, only as regular files directly inside a session folder, never
through a symlink; a folder is removed only if that leaves it empty. Only
folders named like a session id whose state.json has a ledger's shape are
considered at all. Anything unclear (an unreadable state.json, `current` or
transcript folder, a process that cannot be identified, a failed stat) is
kept: every judgement is three-way and "unknown" keeps the folder. Standard
library only; imports proc, never board or ledger. No output and no side
effects on import.

    retention.py [--apply] [--repo PATH]... [ROOT...]   report (and with --apply, remove) per repo
"""
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import proc

MAESTRO_FILES = ("events.jsonl", "state.json", "meta.json", "question.json",
                 "recheck.json", "caffeinate.pid", ".llm-last", "verdict.txt",
                 ".lock", ".recheck.lock")
EVENTS_TTL = 7 * 86400
# Nothing is deleted from a ledger updated within this long, whatever its pid
# or root status say: a process this machine cannot see (another computer, a
# container sharing the repo) may still be writing it.
DELETE_GRACE = 86400
# No Maestro ledger is older than this (2020-01-01T00:00:00Z). A time before it
# was edited or corrupted; it is doubt, never an age.
MIN_PLAUSIBLE_TIME = 1577836800
# A Maestro session folder is named for the first 8 characters of a session id
# (or "nosessio" when a hook call had none). Anything else under
# .claude/maestro is the user's own and is never considered.
SESSION_DIR = re.compile(r"^(?:[0-9a-f]{8}|nosessio)$")
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


def config_dir(home=None):
    """Claude Code's config folder. With `home` given it is <home>/.claude;
    otherwise $CLAUDE_CONFIG_DIR when set to something, else ~/.claude."""
    if home is not None:
        return Path(home) / ".claude"
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env) if env else Path.home() / ".claude"


MACHINE_ID_FILE = "maestro-machine-id"
MACHINE_ID = re.compile(r"[0-9a-f]{32}")
MACHINE_ID_MAX = 64                 # an id and its newline is 33 bytes; more is not one
_ABSENT = object()


def machine_id(home=None, create=False):
    """This machine's id: 32 lowercase hex characters kept in
    <config_dir(home)>/maestro-machine-id, or None when it cannot be read. Each
    ledger records it at session start, so a sweep can tell this machine's
    ledgers from another's. With create=True (the session-start hook only) a
    missing file is created, but only inside a config folder that already
    exists; a file that is there and is not a valid id is never replaced.
    Never raises."""
    try:
        path = config_dir(home) / MACHINE_ID_FILE
        got = _read_machine_id(path)
        if got is _ABSENT:
            return _create_machine_id(path) if create else None
        return got
    except Exception:               # an id that cannot be had is no id
        return None


def _read_machine_id(path):
    """The id held in the regular file `path`; _ABSENT when nothing is there;
    None for anything else (a link, a FIFO, a folder, unreadable, too long, not
    an id). Opened without following a link and without waiting."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return _ABSENT
    except (OSError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = b""
        while len(data) <= MACHINE_ID_MAX:
            b = os.read(fd, MACHINE_ID_MAX + 1 - len(data))
            if not b:
                break
            data += b
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) > MACHINE_ID_MAX:
        return None
    try:
        txt = data.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return txt if MACHINE_ID.fullmatch(txt) else None


def _create_machine_id(path):
    """Create the id file at `path`, once. The id is written in full to a fresh
    temp name in the same folder, then hard-linked to `path`, which fails if
    anything (a file, a link, dangling or not) is already there: no reader ever
    sees half an id, and nothing is written through a link. The temp name always
    goes. If another process got there first, its id is read back."""
    folder = path.parent
    if not os.path.isdir(folder):   # never create the config folder (it may itself be a link)
        return None
    import secrets                  # only here: reading the id never pays for it
    new = secrets.token_hex(16)
    tmp = folder / f".{MACHINE_ID_FILE}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o644)
    try:
        try:
            data = (new + "\n").encode("ascii")
            while data:
                data = data[os.write(fd, data):]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path)
        except FileExistsError:
            got = _read_machine_id(path)
            return got if isinstance(got, str) else None
        return new
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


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


def pid_is_claude(pid):
    """True if `pid` is a claude process, False if it is certainly not, None
    when that cannot be told (no `ps`, a failed or unparseable answer)."""
    alive = proc.pid_alive(pid)
    if alive is not True:
        return alive                # False (gone) or None (unknown)
    try:
        r = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    cmd = r.stdout.strip()
    if r.returncode != 0 or not cmd:
        return None
    return proc._is_claude_cmd(cmd)


def _live(state, now, d, is_claude, name=""):
    """True live, False ended, None unknown. Unknown keeps the folder. A
    recorded pid is asked first: a running process outranks whatever else the
    ledger says. Only the `nosessio` ghost ledger may lack a session id; for
    any other folder a missing or unusable one is doubt."""
    pid = state.get("pid")
    if pid is not None:
        if not isinstance(pid, int) or isinstance(pid, bool):
            return None
        r = is_claude(pid)
        if r is None:
            return None
        if r:
            return True
    sid = state.get("session_id")
    if (not isinstance(sid, str) or not sid) and name != "nosessio":
        return None
    root = (state.get("nodes") or {}).get("root")
    if isinstance(root, dict) and root.get("status") == "done":
        return False
    if pid is not None:
        return False                # a known-dead pid
    return now - last_update(state, d) <= 86400


def _iter_candidates(state, home, flag):
    """Where this session's transcript might be, cheapest first: the recorded
    path, the derived one, and only then every
    <home>/.claude/projects/*/<session_id>.jsonl (only for a plain id). Lazy, so
    a caller that finds the file at the recorded path never lists the projects
    folder. Sets flag["unknown"] when looking was inconclusive."""
    t = state.get("transcript")
    if isinstance(t, str) and t:
        p = Path(t)
        yield p
        if not p.is_absolute():
            flag["unknown"] = True          # relative to who knows what
    sid, cwd = state.get("session_id"), state.get("cwd")
    if isinstance(sid, str) and sid and isinstance(cwd, str) and cwd:
        yield config_dir(home) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{sid}.jsonl"
    if isinstance(sid, str) and _SAFE_ID.fullmatch(sid):
        projects = config_dir(home) / "projects"
        try:
            with os.scandir(projects) as it:
                for ent in it:
                    yield projects / ent.name / f"{sid}.jsonl"
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            flag["unknown"] = True


def _candidates(state, home):
    """(every candidate path, whether looking was inconclusive)."""
    flag = {"unknown": False}
    out = list(_iter_candidates(state, home, flag))
    return out, flag["unknown"]


def transcript_state(state, home=None):
    """"present" if a transcript for this session is a regular file, "gone" if
    it certainly is not anywhere, "unknown" if that could not be told."""
    flag = {"unknown": False}
    for p in _iter_candidates(state, home, flag):
        try:
            st = os.lstat(p)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            flag["unknown"] = True
            continue
        if stat.S_ISREG(st.st_mode):
            return "present"        # the first one found ends the search
        flag["unknown"] = True      # a link or something else: do not guess
    if flag["unknown"]:
        return "unknown"
    # "Gone" must be a real finding, made with this machine's own evidence. A
    # recorded path counts only inside this machine's own projects folder:
    # anywhere else (another user's home, a container, a second config folder)
    # this machine cannot see it, so its absence here proves nothing. With
    # nothing recorded, the projects folder must exist to have been searched.
    rec = state.get("transcript")
    if isinstance(rec, str) and rec:
        return "gone" if _in_own_projects(rec, home) else "unknown"
    return "gone" if _is_dir(config_dir(home) / "projects") else "unknown"


def _in_own_projects(p, home=None):
    """True only when the absolute path `p` lies inside this machine's own
    projects folder (a real folder, not a link). Both are resolved, so a link
    inside that folder pointing out of it makes the answer False. Any path that
    cannot be judged (relative, empty, holding a NUL, too long) is False; never
    raises."""
    try:
        if not isinstance(p, str) or not p or "\0" in p or not os.path.isabs(p):
            return False
        projects = config_dir(home) / "projects"
        if not _is_dir(projects):
            return False
        root = os.path.realpath(projects)
        real = os.path.realpath(p)
        return real != root and os.path.commonpath([root, real]) == root
    except (OSError, ValueError, RuntimeError, TypeError):
        return False


def transcript_path(state, home=None):
    """Where Claude Code keeps this session's transcript: the first candidate
    that is a regular file, else the recorded path, else the derived one; None
    if neither is known."""
    cands, _ = _candidates(state, home)
    for p in cands:
        if _is_file(p):
            return p
    t = state.get("transcript")
    if isinstance(t, str) and t:
        return Path(t)
    sid, cwd = state.get("session_id"), state.get("cwd")
    if isinstance(sid, str) and sid and isinstance(cwd, str) and cwd:
        return config_dir(home) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{sid}.jsonl"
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
    return transcript_state(state, home) == "present"


def last_update(state, d):
    """state["updated"] when it is a real number, else state.json's mtime. When
    neither can be read, infinity: that is never old, so the folder is kept."""
    u = state.get("updated")
    if isinstance(u, (int, float)) and not isinstance(u, bool) and u == u:
        try:
            return float(u)
        except (OverflowError, ValueError):
            pass                    # too large to be a time: as if absent
    try:
        return os.lstat(Path(d) / "state.json").st_mtime
    except OSError:
        return float("inf")


def _updated_in_doubt(state):
    """True when the ledger has an `updated` key that is not a finite real
    number from 2020 on (a bool, a string, NaN, an infinity, zero, a negative,
    a time before MIN_PLAUSIBLE_TIME, an integer too large for a float, a list...). That is doubt, never age: the folder is kept. Only a
    ledger with no `updated` key at all may age by its file's mtime."""
    if "updated" not in state:
        return False
    u = state["updated"]
    if not isinstance(u, (int, float)) or isinstance(u, bool):
        return True
    try:
        return not (math.isfinite(float(u)) and float(u) >= MIN_PLAUSIBLE_TIME)
    except (OverflowError, ValueError):
        return True


def _read_state(d):
    """state.json parsed to a ledger-shaped dict (its "nodes" a dict holding
    "root"), or None for anything else."""
    f = Path(d) / "state.json"
    if not _is_file(f):
        return None
    try:
        s = json.loads(f.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(s, dict) and isinstance(s.get("nodes"), dict) and "root" in s["nodes"]:
        return s
    return None


CURRENT_MAX = 65536                 # far longer than any path; more is not a pointer


def _current(maestro):
    """(ok, identity): the (st_dev, st_ino) of the folder `current` names, so
    the same folder matches however its path is spelled (a link on the way, or
    another Unicode form of a name). A missing `current` is (True, None), and so
    is one naming nothing that exists (it protects nothing). One that is not a
    regular file (a link, a FIFO, a folder), is unreadable, empty, not an
    absolute path, or names something that cannot be looked at is doubt:
    (False, None). It is opened without following a link and without waiting,
    so a FIFO cannot hang the sweep."""
    fd = None
    try:
        fd = os.open(Path(maestro) / "current",
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False, None
        chunks, total = [], 0
        while total <= CURRENT_MAX:
            b = os.read(fd, CURRENT_MAX + 1 - total)
            if not b:
                break
            chunks.append(b)
            total += len(b)
    except FileNotFoundError:
        return True, None
    except (OSError, ValueError):
        return False, None
    finally:
        if fd is not None:
            os.close(fd)
    if total > CURRENT_MAX:
        return False, None
    try:
        txt = b"".join(chunks).decode("utf-8").strip()
    except UnicodeDecodeError:
        return False, None
    if not txt or "\0" in txt or not os.path.isabs(txt):
        return False, None
    try:
        st = os.stat(txt)
    except (FileNotFoundError, NotADirectoryError):
        # A hand-written `..` after a component that does not exist, or is not
        # a folder, fails here though the path names a real folder: resolve it
        # (links first, then `..`) and look again.
        try:
            st = os.stat(os.path.realpath(txt))
        except (FileNotFoundError, NotADirectoryError):
            return True, None
        except (OSError, ValueError):
            return False, None
    except (OSError, ValueError):
        return False, None
    return True, (st.st_dev, st.st_ino)


def _size(f):
    try:
        return os.lstat(f).st_size
    except OSError:
        return 0


def _other_machine(state, me):
    """True when the ledger names a machine this one cannot vouch for: another
    machine's id, a value that is not an id, or any id at all when this
    machine's own (`me`) cannot be read. This machine's processes and
    transcripts say nothing about such a ledger, so it is kept. A ledger with no
    `machine` (every one written before ids were recorded) is judged as before."""
    if "machine" not in state:
        return False
    return not (me is not None and state["machine"] == me)


def plan(repo, now, is_claude=None, home=None):
    """One entry per session folder under <repo>/.claude/maestro that will
    change: {"dir", "action": "delete" | "trim", "files", "bytes", "repo_id"},
    where repo_id is the repo folder's (st_dev, st_ino), so apply() can tell
    the repo was swapped. Deletes nothing. `is_claude(pid)` may answer True,
    False or None (unknown)."""
    is_claude = is_claude or pid_is_claude
    claude_dir = Path(repo) / ".claude"
    maestro = claude_dir / "maestro"
    if not _is_dir(claude_dir) or not _is_dir(maestro):
        return []
    try:
        rst = os.stat(repo)
    except (OSError, ValueError):
        return []
    repo_id = (rst.st_dev, rst.st_ino)
    ok, cur = _current(maestro)
    if not ok:
        return []
    me = machine_id(home)           # read only: only the session-start hook creates it
    out = []
    try:
        names = sorted(os.listdir(maestro))
    except OSError:
        return []
    for name in names:
        d = maestro / name
        if not SESSION_DIR.fullmatch(name) or not _is_dir(d):
            continue
        state = _read_state(d)
        if state is None or _updated_in_doubt(state):
            continue
        if _other_machine(state, me):
            continue                # another machine's ledger, or one this machine cannot place
        sid = state.get("session_id")
        if name != "nosessio" and not (isinstance(sid, str) and _SAFE_ID.fullmatch(sid)):
            continue                # an id that cannot be searched for: doubt
        if "updated" not in state and last_update(state, d) < MIN_PLAUSIBLE_TIME:
            continue                # an impossibly early mtime: doubt
        try:
            if cur is not None:
                dst = os.lstat(d)
                if (dst.st_dev, dst.st_ino) == cur:
                    continue        # the folder `current` names, however it is spelled
            if _live(state, now, d, is_claude, name) is not False:
                continue            # live, or unknown: keep
            ts = transcript_state(state, home)
            if ts == "gone":
                if now - last_update(state, d) <= DELETE_GRACE:
                    continue        # a day's grace before any delete
                action, names_ = "delete", MAESTRO_FILES
            elif (ts == "present" and now - last_update(state, d) > EVENTS_TTL
                  and _is_file(d / "events.jsonl")):
                action, names_ = "trim", ("events.jsonl",)
            else:
                continue
        except (OSError, ValueError, RuntimeError, TypeError, ArithmeticError):
            continue                # in doubt, keep
        files = [d / n for n in names_ if _is_file(d / n)]
        if files:
            out.append({"dir": d, "action": action, "files": files,
                        "bytes": sum(_size(f) for f in files), "repo_id": repo_id})
    return out


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)


def apply(entries):
    """Remove what plan() listed, without ever resolving a path: the chain
    repo / .claude / maestro / <session> is opened with directory descriptors,
    each step refusing a symlink, so a folder swapped for a link after planning
    is not followed. The repo itself may be reached through a link, so the
    folder opened must be the one plan() saw (its repo_id); a repo swapped
    since, or an entry without one, is skipped whole. Each file must be named
    one of MAESTRO_FILES, directly in its entry's folder, and a regular file by
    lstat; a failure skips that file (an entry whose chain cannot be opened is
    skipped whole). A "delete" entry's folder goes only if now empty. Returns
    what was actually removed."""
    sessions = trimmed = nbytes = 0
    for e in entries:
        d = Path(e["dir"])
        if (d.parent.name != "maestro" or d.parent.parent.name != ".claude"
                or not SESSION_DIR.fullmatch(d.name)):
            continue
        repo = d.parent.parent.parent
        fds = []
        try:
            try:
                fds.append(os.open(repo, _DIR_FLAGS))
                rst = os.fstat(fds[0])
                if e.get("repo_id") != (rst.st_dev, rst.st_ino):
                    continue        # not the repo that was planned
                for part in (".claude", "maestro", d.name):
                    fds.append(os.open(part, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fds[-1]))
            except OSError:
                continue
            mfd, sfd = fds[2], fds[3]
            removed = left = 0
            state_gone = False
            # state.json last: plan() needs it, so an interrupted run leaves
            # a folder the next run still recognises and finishes.
            files = [Path(f) for f in e["files"]]
            files.sort(key=lambda f: f.name == "state.json")
            for f in files:
                if f.name not in MAESTRO_FILES or f.parent != d:
                    continue
                if f.name == "state.json" and e["action"] == "delete" and left:
                    continue        # something else is still there: keep the marker
                try:
                    st = os.lstat(f.name, dir_fd=sfd)
                    if not stat.S_ISREG(st.st_mode):
                        left += 1
                        continue
                    os.unlink(f.name, dir_fd=sfd)
                except OSError:
                    left += 1
                    continue
                removed += 1
                nbytes += st.st_size
                state_gone = state_gone or f.name == "state.json"
            if e["action"] == "delete" and state_gone:
                sessions += 1
            elif e["action"] == "trim" and removed:
                trimmed += 1
            if e["action"] == "delete":
                try:
                    os.rmdir(d.name, dir_fd=mfd)    # fails if anything is left
                except OSError:
                    pass
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return {"sessions": sessions, "trimmed": trimmed, "bytes": nbytes}


def repos_under(root):
    """`root` if it has a real .claude/maestro, plus each immediate non-hidden
    child directory that has one (never through a symlink); sorted."""
    def has(r):
        return _is_dir(r / ".claude") and _is_dir(r / ".claude" / "maestro")
    root = Path(root)
    found = []
    if has(root):
        found.append(root)
    try:
        kids = sorted(os.listdir(root))
    except OSError:
        kids = []
    for k in kids:
        c = root / k
        if k.startswith(".") or not _is_dir(c):
            continue
        if has(c):
            found.append(c)
    return sorted(found)


def _mb(n):
    return f"{n / (1024 * 1024):.1f} MB"


USAGE = "usage: retention.py [--apply] [--repo PATH]... [ROOT...]"


def _parse(argv):
    """(apply, [(path, exact)]) or a one-line usage error (str). Every argument
    is read before anything runs, so a bad one plans and deletes nothing. A
    value for --repo that looks like a flag is never taken as a path."""
    do_apply, asked, i = False, [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--apply":
            do_apply = True
        elif a == "--repo":            # exactly this repo, never its children
            if i + 1 >= len(argv) or not argv[i + 1] or argv[i + 1].startswith("-"):
                return "--repo needs a path"
            asked.append((argv[i + 1], True))
            i += 1
        elif a.startswith("-"):
            return f"unknown option {a!r}"
        else:
            asked.append((a, False))
        i += 1
    return do_apply, asked


def main(argv):
    parsed = _parse(argv)
    if isinstance(parsed, str):
        print(f"retention.py: {parsed}; {USAGE}", file=sys.stderr)
        return 2
    do_apply, asked = parsed
    if not do_apply:
        print("DRY RUN — nothing deleted")
    now = time.time()
    tot_s = tot_t = tot_b = 0
    todo = []
    for r, exact in asked:
        root = Path(r).expanduser() if r else None
        if root is None or not root.is_dir():
            print(f"{r}: no such folder, skipped", file=sys.stderr)
            continue
        if exact:
            if _is_dir(root / ".claude") and _is_dir(root / ".claude" / "maestro"):
                todo.append(root)
        else:
            todo.extend(repos_under(root))
    for repo in todo:
        entries = plan(repo, now)
        if do_apply:
            got = apply(entries)
            s, t, b = got["sessions"], got["trimmed"], got["bytes"]
            print(f"{repo}: removed {s} session(s), trimmed {t} log(s), {_mb(b)}")
        else:
            s = sum(1 for e in entries if e["action"] == "delete")
            t = sum(1 for e in entries if e["action"] == "trim")
            b = sum(e["bytes"] for e in entries)
            print(f"{repo}: {s} session(s) to remove, {t} log(s) to trim, {_mb(b)}")
        tot_s, tot_t, tot_b = tot_s + s, tot_t + t, tot_b + b
    if do_apply:
        print(f"total: removed {tot_s} session(s), trimmed {tot_t} log(s), {_mb(tot_b)}")
    else:
        print(f"total: {tot_s} session(s) to remove, {tot_t} log(s) to trim, {_mb(tot_b)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
