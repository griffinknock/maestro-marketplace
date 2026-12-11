#!/usr/bin/env python3
"""Owned, claim-once handoffs.

Each conductor session writes its own handoff file and record under
`<ledger parent>/handoffs/`. The `SessionStart` hook (`handoff.py pickup`)
injects "continue from this handoff" into the one session entitled to it:
a session launched with MAESTRO_HANDOFF=<id>, or the same terminal's
/clear after `claim-here`. Anything else gets nothing — except a reopened
launch tab whose handoff another session already continued, which is told so.

    handoff.py path       --session <sid>   print the handoff file path
    handoff.py ready      --session <sid>   validate: record + by-hand copy
    handoff.py claim-here --session <sid>   let this terminal's /clear continue it
    handoff.py launch     --session <sid>   open a new tab that continues it
    handoff.py pickup                       SessionStart hook (stdin payload)

Standard library only. `pickup` fails open: any error is exit 0, no output.
The other subcommands refuse with exit 2 and the reason on stderr.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import ledger
    import proc
    IMPORT_ERROR = None
except Exception as _e:       # pickup is a hook and must fail open; see main()
    ledger = proc = None
    IMPORT_ERROR = _e

# Loaded by `launch` only (see _board). `pickup` runs on every session start
# and must not pay for the board's web-server imports.
board = None

CLAIM_TTL = 900


class Refused(Exception):
    pass


def _board():
    global board
    if board is None:
        try:
            import board as loaded
        except Exception as e:
            raise Refused(f"cannot open a tab: {e}")
        board = loaded
    return board


def _sid8(sid):
    return (sid or "")[:8]


def _handoffs_dir(sid8):
    """The handoffs directory beside the session's ledger, or None."""
    if not sid8 or not all(c.isalnum() or c in "-_" for c in sid8):
        return None
    d = ledger.session_ledger(sid8)
    return d.parent / "handoffs" if d else None


def _need_dir(sid):
    d = _handoffs_dir(_sid8(sid))
    if d is None:
        raise Refused(f"no ledger for session {_sid8(sid) or '?'}")
    return d


def _claims_dir():
    return ledger.sessions_dir().parent / "handoff-claims"


def _launch_slug(sid8):
    """The Warp tab-config slug `launch` uses: its own file, never the board's
    `maestro-<repo>.toml`."""
    return f"handoff-{sid8}"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@contextmanager
def _locked(d):
    d.mkdir(parents=True, exist_ok=True)
    with open(d / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _write(path, rec):
    tmp = Path(path).with_name(f".{Path(path).name}.tmp")
    tmp.write_text(json.dumps(rec))
    tmp.replace(path)


def _context(text):
    return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                   "additionalContext": text},
            "suppressOutput": True}


def cmd_path(sid):
    d = _need_dir(sid)
    d.mkdir(parents=True, exist_ok=True)
    print(d / f"{_sid8(sid)}.md")


def cmd_ready(sid):
    d = _need_dir(sid)
    sid8 = _sid8(sid)
    f = d / f"{sid8}.md"
    if not f.is_file():
        raise Refused(f"{f} does not exist; write the handoff first")
    with _locked(d):
        _write(d / f"{sid8}.json", {
            "id": sid8, "session": sid, "path": str(f), "sha256": _sha(f),
            "ready_at": time.time(), "claimed_by": None, "claimed_at": None})
        shutil.copyfile(f, d.parent / "HANDOFF.md")
    print(sid8)


def cmd_claim_here(sid):
    d = _need_dir(sid)
    sid8 = _sid8(sid)
    pid = proc.claude_pid()
    if pid is None:
        raise Refused("cannot tell which terminal this is (no claude process found)")
    with _locked(d):
        rec = _read(d / f"{sid8}.json")
        if not rec:
            raise Refused(f"no ready handoff for {sid8}; run `ready` first")
        if rec.get("claimed_by"):
            raise Refused(f"handoff {sid8} was already claimed")
    claims = _claims_dir()
    claims.mkdir(parents=True, exist_ok=True)
    _write(claims / f"{pid}.json", {"id": sid8, "expires": time.time() + CLAIM_TTL})
    print(sid8)


def cmd_launch(sid, title=None):
    d = _need_dir(sid)
    sid8 = _sid8(sid)
    rec = _read(d / f"{sid8}.json")
    if not rec:
        raise Refused(f"no ready handoff for {sid8}; run `ready` first")
    if rec.get("claimed_by"):
        raise Refused(f"handoff {sid8} was already claimed")
    spawner = _board()
    repo = d.parent.parent.parent
    path = rec.get("path") or str(d / f"{sid8}.md")
    # The prompt names this handoff, so a missed injection never falls back
    # to the latest by-hand copy, which may be another session's.
    prompt = f"Continue handoff {sid8}: read {path} and continue from its Next section."
    res = spawner.spawn(repo, prompt, title=title or repo.name,
                        env={"MAESTRO_HANDOFF": sid8}, slug=_launch_slug(sid8))
    print(json.dumps(res))
    return 0 if res.get("ok") else 2


def _entitled_id(payload):
    source = payload.get("source")
    if source == "startup":
        return os.environ.get("MAESTRO_HANDOFF") or None
    if source == "clear":
        pid = proc.claude_pid()
        if pid is None:
            return None
        f = _claims_dir() / f"{pid}.json"
        claim = _read(f)
        try:
            f.unlink()
        except OSError:
            pass
        if claim and float(claim.get("expires", 0)) > time.time():
            return claim.get("id")
    return None


def _drop_launch_config(hid):
    """Warp has read the launch's tab config by the time its session starts;
    removing it takes the launch out of Warp's tab menu, so it cannot be
    reopened to send its prompt again."""
    try:
        (proc.warp_tab_configs() / f"maestro-{_launch_slug(hid)}.toml").unlink()
    except OSError:
        pass


def pickup(payload):
    """The hook JSON dict to print, or None to stay silent."""
    if not isinstance(payload, dict) or payload.get("agent_id"):
        return None
    hid = _entitled_id(payload)
    d = _handoffs_dir(hid)
    if d is None:
        return None
    sid = payload.get("session_id") or "unknown"
    with _locked(d):
        rec = _read(d / f"{hid}.json")
        if not rec:
            return None
        if rec.get("claimed_by"):
            # A launch tab reopened later still carries MAESTRO_HANDOFF.
            if payload.get("source") == "startup" and rec["claimed_by"] != sid:
                return _context(
                    f"MAESTRO HANDOFF — handoff {hid} was already continued by session "
                    f"{str(rec['claimed_by'])[:8]}. Do not continue it. Tell the user this "
                    "tab was reopened from an old launch, and ask what they want to do.")
            return None
        rec["claimed_by"] = sid
        rec["claimed_at"] = time.time()
        _write(d / f"{hid}.json", rec)
    _drop_launch_config(hid)
    path = rec.get("path", "")
    try:
        intact = _sha(path) == rec.get("sha256")
    except OSError:
        intact = False
    if intact:
        text = (f"MAESTRO HANDOFF — this session continues {hid}. Read {path} now and continue "
                "from its `Next` section. Its Decisions are settled; do not re-litigate them.")
    else:
        text = (f"MAESTRO HANDOFF — a handoff from {hid} was waiting, but {path} changed after it "
                "was validated. Tell the user, and ask whether to continue from it or run "
                "/handoff again in the old session.")
    return _context(text)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="handoff.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("path", "ready", "claim-here"):
        sub.add_parser(name).add_argument("--session", required=True)
    sub.add_parser("launch").add_argument("--title")
    sub.choices["launch"].add_argument("--session", required=True)
    sub.add_parser("pickup")
    args = ap.parse_args(argv)

    if IMPORT_ERROR is not None:
        if args.cmd == "pickup":
            if os.environ.get("MAESTRO_DEBUG"):
                print(f"handoff pickup: {IMPORT_ERROR}", file=sys.stderr)
            return 0
        print(f"handoff.py cannot start: {IMPORT_ERROR}", file=sys.stderr)
        return 1

    if args.cmd == "pickup":
        try:
            out = pickup(json.loads(sys.stdin.read() or "{}"))
            if out:
                print(json.dumps(out))
        except Exception as e:
            if os.environ.get("MAESTRO_DEBUG"):
                print(f"handoff pickup: {e}", file=sys.stderr)
        return 0

    try:
        if args.cmd == "launch":
            return cmd_launch(args.session, args.title)
        {"path": cmd_path, "ready": cmd_ready,
         "claim-here": cmd_claim_here}[args.cmd](args.session)
    except (Refused, OSError) as e:
        print(f"handoff.py {args.cmd}: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
