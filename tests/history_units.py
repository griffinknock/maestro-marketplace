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
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import PLUGIN

sys.path.insert(0, str(PLUGIN))
import board

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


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
check("your own name wins", board.one_line({"nodes": {}}, {"name": "Checkout"}, liveA, True) == "Checkout")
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

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all history checks passed")
