# Board First, Stage 1: Dialogs, Handoff, Three Fixes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Terminal sessions get real dialogs for choices, a handoff that resumes without pasted text and cannot be picked up by the wrong session, and three ledger/board fixes.

**Architecture:** Behaviour the conductor follows changes in the output style and four command files (text, checked by a contract test). Handoff ownership is a new script, `handoff.py`, wired as a `SessionStart` hook. The three fixes are small changes in `ledger.py`, `reorchestrate.py` and `board.py`. A new `proc.py` finds the owning Claude process; handoff claims and board liveness both use it.

**Tech Stack:** Python 3 standard library only. Tests are plain scripts in `tests/`, each run as `python3 tests/<file>.py`, exit 0 on pass, using the `check(name, cond, detail)` helper and the `Conductor` replay harness in `tests/replay.py`.

**Spec:** `docs/superpowers/specs/2026-12-08-maestro-board-first-design.md`, section 7 (plus sections 3, 4 and 6 for constraints and decisions).

## Global Constraints

- Python standard library only. No pip packages, no npm, no build step.
- Every hook script fails open: any exception ends in exit 0 with nothing printed, and a hook never blocks a session. `MAESTRO_DEBUG=1` may print the error to stderr.
- Nothing is ever injected into a subagent: a hook that prints `additionalContext` returns early when the payload has `agent_id`.
- Tests never touch the real `~/.claude`. Use the `ENV` from `tests/replay.py` (it sets `MAESTRO_SESSIONS_DIR` to a temp dir) and temp workspaces from `workspace()`.
- `AskUserQuestion` is never available inside a subagent; only the conductor asks.
- Lesson approvals keep their rule: the exact entry is shown first and no option is marked as the pick.
- A dialog is used only when no agents are in flight. With agents in flight the question is registered and printed, and the conductor ends its turn.
- Existing behaviour must hold: all ten scripts (`tests/replay.py`, `tests/*units.py`) pass before and after every task. Baseline on 2026-12-09: all pass.
- Commit messages end with the two trailer lines the session's attribution reminder gives.

Run everything:

```bash
for t in tests/replay.py tests/*units.py; do python3 "$t" >/dev/null || { echo "FAIL $t"; break; }; done; echo done
```

## Review Focus

Five conditions the spec implies and that are most likely to bite. Each is pinned by a test in the task named.

1. An agent finishes while the conductor is idle between turns: its report arrives at once, so it must not be announced as "waiting". (Task 2)
2. A session's process dies with a question open and no `SessionEnd`: the board must not show it as needing you. A dead session's pid later reused by another program must not make it look live. (Task 3)
3. Two conductors in one project hand off within the same minute: each handoff file survives intact and each is claimed only by its own continuation. (Task 4)
4. A handoff file is edited after it was validated: the continuing session is told so, not silently given unvalidated text and not silently started blank. (Task 4)
5. The user types `/clear` long after choosing "Continue here", or in a different terminal in the same project: nothing is injected. (Task 4)

---

### Task 1: A node keeps its dispatch description

The board showed a lane called `cd /private/tmp/…` because `ledger.py` overwrites a node's `description` with its latest Bash call.

**Files:**
- Modify: `maestro/scripts/ledger.py:1274-1279` (the non-Agent `PreToolUse` branch of `apply`)
- Modify: `maestro/dashboard/index.html:623`
- Test: `tests/units.py` (new `description_case`, added to `main()`)

**Interfaces:**
- Produces: node field `activity: str` (latest Bash description or command, at most 120 chars). `description` is now written only at dispatch and at root creation.

- [ ] **Step 1: Write the failing test** in `tests/units.py`

```python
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
```

- [ ] **Step 2: Run it** — `python3 tests/units.py` — expect the four new checks to FAIL.
- [ ] **Step 3: In `apply`, write `n["activity"]` where the Bash branch writes `n["description"]`.** No other writer of `description` changes.
- [ ] **Step 4: In `index.html:623`, show `n.activity||n.description||n.last_tool||''`.** Line 726 (lane heading from `head.description`) stays as is and is now stable.
- [ ] **Step 5: Run** `python3 tests/units.py` and `python3 tests/replay.py` — expect PASS.
- [ ] **Step 6: Commit** — `fix: a node keeps its dispatch description; Bash calls go to activity`

---

### Task 2: A report queued behind the conductor's turn is called queued, and handed over mid-turn

Evidence, from this repo's ledger `.claude/maestro/204f0d35/events.jsonl`: a teammate's `SubagentStop` at `1796752760` carried a 15,094-character report and the ledger set `report_status: delivered`. The conductor's next `Stop` was at `1796782763`. The report reached the conductor only then. A teammate's or background agent's report is queued until the conductor's turn ends; `record_stop` treats "the harness has it" as "the conductor has it".

**Files:**
- Modify: `maestro/scripts/ledger.py` (`record_stop`, `apply`, `retired`, and any other reader of `"delivered"`)
- Modify: `maestro/scripts/reorchestrate.py` (`delivery_findings`, module constants)
- Modify: `maestro/output-styles/maestro.md` (section 4, the paragraph beginning "Trust the report contract"), `README.md` (re-check section and configuration table)
- Test: `tests/units.py` (new `late_report_case`, added to `main()`)

**Interfaces:**
- Produces: `state["turn_open"]: bool` — true from the conductor's first tool event of a turn until its `Stop`; and `state["root_stop_at"]: float`, the time of the conductor's latest `Stop`.
- Produces: `report_status` value `"queued"`, with node field `queued_at: float`. Meaning: the report is on disk and with the harness, and the conductor's current turn has not ended. Becomes `"delivered"` at the conductor's next `Stop`.
- Produces: `record_stop(n, payload, d, now, queued=False)` — new keyword; when true, every place that would set `"delivered"` sets `"queued"` and `queued_at` instead.
- Produces: `MAESTRO_LATE_REPORT_SECONDS` (default `90`), read in `reorchestrate.py` as `LATE_REPORT`.
- Produces: finding fingerprint `report:<id>:waiting`.

- [ ] **Step 1: Write the failing test** in `tests/units.py`

```python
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
```

- [ ] **Step 2: Run it** — `python3 tests/units.py` — expect the new checks to FAIL.
- [ ] **Step 3: Track the turn in `apply`.** Set `state["turn_open"] = True` on `PreToolUse`, `PostToolUse` and `PostToolUseFailure` when `whoami(state, payload) == ROOT`. In the `Stop` branch set it `False`, set `state["root_stop_at"] = now`, and turn every node whose `report_status` is `"queued"` into `"delivered"`.
- [ ] **Step 4: Add `queued` to `record_stop`** and pass it from the `SubagentStop` branch as `state.get("turn_open") and (n.get("background") or n["id"] in state.get("teammates", {}))`. In the `TeammateIdle` branch, a node just marked as a teammate whose status is `"delivered"`, whose `reported_at` is later than `state.get("root_stop_at", 0)`, and with `turn_open` true, becomes `"queued"` (the stop can precede the teammate mark).
- [ ] **Step 5: Make every reader of `"delivered"` that means "a report exists and the harness has it" accept `"queued"` too.** Known sites: `ledger.py:304` (early return on repeat stops), `ledger.py` `retired` (line ~440). Find the rest with `grep -rn '"delivered"\|report_status' maestro/`. The inbox-prune behaviour must not change: `python3 tests/replay.py` still passes.
- [ ] **Step 6: Add the finding in `delivery_findings`.** For `report_status == "queued"` and `now - queued_at >= LATE_REPORT`:

```
REPORT WAITING — <who> finished <N> min ago. Its report is queued behind your
current turn and will arrive in full when this turn ends. Digest now so you can
use it; do not ask it to resend.
<read_report(n)>
```

- [ ] **Step 7: Run** `python3 tests/units.py` and `python3 tests/replay.py` — expect PASS.
- [ ] **Step 8: Document.** In the output style's "Trust the report contract" paragraph add one sentence: `REPORT WAITING` is a digest of a report that will arrive in full when the turn ends; use the digest, do not ask for a resend. In `README.md` add `REPORT WAITING` to "It only reports what would change the next decision" and `MAESTRO_LATE_REPORT_SECONDS | 90 | Seconds a finished report may sit queued behind the conductor's turn before its digest is handed over` to the configuration table.
- [ ] **Step 9: Commit** — `fix: hand over a report queued behind the conductor's turn; stop calling it delivered`

---

### Task 3: Finished and dead sessions stop showing "needs you"

**Files:**
- Create: `maestro/scripts/proc.py`
- Modify: `maestro/scripts/ledger.py` (`apply`: `SessionStart` and `SessionEnd` branches)
- Modify: `maestro/scripts/board.py` (`summarise`, new `session_live`)
- Test: `tests/units.py` (new `stale_flag_case`, added to `main()`)

**Interfaces:**
- Produces, in `proc.py`:
  - `claude_pid(start: int | None = None, parent_of=None) -> int | None` — the nearest process, starting with `start` itself (default this process) and walking up its parents, whose command basename is `claude`. `parent_of(pid)` describes `pid` itself: its parent's pid and its own command. `MAESTRO_CLAUDE_PID`, when set to an integer, is returned instead (the test seam, and an escape hatch). `parent_of(pid) -> (ppid: int, command: str) | None` is injectable; the default reads `ps -o ppid=,comm= -p <pid>`. Walk at most 12 levels.
  - `is_claude(pid: int) -> bool` — the process exists and its command basename is `claude`.
- Produces: `state["pid"]: int | None`, written at `SessionStart`.
- Produces, in `board.py`: `session_live(state: dict, now: float, is_claude=proc.is_claude) -> bool`. Root status `"done"` → false. `state["pid"]` set → `is_claude(pid)`. No pid (a ledger from before this change) → `now - state["updated"] <= 86400`.
- Produces: `summarise()` row gains `"liveSession": bool`; `"needsInput"` is true only when `liveSession` is.

- [ ] **Step 1: Write the failing test** in `tests/units.py`

```python
def stale_flag_case():
    print("\n  finished and dead sessions do not ask for you")
    sys.path.insert(0, str(PLUGIN))
    import board, proc
    chain = {10: (9, "/bin/zsh"), 9: (8, "/Users/x/.local/bin/claude"), 8: (1, "-zsh")}
    check("nearest claude ancestor is found", proc.claude_pid(10, parent_of=chain.get) == 9)
    check("no claude ancestor gives None", proc.claude_pid(8, parent_of=chain.get) is None)

    now = time.time()
    live = {"nodes": {"root": {"id": "root", "status": "idle"}}, "updated": now, "pid": 4242, "needs_input": True}
    check("a live claude pid is live", board.session_live(live, now, is_claude=lambda p: True))
    check("a dead or reused pid is not", not board.session_live(live, now, is_claude=lambda p: False))
    check("an ended session is not", not board.session_live(
        {**live, "nodes": {"root": {"id": "root", "status": "done"}}}, now, is_claude=lambda p: True))
    old = {"nodes": {"root": {"id": "root", "status": "idle"}}, "updated": now - 90000}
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
```

- [ ] **Step 2: Run it** — `python3 tests/units.py` — expect FAIL (`No module named 'proc'`).
- [ ] **Step 3: Write `proc.py`** with the two functions above. Module docstring says what it is for. No output, no side effects on import.
- [ ] **Step 4: In `apply`:** `SessionStart` sets `state["pid"] = claude_pid()` (import inside a `try`; failure leaves it `None`). `SessionEnd` sets `state["needs_input"] = False` and deletes `d / "question.json"` when `d` is given.
- [ ] **Step 5: In `board.py`,** add `session_live` and use it in `summarise` as the Interfaces block says.
- [ ] **Step 6: Run** `python3 tests/units.py` — expect PASS.
- [ ] **Step 7: Commit** — `fix: ended and dead sessions no longer show as needing you`

---

### Task 4: A handoff is owned, and claimed once

**Files:**
- Create: `maestro/scripts/handoff.py`
- Modify: `maestro/hooks/hooks.json` (first `SessionStart` group gains the pickup hook)
- Test: `tests/handoff_units.py` (new; same shape as `tests/units.py`)

**Interfaces:**
- Consumes: `proc.claude_pid()` (Task 3); from `ledger.py`: `session_ledger(sid) -> Path | None`, `sessions_dir() -> Path`.
- Produces — where things live. For a session `<sid>` with ledger directory `L` (`session_ledger(sid)`): the handoff file is `L.parent / "handoffs" / "<sid8>.md"`, its record `L.parent / "handoffs" / "<sid8>.json"`, and a lock `L.parent / "handoffs" / ".lock"` taken with `fcntl.flock` around every record write. `<sid8>` is the first eight characters of the session id. Claims for "Continue here" live at `sessions_dir().parent / "handoff-claims" / "<pid>.json"`.
- Produces — the record: `{"id": sid8, "session": sid, "path": str, "sha256": str, "ready_at": float, "claimed_by": str | None, "claimed_at": float | None}`.
- Produces — the command line, each printing one line and exiting 0 on success, 2 on refusal with the reason on stderr:
  - `handoff.py path --session <sid>` → prints the handoff file path, creating the directory.
  - `handoff.py ready --session <sid>` → requires the file to exist; writes the record with the file's sha256; copies the file to `L.parent / "HANDOFF.md"` (the by-hand copy); prints the id.
  - `handoff.py claim-here --session <sid>` → requires a ready, unclaimed record; writes `handoff-claims/<claude_pid()>.json` as `{"id": sid8, "expires": now + 900}`; refuses if `claude_pid()` is `None`.
  - `handoff.py pickup` → the `SessionStart` hook; reads the payload on stdin; prints hook JSON or nothing.
- Produces — pickup rules. Return silently when the payload has `agent_id`. Entitlement:
  - `source == "startup"` and environment `MAESTRO_HANDOFF=<id>` → that record.
  - `source == "clear"` and `handoff-claims/<claude_pid()>.json` exists and has not expired → the record it names; delete the claim file whatever happens next.
  - anything else → nothing.
  Then, under the lock: no record, or `claimed_by` already set → nothing. Otherwise set `claimed_by` to the payload's `session_id` and `claimed_at`, and print `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": <text>}, "suppressOutput": true}` where the text is, when the file's sha256 matches the record:

  ```
  MAESTRO HANDOFF — this session continues <id>. Read <path> now and continue
  from its `Next` section. Its Decisions are settled; do not re-litigate them.
  ```

  and when it does not match:

  ```
  MAESTRO HANDOFF — a handoff from <id> was waiting, but <path> changed after it
  was validated. Tell the user, and ask whether to continue from it or run
  /handoff again in the old session.
  ```

- [ ] **Step 1: Write the failing tests** in `tests/handoff_units.py`. Helpers: a temp workspace from `replay.workspace()`; `start(sid)` fires `SessionStart` through `Conductor(PLUGIN, ws, sid)` so the ledger exists; `run(*args, env=None, stdin=None)` runs `handoff.py` with `ENV` plus overrides and returns the completed process; `pickup(sid, source, **env)` runs `handoff.py pickup` with payload `{"session_id": sid, "cwd": str(ws), "hook_event_name": "SessionStart", "source": source}` and returns the injected text or `""`; `pickup_as_subagent(sid, **env)` is the same with `"agent_id": "a1"` in the payload and source `startup`. A valid handoff body is any text. The session registry is keyed by the first eight characters of a session id, which is also what `MAESTRO_HANDOFF` carries. Cases and assertions:

```python
A, B, N = "aaaa0000-…", "bbbb0000-…", "nnnn0000-…"      # full 36-char ids in the file

# ready
p = Path(run("path", "--session", A).stdout.strip()); p.write_text("# Handoff — a\n")
check("path is per session", p.name == "aaaa0000.md" and p.parent.name == "handoffs")
check("ready succeeds", run("ready", "--session", A).returncode == 0)
check("by-hand copy written", (p.parent.parent / "HANDOFF.md").read_text() == "# Handoff — a\n")

# an unrelated new session gets nothing
check("a session someone just opens gets nothing", pickup(N, "startup") == "")

# launched to continue
t = pickup(N, "startup", MAESTRO_HANDOFF="aaaa0000")
check("the launched session is told to continue", "continues aaaa0000" in t and str(p) in t)
check("claimed once", pickup("mmmm0000-…", "startup", MAESTRO_HANDOFF="aaaa0000") == "")

# two conductors in one project
pb = Path(run("path", "--session", B).stdout.strip()); pb.write_text("# Handoff — b\n"); run("ready", "--session", B)
check("the first handoff file is untouched", p.read_text() == "# Handoff — a\n")
check("each has its own record", json.loads(pb.with_suffix(".json").read_text())["claimed_by"] is None)

# continue here
check("claim-here succeeds", run("claim-here", "--session", B, env={"MAESTRO_CLAUDE_PID": "5151"}).returncode == 0)
check("another terminal's /clear gets nothing", pickup(N, "clear", MAESTRO_CLAUDE_PID="6262") == "")
check("the same terminal's /clear continues", "continues bbbb0000" in pickup(N, "clear", MAESTRO_CLAUDE_PID="5151"))
check("and only once", pickup(N, "clear", MAESTRO_CLAUDE_PID="5151") == "")

# expiry, edits, subagents, legacy
#   C: ready, claim-here with pid 7373, then rewrite the claim file's "expires" to the past
check("an expired claim gives nothing", pickup(N, "clear", MAESTRO_CLAUDE_PID="7373") == "")
#   D: ready, then change the handoff file
check("an edited handoff is flagged, not trusted", "changed after it was validated" in pickup(N, "startup", MAESTRO_HANDOFF="dddd0000"))
#   E: ready; payload carries agent_id
check("never injected into a subagent", pickup_as_subagent(N, MAESTRO_HANDOFF="eeee0000") == "")
#   F: a fresh workspace holding only .claude/maestro/HANDOFF.md, no record
check("a handoff from before this change is never injected", pickup(N, "startup") == "" and pickup(N, "clear", MAESTRO_CLAUDE_PID="1") == "")
check("claim-here without a ready record refuses", run("claim-here", "--session", "ffff0000-…").returncode == 2)
```

- [ ] **Step 2: Run it** — `python3 tests/handoff_units.py` — expect FAIL (no `handoff.py`).
- [ ] **Step 3: Write `handoff.py`** to the Interfaces block. `argparse` subcommands; the whole of `pickup` inside a `try` that exits 0 on any exception.
- [ ] **Step 4: Wire the hook.** In `maestro/hooks/hooks.json`, first `SessionStart` group, after the `lessons.py inject` entry:

```json
{ "type": "command", "timeout": 10,
  "command": "python3 \"${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py\" pickup" }
```

- [ ] **Step 5: Run** `python3 tests/handoff_units.py` — expect PASS. Run `python3 -c "import json;json.load(open('maestro/hooks/hooks.json'))"` — expect no output.
- [ ] **Step 6: Commit** — `feat: handoffs are owned by a session and claimed once`

---

### Task 5: `/handoff` ends in a dialog, and "new tab" launches the continuation

**Files:**
- Modify: `maestro/scripts/board.py` (`spawn`, `spawn_warp`, `spawn_ghostty`; new `claude_command`)
- Modify: `maestro/scripts/handoff.py` (new `launch` subcommand)
- Modify: `maestro/commands/handoff.md` (steps 4, 5 and 6)
- Modify: `maestro/output-styles/maestro.md` (section 9)
- Test: `tests/handoff_units.py` (additions)

**Interfaces:**
- Consumes: Task 4's `handoff.py` and record.
- Produces, in `board.py`: `claude_command(prompt: str | None, env: dict | None = None, binary: str = "claude") -> str` — one shell line: `K=V` pairs (values through `shlex.quote`, keys sorted), then the binary, then the prompt collapsed to one line and quoted. `spawn(repo, prompt, title=None, color="blue", new_window=False, env=None)`; both spawners take `env` and build their command from `claude_command`. For Ghostty, where the command is a bare binary path, the command becomes `/usr/bin/env K=V <claude_bin()>` when `env` is given.
- Produces: `handoff.py launch --session <sid> [--title <text>]` → requires a ready, unclaimed record; calls `board.spawn(L.parent.parent.parent, "Continue the handoff.", title=<title or repo name>, env={"MAESTRO_HANDOFF": sid8})`; prints the spawn result as JSON; exit 0 when `ok`, else 2.

- [ ] **Step 1: Write the failing tests** (append to `tests/handoff_units.py`)

```python
import board
check("env comes first, sorted, quoted", board.claude_command("go on", {"MAESTRO_HANDOFF": "aaaa0000"}) == "MAESTRO_HANDOFF=aaaa0000 claude 'go on'")
check("no env, no prompt", board.claude_command(None) == "claude")
check("a multi-line prompt becomes one line", board.claude_command("a\n  b") == "claude 'a b'")
check("values are quoted", board.claude_command(None, {"X": "a b"}) == "X='a b' claude")
check("launch without a ready record refuses", run("launch", "--session", "zzzz0000-…").returncode == 2)
```

- [ ] **Step 2: Run** — expect FAIL (`claude_command` missing).
- [ ] **Step 3: Implement `claude_command`, thread `env` through the spawners, add `launch`.** Do not change what `/api/spawn` sends.
- [ ] **Step 4: Run** `python3 tests/handoff_units.py` and `python3 tests/units.py` — expect PASS.
- [ ] **Step 5: Rewrite `commands/handoff.md` steps 4 to 6.** Keep steps 1 to 3, the section list, the hard rules and the closing paragraph. New text:

````markdown
4. **Write the handoff.** Get its path, which belongs to this session:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" path --session "$CLAUDE_CODE_SESSION_ID"
   ```

   Write the handoff to that path. Pointers and decisions, never payloads —
   the next session reads files itself. Exactly these sections:
   <the existing section template and hard rules, unchanged>

5. **Validate, then mark it ready. Do not skip this.**

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff_check.py" "<that path>"
   ```

   Fix every reason it prints and re-run until it says `HANDOFF PASS`. Then:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" ready --session "$CLAUDE_CODE_SESSION_ID"
   ```

6. **Hand over.** No agents are in flight, so ask with `AskUserQuestion`:
   "The handoff is validated. How do you want to continue?" with exactly
   these options, the first marked recommended:

   - **Continue in a new tab** — run
     `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" launch --session "$CLAUDE_CODE_SESSION_ID"`.
     The new session picks the handoff up by itself. Say this tab can be
     closed. If it prints `"ok": false`, show the error and offer the other
     two options.
   - **Continue here** — run
     `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" claim-here --session "$CLAUDE_CODE_SESSION_ID"`,
     then print only this, and stop: "Type `/clear`. The fresh session picks
     up the handoff by itself. This works for the next 15 minutes, in this
     terminal only."
   - **Not yet** — say where the handoff is and that
     `Read <path> and continue from it.` resumes it by hand in any session.

   If `AskUserQuestion` is not available, print the three options as a
   numbered list and act on the reply.
````

- [ ] **Step 6: Update the output style, section 9.** Replace "writes a validated `HANDOFF.md` and hands the user the `/clear`" with "writes a validated handoff owned by this session and asks how to continue: a new tab that picks it up by itself, or `/clear` here". In section 1, replace the opening sentence "If `.claude/maestro/HANDOFF.md` exists, read it first." with: "A `MAESTRO HANDOFF` block at session start means this session was started to continue one: read the file it names before anything else. Read `.claude/maestro/HANDOFF.md` only when the user asks you to continue from it; its mere presence is not a reason, because it may belong to another session." The rest of that paragraph ("Its `Decisions` are settled…") stays and applies to whichever handoff was read.
- [ ] **Step 7: Commit** — `feat: /handoff asks how to continue; a new tab or /clear resumes with nothing pasted`

---

### Task 6: Real dialogs when idle, a card when busy

Text only. The contract test is what keeps it from drifting back.

**Files:**
- Modify: `maestro/output-styles/maestro.md` (section 2)
- Modify: `maestro/commands/brainstorm.md` (step 2), `maestro/commands/orchestrate.md` (step 5 and the closing line), `maestro/commands/lessons.md` (every place it asks; lines ~59, ~82, ~110, ~169, ~240), `maestro/commands/handoff.md` (step 3)
- Create: `tests/doctrine_units.py`

- [ ] **Step 1: Write the failing contract test** `tests/doctrine_units.py` (same `check` helper and exit-code convention as `tests/sweep_skill_units.py`; `norm()` collapses whitespace before matching)

```python
STYLE, CMD = REPO/"maestro"/"output-styles"/"maestro.md", REPO/"maestro"/"commands"
style = norm(STYLE.read_text())
check("the style names the dialog tool", "AskUserQuestion" in style)
check("dialog only when nothing is in flight", "no agents are in flight" in style)
check("card when agents are in flight", "Agents are in flight:" in style and "end your turn" in style)
check("a handoff file is not read just because it exists", "HANDOFF.md` exists, read it first" not in style and "MAESTRO HANDOFF" in style)
check("the question is still registered first", style.index("question.json") < style.index("AskUserQuestion"))
check("the printed format is kept for the busy case and as fallback", "NEED A CALL FROM YOU" in style and "not available" in style)
check("recommended option goes first", "(Recommended)" in style)
for name in ("brainstorm.md", "orchestrate.md", "lessons.md", "handoff.md"):
    check(f"{name} asks through the dialog", "AskUserQuestion" in (CMD/name).read_text())
lessons = norm((CMD/"lessons.md").read_text())
check("lesson approvals mark no pick", "no option is pre-marked" in lessons or "no default pick" in lessons)
check("lesson approvals never carry (Recommended)", "never add \"(Recommended)\"" in lessons)
handoff = (CMD/"handoff.md").read_text()
check("no seed line to paste", "Read .claude/maestro/HANDOFF.md and continue from it." not in handoff)
check("handoff uses the three commands", all(s in handoff for s in ("handoff.py\" ready", "claim-here", "launch")))
check("orchestrate no longer ends on a typed approval", "Say exactly: `Approve, or tell me what to change.`" not in (CMD/"orchestrate.md").read_text())
```

- [ ] **Step 2: Run it** — `python3 tests/doctrine_units.py` — expect FAIL on the style, brainstorm, orchestrate and lessons checks (handoff passes after Task 5).
- [ ] **Step 3: Replace the asking part of section 2 in the output style.** Keep the first paragraph (when the user wants to be interrupted), the `question.json` registration and its JSON shape, the mock sentence, and the final paragraph about low-stakes answers and lessons. Replace from "Then ask — at most 4 numbered options" through "Delete `question.json` once answered." with:

````markdown
Then ask. How depends on whether anything is running.

**No agents are in flight** (brainstorming, a plan to approve, a handoff):
call `AskUserQuestion`. At most 4 options. Put your pick first and end its
label with "(Recommended)"; each option's description says what choosing it
means and why. The user may see only the dialog, so the question must make
sense without the text above it. One question per call, unless a command
says to batch them.

**Agents are in flight:** a dialog holds your turn open, and until it is
answered you cannot act on a lane that finishes. Print the question instead
and end your turn, so finished work is still handled:

```
✋ NEED A CALL FROM YOU
  Q: <question>
  1) <option>  ← my pick, because <clause>
  2) <option>
```

Say what keeps running (`waiting on Q1 · lanes 2 and 3 still working`). Use
the same printed form if `AskUserQuestion` is not available. Delete
`question.json` once answered.
````

- [ ] **Step 4: `brainstorm.md` step 2.** Replace "numbered options, your pick marked, in the ✋ format from the output style, registered in `question.json` first" with "through `AskUserQuestion` as the output style's brainstorm gate describes (nothing is in flight while brainstorming), registered in `question.json` first". Step 3's closing "Say which you would pick and why" gains: "then ask which approach with `AskUserQuestion`."
- [ ] **Step 5: `orchestrate.md`.** Step 5 becomes: print each ambiguity with its options in the plan, then ask them through `AskUserQuestion`, up to four questions in one call, your pick first. The closing line becomes: "Then ask with `AskUserQuestion`: **Approve** (first, recommended), **Change something**. Do not start work before the answer."
- [ ] **Step 6: `lessons.md`.** Wherever it says to ask (accept, publish, trust, repair, and the review flow at ~169 that names "the ✋ format"): show the exact block verbatim in a fenced block first, then ask with `AskUserQuestion` when no agents are in flight, otherwise in the printed form. Add once, near line 16: `These dialogs never add "(Recommended)" to any option and never put a preferred option first for that reason; keep the option order this file already gives.` The `question.json` example keeps its options without `pick`.
- [ ] **Step 7: `handoff.md` step 3.** "run the `/maestro:lessons` review flow now" is unchanged; add "it asks through the dialog, since no agents are in flight here."
- [ ] **Step 8: Run** `python3 tests/doctrine_units.py` — expect PASS. Then the whole suite.
- [ ] **Step 9: Commit** — `feat: the conductor asks through a real dialog when nothing is in flight`

---

### Task 7: Docs, version, and the live check

**Files:**
- Modify: `README.md` (Commands table row for `/handoff`; "Phase boundaries and handoffs"; "Blocking questions"; "Directories it writes"; "Known limits")
- Modify: `maestro/.claude-plugin/plugin.json` (`version` → `0.8.0`), `.claude-plugin/marketplace.json` if it carries a version
- Modify: `.gitignore` (`.claude/maestro/` → `**/.claude/maestro/`, so a ledger written from a subdirectory such as `maestro/.claude/maestro/` is ignored too)

- [ ] **Step 1: README.** "Phase boundaries and handoffs": the handoff lives at `.claude/maestro/handoffs/<session>.md`, `HANDOFF.md` is the latest copy for resuming by hand, and the session ends by asking how to continue; state the claim rules in three sentences (launched to continue; same terminal after `/clear` within 15 minutes; never a session someone simply opens). "Blocking questions": a dialog when no agents are in flight, the printed list and board card when they are, and why. "Directories it writes": add `handoffs/<session>.md`, `handoffs/<session>.json`, and `~/.claude/maestro/handoff-claims/`. "Known limits": a dialog holds the conductor's turn open, which is why it is not used mid-wave.
- [ ] **Step 2: Version and ignore file** as listed.
- [ ] **Step 3: Run the whole suite** with the loop in Global Constraints — expect `done` with no `FAIL` line.
- [ ] **Step 4: Live check, with the user.** Unit tests cannot prove these. After `/reload-plugins` in a fresh terminal session in this repo:
  1. `/maestro:brainstorm should the board default to dark?` → the first question arrives as a dialog, recommended option first.
  2. `/handoff` in a session with no agents → dialog with the three options. Choose **Continue here**, type `/clear`, send any message → the session reads the handoff without being told to.
  3. `/handoff` again in the continued session → choose **Continue in a new tab** → a tab opens and starts from the handoff.
  4. Open a second, unrelated session in the repo → it does not mention any handoff.
  5. On the board, the lane for a running agent shows its dispatch label, and a session closed in step 2 shows no ✋.
  Record what happened for each in the PR description. A failure here is a bug to fix before merging, not a note.
- [ ] **Step 5: Commit** — `docs: 0.8.0 — dialogs, owned handoffs, queued reports`
