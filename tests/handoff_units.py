#!/usr/bin/env python3
"""Checks for owned, claim-once handoffs (maestro/scripts/handoff.py).

    python3 tests/handoff_units.py

Exit code is 0 when every check passes.
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay
from replay import Conductor, workspace, PLUGIN

# The claims directory lives beside the registry; keep both private to this run.
replay.ENV["MAESTRO_SESSIONS_DIR"] = str(
    Path(tempfile.mkdtemp(prefix="maestro-handoff-")) / "sessions")
ENV = replay.ENV
HANDOFF = Path(PLUGIN) / "handoff.py"

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


A = "aaaa0000-0000-0000-0000-00000000000a"
B = "bbbb0000-0000-0000-0000-00000000000b"
C = "cccc0000-0000-0000-0000-00000000000c"
D = "dddd0000-0000-0000-0000-00000000000d"
E = "eeee0000-0000-0000-0000-00000000000e"
F = "ffff0000-0000-0000-0000-00000000000f"
N = "nnnn0000-0000-0000-0000-00000000000a"
M = "mmmm0000-0000-0000-0000-00000000000a"

WS = workspace()


def start(sid, ws=None):
    Conductor(PLUGIN, ws or WS, sid).fire(hook_event_name="SessionStart", source="startup")


def run(*args, env=None, stdin=None):
    return subprocess.run([sys.executable, str(HANDOFF), *args], input=stdin,
                          capture_output=True, text=True, env={**ENV, **(env or {})})


def _pickup(sid, source, extra, env):
    payload = {"session_id": sid, "cwd": str(WS), "hook_event_name": "SessionStart",
               "source": source, **extra}
    r = run("pickup", env=env, stdin=json.dumps(payload))
    if not r.stdout.strip():
        return ""
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def pickup(sid, source, **env):
    return _pickup(sid, source, {}, env)


def pickup_as_subagent(sid, **env):
    return _pickup(sid, "startup", {"agent_id": "a1"}, env)


for s in (A, B, C, D, E):
    start(s)

print("\n=== ready ===")
p = Path(run("path", "--session", A).stdout.strip())
p.write_text("# Handoff — a\n")
check("path is per session", p.name == "aaaa0000.md" and p.parent.name == "handoffs")
check("ready succeeds", run("ready", "--session", A).returncode == 0)
check("by-hand copy written", (p.parent.parent / "HANDOFF.md").read_text() == "# Handoff — a\n")

print("\n=== an unrelated new session gets nothing ===")
check("a session someone just opens gets nothing", pickup(N, "startup") == "")

print("\n=== launched to continue ===")
t = pickup(N, "startup", MAESTRO_HANDOFF="aaaa0000")
check("the launched session is told to continue", "continues aaaa0000" in t and str(p) in t)
check("claimed once", pickup(M, "startup", MAESTRO_HANDOFF="aaaa0000") == "")

print("\n=== two conductors in one project ===")
pb = Path(run("path", "--session", B).stdout.strip())
pb.write_text("# Handoff — b\n")
run("ready", "--session", B)
check("the first handoff file is untouched", p.read_text() == "# Handoff — a\n")
check("each has its own record", json.loads(pb.with_suffix(".json").read_text())["claimed_by"] is None)
check("resume and compact never claim",
      pickup(N, "resume", MAESTRO_HANDOFF="bbbb0000") == ""
      and pickup(N, "compact", MAESTRO_HANDOFF="bbbb0000") == "")

print("\n=== continue here ===")
check("claim-here succeeds", run("claim-here", "--session", B, env={"MAESTRO_CLAUDE_PID": "5151"}).returncode == 0)
check("another terminal's /clear gets nothing", pickup(N, "clear", MAESTRO_CLAUDE_PID="6262") == "")
check("the same terminal's /clear continues", "continues bbbb0000" in pickup(N, "clear", MAESTRO_CLAUDE_PID="5151"))
check("and only once", pickup(N, "clear", MAESTRO_CLAUDE_PID="5151") == "")

print("\n=== expiry, edits, subagents, legacy ===")
pc = Path(run("path", "--session", C).stdout.strip())
pc.write_text("# Handoff — c\n")
run("ready", "--session", C)
run("claim-here", "--session", C, env={"MAESTRO_CLAUDE_PID": "7373"})
claim = Path(ENV["MAESTRO_SESSIONS_DIR"]).parent / "handoff-claims" / "7373.json"
rec = json.loads(claim.read_text())
rec["expires"] = time.time() - 10
claim.write_text(json.dumps(rec))
check("an expired claim gives nothing", pickup(N, "clear", MAESTRO_CLAUDE_PID="7373") == "")

pd = Path(run("path", "--session", D).stdout.strip())
pd.write_text("# Handoff — d\n")
run("ready", "--session", D)
pd.write_text("# Handoff — d, edited\n")
check("an edited handoff is flagged, not trusted",
      "changed after it was validated" in pickup(N, "startup", MAESTRO_HANDOFF="dddd0000"))

pe = Path(run("path", "--session", E).stdout.strip())
pe.write_text("# Handoff — e\n")
run("ready", "--session", E)
check("never injected into a subagent", pickup_as_subagent(N, MAESTRO_HANDOFF="eeee0000") == "")

# F: a fresh workspace holding only the old single HANDOFF.md, with no record.
legacy_ws = workspace()
(legacy_ws / ".claude" / "maestro").mkdir()
(legacy_ws / ".claude" / "maestro" / "HANDOFF.md").write_text("# old handoff\n")
check("a handoff from before this change is never injected",
      pickup(N, "startup") == "" and pickup(N, "clear", MAESTRO_CLAUDE_PID="1") == "")
start(F)      # a ledger exists, but nothing was ever made ready
r = run("claim-here", "--session", F, env={"MAESTRO_CLAUDE_PID": "8484"})
check("claim-here without a ready record refuses",
      r.returncode == 2 and "no ready handoff" in r.stderr, r.stderr)

# pickup fails open when its imports are unavailable (handoff.py alone in a dir)
lone = Path(tempfile.mkdtemp(prefix="maestro-handoff-lone-"))
(lone / "handoff.py").write_text(HANDOFF.read_text())
r = subprocess.run([sys.executable, str(lone / "handoff.py"), "pickup"],
                   input=json.dumps({"session_id": N, "source": "startup"}),
                   capture_output=True, text=True,
                   env={**ENV, "MAESTRO_HANDOFF": "aaaa0000"})
check("pickup fails open when ledger cannot be imported",
      r.returncode == 0 and r.stdout == "", f"rc={r.returncode} err={r.stderr[-200:]}")

print("\n=== launch ===")
sys.path.insert(0, str(Path(PLUGIN)))
import board
check("env comes first, sorted, quoted", board.claude_command("go on", {"MAESTRO_HANDOFF": "aaaa0000"}) == "MAESTRO_HANDOFF=aaaa0000 claude 'go on'")
check("no env, no prompt", board.claude_command(None) == "claude")
check("a multi-line prompt becomes one line", board.claude_command("a\n  b") == "claude 'a b'")
check("values are quoted", board.claude_command(None, {"X": "a b"}) == "X='a b' claude")
check("keys are sorted", board.claude_command(None, {"B": "1", "A": "2"}) == "A=2 B=1 claude")
check("launch without a ready record refuses", run("launch", "--session", "zzzz0000-…").returncode == 2)
r = run("launch", "--session", F)
check("launch with a ledger but no ready record refuses", r.returncode == 2 and "no ready handoff" in r.stderr, r.stderr)
r = run("launch", "--session", B)
check("launch of an already claimed handoff refuses", r.returncode == 2 and "already claimed" in r.stderr, r.stderr)

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all handoff checks passed")
