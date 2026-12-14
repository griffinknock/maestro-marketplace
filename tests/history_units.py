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
(base / "notes").mkdir()                       # not a session folder: ignored
(base / "notes" / "state.json").write_text("{}")

board.proc.claude_pids = lambda: {111}
os.environ["MAESTRO_ROOTS"] = str(root / "none")

rows = board.all_orchestrations(root)
check("the rail lists live sessions only", [r["session"] for r in rows] == [LIVE_A, LIVE_B], rows)
check("the one that needs you is first", rows[0]["needsInput"] is True)
check("a live session says what its agents are doing", rows[0]["line"] == "wire the parser, draft the copy", rows[0])
check("with none running it says the latest", rows[1]["line"] == "trace the rules", rows[1])
s = board.summarise(repo, stale, is_claude=lambda p: False)
check("a dead session never shows agents as running", s["live"] == 0 and s["liveSession"] is False, s)
h = board.history(root, home=home)
check("history is ended sessions that can be resumed", [x["session"] for x in h] == [ENDED, DEAD_STALE], h)
check("an ended session shows its handoff title", h[0]["line"] == "ship the résumé parser", h[0])
check("else its latest dispatch label", h[1]["line"] == "old stale agent", h[1])
check("a session with no transcript is not in history", all(x["session"] != DEAD_GONE for x in h))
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

# Through the server. History reads the real home unless told otherwise:
# point Path.home at the temp home for this process.
Path.home = classmethod(lambda cls: home)
board.Handler.root = root
srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def get(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
        return json.loads(r.read())


try:
    o = get("/api/orchestrations")
    check("the rail payload counts history", o["historyCount"] == 2 and len(o["orchestrations"]) == 2, o)
    check("the history endpoint", [x["session"] for x in get("/api/history")["history"]] == [ENDED, DEAD_STALE])
finally:
    srv.shutdown()

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all history checks passed")
