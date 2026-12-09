#!/usr/bin/env python3
"""Checks for owned, claim-once handoffs (maestro/scripts/handoff.py).

    python3 tests/handoff_units.py

Exit code is 0 when every check passes.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay
from replay import Conductor, workspace, PLUGIN

# The claims directory lives beside the registry; keep both private to this run.
replay.ENV["MAESTRO_SESSIONS_DIR"] = str(
    Path(tempfile.mkdtemp(prefix="maestro-handoff-")) / "sessions")
# Warp's tab configs too: a test never touches ~/.warp.
TAB_CONFIGS = Path(tempfile.mkdtemp(prefix="maestro-warp-tabs-"))
replay.ENV["MAESTRO_WARP_TAB_CONFIGS"] = str(TAB_CONFIGS)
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
G = "gggg0000-0000-0000-0000-00000000000a"
H = "hhhh0000-0000-0000-0000-00000000000a"
N = "nnnn0000-0000-0000-0000-00000000000a"
M = "mmmm0000-0000-0000-0000-00000000000a"
P = "pppp0000-0000-0000-0000-00000000000a"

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
t = pickup(M, "startup", MAESTRO_HANDOFF="aaaa0000")
check("claimed once: a reopened launch does not continue it", "continues" not in t, t)
check("a reopened launch is told it was already continued, by whom",
      t == ("MAESTRO HANDOFF — handoff aaaa0000 was already continued by session nnnn0000. "
            "Do not continue it. Tell the user this tab was reopened from an old launch, "
            "and ask what they want to do."), t)
check("the session that claimed it gets nothing again",
      pickup(N, "startup", MAESTRO_HANDOFF="aaaa0000") == "")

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
check("a subagent's start leaves the handoff unclaimed",
      json.loads(pe.with_suffix(".json").read_text())["claimed_by"] is None)
check("so the entitled session still continues it",
      "continues eeee0000" in pickup(M, "startup", MAESTRO_HANDOFF="eeee0000"))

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

probe = ("import json, sys; sys.path.insert(0, sys.argv[1]); import handoff; "
         "handoff.pickup({'session_id': 'x', 'source': 'startup'}); "
         "print(json.dumps(sorted(m for m in ('board', 'http.server') if m in sys.modules)))")
r = subprocess.run([sys.executable, "-c", probe, str(PLUGIN)], capture_output=True, text=True,
                   env={**ENV, "MAESTRO_HANDOFF": "aaaa0000"})
check("pickup never loads the board or its web server", r.stdout.strip() == "[]",
      r.stdout + r.stderr[-200:])

print("\n=== a filesystem error is a refusal, not a traceback ===")
blocked_ws = workspace()
start(P, ws=blocked_ws)
(blocked_ws / ".claude" / "maestro" / "handoffs").write_text("not a directory\n")
for cmd in ("path", "ready", "claim-here", "launch"):
    r = run(cmd, "--session", P, env={"MAESTRO_CLAUDE_PID": "9595"})
    check(f"{cmd}: exit 2 with the reason on stderr",
          r.returncode == 2 and "Traceback" not in r.stderr and r.stderr.strip() != "",
          f"rc={r.returncode} err={r.stderr.strip()[-200:]}")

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

import proc
os.environ["MAESTRO_WARP_TAB_CONFIGS"] = str(TAB_CONFIGS)
check("the Warp tab-config dir honours MAESTRO_WARP_TAB_CONFIGS",
      proc.warp_tab_configs() == TAB_CONFIGS)
if sys.platform == "darwin":
    # spawn_warp writes the config, then `open`s it: stub the open, and point
    # HOME at a temp dir so even a regression cannot write to the real ~/.warp.
    real_run, real_home = board.subprocess.run, os.environ.get("HOME")
    board.subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=0, stderr="")
    os.environ["HOME"] = tempfile.mkdtemp(prefix="maestro-home-")
    try:
        board.spawn_warp(WS, "go", title=WS.name)
        board.spawn_warp(WS, "go", title=WS.name, slug="handoff-abcd1234")
    finally:
        board.subprocess.run = real_run
        if real_home is not None:
            os.environ["HOME"] = real_home
    own = TAB_CONFIGS / "maestro-handoff-abcd1234.toml"
    check("a launch's tab config has its own file",
          own.is_file() and (TAB_CONFIGS / f"{board.slugify(WS.name)}.toml").is_file())
    check("and keeps the repo name as the tab's title",
          own.is_file() and f'title = {json.dumps(WS.name)}' in own.read_text())
    own.unlink(missing_ok=True)

print("\n=== launch success path (in-process) ===")
start(G)
pg = Path(run("path", "--session", G).stdout.strip())
pg.write_text("# Handoff — g\n")
run("ready", "--session", G)
os.environ["MAESTRO_SESSIONS_DIR"] = ENV["MAESTRO_SESSIONS_DIR"]
import handoff
calls, result = [], {"ok": False, "error": "x"}


def fake_spawn(repo, prompt, **kw):
    calls.append({"repo": repo, "prompt": prompt, **kw})
    return dict(result)


handoff.board = types.SimpleNamespace(spawn=fake_spawn)


def launch_in_process(sid):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = handoff.main(["launch", "--session", sid])
    return rc, buf.getvalue()


rc, out = launch_in_process(G)
check("a failed spawn exits 2", rc == 2 and json.loads(out).get("ok") is False, (rc, out))
check("and leaves the handoff unclaimed", json.loads(pg.with_suffix(".json").read_text())["claimed_by"] is None)
result = {"ok": True}
calls.clear()
rc, out = launch_in_process(G)
call = calls[0] if calls else {}
check("launch exits 0", rc == 0, rc)
check("stdout is the spawn result as JSON", json.loads(out or "{}").get("ok") is True, out)
check("the repo is the workspace root",
      Path(call.get("repo") or "/nonexistent").resolve() == WS.resolve(), call.get("repo"))
check("env is MAESTRO_HANDOFF=<sid8>, not the full id",
      call.get("env") == {"MAESTRO_HANDOFF": "gggg0000"}, call.get("env"))
check("the prompt names the handoff and its path",
      call.get("prompt") == f"Continue handoff gggg0000: read {pg} and continue from its Next section.",
      call.get("prompt"))
check("the tab config gets its own slug", call.get("slug") == "handoff-gggg0000", call.get("slug"))
check("the tab title stays the repo name", call.get("title") == WS.name, call.get("title"))

(TAB_CONFIGS / "maestro-handoff-gggg0000.toml").write_text("dummy\n")
(TAB_CONFIGS / "maestro-board.toml").write_text("the board's own\n")
t = pickup(H, "startup", **(call.get("env") or {}))
check("the launched session claims it", "continues gggg0000" in t and str(pg) in t, t)
check("claiming removes the launch's Warp tab config",
      not (TAB_CONFIGS / "maestro-handoff-gggg0000.toml").exists())
check("and no other tab config", (TAB_CONFIGS / "maestro-board.toml").is_file())
t = pickup(M, "startup", **(call.get("env") or {}))
check("reopening that tab later is told it was already continued",
      "already continued by session hhhh0000" in t, t)

print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all handoff checks passed")
