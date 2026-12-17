#!/usr/bin/env python3
"""Checks for retention (maestro/scripts/retention.py): what is live, what can
still be resumed, and the only files Maestro may delete.

    python3 tests/retention_units.py

Every workspace, the temp home and the "outside" folder live under one temp
directory. Exit code is 0 when every check passes.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay
from replay import PLUGIN

sys.path.insert(0, str(PLUGIN))
import proc
import retention

# Never the real Claude config, here or in any subprocess started from here:
# replay set this process's CLAUDE_CONFIG_DIR to its temp config folder; a
# check that wants another one sets it for its own subprocess.

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


_replay_cfg = replay.ENV.get("CLAUDE_CONFIG_DIR") or ""
check("D: no test process here reads the real Claude config, and every hook it runs gets a temp one",
      os.environ.get("CLAUDE_CONFIG_DIR") == _replay_cfg and bool(_replay_cfg)
      and Path(_replay_cfg).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
      and Path(_replay_cfg).resolve() != (Path.home() / ".claude").resolve(), _replay_cfg)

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


def guard(name, fn):
    """check(name, fn() is True), where an exception is a failure, not a crash."""
    try:
        ok, detail = fn(), ""
    except Exception as ex:             # noqa: BLE001
        ok, detail = False, f"{type(ex).__name__}: {ex}"
    check(name, ok is True, detail)


LEDGER = lambda **kw: {"nodes": {"root": {}}, **kw}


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

hugedir = tmp / "hugeupd"; hugedir.mkdir(); (hugedir / "state.json").write_text("{}")
try:
    got = retention.last_update({"updated": 10**400}, hugedir)
except Exception as e:
    got = f"raised {type(e).__name__}"
check("last_update falls back to the mtime for a number it cannot convert",
      got == (hugedir / "state.json").stat().st_mtime, got)
hugeled = session(ws, "a000000f", sid="huge", updated=10**400)               # an unusable number
os.utime(hugeled / "state.json", (old, old))                                  # and an old file: still doubt

dead = session(ws, "dead0000", sid="dead", updated=old, extra_files=("reports/r.md", "mock.html"))
gone = session(ws, "a0000001", sid="gone", updated=old)                       # nothing but Maestro's files
keep = session(ws, "a0000002", sid="keep", updated=now - 3 * 86400, transcript=make_transcript("keep"))
trim = session(ws, "a0000003", sid="trim", updated=now - 9 * 86400, transcript=make_transcript("trim"))
live = session(ws, "a0000004", sid="live", updated=old, pid=111)          # months old, process alive
cur  = session(ws, "a0000005", sid="curr", updated=old); (ws / ".claude/maestro/current").write_text(str(cur))
bad  = ws / ".claude/maestro/a0000006"; bad.mkdir(); (bad / "state.json").write_text("{not json"); (bad / "events.jsonl").write_text("x")
outside = tmp / "outside"; outside.mkdir()
(outside / "state.json").write_text(json.dumps(LEDGER(session_id="o", updated=old)))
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
check("a ledger with an unusable number plans nothing and does not break the plan", "a000000f" not in by, set(by))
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

# An `updated` that is present but unusable is doubt: never a delete or a trim,
# whatever the file's age. Only a ledger with no `updated` key falls back to the mtime.
dws = new_ws(tmp, "doubt")
long_ago = now - 400 * 86400
(home / ".claude/projects").mkdir(parents=True, exist_ok=True)
for i, (label, bad) in enumerate((("huge", 10**400), ("nan", float("nan")), ("string", "yesterday"),
                                  ("bool", True), ("list", [1]), ("inf", float("inf")))):
    d = session(dws, f"b00000{i:02x}", sid=f"doubt{label}", updated=bad)             # no transcript
    os.utime(d / "state.json", (long_ago, long_ago))
    t = make_transcript(f"doubtr{label}")
    d2 = session(dws, f"c00000{i:02x}", sid=f"doubtr{label}", updated=bad, transcript=t)  # resumable
    os.utime(d2 / "state.json", (long_ago, long_ago))
    os.utime(d2 / "events.jsonl", (long_ago, long_ago))
try:
    planned = {e["dir"].name for e in retention.plan(dws, now, is_claude=alive, home=home)}
except Exception as e:
    planned = f"raised {type(e).__name__}"
check("an unusable `updated` is doubt: nothing planned, old file or not", planned == set(), planned)
nokey = session(dws, "d0000001", sid="nokey", updated=0)
st = json.loads((nokey / "state.json").read_text()); del st["updated"]
(nokey / "state.json").write_text(json.dumps(st))
os.utime(nokey / "state.json", (long_ago, long_ago))
planned = {e["dir"].name: e["action"] for e in retention.plan(dws, now, is_claude=alive, home=home)}
check("a ledger with no `updated` key still ages by its file", planned == {"d0000001": "delete"}, planned)

# a symlinked .claude/maestro is never entered (ledger-shaped, hex-named, so only the symlink check stops it)
ws3 = tmp / "ws3"; (ws3 / ".claude").mkdir(parents=True)
real = tmp / "realmaestro"; real.mkdir(); session_dir = real / "dead0000"; session_dir.mkdir()
(session_dir / "state.json").write_text(json.dumps(LEDGER(session_id="d", updated=old)))
(ws3 / ".claude/maestro").symlink_to(real)
check("a symlinked maestro folder plans nothing", retention.plan(ws3, now, is_claude=alive, home=home) == [])

# `current`: missing is none; present but unreadable, empty or relative is doubt, so plan nothing
ws4 = new_ws(tmp, "ws4"); d4 = session(ws4, "dead0000", sid="d4", updated=old)
check("a missing current is no current session", len(retention.plan(ws4, now, is_claude=alive, home=home)) == 1)
(ws4 / ".claude/maestro/current").mkdir()
check("an unreadable current plans nothing", retention.plan(ws4, now, is_claude=alive, home=home) == [])
(ws4 / ".claude/maestro/current").rmdir()
(ws4 / ".claude/maestro/current").write_text("   \n")
check("an empty current plans nothing", retention.plan(ws4, now, is_claude=alive, home=home) == [])
(ws4 / ".claude/maestro/current").write_text("dead0000")
check("a relative current plans nothing", retention.plan(ws4, now, is_claude=alive, home=home) == [])

real2 = tmp / "real2"; real2.mkdir(); ws5 = tmp / "ws5"; (ws5 / ".claude").mkdir(parents=True)
(ws5 / ".claude/maestro").symlink_to(real2)
check("repos_under skips a symlinked maestro folder", retention.repos_under(ws5) == [])

# I1: a symlinked <repo>/.claude is never followed
par10 = tmp / "par10"; par10.mkdir(); repo10 = par10 / "repo"; repo10.mkdir()
realclaude = tmp / "realclaude"; (realclaude / "maestro").mkdir(parents=True)
(repo10 / ".claude").symlink_to(realclaude)
sd = realclaude / "maestro" / "b0000010"; sd.mkdir()
(sd / "state.json").write_text(json.dumps(LEDGER(session_id="x", updated=old)))
check("a symlinked .claude plans nothing", retention.plan(repo10, now, is_claude=alive, home=home) == [])
check("repos_under skips a symlinked .claude", retention.repos_under(par10) == [] and retention.repos_under(repo10) == [])

# C1: a folder swapped for a symlink between plan and apply
def user_files(d):
    d.mkdir()
    for n in ("state.json", "meta.json", "events.jsonl"):
        (d / n).write_text("user")
    return d


ws6 = new_ws(tmp, "ws6"); d6 = session(ws6, "b0000001", sid="s6", updated=old)
e6 = retention.plan(ws6, now, is_claude=alive, home=home)
uf = user_files(tmp / "userfiles")
shutil.rmtree(d6); d6.symlink_to(uf)
retention.apply(e6)
check("a session folder swapped for a link: the files it points at stay",
      all((uf / n).exists() for n in ("state.json", "meta.json", "events.jsonl")))

ws7 = new_ws(tmp, "ws7"); d7 = session(ws7, "b0000002", sid="s7", updated=old)
e7 = retention.plan(ws7, now, is_claude=alive, home=home)
outm = tmp / "outm"; outm.mkdir(); uf2 = user_files(outm / "b0000002")
(ws7 / ".claude/maestro").rename(ws7 / ".claude/maestro.moved")
(ws7 / ".claude/maestro").symlink_to(outm)
retention.apply(e7)
check("maestro swapped for a link: the files and the folder it points at stay",
      uf2.is_dir() and all((uf2 / n).exists() for n in ("state.json", "meta.json", "events.jsonl")))
check("an entry outside .claude/maestro is refused",
      retention.apply([{"dir": uf, "action": "delete", "files": [uf / "state.json"], "bytes": 0}]) ==
      {"sessions": 0, "trimmed": 0, "bytes": 0} and (uf / "state.json").exists())

# C2: liveness is three-way; unknown keeps the folder
ws8 = new_ws(tmp, "ws8")
session(ws8, "b0000003", sid="s8a", updated=old, pid=4242, transcript=make_transcript("s8a"))
session(ws8, "b0000004", sid="s8b", updated=old, pid=4242)
check("pid unknown: kept with a transcript and without",
      retention.plan(ws8, now, is_claude=lambda p: None, home=home) == [])
check("pid known dead: planned", len(retention.plan(ws8, now, is_claude=lambda p: False, home=home)) == 2)
ws8b = new_ws(tmp, "ws8b"); st = LEDGER(session_id="x", updated=old, pid="abc"); d8b = ws8b / ".claude/maestro/b0000005"; d8b.mkdir()
(d8b / "state.json").write_text(json.dumps(st))
check("a pid that is not an int is unknown: kept", retention.plan(ws8b, now, is_claude=alive, home=home) == [])
guard("pid_alive of this process is True", lambda: proc.pid_alive(os.getpid()) is True)
def _gone_pid():
    c = subprocess.Popen([sys.executable, "-c", "pass"]); c.wait()
    return proc.pid_alive(c.pid) is False
guard("pid_alive of an exited, waited-on child is False", _gone_pid)
guard("pid_alive of a non-pid is None", lambda: proc.pid_alive("x") is None and proc.pid_alive(0) is None and proc.pid_alive(True) is None)
guard("pid_is_claude of a python process is False", lambda: retention.pid_is_claude(os.getpid()) is False)
def _no_ps():
    empty = tmp / "emptypath"; empty.mkdir()
    code = ("import sys, os; sys.path.insert(0, sys.argv[1]); import retention; "
            "print(retention.pid_is_claude(os.getpid()))")
    env = {k: v for k, v in os.environ.items()}; env["PATH"] = str(empty)
    r = subprocess.run([sys.executable, "-c", code, str(PLUGIN)], capture_output=True, text=True, env=env)
    return r.stdout.strip() == "None"
guard("pid_is_claude with no ps answers None", _no_ps)

# C3: transcript_state is three-way; unknown keeps the folder
ws9 = new_ws(tmp, "ws9")
locked = home / ".claude/projects/locked"; locked.mkdir(parents=True)
(locked / "x.jsonl").write_text("x")
session(ws9, "b0000006", sid="s9", updated=old, transcript=locked / "x.jsonl")
os.chmod(locked, 0)
try:
    plan9 = retention.plan(ws9, now, is_claude=alive, home=home)
    st9 = retention.transcript_state({"transcript": str(locked / "x.jsonl")}, home)
finally:
    os.chmod(locked, stat.S_IRWXU)
check("an unreadable transcript folder: the session is kept", plan9 == [], plan9)
guard("and the state is unknown", lambda: st9 == "unknown")
other = home / ".claude/projects/some-other-name"; other.mkdir(parents=True)
(other / "othr1234.jsonl").write_text("x")
ws9b = new_ws(tmp, "ws9b"); d9b = session(ws9b, "b0000007", sid="othr1234", cwd="/nowhere", updated=old)
check("a transcript under another project folder name counts",
      retention.resumable({"session_id": "othr1234", "cwd": "/nowhere"}, home) is True
      and retention.transcript_path({"session_id": "othr1234", "cwd": "/nowhere"}, home) == other / "othr1234.jsonl")
p9 = retention.plan(ws9b, now, is_claude=alive, home=home)
check("and is planned at most as a trim", all(e["action"] == "trim" for e in p9) and len(p9) == 1, p9)
ws9c = new_ws(tmp, "ws9c")
(other / "link1234.jsonl").symlink_to(outside / "state.json")
session(ws9c, "b0000008", sid="link1234", cwd="/nowhere", updated=old)
check("a symlinked transcript keeps the session", retention.plan(ws9c, now, is_claude=alive, home=home) == [])
(other / "decoy.jsonl").write_text("x")
guard("a session id with * never reaches a glob",
      lambda: retention.transcript_state({"session_id": "*", "cwd": ""}, home) == "gone"
      and retention.transcript_state({"session_id": "a/b", "cwd": ""}, home) == "gone")

# R4: safety minors
ws11 = new_ws(tmp, "ws11")
deep = ws11 / ".claude/maestro/b0000009"; deep.mkdir()
(deep / "state.json").write_text("[" * 200000)
(deep / "events.jsonl").write_text("x")
guard("a deeply nested state.json is skipped, not a crash",
      lambda: retention.plan(ws11, now, is_claude=alive, home=home) == [] and (deep / "events.jsonl").exists())
check("a trailing newline is not a session name", retention.SESSION_DIR.fullmatch("abcdef12\n") is None
      and retention.SESSION_DIR.fullmatch("abcdef12") is not None)
nl = ws11 / ".claude/maestro/abcdef12\n"; nl.mkdir()
(nl / "state.json").write_text(json.dumps(LEDGER(session_id="n", updated=old)))
check("a folder named with a trailing newline is skipped", retention.plan(ws11, now, is_claude=alive, home=home) == [])

# round 2 (a): a missing projects folder is doubt, not "every transcript is gone"
home2 = tmp / "home2"; home2.mkdir()
ws12 = new_ws(tmp, "ws12"); d12 = session(ws12, "b000000a", sid="s12", updated=old)
guard("no ~/.claude at all and no recorded transcript: unknown",
      lambda: retention.transcript_state({"session_id": "s12", "cwd": "/x"}, home2) == "unknown")
check("and nothing is planned", retention.plan(ws12, now, is_claude=alive, home=home2) == [])
recdir = tmp / "recdir"; recdir.mkdir()
guard("a recorded transcript outside this machine's projects folder, parent present, file absent: unknown",
      lambda: retention.transcript_state({"transcript": str(recdir / "t.jsonl"), "session_id": "s", "cwd": ""}, home2) == "unknown")
ws13 = new_ws(tmp, "ws13"); d13 = session(ws13, "b000000b", sid="s13", updated=old, transcript=recdir / "t.jsonl")
check("and its session is not planned", retention.plan(ws13, now, is_claude=alive, home=home2) == [])
guard("projects present and the id nowhere in it: gone",
      lambda: retention.transcript_state({"session_id": "nowhere1", "cwd": "/q"}, home) == "gone")

# (c) the id check is a full match
(other / "abc\n.jsonl").write_text("x")
guard("an id with a trailing newline is not safe, so it is not globbed",
      lambda: retention._SAFE_ID.fullmatch("abc\n") is None
      and retention.transcript_state({"session_id": "abc\n", "cwd": ""}, home) == "gone")

# (b) state.json goes last
ws14 = new_ws(tmp, "ws14"); d14 = session(ws14, "b000000c", sid="s14", updated=old)
e14 = retention.plan(ws14, now, is_claude=alive, home=home)
order = []; real_unlink = os.unlink
def spy(path, *a, **kw):
    order.append(path); return real_unlink(path, *a, **kw)
os.unlink = spy
try:
    retention.apply(e14)
finally:
    os.unlink = real_unlink
check("state.json is unlinked last", len(order) == 3 and order[-1] == "state.json", order)

ws15 = new_ws(tmp, "ws15"); d15 = session(ws15, "b000000d", sid="s15", updated=old)
e15 = retention.plan(ws15, now, is_claude=alive, home=home)
(d15 / "events.jsonl").unlink(); (d15 / "events.jsonl").mkdir(); (d15 / "events.jsonl" / "x").write_text("x")
got15 = retention.apply(e15)
check("a later file that cannot be removed keeps state.json, so the job can be finished",
      (d15 / "state.json").exists() and not (d15 / "meta.json").exists() and got15["sessions"] == 0, got15)
shutil.rmtree(d15 / "events.jsonl"); (d15 / "events.jsonl").write_text("x")
got15 = retention.apply(retention.plan(ws15, now, is_claude=alive, home=home))
check("and a second plan and apply finishes it", not d15.exists() and got15["sessions"] == 1, got15)

# (d) a session counts only when its state.json was removed
ws16 = new_ws(tmp, "ws16"); d16 = session(ws16, "b000000e", sid="s16", updated=old)
e16 = retention.plan(ws16, now, is_claude=alive, home=home)
(d16 / "state.json").unlink(); (d16 / "state.json").mkdir(); (d16 / "state.json" / "x").write_text("x")
check("a session whose state.json could not be removed is not counted",
      retention.apply(e16)["sessions"] == 0 and (d16 / "state.json" / "x").exists())

# addendum (a): a broken session id is doubt for a hex folder; a recorded pid is checked first
ws20 = new_ws(tmp, "ws20"); MISSING = object(); n20 = [0]
def raw(ws_, name, sid, upd, pid=None, mtime=None):
    d = ws_ / ".claude/maestro" / name; d.mkdir()
    st = LEDGER(updated=upd)
    if sid is not MISSING:
        st["session_id"] = sid
    if pid is not None:
        st["pid"] = pid
    (d / "state.json").write_text(json.dumps(st)); (d / "events.jsonl").write_text("x")
    if mtime is not None:
        os.utime(d / "state.json", (mtime, mtime))
    return d
broken = []
for sid in (MISSING, "", 123, ["abc"]):
    for upd in (now - 5, old):
        for pid in (None, 999, 111):
            n20[0] += 1; broken.append(raw(ws20, f"c{n20[0]:07x}", sid, upd, pid).name)
check("a hex folder with a broken session id is never planned, fresh or old, dead pid or none or live",
      retention.plan(ws20, now, is_claude=alive, home=home) == [], [e["dir"].name for e in retention.plan(ws20, now, is_claude=alive, home=home)])
ws21 = new_ws(tmp, "ws21"); raw(ws21, "nosessio", MISSING, old, pid=111)
check("nosessio with a live pid is kept", retention.plan(ws21, now, is_claude=alive, home=home) == [])
ws21b = new_ws(tmp, "ws21b"); raw(ws21b, "nosessio", MISSING, old)
check("nosessio with no pid and no session id is still pruned",
      [e["action"] for e in retention.plan(ws21b, now, is_claude=alive, home=home)] == ["delete"])
check("a live pid keeps a folder whatever the id says", retention.plan(ws21, now, is_claude=lambda p: True, home=home) == [])
ws21c = new_ws(tmp, "ws21c"); raw(ws21c, "c0000fff", "", old, pid=111)
check("an unknown pid with a broken id is kept", retention.plan(ws21c, now, is_claude=lambda p: None, home=home) == [])

# addendum (b): CLAUDE_CONFIG_DIR
cfg = tmp / "cfg"; (cfg / "projects/p").mkdir(parents=True); (cfg / "projects/p/cfgsid.jsonl").write_text("x")
home3 = tmp / "home3"; (home3 / ".claude/projects").mkdir(parents=True)
def ts_in_sub(set_cfg):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import retention; "
            "print(retention.transcript_state({'session_id': 'cfgsid', 'cwd': '/zz'}))")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    env["HOME"] = str(home3)
    if set_cfg:
        env["CLAUDE_CONFIG_DIR"] = str(cfg)
    return subprocess.run([sys.executable, "-c", code, str(PLUGIN)], capture_output=True, text=True, env=env).stdout.strip()
guard("CLAUDE_CONFIG_DIR is where transcripts are looked for", lambda: ts_in_sub(True) == "present")
guard("unset, behaviour is as before", lambda: ts_in_sub(False) == "gone")
guard("config_dir(home) is home/.claude", lambda: retention.config_dir(home3) == home3 / ".claude")

# addendum (c): an impossible updated is doubt
ws22 = new_ws(tmp, "ws22")
for i, bad in enumerate((0, -1, -5e300)):
    raw(ws22, f"d{i:07x}", "sid" + str(i), bad, mtime=old)
check("an updated of 0 or below is doubt, not an age", retention.plan(ws22, now, is_claude=alive, home=home) == [])

# addendum round 2: nosessio ages like any ledger
ws23 = new_ws(tmp, "ws23"); d23 = raw(ws23, "nosessio", MISSING, now - 5)
check("a fresh nosessio with no pid is kept", retention.plan(ws23, now, is_claude=alive, home=home) == [])
st23 = json.loads((d23 / "state.json").read_text()); st23["pid"] = None
(d23 / "state.json").write_text(json.dumps(st23))
check("a fresh nosessio with pid null is kept", retention.plan(ws23, now, is_claude=alive, home=home) == [])
st23["updated"] = old; (d23 / "state.json").write_text(json.dumps(st23))
check("an old nosessio with pid null is pruned", [e["action"] for e in retention.plan(ws23, now, is_claude=alive, home=home)] == ["delete"])

# an impossibly early time is doubt (earlier than 2020-01-01)
check("the earliest believable time is named", retention.MIN_PLAUSIBLE_TIME == 1577836800)
ws24 = new_ws(tmp, "ws24")
for i, bad in enumerate((1.0, 5e-324, 1577836799)):
    raw(ws24, f"e{i:07x}", "sid" + str(i), bad, mtime=old)
d24 = raw(ws24, "e0000009", "sidm", 1.0); st = json.loads((d24 / "state.json").read_text()); del st["updated"]
(d24 / "state.json").write_text(json.dumps(st)); os.utime(d24 / "state.json", (1.0, 1.0))
check("an updated before 2020, or an mtime that early, is doubt", retention.plan(ws24, now, is_claude=alive, home=home) == [])
ws24b = new_ws(tmp, "ws24b"); raw(ws24b, "e000000a", "sidr", 1577836800 + 86400)
check("a real old time is still an age", [e["action"] for e in retention.plan(ws24b, now, is_claude=alive, home=home)] == ["delete"])

# an id that cannot be searched is doubt in a hex folder
ws25 = new_ws(tmp, "ws25")
for i, odd in enumerate(("abc def", "abc\n", "a/b", "*")):
    raw(ws25, f"f{i:07x}", odd, old)
check("a hex folder whose session id cannot be searched is kept", retention.plan(ws25, now, is_claude=alive, home=home) == [])

# A1: a ledger written on another machine, or in a container sharing the repo,
# is never judged by this machine's evidence.
def a1_ledger(ws_, name, sid, *, updated, pid=MISSING, root_status="idle", transcript=None,
              machine=MISSING, agents=None):
    d = ws_ / ".claude/maestro" / name; d.mkdir()
    st = {"session_id": sid, "cwd": str(ws_), "updated": updated,
          "nodes": {"root": {"id": "root", "status": root_status}, **(agents or {})}}
    if pid is not MISSING:
        st["pid"] = pid
    if transcript is not None:
        st["transcript"] = str(transcript)
    if machine is not MISSING:
        st["machine"] = machine
    (d / "state.json").write_text(json.dumps(st))
    (d / "events.jsonl").write_text("x"); (d / "meta.json").write_text("{}")
    return d


def actions(ws_, is_claude=alive, home_=home):
    return [e["action"] for e in retention.plan(ws_, now, is_claude=is_claude, home=home_)]


CONT = "c0a1a1a1-0000-0000-0000-000000000000"
ws30 = new_ws(tmp, "ws30")
a1_ledger(ws30, CONT[:8], CONT, updated=now - 30, pid=1, root_status="running",
          transcript=f"/home/node/.claude/projects/-workspace/{CONT}.jsonl",
          agents={"a1": {"id": "a1", "status": "running"}})
check("A1: a container's ledger updated 30 seconds ago (pid 1, transcript under /home/node) is not planned",
      actions(ws30, is_claude=lambda p: False) == [], actions(ws30, is_claude=lambda p: False))
ws30b = new_ws(tmp, "ws30b")
a1_ledger(ws30b, CONT[:8], CONT, updated=old, pid=1, root_status="running",
          transcript=f"/home/node/.claude/projects/-workspace/{CONT}.jsonl")
check("A1: the same ledger 40 days old is still not planned (its transcript is recorded elsewhere)",
      actions(ws30b, is_claude=lambda p: False) == [], actions(ws30b, is_claude=lambda p: False))
ws31 = new_ws(tmp, "ws31"); a1_ledger(ws31, "c1000001", "gracea1", updated=now - 2 * 3600, pid=999, root_status="done")
check("A1: a dead pid, root done, no transcript, updated 2 hours ago: not planned (a day's grace)",
      actions(ws31) == [], actions(ws31))
ws32 = new_ws(tmp, "ws32"); a1_ledger(ws32, "c1000002", "gracea2", updated=now - 2 * 86400, pid=999, root_status="done")
check("A1: the same updated 2 days ago: delete", actions(ws32) == ["delete"], actions(ws32))
otherhome = tmp / "otherhome"; (otherhome / ".claude/projects/p").mkdir(parents=True)
ws33 = new_ws(tmp, "ws33")
a1_ledger(ws33, "c1000003", "elsewh1", updated=old, transcript=otherhome / ".claude/projects/p/elsewh1.jsonl")
check("A1: a transcript recorded under another home, its projects folder present: not planned even at 40 days",
      actions(ws33) == [], actions(ws33))
guard("A1: and its transcript state is unknown",
      lambda: retention.transcript_state({"transcript": str(otherhome / ".claude/projects/p/elsewh1.jsonl"),
                                          "session_id": "elsewh1", "cwd": ""}, home) == "unknown")
ws34 = new_ws(tmp, "ws34")
a1_ledger(ws34, "c1000004", "ownpr1", updated=old, transcript=home / ".claude/projects/vanished-folder/ownpr1.jsonl")
check("A1: a transcript recorded in this machine's own projects folder, file and folder gone, 40 days: delete",
      actions(ws34) == ["delete"], actions(ws34))
outdir = tmp / "outdir"; outdir.mkdir()
(home / ".claude/projects/linkout").symlink_to(outdir)
ws35 = new_ws(tmp, "ws35")
a1_ledger(ws35, "c1000005", "linkout1", updated=old, transcript=home / ".claude/projects/linkout/linkout1.jsonl")
check("A1: a recorded path whose folder in projects is a link out of it is doubt: not planned",
      actions(ws35) == [], actions(ws35))
ODD = ("", "rel/x.jsonl", "/a\0b.jsonl", "/" + "a" * 100000, "/" + "/".join(["b" * 200] * 600))
guard("A1: an odd recorded path (empty, relative, NUL, very long) never raises and is never inside projects",
      lambda: all(retention._in_own_projects(p, home) is False for p in ODD)
      and all(retention.transcript_state({"transcript": p, "session_id": "oddp1", "cwd": ""}, home)
              in ("unknown", "gone") for p in ODD))
guard("A1: and only the empty one (not a recorded path) can be gone",
      lambda: [retention.transcript_state({"transcript": p, "session_id": "oddp1", "cwd": ""}, home)
               for p in ODD] == ["gone", "unknown", "unknown", "unknown", "unknown"])
# R22: each ledger records a random id for the machine it runs on, kept in
# <config>/maestro-machine-id. A ledger naming another machine, or naming one
# when this machine's id cannot be read, is never judged by this machine.
ID_FILE = "maestro-machine-id"
X = "0123456789abcdef0123456789abcdef"
Y = "fedcba9876543210fedcba9876543210"
_nm = [0]


def id_home(kind):
    """A temp home with a projects folder, its id file as `kind` says."""
    _nm[0] += 1
    h = tmp / f"idhome{_nm[0]}-{kind}"; (h / ".claude/projects").mkdir(parents=True)
    f = h / ".claude" / ID_FILE
    if kind == "valid":
        f.write_text(X + "\n")
    elif kind == "garbage":
        f.write_text("not a machine id\n")
    elif kind == "link":
        real_id = tmp / f"idreal{_nm[0]}"; real_id.write_text(X + "\n"); f.symlink_to(real_id)
    elif kind == "folder":
        f.mkdir()
    return h                            # "missing": no id file at all


def machine_actions(h, machine):
    _nm[0] += 1
    w = new_ws(tmp, f"ws36-{_nm[0]}")
    a1_ledger(w, "c1000006", "machx1", updated=old, machine=machine)
    return actions(w, home_=h)


hX = id_home("valid")
guard("R22: machine_id reads this machine's id from <home>/.claude", lambda: retention.machine_id(hX) == X)
for label, m, want in (("another machine's id", Y, []), ("this machine's id", X, ["delete"]),
                       ("no", MISSING, ["delete"]), ("a malformed (5)", 5, []),
                       ("this machine's id in upper case as its", X.upper(), [])):
    got = machine_actions(hX, m)
    check(f"R22: {label} machine, 40 days old, no transcript: " + ("delete" if want else "not planned"),
          got == want, got)
for kind in ("missing", "garbage", "link", "folder"):
    h = id_home(kind)
    got = (retention.machine_id(h), machine_actions(h, X), machine_actions(h, MISSING))
    check(f"R22: this machine's id file {kind}: no id; a ledger recording one is not planned, "
          "one with no machine is still delete", got == (None, [], ["delete"]), got)

hC = tmp / "idcreate"; (hC / ".claude").mkdir(parents=True)
check("R22: reading alone never creates the id", retention.machine_id(hC) is None and not (hC / ".claude" / ID_FILE).exists())
first, second = retention.machine_id(hC, create=True), retention.machine_id(hC, create=True)
check("R22: machine_id(create=True) creates a valid id, 32 lowercase hex and a newline",
      isinstance(first, str) and re.fullmatch(r"[0-9a-f]{32}", first) is not None
      and (hC / ".claude" / ID_FILE).read_text() == first + "\n", first)
check("R22: a second call returns the same id", second == first, (first, second))
check("R22: and no temp file is left in the folder", sorted(os.listdir(hC / ".claude")) == [ID_FILE],
      sorted(os.listdir(hC / ".claude")))
hN = tmp / "idnoconfig"; hN.mkdir()
check("R22: with the config folder missing: None, and nothing is created",
      retention.machine_id(hN, create=True) is None and list(hN.iterdir()) == [], list(hN.iterdir()))
hD = tmp / "iddangle"; (hD / ".claude").mkdir(parents=True); dangle = tmp / "id-dangle-target"
(hD / ".claude" / ID_FILE).symlink_to(dangle)
check("R22: an id path that is a dangling link: None, nothing written through it, the link kept",
      retention.machine_id(hD, create=True) is None and not os.path.lexists(dangle)
      and os.readlink(hD / ".claude" / ID_FILE) == str(dangle) and os.listdir(hD / ".claude") == [ID_FILE],
      (os.path.lexists(dangle), os.listdir(hD / ".claude")))
hLk = tmp / "idlinkvalid"; (hLk / ".claude").mkdir(parents=True); linked = tmp / "id-link-target"
linked.write_text(X + "\n"); (hLk / ".claude" / ID_FILE).symlink_to(linked)
check("R22: an id path that is a link to a valid id: None, the target unchanged, the link kept",
      retention.machine_id(hLk, create=True) is None and linked.read_text() == X + "\n"
      and os.readlink(hLk / ".claude" / ID_FILE) == str(linked) and os.listdir(hLk / ".claude") == [ID_FILE])
GARBAGE = b"garbage\x00\xff not an id\n"
hG = tmp / "idgarbage"; (hG / ".claude").mkdir(parents=True); (hG / ".claude" / ID_FILE).write_bytes(GARBAGE)
check("R22: a garbage id file: None, and its bytes are unchanged",
      retention.machine_id(hG, create=True) is None and (hG / ".claude" / ID_FILE).read_bytes() == GARBAGE
      and os.listdir(hG / ".claude") == [ID_FILE])
CONTENTS = ((X + "\n", X), (X, X), ("  " + X + " \n", X), (X.upper() + "\n", None), (X[:31] + "\n", None),
            (X + "0\n", None), (X + "\n" + X + "\n", None), (X + " " * 64, None), ("", None))
got = []
for i, (text, _) in enumerate(CONTENTS):
    hK = tmp / f"idcontent{i}"; (hK / ".claude").mkdir(parents=True); (hK / ".claude" / ID_FILE).write_text(text)
    got.append(retention.machine_id(hK, create=True))
check("R22: only a full 32-character lowercase hex id, spaces around it aside, is an id; nothing over 64 bytes",
      got == [want for _, want in CONTENTS], got)
ID_SUB = ("import sys; sys.path.insert(0, sys.argv[1]); import retention; from pathlib import Path; "
          "print(retention.machine_id(Path(sys.argv[2]), create=True))")
hF = tmp / "idfifo"; (hF / ".claude").mkdir(parents=True); os.mkfifo(hF / ".claude" / ID_FILE)
try:
    gotF = subprocess.run([sys.executable, "-c", ID_SUB, str(PLUGIN), str(hF)], capture_output=True,
                          text=True, timeout=60).stdout.strip()
except subprocess.TimeoutExpired:
    gotF = "hung"
check("R22: an id path that is a FIFO: None, without hanging", gotF == "None", gotF)
ID_RACE = """
import sys, time
sys.path.insert(0, sys.argv[1]); import retention
from pathlib import Path
go = float(sys.argv[3])
while time.time() < go: pass
print(retention.machine_id(Path(sys.argv[2]), create=True))
"""
race_bad = []
for i in range(20):
    hR = tmp / f"idrace{i}"; (hR / ".claude").mkdir(parents=True)
    go = time.time() + 0.8
    ps = [subprocess.Popen([sys.executable, "-c", ID_RACE, str(PLUGIN), str(hR), str(go)],
                           stdout=subprocess.PIPE, text=True) for _ in range(3)]
    outs = [p_.communicate()[0].strip() for p_ in ps]
    on_disk = (hR / ".claude" / ID_FILE).read_text()
    if not (len(set(outs)) == 1 and on_disk == outs[0] + "\n" and re.fullmatch(r"[0-9a-f]{32}", outs[0])
            and os.listdir(hR / ".claude") == [ID_FILE]):
        race_bad.append((i, outs, on_disk, os.listdir(hR / ".claude")))
check("R22: hooks racing to create the id all get the same one, and no temp file is left (20 trials)",
      race_bad == [], race_bad)
home_file = tmp / "id-home-is-a-file"; home_file.write_text("x")
guard("R22: machine_id never raises, whatever home it is given",
      lambda: all(retention.machine_id(h_, create=c_) is None
                  for h_ in (tmp / "no-such-home", home_file, "\0bad") for c_ in (False, True))
      and home_file.read_text() == "x" and not (tmp / "no-such-home").exists())

cfgR = Path(replay.ENV["CLAUDE_CONFIG_DIR"])
c_m1 = replay.Conductor(PLUGIN, replay.workspace(), "c1000007-0000-0000-0000-000000000000")
c_m1.fire(hook_event_name="SessionStart", source="startup")
c_m2 = replay.Conductor(PLUGIN, replay.workspace(), "c1000008-0000-0000-0000-000000000000")
c_m2.fire(hook_event_name="SessionStart", source="startup")
s_m1, s_m2 = c_m1.state(), c_m2.state()
idR = (cfgR / ID_FILE).read_text().strip() if (cfgR / ID_FILE).is_file() else None
check("R22: a replayed SessionStart records `machine` equal to the id file in the config folder this test set up",
      idR is not None and re.fullmatch(r"[0-9a-f]{32}", idR) is not None and s_m1.get("machine") == idR,
      (s_m1.get("machine"), idR))
check("R22: a second replayed SessionStart in another workspace records the same id",
      s_m2.get("machine") == s_m1.get("machine") == idR, (s_m2.get("machine"), s_m1.get("machine")))
check("R22: no state.json the hook wrote contains `host`", "host" not in s_m1 and "host" not in s_m2,
      (s_m1.get("host"), s_m2.get("host")))

# A3: `current` is written and read without following a link or hanging, and
# names its folder by identity, not by spelling.
wsCL = replay.workspace(); (wsCL / ".claude/maestro").mkdir()
cur_target = tmp / "current-target.txt"; cur_target.write_text("user file")
(wsCL / ".claude/maestro/current").symlink_to(cur_target)
c_cl = replay.Conductor(PLUGIN, wsCL, "c2000001-0000-0000-0000-000000000000")
c_cl.fire(hook_event_name="SessionStart", source="startup")
check("A3: a `current` that is a symlink: the file it points at is unchanged after a hook run",
      cur_target.read_text() == "user file" and (wsCL / ".claude/maestro/current").is_symlink(),
      cur_target.read_text())
check("A3: and the hook still writes its ledger", (c_cl.dir / "state.json").is_file())
wsCF = replay.workspace(); (wsCF / ".claude/maestro").mkdir(); os.mkfifo(wsCF / ".claude/maestro/current")
try:
    rCF = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], capture_output=True, text=True,
                         env=replay.ENV, timeout=60,
                         input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(wsCF),
                                           "session_id": "c2000002-0000-0000-0000-000000000000"}))
    gotCF = (rCF.returncode, rCF.stderr)
except subprocess.TimeoutExpired:
    gotCF = "hung"
check("A3: a `current` that is a FIFO: the hook does not hang on it", gotCF == (0, ""), gotCF)

PLAN_SUB = ("import sys, json; sys.path.insert(0, sys.argv[1]); import retention; from pathlib import Path; "
            "print(json.dumps([e['dir'].name for e in retention.plan(Path(sys.argv[2]), float(sys.argv[3]), "
            "is_claude=lambda p: False, home=Path(sys.argv[4]))]))")
wsQ = new_ws(tmp, "wsFifo"); session(wsQ, "dead00f1", sid="deadf1", updated=old)
os.mkfifo(wsQ / ".claude/maestro/current")
try:
    rQ = subprocess.run([sys.executable, "-c", PLAN_SUB, str(PLUGIN), str(wsQ), repr(now), str(home)],
                        capture_output=True, text=True, timeout=60,
                        env={k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"})
    gotQ = rQ.stdout.strip() or rQ.stderr
except subprocess.TimeoutExpired:
    gotQ = "hung"
check("A3: a `current` that is a FIFO: plan does not hang, and plans nothing for that repo", gotQ == "[]", gotQ)
wsQL = new_ws(tmp, "wsCurLink"); session(wsQL, "dead00f2", sid="deadf2", updated=old)
(tmp / "cur-elsewhere.txt").write_text(str(tmp / "no-such-session"))
(wsQL / ".claude/maestro/current").symlink_to(tmp / "cur-elsewhere.txt")
check("A3: a `current` that is a symlink is doubt: nothing planned", actions(wsQL) == [], actions(wsQL))

import unicodedata
NFC, NFD = unicodedata.normalize("NFC", "café-a3"), unicodedata.normalize("NFD", "café-a3")
wsU = new_ws(tmp, NFC); dU = session(wsU, "dead00e1", sid="deade1", updated=old)
if (tmp / NFD).is_dir():
    for label, written, planned_as in (("NFD, the repo addressed in NFC", NFD, NFC),
                                       ("NFC, the repo addressed in NFD", NFC, NFD)):
        (wsU / ".claude/maestro/current").write_text(str(tmp / written / ".claude/maestro/dead00e1"))
        got = [e["dir"].name for e in retention.plan(tmp / planned_as, now, is_claude=alive, home=home)]
        check(f"A3: `current` written in {label}: its folder is still the current one, not planned", got == [], got)
else:
    print("  (A3 Unicode-form checks skipped: this filesystem tells NFC and NFD names apart)")
check("A3: a `current` naming no folder that exists protects nothing, as before",
      (wsU / ".claude/maestro/current").write_text(str(tmp / "gone-folder")) is not None
      and actions(wsU) == ["delete"], actions(wsU))

# R20: a hand-written `current` spelled with `..` past a component that does not
# exist, or is not a folder, still names its folder. Each workspace has two
# ended, transcript-less sessions idle 40 days: the one `current` names, and one
# that must still be planned (so "nothing planned" from doubt cannot pass here).
def r20(label, pointer):
    w = new_ws(tmp, f"wsR20-{label}")
    session(w, "dead0020", sid="dead0020", updated=old)
    session(w, "dead0021", sid="dead0021", updated=old)
    m = w / ".claude/maestro"
    (m / "current").write_text(pointer(m))
    return {e["dir"].name: e["action"] for e in retention.plan(w, now, is_claude=alive, home=home)}


got = r20("nosuch", lambda m: f"{m}/nosuch/../dead0020")
check("R20: `current` = <maestro>/nosuch/../<id>: that folder is not planned",
      got == {"dead0021": "delete"}, got)
got = r20("statejson", lambda m: f"{m}/dead0021/state.json/../../dead0020")
check("R20: `current` = <maestro>/<other-session>/state.json/../../<id>: that folder is not planned",
      got == {"dead0021": "delete"}, got)
got = r20("nothere", lambda m: f"{m}/nosuch/../nothere")
check("R20: `current` = <maestro>/nosuch/../nothere names nothing: it protects nothing, both still planned",
      got == {"dead0020": "delete", "dead0021": "delete"}, got)
lockedR20 = None
try:
    def _locked_pointer(m):
        global lockedR20
        lockedR20 = m / "locked"; (lockedR20 / "dead0020").mkdir(parents=True)
        os.chmod(lockedR20, 0)
        return f"{m}/nosuch/../locked/dead0020"
    got = r20("locked", _locked_pointer)
finally:
    if lockedR20 is not None:
        os.chmod(lockedR20, stat.S_IRWXU)
check("R20: a `..` pointer whose real path cannot be looked at is doubt: nothing planned", got == {}, got)

# A4: a repo swapped for a link between plan and apply is not followed
wsR = new_ws(tmp, "wsSwapRepo"); session(wsR, "dead00b4", sid="deadb4", updated=old)
eR = retention.plan(wsR, now, is_claude=alive, home=home)
stR = os.stat(wsR)
check("A4: each plan entry records the repo's identity",
      len(eR) == 1 and eR[0].get("repo_id") == (stR.st_dev, stR.st_ino), eR)
otherR = tmp / "otherRepo"; ufR = otherR / ".claude/maestro/dead00b4"; ufR.mkdir(parents=True)
for n in ("state.json", "meta.json", "events.jsonl"):
    (ufR / n).write_text("user")
wsR.rename(tmp / "wsSwapRepo.moved"); wsR.symlink_to(otherR)
gotR = retention.apply(eR)
check("A4: a repo swapped for a link after planning: the files it now points at stay",
      all((ufR / n).is_file() and (ufR / n).read_text() == "user" for n in ("state.json", "meta.json", "events.jsonl"))
      and gotR == {"sessions": 0, "trimmed": 0, "bytes": 0}, (gotR, sorted(p.name for p in ufR.parent.rglob("*"))))
check("A4: an entry with no repo identity is skipped",
      retention.apply([{**eR[0], "repo_id": None}]) == {"sessions": 0, "trimmed": 0, "bytes": 0}
      and (ufR / "state.json").exists())

# CLI
parent = tmp / "parent"; parent.mkdir()
ws2 = new_ws(parent, "repo2")
d2 = session(ws2, "dead0000", sid="dead2", updated=old)
dead2_state = d2 / "state.json"
r = run_cli(str(parent)); check("dry run by default", r.returncode == 0 and r.stdout.startswith("DRY RUN — nothing deleted") and dead2_state.exists(), r.stdout + r.stderr)
check("reports per repo", "1 session(s) to remove" in r.stdout and "MB" in r.stdout, r.stdout)
r = run_cli("--apply", str(parent)); check("--apply deletes", not dead2_state.exists() and "DRY RUN" not in r.stdout, r.stdout + r.stderr)
check("--apply reports what was removed", "repo2: removed 1 session(s), trimmed 0 log(s)" in r.stdout and "to remove" not in r.stdout, r.stdout)
check("a missing root is skipped", run_cli(str(tmp / "nope")).returncode == 0)
check("repos_under finds the repo", retention.repos_under(parent) == [ws2])
import board; check("board keeps the name", board.session_live is retention.session_live)

# the prune starts by itself: once a day, at a session start, detached
import ledger
calls = []
fake = lambda argv, **kw: calls.append((argv, kw)) or types.SimpleNamespace(pid=1)
_n = [0]


def fresh_dir():
    _n[0] += 1
    w = new_ws(tmp, f"fresh{_n[0]}")
    dd = w / ".claude/maestro/abcd00ff"; dd.mkdir()
    return dd


wsP = new_ws(tmp, "wsP")
dP = wsP / ".claude/maestro/abcd0000"; dP.mkdir()
SID = "abcd0001-0000-0000-0000-000000000000"
start = {"hook_event_name": "SessionStart", "source": "startup", "session_id": SID}
os.environ.pop("MAESTRO_RETENTION", None)
check("a startup starts the prune", ledger.maybe_prune(start, dP, popen=fake) is True and len(calls) == 1)
argv, kw = calls[0]
check("it runs retention --apply on the repo", argv[1].endswith("retention.py") and argv[2:] == ["--apply", "--repo", str(wsP)])
check("detached and silent", kw.get("start_new_session") is True and kw.get("stdout") == subprocess.DEVNULL and kw.get("stdin") == subprocess.DEVNULL and kw.get("stderr") == subprocess.DEVNULL)
check("the stamp is written", (wsP / ".claude/maestro/.pruned-at").is_file())
check("a second start the same day does nothing", ledger.maybe_prune(start, dP, popen=fake) is False and len(calls) == 1)
os.utime(wsP / ".claude/maestro/.pruned-at", (time.time() - 90000,) * 2)
check("a day later it runs again", ledger.maybe_prune(start, dP, popen=fake) is True)
for src in ("resume", "clear", "compact"):
    check(f"not on {src}", ledger.maybe_prune({**start, "source": src}, fresh_dir(), popen=fake) is False)
check("not inside a subagent", ledger.maybe_prune({**start, "agent_id": "a1"}, fresh_dir(), popen=fake) is False)
check("not on other events", ledger.maybe_prune({**start, "hook_event_name": "Stop"}, fresh_dir(), popen=fake) is False)
os.environ["MAESTRO_RETENTION"] = "0"
check("switched off by MAESTRO_RETENTION=0", ledger.maybe_prune(start, fresh_dir(), popen=fake) is False)
os.environ.pop("MAESTRO_RETENTION")
boom = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))
check("a failure to start is swallowed", ledger.maybe_prune(start, fresh_dir(), popen=boom) is False)
check("replays never prune", replay.ENV.get("MAESTRO_RETENTION") == "0")
# end to end, through the real hook, switched on for this one run
wsE = new_ws(tmp, "wsE")
deadE = session(wsE, "dead0004", sid="dead0004-0000-0000-0000-000000000000", updated=old)
deadE_state = deadE / "state.json"
# The temp home is the config folder too, for the hook (its machine id) and the
# sweep it starts (transcripts and the id it compares against).
env = {**replay.ENV, "MAESTRO_RETENTION": "1", "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}
t0 = time.time()
r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps({**start, "cwd": str(wsE)}),
                   capture_output=True, text=True, env=env)
try:
    out = json.loads(r.stdout)
except ValueError:
    out = {}
hso = out.get("hookSpecificOutput", {})
check("the hook returns at once and prints nothing",
      r.returncode == 0 and r.stderr == "" and r.stdout.count("\n") == 1
      and hso.get("hookEventName") == "SessionStart"
      and hso.get("additionalContext", "").startswith("Maestro scripts:")
      and time.time() - t0 < 3, r.stdout + r.stderr)


def wait_until(fn, secs):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return fn()


check("and the dead session there is gone soon after", wait_until(lambda: not deadE_state.exists(), 10))
stE = json.loads((wsE / ".claude/maestro" / SID[:8] / "state.json").read_text())
check("R22: the hook's own ledger there records the id in the config folder it was given, and no `host`",
      retention.machine_id(home) is not None and stE.get("machine") == retention.machine_id(home)
      and "host" not in stE, (stE.get("machine"), retention.machine_id(home)))

# the stamp is claimed atomically and never through a link
def stamp_repo(name):
    w = new_ws(tmp, name)
    dd = w / ".claude/maestro/abcd00ee"; dd.mkdir()
    return w, dd, w / ".claude/maestro/.pruned-at"


calls.clear()
wl, dl, sl = stamp_repo("wsLink")
target = tmp / "precious.txt"; target.write_text("precious user data")
os.utime(target, (time.time() - 2 * 86400,) * 2)
sl.symlink_to(target)
check("a stamp that is a symlink: no prune", ledger.maybe_prune(start, dl, popen=fake) is False and not calls)
check("and its target is untouched, the link still a link",
      target.read_text() == "precious user data" and sl.is_symlink())
wd, dd_, sd = stamp_repo("wsDangle")
gone = tmp / "not-there.txt"; sd.symlink_to(gone)
check("a dangling stamp link: no prune and nothing created at its target",
      ledger.maybe_prune(start, dd_, popen=fake) is False and not gone.exists() and not calls)
wm, dm, _ = stamp_repo("wsLinkDir")
real_m = tmp / "realmaestro"; shutil.move(str(wm / ".claude/maestro"), real_m)
(wm / ".claude/maestro").symlink_to(real_m)
check("a .claude/maestro that is a symlink: no prune, nothing created",
      ledger.maybe_prune(start, wm / ".claude/maestro/abcd00ee", popen=fake) is False
      and not (real_m / ".pruned-at").exists() and not calls)
wh, dh, sh = stamp_repo("wsHardLink")
precious_h = tmp / "precious-hard.txt"; precious_h.write_text("precious user data")
os.utime(precious_h, (time.time() - 2 * 86400,) * 2)
os.link(precious_h, sh)
check("A3: a stamp that is a hard link to another file: no prune",
      ledger.maybe_prune(start, dh, popen=fake) is False and not calls, calls)
check("A3: and that file is untouched", precious_h.read_text() == "precious user data")

RACE = """
import sys, time, os
sys.path.insert(0, sys.argv[1]); import ledger
from pathlib import Path
d, log, go = Path(sys.argv[2]), sys.argv[3], float(sys.argv[4])
while time.time() < go: pass
pop = lambda argv, **kw: open(log, "a").write("x\\n")
ledger.maybe_prune({"hook_event_name": "SessionStart", "source": "startup"}, d, popen=pop)
"""
race_ok, race_detail = True, []
for i in range(20):
    wr, dr, _ = stamp_repo(f"wsRace{i}")
    log = tmp / f"race{i}.log"; log.write_text("")
    go = time.time() + 1.0
    ps = [subprocess.Popen([sys.executable, "-c", RACE, str(PLUGIN), str(dr), str(log), str(go)],
                           env={k: v for k, v in os.environ.items() if k != "MAESTRO_RETENTION"})
          for _ in range(2)]
    for p_ in ps:
        p_.wait()
    n = len(log.read_text().splitlines())
    if n != 1:
        race_ok = False; race_detail.append((i, n))
check("two sessions starting together start exactly one prune (20 trials)", race_ok, race_detail)

# --repo is exactly that repo, never its children
par = new_ws(tmp, "repoParent"); kid = new_ws(par, "kidRepo")
dpar = session(par, "dead0010", sid="dead0010-0000-0000-0000-000000000000", updated=old)
dkid = session(kid, "dead0011", sid="dead0011-0000-0000-0000-000000000000", updated=old)
run_cli("--apply", "--repo", str(par))
check("--repo sweeps only that repo, not the repos under it", not dpar.exists() and (dkid / "state.json").exists())

# A2: a flag is never taken as --repo's value, and an unknown flag is a usage error
for i, (label, argv) in enumerate((
        ("--repo followed by a flag", ("--repo", "--apply", "{par}")),
        ("--repo with a value starting with -", ("--apply", "--repo", "-x", "{par}")),
        ("--repo with no value", ("--apply", "{par}", "--repo")),
        ("an unknown flag", ("--apply", "--bogus", "{par}")),
        ("an unknown --flag=value", ("--apply", "--repo={ws}")))):
    parA2 = tmp / f"parentA2-{i}"; parA2.mkdir(); wsA2 = new_ws(parA2, "repoA2")
    dA2 = session(wsA2, "dead00a2", sid="dead00a2-0000-0000-0000-000000000000", updated=old)
    r = run_cli(*(a.format(par=parA2, ws=wsA2) for a in argv))
    check(f"A2: {label} is a usage error: exit 2, one line on stderr, nothing planned, nothing deleted",
          r.returncode == 2 and r.stdout == "" and r.stderr.count("\n") == 1 and r.stderr.strip()
          and (dA2 / "state.json").exists(), (r.returncode, r.stdout, r.stderr))

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all retention checks passed")
