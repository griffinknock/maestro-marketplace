#!/usr/bin/env python3
"""Checks for retention (maestro/scripts/retention.py): what is live, what can
still be resumed, and the only files Maestro may delete.

    python3 tests/retention_units.py

Every workspace, the temp home and the "outside" folder live under one temp
directory. Exit code is 0 when every check passes.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import PLUGIN

sys.path.insert(0, str(PLUGIN))
import retention

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


tmp = Path(tempfile.mkdtemp(prefix="maestro-retention-")).resolve()
home = tmp / "home"; home.mkdir()
alive = lambda p: p == 111


def new_ws(parent, name):
    ws = parent / name
    (ws / ".claude/maestro").mkdir(parents=True)
    return ws


def session(ws, name, *, sid, cwd=None, updated, pid=None, root_status="idle", transcript=None, extra_files=()):
    d = ws / ".claude/maestro" / name
    d.mkdir()
    st = {"cwd": cwd or str(ws), "updated": updated,
          "nodes": {"root": {"id": "root", "status": root_status}}}
    if sid is not None:
        st["session_id"] = sid
    if pid is not None:
        st["pid"] = pid
    if transcript is not None:
        st["transcript"] = str(transcript)
    (d / "state.json").write_text(json.dumps(st))
    (d / "events.jsonl").write_text("event\n" * 10)
    (d / "meta.json").write_text("{}")
    for rel in extra_files:
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("yours")
    return d


def make_transcript(sid):
    p = home / ".claude/projects/some-proj" / f"{sid}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    return p


def run_cli(*args):
    env = {k: v for k, v in os.environ.items() if k != "MAESTRO_CLAUDE_PID"}
    env["HOME"] = str(home)
    return subprocess.run([sys.executable, str(Path(PLUGIN) / "retention.py"), *args],
                          capture_output=True, text=True, env=env)


ws = new_ws(tmp, "w.s")
now = time.time(); old = now - 40 * 86400
# transcripts
t = home / ".claude/projects" / "-tmp-w-s" / "aaaa.jsonl"; t.parent.mkdir(parents=True); t.write_text("x")
check("derived transcript path", retention.transcript_path({"session_id": "aaaa", "cwd": "/tmp/w.s"}, home) == t)
check("recorded transcript wins", retention.transcript_path({"transcript": "/x/y.jsonl", "session_id": "a", "cwd": "/"}, home) == Path("/x/y.jsonl"))
check("no session id, no path", retention.transcript_path({"cwd": "/tmp"}, home) is None)
check("no session id is never live", retention.session_live({"updated": now, "nodes": {"root": {"status": "idle"}}}, now) is False)
check("resumable needs a real file", retention.resumable({"session_id": "aaaa", "cwd": "/tmp/w.s"}, home) is True
      and retention.resumable({"session_id": "zzzz", "cwd": "/tmp/w.s"}, home) is False)
check("a non-string transcript falls through", retention.transcript_path({"transcript": 5, "session_id": "a", "cwd": ""}, home) is None)
check("last_update prefers the recorded time", retention.last_update({"updated": 123.0}, tmp) == 123.0)

dead = session(ws, "dead0000", sid="dead", updated=old, extra_files=("reports/r.md", "mock.html"))
gone = session(ws, "a0000001", sid="gone", updated=old)                       # nothing but Maestro's files
keep = session(ws, "a0000002", sid="keep", updated=now - 3 * 86400, transcript=make_transcript("keep"))
trim = session(ws, "a0000003", sid="trim", updated=now - 9 * 86400, transcript=make_transcript("trim"))
live = session(ws, "a0000004", sid="live", updated=old, pid=111)          # months old, process alive
cur  = session(ws, "a0000005", sid="curr", updated=old); (ws / ".claude/maestro/current").write_text(str(cur))
bad  = ws / ".claude/maestro/a0000006"; bad.mkdir(); (bad / "state.json").write_text("{not json"); (bad / "events.jsonl").write_text("x")
outside = tmp / "outside"; outside.mkdir(); (outside / "state.json").write_text("{}")
(ws / ".claude/maestro/a0000007").symlink_to(outside)                       # a session folder that is a symlink
linkfile = session(ws, "a0000008", sid="lnkf", updated=old); (linkfile / "verdict.txt").symlink_to(outside / "state.json")

# not Maestro's: a user folder with its own state.json, a hex folder with no ledger shape
mocks = ws / ".claude/maestro/mocks"; mocks.mkdir()
(mocks / "state.json").write_text(json.dumps({"nodes": {"root": {}}, "updated": old}))
(mocks / "meta.json").write_text("{}"); (mocks / "index.html").write_text("<p>")
shapeless = ws / ".claude/maestro/ab12cd34"; shapeless.mkdir()
(shapeless / "state.json").write_text('{"hello": 1}'); (shapeless / "events.jsonl").write_text("x")
nosess = session(ws, "nosessio", sid=None, updated=old)

entries = retention.plan(ws, now, is_claude=alive, home=home)
by = {e["dir"].name: e for e in entries}
check("only the dead and the stale-log sessions are planned", set(by) == {"dead0000", "a0000001", "a0000003", "a0000008", "nosessio"}, set(by))
check("a dead session loses Maestro's files", by["dead0000"]["action"] == "delete" and {f.name for f in by["dead0000"]["files"]} == {"state.json", "events.jsonl", "meta.json"})
check("a resumable one loses only its old log", by["a0000003"]["action"] == "trim" and [f.name for f in by["a0000003"]["files"]] == ["events.jsonl"])
check("a symlinked file is never listed", all(f.name != "verdict.txt" for f in by["a0000008"]["files"]))
check("bytes is the size of the listed files", by["a0000003"]["bytes"] == len("event\n" * 10), by["a0000003"]["bytes"])
check("planning deletes nothing", (dead / "state.json").exists())

done = retention.apply(entries)
check("your files stay", (dead / "reports/r.md").exists() and (dead / "mock.html").exists())
check("and so does their folder", dead.is_dir() and not (dead / "state.json").exists())
check("a resumable session keeps its state", (trim / "state.json").exists() and not (trim / "events.jsonl").exists())
check("a recent resumable session is untouched", (keep / "events.jsonl").exists())
check("a live session is untouched however old", (live / "events.jsonl").exists() and (live / "state.json").exists())
check("the current session is untouched", (cur / "state.json").exists())
check("a corrupt ledger is untouched", (bad / "events.jsonl").exists())
check("nothing outside is touched", (outside / "state.json").exists())
check("a folder left empty is removed", not gone.exists())
check("a folder still holding a link stays, and the link is not followed", (linkfile / "verdict.txt").is_symlink() and not (linkfile / "state.json").exists())
check("a user folder with its own state.json is untouched",
      all((mocks / n).exists() for n in ("state.json", "meta.json", "index.html")))
check("a hex folder with no ledger shape is untouched", (shapeless / "state.json").exists() and (shapeless / "events.jsonl").exists())
check("a nosessio ledger is pruned", not nosess.exists())
check("counts what it removed", done["sessions"] == 4 and done["trimmed"] == 1 and done["bytes"] > 0, done)

# a file swapped for a symlink between plan and apply is not removed
sw = session(ws, "a0000009", sid="swap", updated=old)
e2 = [e for e in retention.plan(ws, now, is_claude=alive, home=home) if e["dir"].name == "a0000009"]
(sw / "meta.json").unlink(); (sw / "meta.json").symlink_to(outside / "state.json")
retention.apply(e2)
check("a file turned into a link after planning is left alone", (outside / "state.json").exists() and (sw / "meta.json").is_symlink())

# a symlinked .claude/maestro is never entered
ws3 = tmp / "ws3"; (ws3 / ".claude").mkdir(parents=True)
real = tmp / "realmaestro"; real.mkdir(); session_dir = real / "dead0000"; session_dir.mkdir()
(session_dir / "state.json").write_text(json.dumps({"session_id": "d", "updated": old}))
(ws3 / ".claude/maestro").symlink_to(real)
check("a symlinked maestro folder plans nothing", retention.plan(ws3, now, is_claude=alive, home=home) == [])

# an unreadable or missing `current` means no current session
ws4 = new_ws(tmp, "ws4"); d4 = session(ws4, "dead0000", sid="d4", updated=old)
(ws4 / ".claude/maestro/current").mkdir()
check("an unreadable current is no current session", len(retention.plan(ws4, now, is_claude=alive, home=home)) == 1)

real2 = tmp / "real2"; real2.mkdir(); ws5 = tmp / "ws5"; (ws5 / ".claude").mkdir(parents=True)
(ws5 / ".claude/maestro").symlink_to(real2)
check("repos_under skips a symlinked maestro folder", retention.repos_under(ws5) == [])

# CLI
parent = tmp / "parent"; parent.mkdir()
ws2 = new_ws(parent, "repo2")
d2 = session(ws2, "dead0000", sid="dead2", updated=old)
dead2_state = d2 / "state.json"
r = run_cli(str(parent)); check("dry run by default", r.returncode == 0 and r.stdout.startswith("DRY RUN — nothing deleted") and dead2_state.exists(), r.stdout + r.stderr)
check("reports per repo", "1 session(s) to remove" in r.stdout and "MB" in r.stdout, r.stdout)
r = run_cli("--apply", str(parent)); check("--apply deletes", not dead2_state.exists() and "DRY RUN" not in r.stdout, r.stdout + r.stderr)
check("a missing root is skipped", run_cli(str(tmp / "nope")).returncode == 0)
check("repos_under finds the repo", retention.repos_under(parent) == [ws2])
import board; check("board keeps the name", board.session_live is retention.session_live)

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all retention checks passed")
