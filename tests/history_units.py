#!/usr/bin/env python3
"""Checks for the live-only rail, the one-line summary and History
(maestro/scripts/board.py).

    python3 tests/history_units.py

Exit code is 0 when every check passes.
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import PLUGIN, REPO

sys.path.insert(0, str(PLUGIN))
import board

# History looks for transcripts under $CLAUDE_CONFIG_DIR when it is set: never
# the real one here.
os.environ.pop("CLAUDE_CONFIG_DIR", None)

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


check("D: History in this process never reads the real Claude config",
      "CLAUDE_CONFIG_DIR" not in os.environ)

LIVE_A = "aaaa0001-0000-0000-0000-000000000000"
LIVE_B = "bbbb0002-0000-0000-0000-000000000000"
DEAD_STALE = "cccc0003-0000-0000-0000-000000000000"
DEAD_GONE = "dddd0004-0000-0000-0000-000000000000"
ENDED = "eeee0005-0000-0000-0000-000000000000"

NAN1 = "1111aa01-0000-0000-0000-000000000000"
NAN2 = "1111aa02-0000-0000-0000-000000000000"
NAN3 = "1111aa03-0000-0000-0000-000000000000"
BADEND = "2222bb01-0000-0000-0000-000000000000"      # ended, resumable, malformed
BADLIVE = "2222bb02-0000-0000-0000-000000000000"     # live, malformed
DEEP = "3333cc01-0000-0000-0000-000000000000"        # nested past the recursion limit
LINKED = "4444dd01-0000-0000-0000-000000000000"      # session folder that is a symlink
NOTES_SID = "5555ee01-0000-0000-0000-000000000000"
ARCHIVE_SID = "5555ee02-0000-0000-0000-000000000000"
NEWLINE = "6666ff01-0000-0000-0000-000000000000"
HUGE_END = "8888aa01-0000-0000-0000-000000000000"    # ended, root `ended` a 400-digit integer
HUGE_UPD = "8888aa02-0000-0000-0000-000000000000"    # live, `updated` a 400-digit integer
NAN_UPD = "8888aa03-0000-0000-0000-000000000000"     # live, `updated` NaN
META_NAN = "8888aa04-0000-0000-0000-000000000000"    # ended, meta.json name NaN
NOSID = "7777aa01-0000-0000-0000-000000000000"

now = time.time()
root = Path(tempfile.mkdtemp(prefix="maestro-history-roots-"))
home = Path(tempfile.mkdtemp(prefix="maestro-history-home-"))
(home / ".claude" / "projects" / "p").mkdir(parents=True)
repo = root / "shop"
(repo / ".git").mkdir(parents=True)
base = repo / ".claude" / "maestro"


def agent(i, status, desc, started):
    return {"id": i, "status": status, "description": desc, "started": started}


def session(sid, nodes, pid=None, root_status="idle", updated=None, needs=False,
            transcript=True, ended=None):
    d = base / sid[:8]
    d.mkdir(parents=True)
    r = {"id": "root", "status": root_status}
    if ended is not None:
        r["ended"] = ended
    st = {"session_id": sid, "cwd": str(repo), "updated": updated or now,
          "needs_input": needs, "nodes": {"root": r, **nodes}}
    if pid is not None:
        st["pid"] = pid
    if transcript:
        t = home / ".claude" / "projects" / "p" / f"{sid}.jsonl"
        t.write_text("{}\n")
        st["transcript"] = str(t)
    (d / "state.json").write_text(json.dumps(st))
    return d


liveA = session(LIVE_A, {"a1": agent("a1", "running", "wire the parser", 1),
                         "a2": agent("a2", "running", "draft the copy", 2),
                         "a3": agent("a3", "done", "old job", 0)},
                pid=111, needs=True, updated=now - 50, transcript=False)
liveB = session(LIVE_B, {"b1": agent("b1", "done", "trace the rules", 1)},
                pid=111, updated=now - 5, transcript=False)
stale = session(DEAD_STALE, {"s1": agent("s1", "running", "old stale agent", now - 109 * 86400)},
                pid=222, updated=now - 109 * 86400)
gone = session(DEAD_GONE, {"g1": agent("g1", "done", "gone agent", 1)},
               pid=222, transcript=False)
ended = session(ENDED, {"e1": agent("e1", "done", "something else", 1)},
                root_status="done", ended=now - 100)
(base / "handoffs").mkdir()
(base / "handoffs" / f"{ENDED[:8]}.md").write_text("# Handoff — ship the résumé parser\nbody\n", encoding="utf-8")

# hand-edited ended ledgers: a browser's .json() rejects NaN and Infinity
for sid, bad, off in ((NAN1, float("nan"), 200), (NAN2, float("inf"), 210), (NAN3, float("-inf"), 220)):
    session(sid, {"n": agent("n", "done", "n", 1)}, pid=222, root_status="done",
            updated=now - off, ended=bad)
# numbers a browser cannot read, or a float cannot hold
session(HUGE_END, {"h": agent("h", "done", "h", 1)}, pid=222, root_status="done",
        updated=now - 300, ended=10**400)
session(HUGE_UPD, {"h": agent("h", "running", "huge job", 1)}, pid=111, updated=10**400, transcript=False)
# no pid: liveness does arithmetic on `updated`, which overflows; that ledger is skipped
session("8888aa05-0000-0000-0000-000000000000", {}, updated=10**400, transcript=False)
session(NAN_UPD, {"h": agent("h", "running", "nan job", 1)}, pid=111, updated=float("nan"), transcript=False)
d = session(META_NAN, {"h": agent("h", "done", "meta job", 1)}, pid=222, updated=now - 310)
(d / "meta.json").write_text('{"name": NaN}')
# a malformed ledger that is ended and resumable, and one that is live
for sid, pid, tr in ((BADEND, 222, True), (BADLIVE, 111, False)):
    d = session(sid, {}, pid=pid, transcript=tr)
    st = json.loads((d / "state.json").read_text())
    st["nodes"] = {"root": "x"}
    (d / "state.json").write_text(json.dumps(st))
# a ledger with no session id never appears in History, whatever its transcript
nos = session(NOSID, {}, pid=222)
st = json.loads((nos / "state.json").read_text())
st.pop("session_id")
(base / "nosessio").mkdir()
(base / "nosessio" / "state.json").write_text(json.dumps(st))
for f in nos.iterdir():
    f.unlink()
nos.rmdir()
# a nested-past-the-recursion-limit ledger is skipped, the rest still listed
(base / DEEP[:8]).mkdir()
(base / DEEP[:8] / "state.json").write_text('{"a":' * 200000)
# folders whose names are not session names, holding live-looking or resumable ledgers
for name, sid, pid in (("notes", NOTES_SID, 111), ("archive", ARCHIVE_SID, 222), (NEWLINE[:8] + "\n", NEWLINE, 222)):
    d = base / name
    d.mkdir()
    t = home / ".claude" / "projects" / "p" / f"{sid}.jsonl"
    t.write_text("{}\n")
    (d / "state.json").write_text(json.dumps({
        "session_id": sid, "cwd": str(repo), "updated": now, "pid": pid, "transcript": str(t),
        "nodes": {"root": {"id": "root", "status": "idle"}}}))
# a session folder that is a symlink to a real ledger folder
real = root / "elsewhere" / "realdir"
real.mkdir(parents=True)
t = home / ".claude" / "projects" / "p" / f"{LINKED}.jsonl"
t.write_text("{}\n")
(real / "state.json").write_text(json.dumps({
    "session_id": LINKED, "cwd": str(repo), "updated": now, "pid": 222, "transcript": str(t),
    "nodes": {"root": {"id": "root", "status": "idle"}}}))
os.symlink(real, base / LINKED[:8])

REAL_CLAUDE_PIDS = board.proc.claude_pids
board.proc.claude_pids = lambda: {111}
os.environ["MAESTRO_ROOTS"] = str(root / "none")

rows = board.all_orchestrations(root)
RAIL = {LIVE_A, LIVE_B, HUGE_UPD, NAN_UPD}
by_sid = {r["session"]: r for r in rows}
check("the rail lists live sessions only", {r["session"] for r in rows} == RAIL and len(rows) == len(RAIL), rows)
check("the one that needs you is first", rows[0]["needsInput"] is True and rows[0]["session"] == LIVE_A)
check("a live session says what its agents are doing", by_sid[LIVE_A]["line"] == "wire the parser, draft the copy", rows[0])
check("with none running it says the latest", by_sid[LIVE_B]["line"] == "trace the rules", by_sid[LIVE_B])
check("an unusable `updated` becomes the file's time", all(
    isinstance(by_sid[x]["updated"], float) and abs(by_sid[x]["updated"] - now) < 600 for x in (HUGE_UPD, NAN_UPD)), by_sid)
s = board.summarise(repo, stale, is_claude=lambda p: False)
check("a dead session never shows agents as running", s["live"] == 0 and s["liveSession"] is False, s)
h = board.history(root, home=home)
EXPECT = [ENDED, NAN1, NAN2, NAN3, HUGE_END, META_NAN, DEAD_STALE]
check("history is ended sessions that can be resumed", [x["session"] for x in h] == EXPECT, h)
check("a non-finite `ended` falls back to the last update", all(
    isinstance(x["endedAt"], float) and abs(x["endedAt"]) != float("inf") and x["endedAt"] == x["endedAt"]
    for x in h if x["session"] in (NAN1, NAN2, NAN3)), h)
check("a malformed ledger, ended or live, does not empty the rail or History",
      all(x["session"] != BADEND for x in h) and {r["session"] for r in rows} == RAIL, (h, rows))
check("a ledger with no session id is not in History", all(
    not x["id"].endswith("nosessio") and x["session"] != NOSID for x in h), h)
check("a folder that is not a session name is not listed", all(
    x["session"] not in (NOTES_SID, ARCHIVE_SID, NEWLINE) for x in h)
    and all(r["session"] not in (NOTES_SID, ARCHIVE_SID, NEWLINE) for r in rows), (h, rows))
check("a session folder that is a symlink is not listed", all(
    x["session"] != LINKED for x in h) and all(r["session"] != LINKED for r in rows), (h, rows))
check("an ended session shows its handoff title", h[0]["line"] == "ship the résumé parser", h[0])
check("else its latest dispatch label", h[-1]["line"] == "old stale agent", h[-1])
check("a session with no transcript is not in history", all(x["session"] != DEAD_GONE for x in h))
check("a meta name that is not a string is ignored", board.one_line(
    {"nodes": {"a": {"id": "a", "status": "running", "started": 1, "description": "job"}}},
    {"name": float("nan")}, liveA, True) == "job")
check("a custom name is the title, never the line", board.one_line(
    {"nodes": {"a": {"id": "a", "status": "running", "started": 1, "description": "job"}}},
    {"name": "Checkout"}, liveA, True) == "job"
    and board.one_line({"nodes": {}}, {"name": "Checkout"}, liveA, True) == "no agents dispatched")
check("nothing dispatched says so", board.one_line({"nodes": {"root": {}}}, {}, liveB, True) == "no agents dispatched")
many = {"nodes": {f"a{i}": {"id": f"a{i}", "status": "running", "started": i, "description": f"job {i}"} for i in range(5)}}
check("more than two running are counted, not listed", board.one_line(many, {}, liveA, True) == "job 0, job 1 +3 more")
check("one line is at most 120 characters", len(board.one_line(
    {"nodes": {"a": {"id": "a", "status": "running", "started": 1, "description": "x" * 400}}}, {}, liveA, True)) <= 120)
odd = {"nodes": {"a": "text", "b": {"id": "b", "status": "running", "description": 7},
                 "c": {"id": "c", "status": "done", "description": "fine"}}}
try:
    got = board.one_line(odd, {}, liveA, True)
except Exception as e:
    got = f"raised {type(e).__name__}"
check("odd node data is treated as absent", got == "fine", got)

# handoff_title reads only a plain file, and only a short first line.
(base / "handoffs" / "9999aa01.md").symlink_to(base / "handoffs" / f"{ENDED[:8]}.md")
check("a symlinked handoff file is not read", board.handoff_title(base / "9999aa01") is None)
(base / "handoffs" / "9999aa02.md").write_text("# Handoff \u2014 " + "x" * 5000 + "\n", encoding="utf-8")
check("a first line over 4096 characters is not read", board.handoff_title(base / "9999aa02") is None)
os.mkfifo(base / "handoffs" / "9999aa03.md")
check("a FIFO is not read", board.handoff_title(base / "9999aa03") is None)
check("a plain handoff is read", board.handoff_title(base / ENDED[:8]) == "ship the r\u00e9sum\u00e9 parser")

# Through the server. History reads the real home unless told otherwise:
# point Path.home at the temp home for this process.
Path.home = classmethod(lambda cls: home)
board.Handler.root = root
srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def raw(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
        return r.read().decode()


def get(path):
    return json.loads(raw(path))


try:
    o = get("/api/orchestrations")
    check("the rail payload counts history", o["historyCount"] == len(EXPECT) and len(o["orchestrations"]) == len(RAIL), o)
    check("the history endpoint", [x["session"] for x in get("/api/history")["history"]] == EXPECT)
    body = raw("/api/history") + raw("/api/orchestrations")
    check("the bodies hold no NaN or Infinity", "NaN" not in body and "Infinity" not in body)

    def strict(c):
        raise ValueError(c)
    try:
        json.loads(raw("/api/history"), parse_constant=strict)
        json.loads(raw("/api/orchestrations"), parse_constant=strict)
        parsed = True
    except ValueError as e:
        parsed = f"rejected {e}"
    check("both bodies parse with a strict parser", parsed is True, parsed)
    check("a name that is not a string is ignored", all(
        x["name"] == "shop" for x in get("/api/history")["history"] if x["session"] == META_NAN))
finally:
    srv.shutdown()

# Cost: History must not scan the projects folder for a session whose
# transcript is at its recorded path, and costs a constant few calls per session.
bulk_root = Path(tempfile.mkdtemp(prefix="maestro-history-bulk-"))
bulk_home = Path(tempfile.mkdtemp(prefix="maestro-history-bulkhome-"))
bulk_base = bulk_root / "big" / ".claude" / "maestro"
(bulk_root / "big" / ".git").mkdir(parents=True)
N = 200
for i in range(N):
    (bulk_home / ".claude" / "projects" / f"proj{i}").mkdir(parents=True)
    sid = f"{i:08x}-0000-0000-0000-000000000000"
    t = bulk_home / ".claude" / "projects" / f"proj{i}" / f"{sid}.jsonl"
    t.write_text("{}\n")
    d = bulk_base / sid[:8]
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({
        "session_id": sid, "cwd": "/x", "updated": now - i, "pid": 222, "transcript": str(t),
        "nodes": {"root": {"id": "root", "status": "done"}}}))
scans, lstats = [], []
real_scandir, real_lstat = os.scandir, os.lstat


def counting_scandir(p=".", *a, **k):
    if str(p).endswith("projects"):
        scans.append(str(p))
    return real_scandir(p, *a, **k)


def counting_lstat(p, *a, **k):
    lstats.append(str(p))
    return real_lstat(p, *a, **k)


os.scandir, os.lstat = counting_scandir, counting_lstat
try:
    hb = board.history(bulk_root, home=bulk_home)
finally:
    os.scandir, os.lstat = real_scandir, real_lstat
check("the bulk fixtures are all in History", len(hb) == N, len(hb))
check("history does not list the projects folder when transcripts are at their recorded paths",
      len(scans) == 0, len(scans))
check("history makes a small constant number of lstat calls per session",
      len(lstats) <= 6 * N, len(lstats) / N)

# ── Resume: a guarded endpoint that opens a terminal on an old session ──
check("args go between the binary and the prompt", board.claude_command("go", None, "claude", ["--resume", "abc"]) == "claude --resume abc go")
check("args are quoted", board.claude_command(None, args=["--resume", "a b"]) == "claude --resume 'a b'")
check("no args, as before", board.claude_command("go on", {"K": "v"}) == "K=v claude 'go on'")
check("a quoted arg cannot break out", board.claude_command(None, args=["--resume", "x; rm -rf ~"]) == "claude --resume 'x; rm -rf ~'")

R_OK = "9999bb01-0000-0000-0000-000000000000"        # ended, resumable, cwd is a real dir with shell characters
R_GONECWD = "9999bb02-0000-0000-0000-000000000000"   # ended, resumable, cwd no longer exists
R_EVIL = "9999bb03-0000-0000-0000-000000000000"      # session id holds shell characters
R_NOSESSIONFOLDER = "9999bb04-0000-0000-0000-000000000000"
R_ELSE = "9999bb05-0000-0000-0000-000000000000"      # in a repo the board does not watch
R_NL = "9999bb06-0000-0000-0000-000000000000"        # session id ends in a newline
R_FILECWD = "9999bb07-0000-0000-0000-000000000000"   # cwd is a symlink to a directory


def edit(d, **kw):
    st = json.loads((d / "state.json").read_text())
    st.update(kw)
    (d / "state.json").write_text(json.dumps(st))
    return d


liveA_dir, dead_gone_dir, ended_dir = liveA, gone, ended
shell_cwd = Path(tempfile.mkdtemp(prefix="maestro-history-cwd-")) / "a;b $(c)"
shell_cwd.mkdir()
ok_dir = edit(session(R_OK, {}, pid=222, root_status="done", ended=now - 10), cwd=str(shell_cwd))
gone_cwd_dir = edit(session(R_GONECWD, {}, pid=222), cwd=str(root / "no-such-dir"))
evil_dir = edit(session(R_EVIL, {}, pid=222), session_id="x; rm -rf ~")
nl_dir = edit(session(R_NL, {}, pid=222), session_id=R_NL + "\n")
link_cwd = root / "linkcwd"
os.symlink(shell_cwd, link_cwd)
link_cwd_dir = edit(session(R_FILECWD, {}, pid=222), cwd=str(link_cwd))
link_dir = base / LINKED[:8]
newline_dir = base / (NEWLINE[:8] + "\n")
notes_dir = base / "notes"
# a repo the board does not watch
other_repo = Path(tempfile.mkdtemp(prefix="maestro-history-other-")) / "far"
elsewhere_dir = other_repo / ".claude" / "maestro" / R_ELSE[:8]
elsewhere_dir.mkdir(parents=True)
(elsewhere_dir / "state.json").write_text(json.dumps({
    "session_id": R_ELSE, "cwd": str(other_repo), "updated": now, "pid": 222,
    "transcript": str(home / ".claude" / "projects" / "p" / f"{ENDED}.jsonl"),
    "nodes": {"root": {"id": "root", "status": "done"}}}))
# a `nosessio` folder that does carry a real-looking id and transcript
r3 = root / "third"
(r3 / ".git").mkdir(parents=True)
nosess_dir = r3 / ".claude" / "maestro" / "nosessio"
nosess_dir.mkdir(parents=True)
t = home / ".claude" / "projects" / "p" / f"{R_NOSESSIONFOLDER}.jsonl"
t.write_text("{}\n")
(nosess_dir / "state.json").write_text(json.dumps({
    "session_id": R_NOSESSIONFOLDER, "cwd": str(r3), "updated": now, "pid": 222, "transcript": str(t),
    "nodes": {"root": {"id": "root", "status": "done"}}}))
# a ledger that is not ledger-shaped
shapeless = base / "7e7e7e7e"
shapeless.mkdir()
(shapeless / "state.json").write_text(json.dumps({"session_id": ENDED, "transcript": str(home / ".claude/projects/p" / f"{ENDED}.jsonl")}))

roots = [repo, r3]
nobody = lambda p: False
rt = lambda d, live=nobody, rs=roots: board.resume_target(str(d), rs, now, live, home)
st, p = rt(ended_dir)
check("an ended, resumable session can be resumed", st == 200 and p["ok"] is True and p["session"] == ENDED and p["cwd"] == repo and p["repo"] == repo, (st, p))
check("its name is the one the rail shows", p["name"] == "shop", p)
check("a live one cannot", rt(liveA_dir, lambda q: True)[0] == 409)
check("a live one says why", rt(liveA_dir, lambda q: True)[1] == {"ok": False, "error": "that session is still running"})
check("one with no transcript cannot", rt(dead_gone_dir)[0] == 410)
check("it says its transcript is gone", rt(dead_gone_dir)[1]["error"] == "its transcript is gone; it can no longer be resumed")
check("an unknown id is 404", rt(repo / ".claude/maestro/nope")[0] == 404)
check("an id that is no path at all is 404", all(board.resume_target(x, roots, now, nobody, home)[0] in (400, 403, 404)
      for x in ("", "nope", "a\0b", None, 7, ["x"], {"a": 1})))
check("a folder outside the watched roots is refused", rt(elsewhere_dir)[0] == 403)
check("a path that climbs out of a watched repo is refused", rt(repo / ".claude/maestro" / ".." / ".." / ".." / "shop" / ".claude/maestro" / ENDED[:8])[0] in (403, 404))
check("a folder that is not under .claude/maestro is refused", rt(repo)[0] in (403, 404))
check("a session id with shell characters is refused", rt(evil_dir)[0] == 400)
check("a session id ending in a newline is refused", rt(nl_dir)[0] == 400)
check("a symlinked session folder is refused", rt(link_dir)[0] in (403, 404))
check("a folder whose name is not a session name is refused", rt(notes_dir)[0] in (403, 404) and rt(newline_dir)[0] in (403, 404))
check("the nosessio folder is never resumed", rt(nosess_dir)[0] in (400, 403, 404))
check("a ledger that is not ledger-shaped is refused", rt(shapeless)[0] in (400, 404))
st, p = rt(gone_cwd_dir)
check("a vanished cwd falls back to the repo", st == 200 and p["cwd"] == repo, (st, p))
st, p = rt(link_cwd_dir)
check("a cwd that is a symlink falls back to the repo", st == 200 and p["cwd"] == repo, (st, p))
st, p = rt(ok_dir)
check("a real cwd is used unchanged", st == 200 and p["cwd"] == shell_cwd and isinstance(p["cwd"], Path), (st, p))
check("a malformed ledger does not raise", rt(base / BADEND[:8])[0] in (400, 404, 409, 410))

# through the server, with the terminal spawner replaced by a recorder
spawned = []
real_spawn = board.spawn
board.spawn = lambda repo_, prompt, **kw: (spawned.append((repo_, prompt, kw)), {"ok": True, "terminal": "test"})[1]
srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def post(path, obj, origin=None, ctype="application/json"):
    h = {"Content-Type": ctype}
    if origin:
        h["Origin"] = origin
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(obj).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


try:
    st, body = post("/api/resume", {"id": str(ended_dir)})
    check("resume spawns claude --resume in the session's cwd", st == 200 and spawned == [
        (repo, None, {"title": "shop", "slug": f"resume-{ENDED[:8]}", "args": ["--resume", ENDED]})], (st, spawned))
    check("a refused resume spawns nothing", post("/api/resume", {"id": str(liveA_dir)})[0] == 409 and len(spawned) == 1, spawned)
    for what, d in (("a missing folder", repo / ".claude/maestro/nope"), ("an unwatched folder", elsewhere_dir),
                    ("a gone transcript", dead_gone_dir), ("a bad session id", evil_dir),
                    ("a symlinked folder", link_dir), ("nosessio", nosess_dir), ("a newline name", newline_dir)):
        before = len(spawned)
        st, _ = post("/api/resume", {"id": str(d)})
        check(f"{what} is refused and spawns nothing", st in (400, 403, 404, 410) and len(spawned) == before, (st, spawned))
    before = len(spawned)
    check("a body with no id spawns nothing", post("/api/resume", {})[0] in (400, 404) and post("/api/resume", {"id": 7})[0] in (400, 404)
          and len(spawned) == before)
    check("a foreign origin cannot resume", post("/api/resume", {"id": str(ended_dir)}, origin="http://evil.example")[0] == 403 and len(spawned) == before)
    check("a form post cannot resume", post("/api/resume", {"id": str(ended_dir)}, ctype="text/plain")[0] == 403 and len(spawned) == before)
    st, body = post("/api/resume", {"id": str(ok_dir)})
    rp, rprompt, rkw = spawned[-1]
    check("a cwd with shell characters reaches spawn as a path, unchanged", st == 200 and rp == shell_cwd
          and isinstance(rp, Path) and str(rp) == str(shell_cwd), (st, spawned[-1]))
    check("and appears nowhere in the arguments", all(str(shell_cwd) not in a and "$(c)" not in a and ";" not in a for a in rkw["args"])
          and rprompt is None and rkw["args"] == ["--resume", R_OK], rkw)
    board.spawn = lambda *a, **k: {"ok": False, "error": "no terminal"}
    check("a terminal that fails is a 500", post("/api/resume", {"id": str(ended_dir)})[0] == 500)
finally:
    srv.shutdown()
    board.spawn = real_spawn

# ── B1: dismissing and the music transport change things, so they are guarded POSTs ──
DIS = "abab0001-0000-0000-0000-000000000000"
dis_dir = edit(session(DIS, {}, pid=111, needs=True, transcript=False), alert="question")


def snapshot(d):
    return {f.name: f.read_bytes() for f in sorted(Path(d).iterdir()) if f.is_file() and not f.is_symlink()}


def plant_question(d):
    (Path(d) / "question.json").write_text('{"question": "?"}')
    return snapshot(d)


music_calls = []
real_music_do, real_now_playing = board.music_do, board.now_playing
board.music_do = lambda a: (music_calls.append(a), {"ok": True, "available": False})[1]
board.now_playing = lambda: {"available": False}
srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def status_get(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


try:
    before = plant_question(dis_dir)
    st, _ = status_get("/api/dismiss?id=" + urllib.parse.quote(str(dis_dir)))
    check("B1: GET /api/dismiss answers 405 and changes nothing", st == 405 and snapshot(dis_dir) == before, st)
    st, body = post("/api/dismiss", {"id": str(dis_dir)})
    s_after = json.loads((dis_dir / "state.json").read_text())
    check("B1: POST /api/dismiss for a valid session clears its question",
          st == 200 and body.get("ok") is True and not (dis_dir / "question.json").exists()
          and s_after.get("needs_input") is False and "alert" not in s_after
          and s_after.get("session_id") == DIS and "root" in s_after.get("nodes", {}), (st, body, s_after))
    for what, d, seen in (("a folder outside the watched roots", elsewhere_dir, elsewhere_dir),
                          ("a folder that is not a session folder", notes_dir, notes_dir),
                          ("a repo, not a session folder", repo, repo),
                          ("a symlinked session folder", link_dir, real)):
        before = plant_question(seen)
        st, body = post("/api/dismiss", {"id": str(d)})
        check(f"B1: a POST dismiss naming {what} is refused and changes nothing",
              st in (400, 403, 404) and body.get("ok") is False and snapshot(seen) == before, (st, body))
    before = plant_question(dis_dir)
    for what, payload in (("no id", {}), ("an id that is not a string", {"id": 7}), ("a relative id", {"id": "shop/x"}),
                          ("a body that is not an object", [str(dis_dir)])):
        st, body = post("/api/dismiss", payload)
        check(f"B1: a POST dismiss with {what} is refused and changes nothing",
              st in (400, 404) and snapshot(dis_dir) == before, (st, body))
    st, _ = post("/api/dismiss", {"id": str(dis_dir)}, origin="http://evil.example")
    check("B1: a foreign-origin POST dismiss is refused and changes nothing",
          st == 403 and snapshot(dis_dir) == before, st)
    st, _ = post("/api/dismiss", {"id": str(dis_dir)}, ctype="text/plain")
    check("B1: a form POST dismiss is refused and changes nothing", st == 403 and snapshot(dis_dir) == before, st)
    st, _ = status_get("/api/music?a=next")
    check("B1: a GET music action answers 405 and runs nothing", st == 405 and music_calls == [], (st, music_calls))
    st, body = status_get("/api/music")
    check("B1: reading what is playing stays a GET", st == 200 and json.loads(body) == {"available": False}, (st, body))
    st, body = post("/api/music", {"a": "next"})
    check("B1: POST /api/music runs the action", st == 200 and music_calls == ["next"], (st, body, music_calls))
    st, _ = post("/api/music", {"a": "next"}, origin="http://evil.example")
    check("B1: a foreign-origin POST music is refused", st == 403 and music_calls == ["next"], (st, music_calls))
    st, _ = post("/api/music", {"a": "rm -rf"})
    check("B1: an unknown music action is refused", st == 400 and music_calls == ["next"], (st, music_calls))
finally:
    srv.shutdown()
    board.music_do, board.now_playing = real_music_do, real_now_playing

# ── B2: History lists only sessions that have certainly ended ──
import types
real_run = board.proc.subprocess.run


def fake_run(out="", code=0, exc=None):
    def run(*a, **k):
        if exc:
            raise exc
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")
    return run


for what, fr, want in (("ps cannot run", fake_run(exc=OSError("no ps")), None),
                       ("ps fails", fake_run(code=1), None),
                       ("ps answers no process at all", fake_run(out="\n"), None),
                       ("ps answers", fake_run(out="  1 /sbin/launchd\n 111 claude\n 222 /usr/bin/python3\n"), {111})):
    board.proc.subprocess.run = fr
    try:
        got = REAL_CLAUDE_PIDS()
    except Exception as e:
        got = f"raised {type(e).__name__}"
    finally:
        board.proc.subprocess.run = real_run
    check(f"B2: claude_pids() when {what}: {want!r}", got == want, got)

CANNOT = {"ok": False, "error": "cannot tell whether that session is still running"}
RUNNING = {"ok": False, "error": "that session is still running"}
board.proc.claude_pids = lambda: None
try:
    h_none = board.history(root, home=home)
    rail_none = board.all_orchestrations(root)
finally:
    board.proc.claude_pids = lambda: {111}
check("B2: with no process snapshot, History is empty", h_none == [], [x["session"] for x in h_none])
check("B2: and no session with a recorded pid is on the rail as live by guesswork",
      all(r["session"] not in (LIVE_A, LIVE_B, HUGE_UPD, NAN_UPD) for r in rail_none), rail_none)
check("B2: with no process snapshot, resume_target answers 409",
      board.resume_target(str(ended_dir), roots, now, None, home) == (409, CANNOT),
      board.resume_target(str(ended_dir), roots, now, None, home))
odd_pid_dirs = []
for i, bad_pid in enumerate(("abc", True, 0, 1.5, [111])):
    odd_pid_dirs.append(session(f"abcd0b2{i}-0000-0000-0000-000000000000", {}, pid=bad_pid))
h_odd = {x["session"] for x in board.history(root, home=home)}
check("B2: a recorded pid the snapshot cannot classify is not in History",
      not any(json.loads((d / "state.json").read_text())["session_id"] in h_odd for d in odd_pid_dirs), h_odd)
check("B2: and resuming it answers 409",
      all(rt(d, lambda p: p in {111}) == (409, CANNOT) for d in odd_pid_dirs),
      [rt(d, lambda p: p in {111}) for d in odd_pid_dirs])
TWIN = "abcd7777-0000-0000-0000-000000000000"
TWIN2 = "abcd7778-0000-0000-0000-000000000000"
twin_repo = root / "twin"
(twin_repo / ".git").mkdir(parents=True)
for sid, pid in ((TWIN, 111), (TWIN2, "not-a-pid")):
    td = twin_repo / ".claude" / "maestro" / sid[:8]
    td.mkdir(parents=True)
    (td / "state.json").write_text(json.dumps({
        "session_id": sid, "cwd": str(twin_repo), "updated": now, "pid": pid,
        "nodes": {"root": {"id": "root", "status": "idle"}}}))
twin_ended = session(TWIN, {}, pid=222, root_status="done", ended=now - 50)
twin2_ended = session(TWIN2, {}, pid=222, root_status="done", ended=now - 60)
h_twin = {x["session"] for x in board.history(root, home=home)}
check("B2: a session id live in another ledger folder is not in History", TWIN not in h_twin, h_twin)
check("B2: nor one whose other folder's liveness cannot be told", TWIN2 not in h_twin, h_twin)
check("B2: History still lists a certainly ended one", ENDED in h_twin, h_twin)
twin_roots = [repo, r3, twin_repo]
check("B2: resuming a session id live in another folder answers 409",
      rt(twin_ended, lambda p: p in {111}, twin_roots) == (409, RUNNING), rt(twin_ended, lambda p: p in {111}, twin_roots))
check("B2: and one whose other folder cannot be judged answers 409",
      rt(twin2_ended, lambda p: p in {111}, twin_roots) == (409, CANNOT), rt(twin2_ended, lambda p: p in {111}, twin_roots))
CLEARED = "abcd7779-0000-0000-0000-000000000000"     # ended by /clear: same process, new session id
cleared_dir = session(CLEARED, {}, pid=111, root_status="done", ended=now - 70)
check("B2: a cleared session (root done, its process running a new session) is in History",
      CLEARED in {x["session"] for x in board.history(root, home=home)})
check("B2: and can be resumed", rt(cleared_dir, lambda p: p in {111}, twin_roots)[0] == 200,
      rt(cleared_dir, lambda p: p in {111}, twin_roots))
# through the server: no snapshot, or the id live elsewhere, spawns nothing
spawned = []
board.spawn = lambda repo_, prompt, **kw: (spawned.append((repo_, prompt, kw)), {"ok": True, "terminal": "test"})[1]
srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    board.proc.claude_pids = lambda: None
    st, body = post("/api/resume", {"id": str(ended_dir)})
    check("B2: POST /api/resume with no process snapshot is 409 and spawns nothing",
          (st, body) == (409, CANNOT) and spawned == [], (st, body, spawned))
    board.proc.claude_pids = lambda: {111}
    st, body = post("/api/resume", {"id": str(twin_ended)})
    check("B2: POST /api/resume of a session id live in another folder is 409 and spawns nothing",
          (st, body) == (409, RUNNING) and spawned == [], (st, body, spawned))
    st, body = post("/api/resume", {"id": str(ended_dir)})
    check("B2: a certainly ended session still resumes", st == 200 and len(spawned) == 1, (st, body, spawned))
finally:
    srv.shutdown()
    board.spawn = real_spawn
    board.proc.claude_pids = lambda: {111}

# ── B3: smaller server fixes ──
# a state.json deleted between the listing and the sort does not fail the poll
race_root = Path(tempfile.mkdtemp(prefix="maestro-history-race-"))
race_repo = race_root / "racy"
(race_repo / ".git").mkdir(parents=True)
for sid in ("ab12ab01-0000-0000-0000-000000000000", "ab12ab02-0000-0000-0000-000000000000"):
    rd = race_repo / ".claude" / "maestro" / sid[:8]
    rd.mkdir(parents=True)
    (rd / "state.json").write_text(json.dumps({"session_id": sid, "cwd": str(race_repo), "updated": now, "pid": 111,
                                               "nodes": {"root": {"id": "root", "status": "idle"}}}))
victim = race_repo / ".claude" / "maestro" / "ab12ab01" / "state.json"
victim_text = victim.read_text()
real_is_file = Path.is_file


def racing_is_file(self, *a, **k):
    r = real_is_file(self, *a, **k)
    if r and self == victim:
        self.unlink()                       # gone right after it was seen
    return r


got_race = []
for call in (lambda: [d.name for d in board.sessions_in(race_repo)],
             lambda: [r["session"][:8] for r in board.all_orchestrations(race_root)]):
    victim.write_text(victim_text)
    Path.is_file = racing_is_file
    try:
        got_race.append(call())
    except Exception as e:
        got_race.append(f"raised {type(e).__name__}: {e}")
    finally:
        Path.is_file = real_is_file
check("B3: a state.json deleted mid-poll does not fail the listing or the rail",
      got_race == [["ab12ab02"], ["ab12ab02"]], got_race)

# the resumable verdict is cached per folder and state.json mtime
cache_root = Path(tempfile.mkdtemp(prefix="maestro-history-cache-"))
cache_home = Path(tempfile.mkdtemp(prefix="maestro-history-cachehome-"))
(cache_root / "c" / ".git").mkdir(parents=True)
CS = "cace0001-0000-0000-0000-000000000000"
cdir = cache_root / "c" / ".claude" / "maestro" / CS[:8]
cdir.mkdir(parents=True)
(cache_home / ".claude" / "projects" / "some-other-folder").mkdir(parents=True)
(cache_home / ".claude" / "projects" / "some-other-folder" / f"{CS}.jsonl").write_text("{}\n")
(cdir / "state.json").write_text(json.dumps({"session_id": CS, "cwd": "/not/where/it/ran", "updated": now - 100,
                                             "pid": 222, "nodes": {"root": {"id": "root", "status": "done"}}}))
scans.clear()
os.scandir = counting_scandir
try:
    h1 = board._scan(cache_root, home=cache_home)[1]
    h2 = board._scan(cache_root, home=cache_home)[1]
    after_two = len(scans)
    os.utime(cdir / "state.json", (now - 50, now - 50))
    board._scan(cache_root, home=cache_home)
    after_touch = len(scans)
finally:
    os.scandir = real_scandir
check("B3: two consecutive _scan calls list the projects folder once",
      after_two == 1 and [x["session"] for x in h1] == [x["session"] for x in h2] == [CS], (after_two, h1, h2))
check("B3: a changed state.json is looked up again", after_touch == 2, after_touch)

# Warp's tab config is TOML a parser accepts, whatever the title and folder hold;
# and a resume's args reach both terminals' command lines
if sys.platform == "darwin":
    import tomllib
    tab_dir = Path(tempfile.mkdtemp(prefix="maestro-history-tabs-"))
    weird_title = 'ship \U0001F680 "it" C:\\path\nnext line'
    weird_dir = Path(tempfile.mkdtemp(prefix="maestro-history-weird-")) / 'repo \U0001F3B8 "q" back\\slash\nnl'
    weird_dir.mkdir()
    RSID = "abcd9999-0000-0000-0000-000000000000"
    ran = []
    saved = {k: os.environ.get(k) for k in ("MAESTRO_WARP_TAB_CONFIGS", "MAESTRO_TERMINAL")}
    real_sub_run, real_bin = board.subprocess.run, board.claude_bin
    board.subprocess.run = lambda argv, **k: (ran.append(argv), types.SimpleNamespace(returncode=0, stderr="", stdout=""))[1]
    board.claude_bin = lambda: "/opt/test/bin/claude"
    os.environ["MAESTRO_WARP_TAB_CONFIGS"] = str(tab_dir)
    try:
        os.environ["MAESTRO_TERMINAL"] = "warp"
        res_w = board.spawn(weird_dir, None, title=weird_title, slug=f"resume-{RSID[:8]}", args=["--resume", RSID])
        try:
            cfg = tomllib.loads((tab_dir / f"maestro-resume-{RSID[:8]}.toml").read_text(encoding="utf-8"))
        except Exception as e:
            cfg = {"error": f"{type(e).__name__}: {e}"}
        os.environ["MAESTRO_TERMINAL"] = "ghostty"
        res_g = board.spawn(weird_dir, None, title="t", slug=f"resume-{RSID[:8]}", args=["--resume", RSID])
    finally:
        board.subprocess.run, board.claude_bin = real_sub_run, real_bin
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    pane = (cfg.get("panes") or [{}])[0]
    check("B3: the Warp tab config parses as TOML with an emoji, a quote, a backslash and a newline",
          cfg.get("title") == weird_title and cfg.get("name") == weird_title
          and pane.get("directory") == str(weird_dir), cfg)
    check("B3: a resume's args reach Warp's commands line",
          res_w.get("terminal") == "warp" and pane.get("commands") == [f"claude --resume {RSID}"], (res_w, pane))
    script = next((a[2] for a in ran if a[:2] == ["osascript", "-e"]), "")
    check("B3: and Ghostty's command string",
          res_g.get("terminal") == "ghostty"
          and f'set command of cfg to "/opt/test/bin/claude --resume {RSID}"' in script, (res_g, script))
    check("B3: no prompt is typed into a resumed Ghostty tab", "initial input" not in script, script)
else:
    print("  (B3 terminal checks skipped: the spawners are macOS only)")

board_src = (PLUGIN / "board.py").read_text()
check("B3: the module docstring no longer says the board is read-only apart from music",
      "Read-only apart from" not in board.__doc__ and "loopback" in board.__doc__, board.__doc__)
check("B3: nor does the --lan banner", "Read-only, except the music transport" not in board_src
      and "this Mac" in board_src.split("def main():", 1)[1])

html = (REPO / "maestro" / "dashboard" / "index.html").read_text()
check("B1: the page dismisses with a JSON POST",
      "fetch('/api/dismiss',{method:'POST',headers:{'Content-Type':'application/json'}" in html)
check("B1: the page sends a music action as a JSON POST and only reads with a GET",
      "fetch('/api/music',{method:'POST',headers:{'Content-Type':'application/json'}" in html
      and "/api/music?" not in html and "/api/music'+" not in html)
check("B1: the page never puts an id on a dismiss URL", "/api/dismiss?" not in html and "/api/dismiss'+" not in html)
check("the rail shows each session's one line", "o.line" in html)
check("the count pill is gone", "railCount" not in html)
check("the counts line is gone", "running`:o.agents?" not in html and " lanes`" not in html)
check("an empty rail says so", "Nothing running." in html)
check("history is fetched", "/api/history" in html and "historyCount" in html)
check("resume posts JSON", "/api/resume" in html and html.count("'Content-Type':'application/json'") >= 3)
check("the page never asks for state without an id", "fetch('/api/state')" not in html)
check("the page never asks about a question without an id",
      "fetch('/api/question')" not in html and "'/api/dismiss'+(CURRENT?" not in html
      and "fetch('/api/dismiss')" not in html)
check("a resumed session cannot be resumed twice", "const RESUMED = new Map()" in html
      and "RESUMED.set(" in html and "RESUMED.get(id)" in html and "if(busy(h.id))" in html and "Resuming" in html)
check("a late question answer is dropped", "CURRENT!==qid" in html)
check("a toast never gets escaped text", "toast(esc(" not in html)
check("an empty history says so", "No sessions to resume." in html and "Couldn't load history." in html)
check("history rows are buttons with a name", "'aria-label','Resume '+h.name" in html and "m=document.createElement('button')" in html
      and "r.onclick" not in html)


def body_of(start):
    """The page's source from `start` to the next line that is only `}` or `};`."""
    i = html.find(start)
    if i < 0:
        return ""
    j = min((k for k in (html.find("\n}\n", i), html.find("\n};\n", i)) if k >= 0), default=len(html))
    return html[i:j]


resume_click = html[html.find("b.onclick=async e=>{"):html.find("r.append(m,b);")]
check("C: Resume marks its row busy before the request",
      "RESUMED.set(h.id,Date.now())" in resume_click and "fetch('/api/resume'" in resume_click
      and resume_click.index("RESUMED.set(h.id,Date.now())") < resume_click.index("fetch('/api/resume'"), resume_click)
check("C: and clears the mark when the request fails",
      "RESUMED.delete(h.id)" in resume_click, resume_click)
poll = body_of("async function pollQuestion(){")
guard_at = poll.find("if(CURRENT!==qid) return;")
check("C: a question is fetched into a local and assigned only after the late-answer guard",
      guard_at > 0 and "QUESTION=" not in poll[:guard_at] and "QUESTION=q;" in poll[guard_at:], poll)
hist_fn = body_of("async function loadHist(){")
sig_at = hist_fn.find("sig=")
check("C: History's redraw signature holds each row's rendered age",
      sig_at > 0 and "hAge(h.endedAt)" in hist_fn[sig_at:hist_fn.find("if(sig===HISTSIG)")], hist_fn[:400])
title_fn = body_of("function setTitle(){")
check("C: the tab title carries the mark when any rail row needs you",
      "ORCS.some(o=>o.needsInput)" in title_fn and "✋ Maestro — needs you" in title_fn, title_fn)
rail_fn = body_of("async function loadRail(){")
check("C: the rail sets the tab title on every poll", "setTitle();" in rail_fn, rail_fn[:300])
check("C: no other code sets the tab title", html.count("document.title=") == html.count("document.title=t"),
      html.count("document.title="))
check("C: a selected session that leaves the rail is kept on screen, as if picked",
      "CURRENT=null;" not in rail_fn and "PICKED=CURRENT;" in rail_fn and "showCurrent(true)" in rail_fn, rail_fn)
show_fn = body_of("function showCurrent(fallback){")
check("C: and the page falls back to the first rail item only if its state cannot be loaded",
      "if(fallback)" in show_fn and "ORCS[0].id" in show_fn, show_fn)

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all history checks passed")
