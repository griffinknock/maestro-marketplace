#!/usr/bin/env python3
"""Focused checks for the 0.4.0 surface: token accounting, digest recovery,
and the handoff gate. Complements replay.py, which owns the messaging cases.

    python3 tests/units.py

Exit code is 0 when every check passes.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import Conductor, workspace, PLUGIN, ENV, IDLE_FRAME, report_text, REPO

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def usage_rec(rid, i=0, cw=0, cr=0, out=0, sidechain=False, text="…"):
    return json.dumps({
        "type": "assistant", "requestId": rid, "isSidechain": sidechain,
        "message": {"role": "assistant",
                    "content": [{"type": "text", "text": text}],
                    "usage": {"input_tokens": i,
                              "cache_creation_input_tokens": cw,
                              "cache_read_input_tokens": cr,
                              "output_tokens": out}}})


def write_lines(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def tokens_case():
    """SubagentStop sums the agent transcript, deduped by requestId."""
    print("\n=== token accounting — subagent ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "aaaa9991-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, names=["scout-tok"])
    tr = write_lines(ws / "tr" / "tok.jsonl", [
        usage_rec("R1", i=2, cw=100, cr=50, out=10),
        usage_rec("R1", i=2, cw=100, cr=50, out=10),      # same request, split record
        json.dumps({"type": "user", "message": {"role": "user"}}),
        usage_rec("R2", i=1, cw=5, cr=200, out=20),
        json.dumps({"type": "assistant", "message": {"role": "assistant"}}),
    ])
    c.finish(ids["scout-tok"], "scout-tok", transcript=tr)
    n = next(v for v in c.state()["nodes"].values() if v.get("name") == "scout-tok")
    check("tokens = in + cache write + out, deduped", n.get("tokens") == 138,
          f"got {n.get('tokens')}")
    check("cached reads kept in the breakdown", (n.get("usage") or {}).get("cr") == 250,
          f"got {(n.get('usage') or {}).get('cr')}")
    check("two requests counted, not three", (n.get("usage") or {}).get("reqs") == 2)

    # The conductor's own spend, sidechains excluded.
    print("=== token accounting — conductor ===")
    main_tr = write_lines(ws / "tr" / "main.jsonl", [
        usage_rec("R3", i=10, cw=1000, cr=5000, out=200),
        usage_rec("R4", i=99, cw=99, cr=99, out=99, sidechain=True),
    ])
    c.fire(hook_event_name="Stop", transcript_path=str(main_tr))
    root = c.state()["nodes"]["root"]
    check("root tokens exclude sidechain records", root.get("tokens") == 1210,
          f"got {root.get('tokens')}")


def digest_case():
    """A recovered report arrives as a digest plus a pointer, not in full."""
    print("\n=== recovered report is a digest ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "bbbb9992-0000-0000-0000-00000000000b")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, names=["scout-long"])
    long_report = "```\nRETURN:\n  answer: line one of many\n" + \
        "\n".join(f"  detail {i}: something that happened" for i in range(40)) + "\n```"
    tr = write_lines(ws / "tr" / "long.jsonl", [json.dumps(
        {"type": "assistant",
         "message": {"role": "assistant",
                     "content": [{"type": "text", "text": long_report}]}})])
    time.sleep(2.5)
    c.tool_call()
    c.finish(ids["scout-long"], "scout-long", last=IDLE_FRAME, transcript=tr)
    time.sleep(5.5)
    c.tool_call()
    msg = next((m for m in c.msgs if "REPORT RECOVERED" in m), "")
    check("swallowed report still surfaces", bool(msg))
    if msg:
        check("digest is bounded", len(msg.splitlines()) <= 25,
              f"{len(msg.splitlines())} lines")
        check("pointer to the durable copy", "on disk" in msg and "/reports/" in msg)


def handoff_case():
    """handoff_check.py passes a true handoff and names every lie in a false one."""
    print("\n=== handoff gate ===")
    script = PLUGIN / "handoff_check.py"
    ws = Path(tempfile.mkdtemp(prefix="maestro-handoff-"))
    subprocess.run(["git", "-C", str(ws), "init", "-q", "-b", "main"], check=True)
    (ws / "src").mkdir()
    (ws / "src" / "auth.ts").write_text("export const x = 1\n")
    subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(ws), "-c", "user.email=t@example.com",
                    "-c", "user.name=t", "commit", "-qm", "init"], check=True)

    good = write_lines(ws / ".claude" / "maestro" / "HANDOFF.md", [
        "# Handoff — token column",
        "## Goal",
        "Ship the token column.",
        "## Decisions",
        "- headline = in + cw + out — cache reads are 10x cheaper",
        "## World state",
        "- branch: main",
        "- key files: `src/auth.ts:1` — the entry point",
        "## Open questions",
        "- none",
        "## Next",
        "1. Merge it.",
    ])
    r = subprocess.run([sys.executable, str(script), str(good)],
                       capture_output=True, text=True, cwd=ws)
    check("valid handoff passes", r.returncode == 0 and "HANDOFF PASS" in r.stdout,
          r.stdout.strip())

    bad = write_lines(ws / ".claude" / "maestro" / "HANDOFF.md", [
        "# Handoff — broken",
        "## Goal",
        "x",
        "## World state",
        "- branch: feat/does-not-exist",
        "- worktree: .claude/worktrees/ghost",
        "- key files: `src/missing.ts:9`",
        "```",
        *(f"pasted transcript line {i}" for i in range(30)),
        "```",
        "## Next",
        "1. n/a",
    ])
    r = subprocess.run([sys.executable, str(script), str(bad)],
                       capture_output=True, text=True, cwd=ws)
    out = r.stdout
    check("invalid handoff fails", r.returncode == 1 and "HANDOFF FAIL" in out)
    check("missing section named", "## Decisions" in out)
    check("dead path named", "src/missing.ts" in out)
    check("dead branch named", "feat/does-not-exist" in out)
    check("dead worktree named", "ghost" in out)
    check("oversize fence named", "fenced block" in out)
    shutil.rmtree(ws, ignore_errors=True)

    # Multi-repo workspace: the root is not a repo, its children are.
    root = Path(tempfile.mkdtemp(prefix="maestro-handoff-multi-"))
    for name in ("alpha", "beta"):
        repo = root / name
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
        (repo / "f.txt").write_text(name)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com",
                        "-c", "user.name=t", "commit", "-qm", "init"], check=True)
    subprocess.run(["git", "-C", str(root / "beta"), "branch", "feat/only-beta"], check=True)

    def multi(branch):
        h = write_lines(root / ".claude" / "maestro" / "HANDOFF.md", [
            "# Handoff — multi", "## Goal", "x", "## Decisions", "- y",
            "## World state", f"- branch: {branch}", "## Next", "1. go",
        ])
        return subprocess.run([sys.executable, str(script), str(h)],
                              capture_output=True, text=True, cwd=root)

    r = multi("feat/only-beta")
    check("non-repo root: branch in second child repo passes",
          r.returncode == 0 and "HANDOFF PASS" in r.stdout, r.stdout.strip())
    r = multi("feat/nowhere")
    check("non-repo root: branch nowhere fails naming checked repos",
          r.returncode == 1 and "feat/nowhere" in r.stdout
          and "alpha" in r.stdout and "beta" in r.stdout, r.stdout.strip())
    shutil.rmtree(root, ignore_errors=True)


def handoff_dir_case():
    """A per-session handoff resolves its paths against the workspace, not the
    shell's cwd: a conductor that has cd'd into src/ gets no false failures."""
    print("\n=== handoff gate — per-session file, run from a subdirectory ===")
    script = PLUGIN / "handoff_check.py"
    ws = Path(tempfile.mkdtemp(prefix="maestro-handoff-dir-"))
    subprocess.run(["git", "-C", str(ws), "init", "-q", "-b", "main"], check=True)
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(ws), "-c", "user.email=t@example.com",
                    "-c", "user.name=t", "commit", "-qm", "init"], check=True)

    def handoff(key_file):
        h = write_lines(ws / ".claude" / "maestro" / "handoffs" / "abcd1234.md", [
            "# Handoff — per session", "## Goal", "x", "## Decisions", "- y",
            "## World state", "- branch: main", f"- key files: `{key_file}` — entry",
            "## Next", "1. go",
        ])
        return subprocess.run([sys.executable, str(script), str(h)],
                              capture_output=True, text=True, cwd=ws / "src")

    r = handoff("src/app.py:3")
    check("handoffs/<sid8>.md passes when checked from a subdirectory",
          r.returncode == 0 and "HANDOFF PASS" in r.stdout, r.stdout.strip())
    r = handoff("src/missing.py:3")
    check("and a missing path in it still fails",
          r.returncode == 1 and "src/missing.py" in r.stdout, r.stdout.strip())
    shutil.rmtree(ws, ignore_errors=True)


def handback_rec(tid, message):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": "SubagentHandback",
         "input": {"message": message}}]}})


def handback_result(tid):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text",
         "text": '{"success":true,"message":"Report delivered to your caller."}'}]}]}})


def text_rec(text, role="assistant"):
    return json.dumps({"type": role, "message": {"role": role,
                       "content": [{"type": "text", "text": text}]}})


def handback_case():
    """A background agent reports through the SubagentHandback tool.

    Its final turn ends on a tool call, so SubagentStop carries no
    last_assistant_message and the transcript's newest prose is mid-work
    narration. The harness already delivered the report; that is not a loss,
    and the narration must never be re-sent as "its real report".
    """
    print("\n=== handback is a delivery ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "cccc9993-0000-0000-0000-00000000000c")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(2, names=["gp-handback", "gp-stale"])
    report = "Lane EYE is finished. Six commits on lane/eye; 201 tests pass."
    fresh = write_lines(ws / "tr" / "handback.jsonl", [
        text_rec("All gates green. Now I'll true up the spec against what was built."),
        handback_rec("toolu_hb1", report),
        handback_result("toolu_hb1"),
    ])
    # Resumed after an earlier handback; this run stopped without handing back.
    stale = write_lines(ws / "tr" / "stale.jsonl", [
        handback_rec("toolu_hb0", "Round 1 is done."),
        handback_result("toolu_hb0"),
        text_rec("Fix the review items.", role="user"),
        text_rec("Reading the review notes"),
    ])
    time.sleep(2.5)
    c.tool_call()
    for name, tr in (("gp-handback", fresh), ("gp-stale", stale)):
        c.fire(hook_event_name="SubagentStop", agent_id=ids[name], agent_type=name,
               agent_transcript_path=str(tr))
    time.sleep(5.5)
    c.tool_call()
    nodes = {v.get("name"): v for v in c.state()["nodes"].values()}
    hb = nodes.get("gp-handback") or {}
    check("handback counts as delivered", hb.get("report_status") == "delivered",
          f"got {hb.get('report_status')}")
    check("the handback message is the report", report in (hb.get("result") or ""),
          repr((hb.get("result") or "")[:80]))
    flagged = [m for m in c.msgs if "gp-handback" in m
               and ("REPORT RECOVERED" in m or "REPORT NOT DELIVERED" in m)]
    check("no false delivery alarm", not flagged, flagged[0][:120] if flagged else "")
    st = nodes.get("gp-stale") or {}
    check("an earlier run's handback is not this run's delivery",
          st.get("report_status") != "delivered", f"got {st.get('report_status')}")


def collide_case():
    """Only two writers can conflict at merge; shared reads are the design.

    Every builder reads the same contract file by design, so counting reads
    turned each contract-first wave into "serialize them or the merge
    conflicts" for a file nobody edited.
    """
    print("\n=== collisions count writers only ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "dddd9994-0000-0000-0000-00000000000d")
    c.fire(hook_event_name="SessionStart", source="startup")
    names = ["rev-a", "rev-b", "impl-a", "impl-b"]
    ids = c.dispatch(4, kind="builder", names=names)
    time.sleep(2.5)
    for name, tool, path in (("rev-a", "Read", "/w/reviewer-contract.md"),
                             ("rev-b", "Read", "/w/reviewer-contract.md"),
                             ("impl-a", "Edit", "/w/WaveTabs.tsx"),
                             ("impl-b", "Write", "/w/WaveTabs.tsx")):
        c.fire(hook_event_name="PostToolUse", tool_name=tool, agent_id=ids[name],
               agent_type=name, tool_input={"file_path": path},
               tool_response={"ok": True})
    c.tool_call()
    time.sleep(5.5)
    c.tool_call()
    said = "\n".join(c.msgs)
    check("two readers of one file are not a collision",
          "reviewer-contract.md" not in said, said[-200:])
    check("two writers of one file still are", "both live on" in said and "WaveTabs.tsx" in said,
          said[-200:])


def workflow_case():
    """A Workflow's agents return to the script, never to the conductor.

    They end on a StructuredOutput call with no last_assistant_message, and
    the conductor hears from the Workflow's own completion notice. Flagging
    each one as REPORT NOT DELIVERED asked for a resend that cannot exist.
    """
    print("\n=== workflow agents are not a lost report ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "eeee9995-0000-0000-0000-00000000000e")
    c.fire(hook_event_name="SessionStart", source="startup")
    tr = write_lines(ws / "tr" / "wf.jsonl", [json.dumps(
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_so1", "name": "StructuredOutput",
             "input": {"findings": []}}]}})])
    c.fire(hook_event_name="SubagentStart", agent_id="awf000000001",
           agent_type="workflow-subagent")
    time.sleep(2.5)
    c.tool_call()
    c.fire(hook_event_name="SubagentStop", agent_id="awf000000001",
           agent_type="workflow-subagent", agent_transcript_path=str(tr))
    time.sleep(5.5)
    c.tool_call()
    flagged = [m for m in c.msgs if "workflow-subagent" in m
               and ("REPORT NOT DELIVERED" in m or "REPORT RECOVERED" in m)]
    check("no delivery alarm for a workflow agent", not flagged,
          flagged[0][:120] if flagged else "")


def live_nodes(state):
    return [n for n in state["nodes"].values()
            if n["id"] != "root" and n.get("status") in ("running", "spawning")]


def worktree_ledger_case():
    """A builder's hooks land in the conductor's ledger, not its worktree's."""
    print("\n=== one ledger per session, worktrees included ===")
    ws = workspace()
    (ws / ".git").mkdir()
    c = Conductor(PLUGIN, ws, "aaaa9994-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, kind="builder", names=["builder-wt"])
    wt = ws / ".claude" / "worktrees" / "agent-x1"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: elsewhere\n")      # a worktree's .git is a file
    c.fire(hook_event_name="PostToolUse", tool_name="Edit", agent_id=ids["builder-wt"],
           agent_type="builder-wt", cwd=str(wt), tool_input={"file_path": str(wt / "a.py")},
           tool_response={"ok": True})
    c.fire(hook_event_name="SubagentStop", agent_id=ids["builder-wt"], agent_type="builder-wt",
           cwd=str(wt), last_assistant_message=report_text("builder-wt"))
    check("no private ledger inside the worktree",
          not (wt / ".claude" / "maestro").exists())
    n = c.state()["nodes"].get(ids["builder-wt"], {})
    check("the builder's edit and stop reached the conductor's ledger",
          n.get("status") == "done" and n.get("tools", {}).get("Edit") == 1, n)


def phantom_case():
    """A stop for an agent this ledger never saw start is not adopted as running."""
    print("\n=== no phantom agents from unmatched stops ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "aaaa9995-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    wt = ws / ".claude" / "worktrees" / "big-pulls"
    wt.mkdir(parents=True)
    for i in range(3):
        c.fire(hook_event_name="SubagentStop", agent_id=f"a1e4b5d634b7{i:05d}",
               cwd=str(wt), last_assistant_message="done")
    c.tool_call()
    check("nothing counted as running", live_nodes(c.state()) == [], live_nodes(c.state()))
    check("no message about them", not c.msgs, c.msgs)


def age_node(c, aid, seconds):
    sf = c.dir / "state.json"
    st = json.loads(sf.read_text())
    now = time.time()
    st["nodes"][aid]["last_activity"] = now - seconds
    st["nodes"][aid]["started"] = now - seconds - 10
    sf.write_text(json.dumps(st))
    return st


def stall_case():
    """Liveness counts transcript writes, not just tool calls."""
    print("\n=== stall: transcript writes are signs of life ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "aaaa9996-0000-0000-0000-00000000000a")
    session_tr = ws / "projects" / f"{c.sid}.jsonl"
    session_tr.parent.mkdir(parents=True)
    session_tr.write_text("")
    c.fire(hook_event_name="SessionStart", source="startup",
           transcript_path=str(session_tr))
    ids = c.dispatch(1, kind="surgeon", names=["surgeon-big"])
    aid = ids["surgeon-big"]
    agent_tr = session_tr.with_suffix("") / "subagents" / f"agent-{aid}.jsonl"
    agent_tr.parent.mkdir(parents=True)
    agent_tr.write_text("{}\n")                      # written just now
    age_node(c, aid, 700)                            # past stall (600), before reap (900)
    c.tool_call()
    check("a growing transcript is not a stall",
          not any("no activity" in m for m in c.msgs), c.msgs)

    old = time.time() - 700
    os.utime(agent_tr, (old, old))
    age_node(c, aid, 700)
    c.tool_call()
    c.tool_call()
    stalls = [m for m in c.msgs if "no activity" in m]
    check("a silent agent is reported, once", len(stalls) == 1, c.msgs)


def quiet_case():
    """The retired coaching nudges stay silent."""
    print("\n=== no serial or inline coaching ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "aaaa9997-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    for i in range(3):                                # three solo dispatches
        ids = c.dispatch(1, names=[f"scout-q{i}"])
        time.sleep(2.2)
        c.tool_call()
        c.finish(ids[f"scout-q{i}"], f"scout-q{i}")
    for _ in range(10):                               # then work by hand
        c.tool_call()
    check("nothing said", not c.msgs, c.msgs)


def conductor_in_worktree_case():
    """A conductor running inside a worktree keeps its ledger there, where the
    board, notify and /tree look — and its builders' hooks still reach it."""
    print("\n=== conductor inside a worktree ===")
    ws = workspace()
    (ws / ".git").mkdir()
    feat = ws / ".claude" / "worktrees" / "feat"
    feat.mkdir(parents=True)
    (feat / ".git").write_text("gitdir: elsewhere\n")
    c = Conductor(PLUGIN, feat, "aaaa9998-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, kind="builder", names=["builder-y"])
    wt = ws / ".claude" / "worktrees" / "agent-y"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: elsewhere\n")
    c.fire(hook_event_name="SubagentStop", agent_id=ids["builder-y"], agent_type="builder-y",
           cwd=str(wt), last_assistant_message=report_text("builder-y"))
    check("ledger and pointer sit in the conductor's worktree",
          (feat / ".claude" / "maestro" / "current").is_file() and c.dir.is_dir())
    check("the sibling worktree's stop reached it",
          c.state()["nodes"].get(ids["builder-y"], {}).get("status") == "done")
    check("no ledger at the main root or in the builder's worktree",
          not (ws / ".claude" / "maestro").exists() and not (wt / ".claude" / "maestro").exists())


def cd_up_case():
    """A conductor command run one directory up does not move the ledger."""
    print("\n=== a cd .. does not move the ledger ===")
    ws = workspace()
    repo = ws / "repo"
    (repo / ".git").mkdir(parents=True)
    c = Conductor(PLUGIN, repo, "aaaa9999-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, names=["scout-up"])
    c.fire(hook_event_name="PostToolUse", tool_name="Bash", cwd=str(ws),
           tool_input={"command": "ls"}, tool_response={"stdout": ""})
    c.finish(ids["scout-up"], "scout-up")
    check("no second ledger above the repo", not (ws / ".claude" / "maestro").exists())
    check("the stop still landed", c.state()["nodes"][ids["scout-up"]].get("status") == "done")
    other = ws / "other"
    (other / ".git").mkdir(parents=True)
    c.fire(hook_event_name="SessionStart", source="resume", cwd=str(other))
    check("a resume from another directory re-pins there",
          (other / ".claude" / "maestro" / c.sid[:8] / "state.json").is_file())


def long_tool_case():
    """An agent inside one long tool call gets the tool's timeout on top."""
    print("\n=== stall: a long tool call is not a stall ===")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "aaaa999a-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, kind="codex", names=["codex-run"])
    aid = ids["codex-run"]
    c.fire(hook_event_name="PreToolUse", tool_name="Bash", agent_id=aid,
           agent_type="codex-run", tool_input={"command": "codex exec -"})
    age_node(c, aid, 700)
    c.tool_call()
    check("no stall while its Bash call runs", not c.msgs, c.msgs)


def untyped_failure_case():
    """A failed node with no type must not silence the whole re-check."""
    print("\n=== repeated failures tolerate an untyped node ===")
    sys.path.insert(0, str(PLUGIN))
    import reorchestrate
    st = {"nodes": {"a": {"id": "a", "status": "failed", "type": None},
                    "b": {"id": "b", "status": "failed", "type": "builder"},
                    "c": {"id": "c", "status": "failed", "type": "builder"}}}
    try:
        found = [fp for fp, _ in reorchestrate.check(st, time.time())]
    except TypeError as e:
        found = [f"raised {e}"]
    check("builder's two failures still reported", "fail:builder:2" in found, found)


def ws_git():
    ws = workspace()
    (ws / ".git").mkdir()
    return ws


def wt_edit(c, aid, name, ws, wt, rel):
    path = ws / ".claude" / "worktrees" / wt / rel
    c.fire(hook_event_name="PostToolUse", tool_name="Edit", agent_id=aid, agent_type=name,
           cwd=str(ws / ".claude" / "worktrees" / wt), tool_input={"file_path": str(path)},
           tool_response={"ok": True})


def worktree_collide_case():
    """Two builders editing one repo file in their own worktrees collide."""
    print("\n=== collisions across worktrees ===")
    ws = ws_git()
    c = Conductor(PLUGIN, ws, "bbbb0001-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(2, kind="builder", names=["builder-l", "builder-r"])
    wt_edit(c, ids["builder-l"], "builder-l", ws, "agent-l", "src/x.py")
    wt_edit(c, ids["builder-r"], "builder-r", ws, "agent-r", "src/x.py")
    c.tool_call()
    check("same repo file in two worktrees is a collision",
          any("both live on src/x.py" in m for m in c.msgs), c.msgs)


def peers_case():
    """Conductor addresses are captured, listed by peers.py, and a peer's
    agent writing the same file is reported to the other conductor."""
    print("\n=== conductors see each other ===")
    ws = ws_git()
    a = Conductor(PLUGIN, ws, "bbbb0002-0000-0000-0000-00000000000a")
    b = Conductor(PLUGIN, ws, "bbbb0003-0000-0000-0000-00000000000b")
    for c, name in ((a, "proj-aa"), (b, "proj-bb")):
        c.fire(hook_event_name="SessionStart", source="startup")
        c.fire(hook_event_name="PostToolUse", tool_name="ListAgents", tool_input={},
               tool_response={"listing": f"This session is {name} [abc123] — the name"})
    check("own address captured", a.state().get("peer_name") == "proj-aa", a.state().get("peer_name"))
    ia = a.dispatch(1, kind="builder", names=["builder-a"])
    ib = b.dispatch(1, kind="builder", names=["builder-b"])
    wt_edit(b, ib["builder-b"], "builder-b", ws, "agent-b", "api/handler.ts")
    r = subprocess.run([sys.executable, str(PLUGIN / "peers.py"), "--json"], cwd=ws,
                       capture_output=True, text=True,
                       env={**ENV, "CLAUDE_CODE_SESSION_ID": a.sid})
    here = os.path.realpath(ws)
    rows = [x for x in json.loads(r.stdout or "[]") if os.path.realpath(x["repo"]) == here]
    check("peers.py lists the other conductor, not itself",
          [x["address"] for x in rows] == ["proj-bb"], r.stdout + r.stderr)
    check("with the file its agent is writing",
          rows and rows[0]["writing"] == ["api/handler.ts"], rows)
    wt_edit(a, ia["builder-a"], "builder-a", ws, "agent-a", "api/handler.ts")
    a.tool_call()
    hits = [m for m in a.msgs if "another conductor" in m and '"proj-bb"' in m]
    check("the overlap is reported once, naming the peer's address", len(hits) == 1, a.msgs)
    a.tool_call()
    check("and not repeated", len([m for m in a.msgs if "another conductor" in m]) == 1)


def teammate_retire_case():
    """A teammate that has reported is stopped when it goes idle."""
    print("\n=== reported teammates are retired, not left idling ===")
    ws = ws_git()
    c = Conductor(PLUGIN, ws, "bbbb0004-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(2, names=["scout-done", "scout-busy"])
    c.finish(ids["scout-done"], "scout-done")

    def idle(name, aid, extra=None):
        p = {"session_id": c.sid, "cwd": str(ws), "hook_event_name": "TeammateIdle",
             "teammate_name": name, "agent_id": aid}
        r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps(p),
                           capture_output=True, text=True, env={**ENV, **(extra or {})})
        return r.stdout.strip()

    out = idle("scout-done", ids["scout-done"])
    check("stopped with continue:false",
          out and json.loads(out).get("continue") is False and "Message it" in out, out)
    check("a teammate still working is left alone", idle("scout-busy", ids["scout-busy"]) == "")
    check("MAESTRO_KEEP_TEAMMATES=1 keeps it",
          idle("scout-done", ids["scout-done"], {"MAESTRO_KEEP_TEAMMATES": "1"}) == "")


def panel_case():
    """Finished agents leave the panel; idle ones are one quiet line."""
    print("\n=== agent panel hides finished rows ===")
    tasks = [{"id": "1", "type": "scout", "status": "running", "description": "reading"},
             {"id": "2", "type": "builder", "status": "completed", "description": "done"},
             {"id": "3", "type": "builder", "status": "idle", "description": "waiting"}]
    r = subprocess.run([sys.executable, str(PLUGIN / "subagent_tree.py")],
                       input=json.dumps({"columns": 100, "tasks": tasks}),
                       capture_output=True, text=True, env=ENV)
    rows = {x["id"]: x["content"] for x in map(json.loads, r.stdout.splitlines())}
    check("completed row hidden", rows.get("2") == "", rows)
    check("idle row has no context bar or clock",
          "idle" in rows.get("3", "") and "%" not in rows.get("3", ""), rows.get("3"))
    check("running row still drawn", "reading" in rows.get("1", ""), rows.get("1"))
    r = subprocess.run([sys.executable, str(PLUGIN / "subagent_tree.py")],
                       input=json.dumps({"columns": 100, "tasks": [
                           {"id": "9", "type": "local_agent", "agentType": "maestro:surgeon",
                            "status": "running", "description": "fix"}]}),
                       capture_output=True, text=True, env=ENV)
    check("rows are labelled by agentType, not local_agent",
          "surgeon" in r.stdout and "local_agent" not in r.stdout, r.stdout)


def report_frame_case():
    """An idle frame carrying a teammate's report is the report: never pruned."""
    print("\n=== idle frames carrying a report survive pruning ===")
    sid = "bbbb0005-0000-0000-0000-00000000000a"
    team = Path.home() / ".claude" / "teams" / f"session-{sid[:8]}"
    shutil.rmtree(team, ignore_errors=True)
    (team / "inboxes").mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({
        "leadAgentId": "lead@x", "members": [{"agentId": "lead@x", "name": "team-lead"}]}))

    def frame(who, **kw):
        return {"from": who, "timestamp": "t", "text": json.dumps(
            {"type": "idle_notification", "from": who, "timestamp": "t", **kw})}

    box = team / "inboxes" / "team-lead.json"
    box.write_text(json.dumps([frame("eval-a"),
                               frame("eval-b", result="RETURN:\n  answer: grafana scored 7/10"),
                               frame("eval-c", failureReason="API error")]))
    try:
        ws = ws_git()
        c = Conductor(PLUGIN, ws, sid)
        c.fire(hook_event_name="SessionStart", source="startup")
        ids = c.dispatch(3, names=["eval-a", "eval-b", "eval-c"])
        for n in ("eval-a", "eval-b", "eval-c"):
            c.finish(ids[n], n)
        c.tool_call()
        left = [m["from"] for m in json.loads(box.read_text())]
        check("a bare ping from a reported agent is pruned", "eval-a" not in left, left)
        check("a frame carrying result is kept", "eval-b" in left, left)
        check("a frame carrying failureReason is kept", "eval-c" in left, left)
    finally:
        shutil.rmtree(team, ignore_errors=True)


def question_not_retired_case():
    """A teammate whose last word is a question is waiting, not done."""
    print("\n=== a teammate that asked a question is not stopped ===")
    ws = ws_git()
    c = Conductor(PLUGIN, ws, "bbbb0006-0000-0000-0000-00000000000a")
    c.fire(hook_event_name="SessionStart", source="startup")
    ids = c.dispatch(1, names=["impl-q"])
    c.finish(ids["impl-q"], "impl-q", last="Should the migration also backfill old rows?")
    p = {"session_id": c.sid, "cwd": str(ws), "hook_event_name": "TeammateIdle",
         "teammate_name": "impl-q", "agent_id": ids["impl-q"]}
    r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps(p),
                       capture_output=True, text=True, env=ENV)
    check("no continue:false for a question", "continue" not in r.stdout, r.stdout)


def merge_key_case():
    """One file, however it is reached, is one key."""
    print("\n=== merge keys ===")
    sys.path.insert(0, str(PLUGIN))
    import ledger
    ws = ws_git()
    a = ledger.merge_key(ws / "infra" / "src" / "x.ts")
    b = ledger.merge_key(ws / "infra" / ".claude" / "worktrees" / "w1" / "src" / "x.ts")
    c = ledger.merge_key(ws / ".claude" / "worktrees" / "a" / ".claude" / "worktrees" / "b" / "y.py")
    check("main checkout and a worktree agree", a == b, (a, b))
    check("nested worktrees strip fully", c == ledger.merge_key(ws / "y.py"), c)
    check("display is relative to the given root",
          ledger.rel_path(a, ws) == "infra/src/x.ts" and ledger.rel_path(a, ws / "infra") == "src/x.ts")


def cross_root_peer_case():
    """A conductor at a workspace root and one inside a repo of it collide."""
    print("\n=== peers at different roots of one workspace ===")
    ws = workspace()                                   # workspace root: .claude, no .git
    repo = ws / "infra"
    (repo / ".git").mkdir(parents=True)
    top = Conductor(PLUGIN, ws, "bbbb0007-0000-0000-0000-00000000000a")
    inner = Conductor(PLUGIN, repo, "bbbb0008-0000-0000-0000-00000000000b")
    for c in (top, inner):
        c.fire(hook_event_name="SessionStart", source="startup")
    it = top.dispatch(1, kind="builder", names=["builder-top"])
    ii = inner.dispatch(1, kind="builder", names=["builder-in"])
    top.fire(hook_event_name="PostToolUse", tool_name="Edit", agent_id=it["builder-top"],
             agent_type="builder-top", tool_input={"file_path": str(repo / "src" / "x.ts")},
             tool_response={"ok": True})
    wt_edit(inner, ii["builder-in"], "builder-in", repo, "agent-in", "src/x.ts")
    top.tool_call()
    check("the workspace-root conductor hears about the repo conductor",
          any("another conductor" in m and "infra/src/x.ts" in m for m in top.msgs), top.msgs)


def scripts_dir_case():
    """Session start tells the conductor where the scripts really are."""
    print("\n=== session start names the scripts directory ===")
    ws = ws_git()
    p = {"session_id": "bbbb0009-0000-0000-0000-00000000000a", "cwd": str(ws),
         "hook_event_name": "SessionStart", "source": "startup"}
    r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps(p),
                       capture_output=True, text=True, env=ENV)
    ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout else ""
    check("an absolute path to lessons.py's directory",
          ctx.startswith("Maestro scripts: ") and Path(ctx.split(": ", 1)[1], "lessons.py").is_file(), ctx)


def description_case():
    print("\n  a node keeps the description it was dispatched with")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "desc0000-0000-0000-0000-000000000000")
    ids = c.dispatch(1, names=["scout-lanes"])
    aid = ids["scout-lanes"]
    c.fire(hook_event_name="PreToolUse", tool_name="Bash", agent_id=aid,
           agent_type="scout-lanes",
           tool_input={"command": "cd /private/tmp && ls", "description": "cd /private/tmp && ls"})
    n = c.state()["nodes"][aid]
    check("description is still the dispatch label", n.get("description") == "scout-lanes", n.get("description"))
    check("the Bash call is recorded as activity", n.get("activity") == "cd /private/tmp && ls", n.get("activity"))
    c.tool_call()
    root = c.state()["nodes"]["root"]
    check("the conductor keeps 'conducting'", root.get("description") == "conducting", root.get("description"))
    check("the conductor's Bash call is its activity", root.get("activity") == "git status", root.get("activity"))


def late_report_case():
    print("\n  a report queued behind the conductor's turn")
    def teammate(c, name):
        ids = c.dispatch(1, names=[name])
        c.fire(hook_event_name="PostToolUse", tool_name="Agent", tool_input={},
               tool_response={"status": "teammate_spawned", "agent_id": ids[name],
                              "team_name": "session-late"})
        return ids[name]
    def age_queue(c, aid, seconds):
        sf = c.dir / "state.json"
        st = json.loads(sf.read_text())
        st["nodes"][aid]["queued_at"] = time.time() - seconds
        st["nodes"][aid]["last_stop_at"] = time.time() - seconds
        sf.write_text(json.dumps(st))

    ws = workspace()
    c = Conductor(PLUGIN, ws, "late0000-0000-0000-0000-000000000000")
    aid = teammate(c, "scout-late")
    c.tool_call()                                   # the conductor is mid-turn
    c.finish(aid, "scout-late")
    n = c.state()["nodes"][aid]
    check("mid-turn teammate report is queued, not delivered", n.get("report_status") == "queued", n.get("report_status"))
    c.tool_call()
    check("nothing said inside the grace period", not c.msgs, c.msgs)
    age_queue(c, aid, 120)
    c.tool_call()
    waiting = [m for m in c.msgs if "REPORT WAITING" in m]
    check("the digest is handed over mid-turn", len(waiting) == 1 and "scout-late" in waiting[0], c.msgs)
    check("the digest carries the report", "traced the attribution rules" in (waiting[0] if waiting else ""))
    c.tool_call()
    check("said once", len([m for m in c.msgs if "REPORT WAITING" in m]) == 1, c.msgs)
    c.fire(hook_event_name="Stop")
    check("the turn ending marks it delivered", c.state()["nodes"][aid].get("report_status") == "delivered")

    c2 = Conductor(PLUGIN, workspace(), "late1111-0000-0000-0000-000000000000")
    aid2 = teammate(c2, "scout-idle")
    c2.fire(hook_event_name="Stop")                 # the conductor is idle
    c2.finish(aid2, "scout-idle")
    check("a report landing while the conductor is idle is delivered", c2.state()["nodes"][aid2].get("report_status") == "delivered")
    c2.tool_call(); age_queue(c2, aid2, 120); c2.tool_call()
    check("and is never announced as waiting", not [m for m in c2.msgs if "REPORT WAITING" in m], c2.msgs)

    c3 = Conductor(PLUGIN, workspace(), "late2222-0000-0000-0000-000000000000")
    ids3 = c3.dispatch(1, names=["scout-fg"])
    c3.tool_call(); c3.finish(ids3["scout-fg"], "scout-fg")
    check("a foreground agent's report is still delivered", c3.state()["nodes"][ids3["scout-fg"]].get("report_status") == "delivered")

    # The stop can precede the teammate mark: TeammateIdle flips it to queued.
    c4 = Conductor(PLUGIN, workspace(), "late3333-0000-0000-0000-000000000000")
    ids4 = c4.dispatch(1, names=["scout-flip"])
    aid4 = ids4["scout-flip"]
    c4.tool_call()
    c4.finish(aid4, "scout-flip")
    check("unmarked agent finishing mid-turn is first recorded delivered",
          c4.state()["nodes"][aid4].get("report_status") == "delivered")
    c4.fire(hook_event_name="TeammateIdle", teammate_name="scout-flip",
            agent_id=aid4, team_name="session-late")
    check("TeammateIdle flips it to queued", c4.state()["nodes"][aid4].get("report_status") == "queued",
          c4.state()["nodes"][aid4].get("report_status"))

    # Two queue periods for one long-lived teammate: the clock restarts.
    c5 = Conductor(PLUGIN, workspace(), "late4444-0000-0000-0000-000000000000")
    aid5 = teammate(c5, "scout-long")
    c5.tool_call(); c5.finish(aid5, "scout-long")
    age_queue(c5, aid5, 240); c5.tool_call()
    check("cycle 1 announced once", len([m for m in c5.msgs if "REPORT WAITING" in m]) == 1, c5.msgs)
    c5.fire(hook_event_name="Stop")
    c5.tool_call()                                  # an ordinary tool call reopens the turn
    c5.finish(aid5, "scout-long")
    n5 = c5.state()["nodes"][aid5]
    check("cycle 2 report is queued", n5.get("report_status") == "queued", n5.get("report_status"))
    check("cycle 2 has a fresh queue clock", time.time() - float(n5.get("queued_at") or 0) < 10, n5.get("queued_at"))
    c5.tool_call()
    check("cycle 2 is quiet inside the grace period", len([m for m in c5.msgs if "REPORT WAITING" in m]) == 1, c5.msgs)
    age_queue(c5, aid5, 120); c5.tool_call()
    check("cycle 2 is announced too", len([m for m in c5.msgs if "REPORT WAITING" in m]) == 2, c5.msgs)

    # An already-marked teammate's status is right as recorded: no flip.
    c6 = Conductor(PLUGIN, workspace(), "late5555-0000-0000-0000-000000000000")
    aid6 = teammate(c6, "scout-marked")
    c6.fire(hook_event_name="Stop")
    c6.finish(aid6, "scout-marked")
    c6.tool_call()
    c6.fire(hook_event_name="TeammateIdle", teammate_name="scout-marked",
            agent_id=aid6, team_name="session-late")
    check("an already-marked teammate does not flip to queued",
          c6.state()["nodes"][aid6].get("report_status") == "delivered",
          c6.state()["nodes"][aid6].get("report_status"))

    # A repeat stop during the queue period must not leak the old clock.
    c7 = Conductor(PLUGIN, workspace(), "late6666-0000-0000-0000-000000000000")
    aid7 = teammate(c7, "scout-repeat")
    c7.tool_call(); c7.finish(aid7, "scout-repeat")
    age_queue(c7, aid7, 240); c7.tool_call()
    check("repeat: cycle 1 announced once", len([m for m in c7.msgs if "REPORT WAITING" in m]) == 1, c7.msgs)
    c7.finish(aid7, "scout-repeat", last="Report stands as sent.")
    c7.fire(hook_event_name="Stop")
    c7.tool_call()
    c7.finish(aid7, "scout-repeat")
    n7 = c7.state()["nodes"][aid7]
    check("repeat: cycle 2 is queued", n7.get("report_status") == "queued", n7.get("report_status"))
    check("repeat: cycle 2 has a fresh queue clock", time.time() - float(n7.get("queued_at") or 0) < 10, n7.get("queued_at"))
    age_queue(c7, aid7, 120); c7.tool_call()
    check("repeat: cycle 2 is announced", len([m for m in c7.msgs if "REPORT WAITING" in m]) == 2, c7.msgs)

    # The flip guard also holds for a TeammateIdle without agent_id.
    c8 = Conductor(PLUGIN, workspace(), "late7777-0000-0000-0000-000000000000")
    aid8 = teammate(c8, "scout-noid")
    c8.fire(hook_event_name="Stop")
    c8.finish(aid8, "scout-noid")
    c8.tool_call()
    c8.fire(hook_event_name="TeammateIdle", teammate_name="scout-noid", team_name="session-late")
    check("an agent_id-less TeammateIdle does not flip a marked teammate",
          c8.state()["nodes"][aid8].get("report_status") == "delivered",
          c8.state()["nodes"][aid8].get("report_status"))

    # The user pressed Esc mid-turn: no Stop fires, so the turn still looks open.
    c9 = Conductor(PLUGIN, workspace(), "late8888-0000-0000-0000-000000000000")
    aid9 = teammate(c9, "scout-esc")
    c9.tool_call()                                  # mid-turn, then Esc: no Stop
    c9.finish(aid9, "scout-esc")
    check("interrupt: a report landing after Esc is first recorded queued",
          c9.state()["nodes"][aid9].get("report_status") == "queued",
          c9.state()["nodes"][aid9].get("report_status"))
    c9.fire(hook_event_name="UserPromptSubmit", prompt="carry on")
    n9 = c9.state()["nodes"][aid9]
    check("interrupt: the user's next prompt hands it over (delivered)",
          n9.get("report_status") == "delivered" and "queued_at" not in n9, n9.get("report_status"))
    check("interrupt: and opens the new turn", c9.state().get("turn_open") is True)
    c9.tool_call(); age_queue(c9, aid9, 120); c9.tool_call()
    check("interrupt: no redundant REPORT WAITING",
          not [m for m in c9.msgs if "REPORT WAITING" in m], c9.msgs)

    # A prompt that handed a report over also closes the flip window.
    c11 = Conductor(PLUGIN, workspace(), "lateaaaa-0000-0000-0000-000000000000")
    ids11 = c11.dispatch(1, names=["scout-preflip"])
    aid11 = ids11["scout-preflip"]
    c11.tool_call(); c11.finish(aid11, "scout-preflip")
    time.sleep(0.05)
    c11.fire(hook_event_name="UserPromptSubmit", prompt="next")
    c11.fire(hook_event_name="TeammateIdle", teammate_name="scout-preflip",
             agent_id=aid11, team_name="session-late")
    check("a report handed over by a prompt is not flipped back to queued",
          c11.state()["nodes"][aid11].get("report_status") == "delivered",
          c11.state()["nodes"][aid11].get("report_status"))

    # Quit with a report still queued, then resume.
    c10 = Conductor(PLUGIN, workspace(), "late9999-0000-0000-0000-000000000000")
    c10.fire(hook_event_name="SessionStart", source="startup")
    aid10 = teammate(c10, "scout-quit")
    c10.tool_call(); c10.finish(aid10, "scout-quit")
    check("resume: queued before the session ends",
          c10.state()["nodes"][aid10].get("report_status") == "queued")
    c10.fire(hook_event_name="SessionEnd")
    n10 = c10.state()["nodes"][aid10]
    check("resume: SessionEnd turns a queued report into recovered",
          n10.get("report_status") == "recovered" and "queued_at" not in n10,
          (n10.get("report_status"), n10.get("queued_at")))
    c10.fire(hook_event_name="SessionStart", source="resume")
    check("resume: the resumed session starts with no open turn",
          c10.state().get("turn_open") is False, c10.state().get("turn_open"))
    age_queue(c10, aid10, 120)                      # past the grace and the late-report wait
    c10.tool_call()
    recovered = [m for m in c10.msgs if "REPORT RECOVERED" in m and "scout-quit" in m]
    check("resume: exactly one REPORT RECOVERED", len(recovered) == 1, c10.msgs)
    check("resume: no REPORT WAITING", not [m for m in c10.msgs if "REPORT WAITING" in m], c10.msgs)


def prompt_hook_case():
    """ledger.py on UserPromptSubmit: silent on stdout (a prompt hook's stdout
    joins the user's prompt), exit 0, and only the prompt's length is stored."""
    print("\n  UserPromptSubmit is recorded silently")
    ws = workspace()
    c = Conductor(PLUGIN, ws, "prmt0000-0000-0000-0000-000000000000")
    c.fire(hook_event_name="SessionStart", source="startup")
    long_prompt = "please keep this private " * 400
    for extra in ({}, {"agent_id": "a-teammate-1"}):
        p = {"session_id": c.sid, "cwd": str(ws), "hook_event_name": "UserPromptSubmit",
             "prompt": long_prompt, **extra}
        r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps(p),
                           capture_output=True, text=True, env=ENV)
        who = "a subagent's" if extra else "the conductor's"
        check(f"{who} prompt: nothing on stdout, exit 0",
              r.stdout == "" and r.returncode == 0, (r.returncode, r.stdout[:200]))
    lines = [json.loads(x) for x in (c.dir / "events.jsonl").read_text().splitlines()]
    prompts = [x for x in lines if x.get("hook_event_name") == "UserPromptSubmit"]
    check("both prompts were logged", len(prompts) == 2, len(prompts))
    check("the events log keeps no prompt text",
          prompts and all("prompt" not in x for x in prompts),
          [sorted(x) for x in prompts])
    check("only the prompt's length",
          prompts and all(x.get("prompt_len") == len(long_prompt) for x in prompts),
          [x.get("prompt_len") for x in prompts])
    check("and not even a head of it",
          "please keep this private" not in (c.dir / "events.jsonl").read_text())
    hooks = json.loads((PLUGIN.parent / "hooks" / "hooks.json").read_text())["hooks"]
    cmds = [h["command"] for e in hooks.get("UserPromptSubmit", []) for h in e["hooks"]]
    check("hooks.json wires ledger.py to UserPromptSubmit",
          any("ledger.py" in x for x in cmds), cmds)
    check("and only ledger.py (the re-check stays unwired)",
          all("ledger.py" in x for x in cmds) and not any("reorchestrate" in x for x in cmds), cmds)


def needs_you_case():
    print("\n  needs-you: set while something blocks on you, cleared once it is answered")
    sys.path.insert(0, str(PLUGIN))
    import board
    ws = workspace()
    sid = "hand0000-0000-0000-0000-000000000000"
    c = Conductor(PLUGIN, ws, sid)
    c.fire(hook_event_name="SessionStart", source="startup")
    c.fire(hook_event_name="UserPromptSubmit", prompt="go")
    need = lambda: c.state().get("needs_input")
    prompt = lambda kind="permission_prompt": c.fire(
        hook_event_name="Notification", notification_type=kind, message="Claude needs your permission")

    # The dialog case: the root asks, the prompt shows, the answer comes back mid-turn.
    c.fire(hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": []})
    prompt()
    check("a permission prompt sets needs_input", need() is True, c.state().get("needs_input"))
    c.fire(hook_event_name="PostToolUse", tool_name="AskUserQuestion", tool_input={}, tool_response={})
    check("answering it clears needs_input before the turn ends",
          need() is False and c.state().get("turn_open") is True, (need(), c.state().get("turn_open")))
    check("and leaves no wait behind", "waiting_on" not in c.state(), c.state().get("waiting_on"))

    # Another call in flight when the prompt showed: it may be the one waiting.
    aid = c.dispatch(1, names=["scout-hand"])["scout-hand"]
    c.fire(hook_event_name="PreToolUse", tool_name="Bash", agent_id=aid, tool_input={"command": "sleep 1"})
    c.fire(hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": "rm x"})
    prompt()
    c.fire(hook_event_name="PostToolUse", tool_name="Bash", tool_input={}, tool_response={})
    check("a prompt stays while another call in flight at the prompt has not finished", need() is True)
    c.fire(hook_event_name="PostToolUse", tool_name="Bash", agent_id=aid, tool_input={}, tool_response={})
    check("and clears once every call in flight at the prompt has finished", need() is False)

    c.fire(hook_event_name="PreToolUse", tool_name="Bash", agent_id=aid, tool_input={"command": "ls"})
    prompt()
    check("a subagent's prompt sets needs_input", need() is True)
    c.fire(hook_event_name="SubagentStop", agent_id=aid, agent_type="scout-hand")
    check("a subagent that stops settles its wait", need() is False)

    # Nothing in flight: only the user's own message, a stop or the end clears it.
    prompt()
    c.fire(hook_event_name="PreToolUse", tool_name="Read", tool_input={"file_path": "/x"})
    c.fire(hook_event_name="PostToolUse", tool_name="Read", tool_input={"file_path": "/x"}, tool_response={})
    check("with nothing in flight at the prompt, a later tool call does not clear it", need() is True)
    c.fire(hook_event_name="UserPromptSubmit", prompt="hi", agent_id=aid)
    check("a subagent's prompt submit does not clear it", need() is True)
    c.fire(hook_event_name="UserPromptSubmit", prompt="answered")
    check("the user's next message clears it", need() is False and "waiting_on" not in c.state())

    # Soft notifications never raise the hand, and never lower a raised one.
    prompt("idle_prompt")
    check("an idle notification does not set needs_input", need() is False)
    c.fire(hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": []})
    prompt()
    prompt("agent_completed")
    prompt("idle_prompt")
    check("a soft notification does not hide an open prompt", need() is True)
    c.fire(hook_event_name="PostToolUse", tool_name="AskUserQuestion", tool_input={}, tool_response={})
    check("the answer still clears it", need() is False)
    prompt("elicitation")
    check("an elicitation sets needs_input", need() is True)
    c.fire(hook_event_name="Stop")
    check("a stop clears it and its wait", need() is False and "waiting_on" not in c.state())

    # One writer: notify.py raises its alerts but leaves state.json to the ledger.
    prompt()
    before = (c.dir / "state.json").read_bytes()
    r = subprocess.run([sys.executable, str(PLUGIN / "notify.py")], capture_output=True, text=True, env=ENV,
                       input=json.dumps({"session_id": sid, "cwd": str(ws), "hook_event_name": "Notification",
                                         "notification_type": "idle_prompt", "message": "x"}))
    check("notify.py leaves state.json to the ledger",
          r.returncode == 0 and (c.dir / "state.json").read_bytes() == before, r.stderr)

    # The board: idle sessions raise the hand only when the board's settings
    # file turns it on; a config folder of this check's own, never the user's.
    now = time.time()
    d = Path(tempfile.mkdtemp())
    idle = {"session_id": sid, "turn_open": False, "needs_input": False, "updated": now,
            "nodes": {"root": {"id": "root", "status": "idle"}}}
    (d / "state.json").write_text(json.dumps(idle))
    cfg = Path(tempfile.mkdtemp(prefix="maestro-units-cfg-"))
    (cfg / "maestro").mkdir()
    saved = os.environ.get("CLAUDE_CONFIG_DIR")
    os.environ["CLAUDE_CONFIG_DIR"] = str(cfg)
    try:
        prefs = lambda v: (cfg / "maestro" / "settings.json").write_text(json.dumps({"idle_hand": v}))
        row = lambda s, alive=True: board._row(ws, d, s, alive, now)["needsInput"]
        check("an idle session does not ask for you by default", row(idle) is False)
        prefs(False)
        check("nor with idle_hand off", row(idle) is False)
        prefs(True)
        check("with idle_hand on an idle session asks for you", row(idle) is True)
        check("but not while its turn is open", row({**idle, "turn_open": True}) is False)
        check("nor while an agent is running", row({**idle, "nodes": {
            **idle["nodes"], "a": {"id": "a", "status": "running"}}}) is False)
        check("nor once the session is not live", row(idle, alive=False) is False)
        (cfg / "maestro" / "settings.json").unlink()
        check("a blocked session asks for you with the preference off",
              row({**idle, "turn_open": True, "needs_input": True}) is True)
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = saved
    check("the README documents the board's idle_hand setting", "`idle_hand`" in (REPO / "README.md").read_text())


def stale_flag_case():
    print("\n  finished and dead sessions do not ask for you")
    sys.path.insert(0, str(PLUGIN))
    import board, proc
    chain = {10: (9, "/bin/zsh"), 9: (8, "/Users/x/.local/bin/claude"), 8: (1, "-zsh")}
    check("nearest claude ancestor is found", proc.claude_pid(10, parent_of=chain.get) == 9)
    check("no claude ancestor gives None", proc.claude_pid(8, parent_of=chain.get) is None)

    now = time.time()
    live = {"session_id": "s", "nodes": {"root": {"id": "root", "status": "idle"}}, "updated": now, "pid": 4242, "needs_input": True}
    check("a live claude pid is live", board.session_live(live, now, is_claude=lambda p: True))
    check("a dead or reused pid is not", not board.session_live(live, now, is_claude=lambda p: False))
    check("an ended session is not", not board.session_live(
        {**live, "nodes": {"root": {"id": "root", "status": "done"}}}, now, is_claude=lambda p: True))
    old = {"session_id": "s", "nodes": {"root": {"id": "root", "status": "idle"}}, "updated": now - 90000}
    check("an old ledger with no pid is not", not board.session_live(old, now))
    check("a recent ledger with no pid is", board.session_live({**old, "updated": now - 60}, now))

    ws = workspace()
    c = Conductor(PLUGIN, ws, "flag0000-0000-0000-0000-000000000000")
    c.fire(hook_event_name="SessionStart", source="startup")
    c.fire(hook_event_name="Notification", notification_type="permission_prompt", message="x")
    (c.dir / "question.json").write_text('{"question": "?"}')
    c.fire(hook_event_name="SessionEnd")
    check("ending a session clears needs_input", c.state().get("needs_input") is False)
    check("and removes its open question", not (c.dir / "question.json").exists())
    row = board.summarise(ws, c.dir)
    check("the rail row does not ask for you", row["needsInput"] is False and row["liveSession"] is False, row)

    # A process that died with a question open and no SessionEnd.
    qd = Path(tempfile.mkdtemp())
    (qd / "question.json").write_text('{"question": "?"}')
    st = {"session_id": "s", "nodes": {"root": {"id": "root", "status": "idle"}}, "updated": now, "pid": 4242, "needs_input": True}
    dead = board.served_state(st, now, is_claude=lambda p: False)
    check("a dead session is served without needs_input", dead["needs_input"] is False and dead["liveSession"] is False, dead)
    check("serving does not mutate the state", st["needs_input"] is True and "liveSession" not in st)
    check("a dead session serves no question", board.open_question(qd, st, now, is_claude=lambda p: False) is None)
    alive = board.served_state(st, now, is_claude=lambda p: True)
    check("a live session keeps needs_input", alive["needs_input"] is True and alive["liveSession"] is True, alive)
    check("a live session serves its question",
          board.open_question(qd, st, now, is_claude=lambda p: True) == '{"question": "?"}')
    check("an empty state passes through", board.served_state({"empty": True}, now) == {"empty": True})
    two = {"session_id": "s", "pid": 4242, "updated": now, "nodes": {
        "root": {"id": "root", "status": "idle"},
        "a": {"id": "a", "status": "running"}, "b": {"id": "b", "status": "done"},
        "c": {"id": "c", "status": "spawning"}}}
    gone = board.served_state(two, now, is_claude=lambda p: False)
    check("a dead session serves its running agents as orphaned",
          [gone["nodes"][k]["status"] for k in "abc"] == ["orphaned", "done", "orphaned"], gone["nodes"])
    check("serving a dead session leaves the input untouched",
          [two["nodes"][k]["status"] for k in "abc"] == ["running", "done", "spawning"], two["nodes"])
    kept = board.served_state(two, now, is_claude=lambda p: True)
    check("a live session's nodes pass through unchanged",
          [kept["nodes"][k]["status"] for k in "abc"] == ["running", "done", "spawning"], kept["nodes"])

    # A hand-edited pid must not break the rail for every session.
    for bad in ("abc", [1], {"pid": 1}, "4242"):
        try:
            got = board.session_live({**live, "pid": bad}, now, is_claude=lambda p: p in {4242})
        except Exception as e:
            got = f"raised {type(e).__name__}"
        check(f"a malformed pid {bad!r} is not live", got is False, got)
    for bad in ("abc", [1], {"pid": 1}):
        try:
            got = (proc._ps_parent_of(bad), proc.is_claude(bad))
        except Exception as e:
            got = f"raised {type(e).__name__}"
        check(f"proc tolerates a non-integer pid {bad!r}", got == (None, False), got)
    pids = proc.claude_pids() if hasattr(proc, "claude_pids") else None
    check("claude_pids() is a set of ints", isinstance(pids, set) and all(
        isinstance(p, int) for p in pids), pids)

    # The rail: one ps snapshot per poll, never one per session.
    c2 = Conductor(PLUGIN, ws, "flag1111-0000-0000-0000-000000000000")
    c2.fire(hook_event_name="SessionStart", source="startup")
    c2.fire(hook_event_name="Notification", notification_type="permission_prompt", message="x")
    (c2.dir / "question.json").write_text('{"question": "?"}')
    check("replayed sessions record the pid from MAESTRO_CLAUDE_PID",
          c2.state().get("pid") == int(ENV["MAESTRO_CLAUDE_PID"]), c2.state().get("pid"))
    spawned, asked = [], []
    real_run = subprocess.run

    def no_ps(*a, **k):
        spawned.append(a)
        raise OSError("no ps in this test")

    subprocess.run = no_ps
    try:
        dead_row = board.summarise(ws, c2.dir, is_claude=lambda p: asked.append(p) or False)
        live_row = board.summarise(ws, c2.dir, is_claude=lambda p: True)
    finally:
        subprocess.run = real_run
    check("summarise asks the injected is_claude once per row", len(asked) == 1, asked)
    check("and spawns no ps of its own", not spawned, spawned)
    check("a dead session with an open question does not ask for you on the rail",
          dead_row and dead_row["needsInput"] is False and dead_row["liveSession"] is False, dead_row)
    check("a live one with the same question does",
          live_row and live_row["needsInput"] is True and live_row["liveSession"] is True, live_row)

    roots = Path(tempfile.mkdtemp(prefix="maestro-roots-"))
    for name, sid in (("alpha", "aaaa2222-0000-0000-0000-000000000000"),
                      ("beta", "bbbb3333-0000-0000-0000-000000000000")):
        repo = roots / name
        (repo / ".claude").mkdir(parents=True)
        Conductor(PLUGIN, repo, sid).fire(hook_event_name="SessionStart", source="startup")
    bad = roots / "beta" / ".claude" / "maestro" / "bbbb3333" / "state.json"
    st = json.loads(bad.read_text())
    st["pid"] = [1]                                  # hand-edited
    bad.write_text(json.dumps(st))
    mangled = roots / "gamma" / ".claude" / "maestro" / "cccc4444"
    mangled.mkdir(parents=True)
    (mangled / "state.json").write_text(json.dumps(
        {"session_id": "cccc4444-0000-0000-0000-000000000000", "pid": int(ENV["MAESTRO_CLAUDE_PID"]),
         "updated": now, "nodes": ["not", "a", "dict"]}))      # live, and raises in the row builder
    odd = roots / "delta" / ".claude" / "maestro" / "dddd5555"
    odd.mkdir(parents=True)
    (odd / "state.json").write_text('{"nodes": {}, "updated": "yesterday"}')
    snaps, real_pids, real_roots = [], getattr(proc, "claude_pids", None), os.environ.get("MAESTRO_ROOTS")
    proc.claude_pids = lambda: snaps.append(1) or {int(ENV["MAESTRO_CLAUDE_PID"])}
    os.environ["MAESTRO_ROOTS"] = str(roots / "none")
    subprocess.run, spawned[:] = no_ps, []
    try:
        rows = board.all_orchestrations(roots)
    except Exception as e:
        rows = f"raised {type(e).__name__}: {e}"
    finally:
        subprocess.run = real_run
        if real_pids is None:
            del proc.claude_pids
        else:
            proc.claude_pids = real_pids
        if real_roots is None:
            os.environ.pop("MAESTRO_ROOTS", None)
        else:
            os.environ["MAESTRO_ROOTS"] = real_roots
    by_repo = {Path(r["repo"]).name: r for r in rows} if isinstance(rows, list) else {}
    check("all_orchestrations takes one claude_pids snapshot per call", snaps == [1], (snaps, rows))
    check("and spawns no ps per session", not spawned, spawned)
    check("the snapshot decides liveness", by_repo.get("alpha", {}).get("liveSession") is True, by_repo)
    check("a ledger with a malformed pid is not live, so not on the rail, and not an error",
          isinstance(rows, list) and "beta" not in by_repo, rows)
    beta_dir = roots / "beta" / ".claude" / "maestro" / "bbbb3333"
    beta_row = board.summarise(roots / "beta", beta_dir, is_claude=lambda p: True)
    check("the malformed pid was judged not live, not skipped by an error",
          beta_row is not None and beta_row["liveSession"] is False, beta_row)
    check("a ledger that cannot be summarised is skipped, the rest still listed",
          "gamma" not in by_repo and "alpha" in by_repo, sorted(by_repo))
    delta_row = board.summarise(roots / "delta", odd, is_claude=lambda p: False)
    check("a non-numeric `updated` does not break the rail's sort",
          isinstance(delta_row.get("updated"), float), delta_row)


def post_guard_case():
    """The board's POST endpoints answer only a same-origin JSON request from
    loopback: any page open in the browser could otherwise POST /api/spawn."""
    print("\n  the board refuses cross-origin and non-JSON POSTs")
    sys.path.insert(0, str(PLUGIN))
    import board
    import threading
    import urllib.error
    import urllib.request
    from email.message import Message
    from http.server import ThreadingHTTPServer

    def hdrs(**kv):
        m = Message()
        for k, v in kv.items():
            m[k.replace("_", "-")] = v
        return m

    allowed = getattr(board, "post_allowed", None)
    if allowed is None:
        check("board.post_allowed exists", False)
        allowed = lambda *a: None
    js = "application/json"
    check("same-origin JSON is allowed",
          allowed(hdrs(Content_Type=js, Origin="http://127.0.0.1:7717"), "127.0.0.1", 7717) is True)
    check("localhost origin and a charset parameter are allowed",
          allowed(hdrs(Content_Type="application/json; charset=utf-8",
                       Origin="http://localhost:7717"), "::1", 7717) is True)
    check("JSON with no Origin (curl) is allowed",
          allowed(hdrs(Content_Type=js), "127.0.0.1", 7717) is True)
    check("a foreign Origin is refused",
          allowed(hdrs(Content_Type=js, Origin="https://evil.example"), "127.0.0.1", 7717) is False)
    check("the board's origin on another port is refused",
          allowed(hdrs(Content_Type=js, Origin="http://127.0.0.1:8080"), "127.0.0.1", 7717) is False)
    check("Origin: null is refused",
          allowed(hdrs(Content_Type=js, Origin="null"), "127.0.0.1", 7717) is False)
    check("text/plain is refused", allowed(hdrs(Content_Type="text/plain"), "127.0.0.1", 7717) is False)
    check("a form post is refused",
          allowed(hdrs(Content_Type="application/x-www-form-urlencoded"), "127.0.0.1", 7717) is False
          and allowed(hdrs(Content_Type="multipart/form-data; boundary=x"), "127.0.0.1", 7717) is False)
    check("no Content-Type is refused", allowed(hdrs(), "127.0.0.1", 7717) is False)
    check("a non-loopback client is refused",
          allowed(hdrs(Content_Type=js, Origin="http://127.0.0.1:7717"), "192.168.1.20", 7717) is False)

    # Through the real handler. /api/meta only: never POST /api/spawn in a test.
    srv = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def post(ctype=None, origin=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/meta", method="POST",
                                     data=json.dumps({"id": "/nonexistent"}).encode())
        if ctype:
            req.add_header("Content-Type", ctype)
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    try:
        st, body = post(js, f"http://127.0.0.1:{port}")
        check("the dashboard's own request reaches the endpoint", st == 404, (st, body))
        st, body = post(js)
        check("a curl-style request reaches the endpoint", st == 404, (st, body))
        st, body = post(js, "https://evil.example")
        check("a foreign page gets 403 with the JSON error shape",
              st == 403 and body.get("ok") is False and body.get("error"), (st, body))
        st, body = post("text/plain", f"http://127.0.0.1:{port}")
        check("a text/plain post gets 403", st == 403, (st, body))
        st, body = post(None)
        check("a form post (urllib's default type) gets 403", st == 403, (st, body))
    finally:
        srv.shutdown()
        srv.server_close()


def main():
    tokens_case()
    digest_case()
    handoff_case()
    handoff_dir_case()
    handback_case()
    collide_case()
    workflow_case()
    worktree_ledger_case()
    phantom_case()
    stall_case()
    quiet_case()
    conductor_in_worktree_case()
    cd_up_case()
    long_tool_case()
    untyped_failure_case()
    worktree_collide_case()
    peers_case()
    teammate_retire_case()
    panel_case()
    report_frame_case()
    question_not_retired_case()
    merge_key_case()
    cross_root_peer_case()
    scripts_dir_case()
    description_case()
    late_report_case()
    prompt_hook_case()
    needs_you_case()
    stale_flag_case()
    post_guard_case()
    print("\n  " + ("PASS" if not FAILURES else f"FAIL ({len(FAILURES)})"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
