# Board as a Current View — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The board's rail lists live sessions only, each with one line saying what it is working on; ended sessions that can still be resumed move to a separate History view with a Resume button; Maestro deletes its own files for ended sessions that can no longer be resumed.

**Architecture:** One new module, `maestro/scripts/retention.py`, holds the single rule (what is live, what can be resumed, what may be deleted) and is used three ways: by a detached once-a-day prune that `ledger.py` starts at session start, by a command-line sweep, and by `board.py` to split sessions into the live rail and History. `board.py` gains a History endpoint and a guarded Resume endpoint that reuses the existing terminal spawner. `dashboard/index.html` gets the smallest change that shows it.

**Tech Stack:** Python 3 standard library only; the dashboard is one static HTML file with inline JS. Tests are plain scripts in `tests/`, run as `python3 tests/<file>.py`, exit 0 on pass, using a `check(name, cond, detail)` helper; the `Conductor` harness and `workspace()` are in `tests/replay.py`.

**Spec:** `docs/superpowers/specs/2026-12-14-board-current-view-design.md` (commit `fc20746`, approved by Griffin 2026-12-14).

## Global Constraints

- Python standard library only. No pip packages, no npm, no build step.
- Delete only Maestro's own files, exactly this list, and only when they are regular files directly inside a session folder: `events.jsonl`, `state.json`, `meta.json`, `question.json`, `recheck.json`, `caffeinate.pid`, `.llm-last`, `verdict.txt`, `.lock`, `.recheck.lock`. Remove a session folder only if it is then empty. `.claude/maestro/` also holds the user's work (mocks, plans, handoffs, reports and HTML inside session folders): nothing else is ever touched.
- Never follow a symlink: a session folder that is a symlink, a listed file that is a symlink, and a `.claude/maestro` that is a symlink are all left alone.
- Never touch a live session, or the session folder `current` points to.
- When in doubt, keep: an unreadable or unparseable `state.json` means the folder is skipped.
- The session-start hook never waits for the prune and never fails because of it. Every hook script fails open: any exception ends in exit 0 with nothing printed.
- The events log goes 7 days after a session ends; the prune runs at most once a day per repo.
- No stats, counters or panels that do not say what the work is doing.
- Tests never touch the real `~/.claude` or real repos: temp workspaces only, a temp home passed in, and `replay.ENV`.
- All test scripts (`tests/replay.py` and every `tests/*units.py`) pass before every commit. They pass at the start.
- Maestro runs live from the main checkout in every Claude session on this machine. Build in a worktree; nothing in this plan runs `retention.py --apply` against a real repo.

Run everything:

```bash
for t in tests/replay.py tests/*units.py; do python3 "$t" >/dev/null || { echo "FAIL $t"; break; }; done; echo done
```

## Review Focus

1. A session folder holds the user's own files (a `reports/` folder, an HTML mock) beside Maestro's: after a prune they are all still there, and so is the folder. (Task 1)
2. A session is live but looks old: its ledger has a pid that is still a `claude` process and its last update was months ago. Nothing in it is deleted, and its events log is kept. (Task 1)
3. `state.json` is corrupt, or a listed file or the session folder is a symlink pointing outside: nothing is deleted and nothing outside is touched. (Task 1)
4. Two sessions start in one repo in the same second: the prune is started once, and neither start waits for it. (Task 2)
5. A hand-edited `state.json` carries a `session_id` or `cwd` with shell characters: Resume refuses it and no terminal command is built. (Task 4)

---

### Task 1: `retention.py` — the one rule, and the sweep command

**Files:**
- Create: `maestro/scripts/retention.py`
- Modify: `maestro/scripts/board.py` (`session_live` moves out; `board.session_live` stays as a name)
- Test: `tests/retention_units.py` (new)

**Interfaces:**
- Produces, in `retention.py` (imports `proc`; must not import `board` or `ledger`):
  - `MAESTRO_FILES: tuple[str, ...]` — the ten names in Global Constraints, in that order.
  - `EVENTS_TTL = 7 * 86400`
  - `session_live(state: dict, now: float, is_claude=proc.is_claude) -> bool` — moved verbatim from `board.py`, with one addition: a state with no `session_id` is never live (from the tweak list, 2026-12-10: a hook call with no session id writes a `nosessio` ledger that sat on the rail as a ghost live item). `board.py` keeps the name with `from retention import session_live`.
  - `transcript_path(state: dict, home: Path | None = None) -> Path | None` — `Path(state["transcript"])` when that is a non-empty string; otherwise, when `session_id` and `cwd` are non-empty strings, `<home>/.claude/projects/<cwd with every character that is not an ASCII letter or digit replaced by "-">/<session_id>.jsonl`; otherwise `None`. `home` defaults to `Path.home()`.
  - `resumable(state: dict, home: Path | None = None) -> bool` — `transcript_path` is not `None` and is a regular file.
  - `last_update(state: dict, d: Path) -> float` — `state["updated"]` when it is a real number, else the mtime of `d/"state.json"`.
  - `plan(repo: Path, now: float, is_claude=proc.is_claude, home: Path | None = None) -> list[dict]` — one entry per session folder that will change: `{"dir": Path, "action": "delete" | "trim", "files": [Path, ...], "bytes": int}`. `"delete"` lists every `MAESTRO_FILES` member present as a regular file; `"trim"` lists only `events.jsonl`. A folder is considered only if it is a real directory (not a symlink) directly inside `<repo>/.claude/maestro` (itself not a symlink) and holds a regular-file `state.json` that parses to a dict. It is skipped when live, or when it is the folder `current` names. Not resumable → `"delete"`. Resumable and `now - last_update > EVENTS_TTL` and `events.jsonl` present → `"trim"`. Otherwise no entry.
  - `apply(entries: list[dict]) -> dict` — unlinks each listed file (re-checking it is still a regular file, not a symlink; an `OSError` skips that file), then for `"delete"` entries removes the folder with `os.rmdir` only if it is empty. Returns `{"sessions": int, "trimmed": int, "bytes": int}` for what was actually removed.
  - `repos_under(root: Path) -> list[Path]` — `root` itself if it has `.claude/maestro`, plus each immediate child directory that has one; no hidden directories; sorted.
  - CLI `retention.py [--apply] ROOT...` — for every repo under every ROOT prints one line, `<repo>: <N> session(s) to remove, <M> log(s) to trim, <X.X> MB`, then a total line. Without `--apply` the first line printed is `DRY RUN — nothing deleted` and nothing is deleted. Exit 0; a ROOT that does not exist is reported on stderr and skipped.

- [ ] **Step 1: Write the failing tests** in `tests/retention_units.py`. A helper `session(ws, name, *, sid, cwd=None, updated, pid=None, root_status="idle", transcript=None, extra_files=())` writes `<ws>/.claude/maestro/<name>/state.json` plus an `events.jsonl` and `meta.json`, and returns the folder. `make_transcript(sid)` writes a transcript file under the temp home and returns its path. `home` is a temp dir; `alive = lambda p: p == 111`.

```python
now = time.time(); old = now - 40 * 86400
# transcripts
t = home / ".claude/projects" / "-tmp-w-s" / "aaaa.jsonl"; t.parent.mkdir(parents=True); t.write_text("x")
check("derived transcript path", retention.transcript_path({"session_id": "aaaa", "cwd": "/tmp/w.s"}, home) == t)
check("recorded transcript wins", retention.transcript_path({"transcript": "/x/y.jsonl", "session_id": "a", "cwd": "/"}, home) == Path("/x/y.jsonl"))
check("no session id, no path", retention.transcript_path({"cwd": "/tmp"}, home) is None)
check("no session id is never live", retention.session_live({"updated": now, "nodes": {"root": {"status": "idle"}}}, now) is False)

dead = session(ws, "dead0000", sid="dead", updated=old, extra_files=("reports/r.md", "mock.html"))
gone = session(ws, "gone0000", sid="gone", updated=old)                       # nothing but Maestro's files
keep = session(ws, "keep0000", sid="keep", updated=now - 3 * 86400, transcript=make_transcript("keep"))
trim = session(ws, "trim0000", sid="trim", updated=now - 9 * 86400, transcript=make_transcript("trim"))
live = session(ws, "live0000", sid="live", updated=old, pid=111)          # months old, process alive
cur  = session(ws, "curr0000", sid="curr", updated=old); (ws / ".claude/maestro/current").write_text(str(cur))
bad  = ws / ".claude/maestro/bad00000"; bad.mkdir(); (bad / "state.json").write_text("{not json"); (bad / "events.jsonl").write_text("x")
outside = tmp / "outside"; outside.mkdir(); (outside / "state.json").write_text("{}")
(ws / ".claude/maestro/link0000").symlink_to(outside)                       # a session folder that is a symlink
linkfile = session(ws, "lnkf0000", sid="lnkf", updated=old); (linkfile / "verdict.txt").symlink_to(outside / "state.json")

entries = retention.plan(ws, now, is_claude=alive, home=home)
by = {e["dir"].name: e for e in entries}
check("only the dead and the stale-log sessions are planned", set(by) == {"dead0000", "gone0000", "trim0000", "lnkf0000"}, set(by))
check("a dead session loses Maestro's files", by["dead0000"]["action"] == "delete" and {f.name for f in by["dead0000"]["files"]} == {"state.json", "events.jsonl", "meta.json"})
check("a resumable one loses only its old log", by["trim0000"]["action"] == "trim" and [f.name for f in by["trim0000"]["files"]] == ["events.jsonl"])
check("a symlinked file is never listed", all(f.name != "verdict.txt" for f in by["lnkf0000"]["files"]))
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
check("counts what it removed", done["sessions"] == 3 and done["trimmed"] == 1 and done["bytes"] > 0, done)

# CLI
#   a second workspace ws2 inside a parent dir, with one dead session
r = run_cli(str(parent)); check("dry run by default", r.returncode == 0 and r.stdout.startswith("DRY RUN — nothing deleted") and dead2_state.exists())
check("reports per repo", "1 session(s) to remove" in r.stdout and "MB" in r.stdout)
r = run_cli("--apply", str(parent)); check("--apply deletes", not dead2_state.exists() and "DRY RUN" not in r.stdout)
check("a missing root is skipped", run_cli(str(tmp / "nope")).returncode == 0)
import board; check("board keeps the name", board.session_live is retention.session_live)
```

(`run_cli` runs the script with `HOME` set to the temp home and `MAESTRO_CLAUDE_PID` unset.)

- [ ] **Step 2: Run** `python3 tests/retention_units.py` — expect FAIL (`No module named 'retention'`).
- [ ] **Step 3: Write `retention.py`** to the Interfaces block, with a module docstring stating the rule and that it never deletes what Maestro did not write. Move `session_live` out of `board.py` and import it back.
- [ ] **Step 4: Run** `python3 tests/retention_units.py` and `python3 tests/units.py` — expect PASS. `tests/units.py` builds some states by hand with no `session_id` and expects them live; give those states `"session_id": "s"` and change no assertion. Then the whole suite.
- [ ] **Step 5: Commit** — `feat: retention — one rule for what is live, resumable, and safe to delete`

---

### Task 2: The prune runs by itself, once a day, at session start

**Files:**
- Modify: `maestro/scripts/ledger.py` (new `maybe_prune`, called from `main`)
- Modify: `tests/replay.py` (`ENV` gains `"MAESTRO_RETENTION": "0"`)
- Test: `tests/retention_units.py`

**Interfaces:**
- Consumes: `retention.py`'s CLI (Task 1).
- Produces: `maybe_prune(payload: dict, d: Path, now: float | None = None, popen=subprocess.Popen) -> bool` in `ledger.py`. Returns `True` only when it started a prune. It does nothing unless: `MAESTRO_RETENTION` is not `"0"`; the event is `SessionStart`; `source == "startup"`; there is no `agent_id`. The repo is `d.parent.parent.parent`; the stamp is `<repo>/.claude/maestro/.pruned-at`. If the stamp's mtime is less than 86400 seconds old, do nothing. Otherwise write the stamp first (so a second start in the same second sees it), then start `[sys.executable, <scripts>/retention.py, "--apply", str(repo)]` with stdin, stdout and stderr on `DEVNULL`, `start_new_session=True`, and return without waiting. Any exception → `False`. `main()` calls it after the ledger lock is released, inside its own `try`.

- [ ] **Step 1: Write the failing tests** (append to `tests/retention_units.py`)

```python
sys.path.insert(0, str(PLUGIN)); import ledger
calls = []
fake = lambda argv, **kw: calls.append((argv, kw)) or types.SimpleNamespace(pid=1)
d = ws3 / ".claude/maestro/sess0000"; d.mkdir(parents=True)
start = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "sess0000-x"}
os.environ.pop("MAESTRO_RETENTION", None)
check("a startup starts the prune", ledger.maybe_prune(start, d, popen=fake) is True and len(calls) == 1)
argv, kw = calls[0]
check("it runs retention --apply on the repo", argv[1].endswith("retention.py") and argv[2:] == ["--apply", str(ws3)])
check("detached and silent", kw.get("start_new_session") is True and kw.get("stdout") == subprocess.DEVNULL and kw.get("stdin") == subprocess.DEVNULL)
check("the stamp is written", (ws3 / ".claude/maestro/.pruned-at").is_file())
check("a second start the same day does nothing", ledger.maybe_prune(start, d, popen=fake) is False and len(calls) == 1)
os.utime(ws3 / ".claude/maestro/.pruned-at", (time.time() - 90000,) * 2)
check("a day later it runs again", ledger.maybe_prune(start, d, popen=fake) is True)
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
env = {**replay.ENV, "MAESTRO_RETENTION": "1", "HOME": str(home)}
t0 = time.time(); r = subprocess.run([sys.executable, str(PLUGIN / "ledger.py")], input=json.dumps({**start, "cwd": str(ws4)}), capture_output=True, text=True, env=env)
check("the hook returns at once and prints nothing", r.returncode == 0 and r.stdout == "" and time.time() - t0 < 3)
check("and the dead session there is gone soon after", wait_until(lambda: not dead4_state.exists(), 10))
```

(`fresh_dir()` returns a new session folder in a new temp workspace, so no stamp exists. `ws4` holds one dead, non-resumable session.)

- [ ] **Step 2: Run** — expect FAIL (`maybe_prune` missing).
- [ ] **Step 3: Implement `maybe_prune`, call it from `main`, and add `MAESTRO_RETENTION: "0"` to `replay.ENV`** with a comment saying why.
- [ ] **Step 4: Run** the whole suite — expect `done`.
- [ ] **Step 5: Commit** — `feat: ended sessions that cannot be resumed are pruned once a day at session start`

---

### Task 3: The rail is live sessions only; each says what it is doing; History lists what can be resumed

**Files:**
- Modify: `maestro/scripts/board.py` (`summarise`, `all_orchestrations`, new `one_line`, `handoff_title`, `history`, `GET /api/history`, `/api/orchestrations`)
- Test: `tests/history_units.py` (new)

**Interfaces:**
- Consumes: `retention.session_live`, `retention.resumable` (Task 1).
- Produces:
  - `handoff_title(d: Path) -> str | None` — the text after `# Handoff — ` on the first line of `<d.parent>/handoffs/<d.name>.md`, or `None`.
  - `one_line(state: dict, meta: dict, d: Path, alive: bool) -> str` — the spec's rule, in this order: `meta["name"]` if set; live → the `description` of each running or spawning agent, in start order, joined with `", "`, the first two only followed by ` +N more` when there are more; live with none running → the `description` of the most recently started agent; ended → `handoff_title(d)`, else the most recently started agent's `description`; else `"no agents dispatched"`. Agents are every node but `root`; an empty description is skipped. At most 120 characters.
  - `summarise()` rows gain `"line": str`; `"live"` and `"depth"` are `0` unless the session is live.
  - `all_orchestrations(extra=None) -> list[dict]` — live rows only, sorted needs-you first, then newest update.
  - `history(extra=None, now=None, home=None) -> list[dict]` — for every session that is not live and is `resumable`: `{"id": str(d), "session": session_id, "name": meta name or repo name, "repo": str(repo), "repoName": repo.name, "endedAt": root's `ended` or `last_update`, "line": one_line(...)}`, newest `endedAt` first. Uses one `proc.claude_pids()` snapshot, as `all_orchestrations` does.
  - `/api/orchestrations` response gains `"historyCount": len(history(...))`. `GET /api/history` returns `{"history": [...]}`.

- [ ] **Step 1: Write the failing tests** in `tests/history_units.py`. Fixtures are written straight to a temp root set as `MAESTRO_ROOTS` (one repo, with a `.git` folder), with `home` a temp dir and liveness injected by monkeypatching `board.proc.claude_pids` to return `{111}`.

```python
# liveA: pid 111, needs_input True, two running agents "wire the parser", "draft the copy", one done
# liveB: pid 111, one done agent "trace the rules", none running
# deadStale: pid 222 (not alive), root idle, an agent still "running" from 109 days ago, transcript present
# deadGone: no transcript
# ended: root done, transcript present, a handoff file "# Handoff — ship the résumé parser\n"
rows = board.all_orchestrations(root)
check("the rail lists live sessions only", [r["session"] for r in rows] == ["liveA", "liveB"], rows)
check("the one that needs you is first", rows[0]["needsInput"] is True)
check("a live session says what its agents are doing", rows[0]["line"] == "wire the parser, draft the copy")
check("with none running it says the latest", rows[1]["line"] == "trace the rules")
s = board.summarise(repo, dead_stale_dir, is_claude=lambda p: False)
check("a dead session never shows agents as running", s["live"] == 0 and s["liveSession"] is False)
h = board.history(root, home=home)
check("history is ended sessions that can be resumed", [x["session"] for x in h] == ["ended", "deadStale"], h)
check("an ended session shows its handoff title", h[0]["line"] == "ship the résumé parser")
check("else its latest dispatch label", h[1]["line"] == "old stale agent")
check("a session with no transcript is not in history", all(x["session"] != "deadGone" for x in h))
check("your own name wins", board.one_line({"nodes": {}}, {"name": "Checkout"}, liveA_dir, True) == "Checkout")
check("nothing dispatched says so", board.one_line({"nodes": {"root": {}}}, {}, liveB_dir, True) == "no agents dispatched")
many = {"nodes": {f"a{i}": {"id": f"a{i}", "status": "running", "started": i, "description": f"job {i}"} for i in range(5)}}
check("more than two running are counted, not listed", board.one_line(many, {}, liveA_dir, True) == "job 0, job 1 +3 more")
check("one line is at most 120 characters", len(board.one_line({"nodes": {"a": {"id": "a", "status": "running", "started": 1, "description": "x" * 400}}}, {}, liveA_dir, True)) <= 120)
# through the server (start board.Handler on a free port, as the POST tests in tests/units.py do)
o = get("/api/orchestrations"); check("the rail payload counts history", o["historyCount"] == 2 and len(o["orchestrations"]) == 2)
check("the history endpoint", [x["session"] for x in get("/api/history")["history"]] == ["ended", "deadStale"])
```

- [ ] **Step 2: Run** `python3 tests/history_units.py` — expect FAIL.
- [ ] **Step 3: Implement** to the Interfaces block. `history` and `all_orchestrations` share one helper that walks the repos once with one process snapshot.
- [ ] **Step 4: Run** the whole suite — expect `done`. `tests/units.py` has checks on `summarise` rows; update only an assertion that the new live-only rule makes untrue, and say which in the report.
- [ ] **Step 5: Commit** — `feat: the rail is live sessions only; History lists what can be resumed`

---

### Task 4: Resume opens a terminal tab on the old session

**Files:**
- Modify: `maestro/scripts/board.py` (`claude_command`, `spawn`, `spawn_warp`, `spawn_ghostty`, new `resume_target`, `POST /api/resume`)
- Test: `tests/history_units.py`

**Interfaces:**
- Consumes: `history`-style liveness and `retention.resumable` (Tasks 1, 3); the existing `post_allowed` guard, which already runs before every POST.
- Produces:
  - `claude_command(prompt, env=None, binary="claude", args=()) -> str` — `args` are shell-quoted and placed after the binary, before the prompt. `spawn`, `spawn_warp` and `spawn_ghostty` take `args=None` as their last parameter and pass it through; in Ghostty the arguments join the command string after the binary path.
  - `SESSION_ID = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{7,63}$")`
  - `resume_target(body_id: str, roots, now: float, is_claude, home=None) -> tuple[int, dict]` — a pure check returning an HTTP status and a payload. `200` with `{"ok": True, "repo": Path, "cwd": Path, "session": str, "name": str}` only when: `body_id` resolves to a real directory (not a symlink) of the form `<repo>/.claude/maestro/<name>` whose `<repo>` is one of `roots` (compare resolved paths); its `state.json` parses; its `session_id` matches `SESSION_ID`; the session is not live; and it is `resumable`. `cwd` is the state's `cwd` when that is an existing directory, else the repo. Otherwise: `404` unknown id, `403` outside the watched roots, `409` `{"error": "that session is still running"}`, `410` `{"error": "its transcript is gone; it can no longer be resumed"}`, `400` for a bad session id — each with `"ok": False`.
  - `POST /api/resume {"id": "<session folder>"}` — on `200` from `resume_target`, calls `spawn(cwd, None, title=name, slug=f"resume-{session[:8]}", args=["--resume", session])` and returns its result (HTTP 200 if `ok`, else 500).

- [ ] **Step 1: Write the failing tests** (append to `tests/history_units.py`, reusing Task 3's fixtures)

```python
check("args go between the binary and the prompt", board.claude_command("go", None, "claude", ["--resume", "abc"]) == "claude --resume abc go")
check("args are quoted", board.claude_command(None, args=["--resume", "a b"]) == "claude --resume 'a b'")
check("no args, as before", board.claude_command("go on", {"K": "v"}) == "K=v claude 'go on'")
roots = [repo]; nobody = lambda p: False
st, p = board.resume_target(str(ended_dir), roots, now, nobody, home)
check("an ended, resumable session can be resumed", st == 200 and p["session"] == ENDED_ID and p["cwd"] == repo)
check("a live one cannot", board.resume_target(str(liveA_dir), roots, now, lambda p: True, home)[0] == 409)
check("one with no transcript cannot", board.resume_target(str(dead_gone_dir), roots, now, nobody, home)[0] == 410)
check("an unknown id is 404", board.resume_target(str(repo / ".claude/maestro/nope"), roots, now, nobody, home)[0] == 404)
check("a folder outside the watched roots is refused", board.resume_target(str(elsewhere_dir), roots, now, nobody, home)[0] == 403)
check("a session id with shell characters is refused", board.resume_target(str(evil_dir), roots, now, nobody, home)[0] == 400)   # session_id "x; rm -rf ~"
check("a symlinked session folder is refused", board.resume_target(str(link_dir), roots, now, nobody, home)[0] in (403, 404))
check("a vanished cwd falls back to the repo", board.resume_target(str(gone_cwd_dir), roots, now, nobody, home)[1]["cwd"] == repo)
# through the server, with board.spawn replaced by a recorder
st, body = post("/api/resume", {"id": str(ended_dir)})
check("resume spawns claude --resume in the session's cwd", st == 200 and spawned == [(repo, None, {"title": "…", "slug": f"resume-{ENDED_ID[:8]}", "args": ["--resume", ENDED_ID]})], spawned)
check("a refused resume spawns nothing", post("/api/resume", {"id": str(liveA_dir)})[0] == 409 and len(spawned) == 1)
check("a foreign origin cannot resume", post("/api/resume", {"id": str(ended_dir)}, origin="http://evil.example")[0] == 403)
```

(`ENDED_ID` and the other fixture session ids are UUID-shaped. Compare the recorded `title` to the fixture's name rather than the `…` shown.)

- [ ] **Step 2: Run** — expect FAIL.
- [ ] **Step 3: Implement.** `/api/spawn` and `handoff.py launch` must behave exactly as before; run `python3 tests/handoff_units.py` to confirm.
- [ ] **Step 4: Run** the whole suite — expect `done`.
- [ ] **Step 5: Commit** — `feat: Resume reopens an ended session in a terminal tab`

---

### Task 5: The dashboard shows it

**Files:**
- Modify: `maestro/dashboard/index.html` (the rail markup at the `<nav id="rail">` block, `loadRail`, `select`, the initial load at the end of the script; one new function for the History list)
- Test: `tests/history_units.py` (a contract check on the file's text)

**Interfaces:**
- Consumes: `/api/orchestrations` (`orchestrations` live only, each with `line`, `repoName`, `needsInput`, `name`; `historyCount`), `GET /api/history`, `POST /api/resume` (Tasks 3, 4).

What the page does:
- A rail item shows the session's name (with ✋ when it needs you), its repo, and its one line. The line of counts (`N running`, lanes, depth) and the `railCount` pill are removed.
- With no live session the rail reads exactly: `Nothing running.` followed by a link `See history` when `historyCount > 0`. The main pane shows its existing empty state, not a dead session.
- The board opens on the first rail item (the API already sorts needs-you first). It never fetches `/api/state` without an id.
- `History (N)` is a button at the foot of the rail, above `+ New orchestration`, hidden when N is 0. It replaces the main pane with a list: one row per session with its name, repo, when it ended (the existing `ago()`), its one line, and a `Resume` button. Clicking a row (not the button) shows that session's recorded tree with the existing view (`select(id)`); selecting a rail item or the History button again leaves it.
- `Resume` posts `{"id": row.id}` to `/api/resume` as JSON; on success it toasts `Resuming in a new terminal tab`; on failure it toasts the server's `error`.
- All text built from session data goes through the existing `esc()`.

- [ ] **Step 1: Write the failing contract check** (append to `tests/history_units.py`)

```python
html = (REPO / "maestro" / "dashboard" / "index.html").read_text()
check("the rail shows each session's one line", "o.line" in html)
check("the count pill is gone", "railCount" not in html)
check("the counts line is gone", "running`:o.agents?" not in html and " lanes`" not in html)
check("an empty rail says so", "Nothing running." in html)
check("history is fetched", "/api/history" in html and "historyCount" in html)
check("resume posts JSON", "/api/resume" in html and html.count("'Content-Type':'application/json'") >= 3)
check("the page never asks for state without an id", "fetch('/api/state')" not in html)
```

- [ ] **Step 2: Run** — expect FAIL.
- [ ] **Step 3: Make the change**, in the page's existing style and with its existing CSS variables and classes where they fit. Keep it small: this file is replaced in a later stage.
- [ ] **Step 4: Run** the whole suite — expect `done`. Then start the board against a throwaway fixture root (`MAESTRO_ROOTS=<temp root> MAESTRO_PORT=<free port> python3 maestro/scripts/board.py <temp root> --no-open`, fixtures as in Task 3) and confirm with `curl` that `/`, `/api/orchestrations` and `/api/history` answer 200; stop it afterwards. Say in the report that the look itself was not checked.
- [ ] **Step 5: Commit** — `feat: the board lists what is running now, with History one click away`

---

### Task 6: Docs

**Files:**
- Modify: `README.md` ("The board", its API table, "Directories it writes", "Configuration", "Known limits")
- Modify: `maestro/commands/board.md` only if it describes the rail

- [ ] **Step 1: README.** "The board": the rail lists live sessions only, needs-you first, each with one line saying what it is working on; History is a separate list of ended sessions that can still be resumed, with Resume (`claude --resume <id>` in the session's folder). API table: `/api/orchestrations` now returns live sessions and `historyCount`; add `GET /api/history` and `POST /api/resume {id}` (loopback, same-origin JSON, watched roots). "Directories it writes": a new short paragraph, "What Maestro cleans up" — the rule from the spec in three sentences, the exact file list, that nothing else in `.claude/maestro/` is ever touched, that it runs at most once a day per repo at session start, and the `.pruned-at` stamp; how to run the sweep by hand (`python3 maestro/scripts/retention.py ROOT...` is a dry run, `--apply` deletes). "Configuration": `MAESTRO_RETENTION | on | 0 turns the once-a-day cleanup off`. "Known limits": a session Maestro has deleted cannot be brought back; a session whose transcript Claude Code has removed leaves History.
- [ ] **Step 2: Check every statement** against the code as committed, then run the whole suite — expect `done`. Do not change the version: this ships in the same 0.8.0 pull request.
- [ ] **Step 3: Commit** — `docs: the board is a current view; what Maestro cleans up, and when`

---

## After the tasks (controller, with Griffin)

1. Look at the built board by eye against a fixture root and against the live data.
2. The one-time sweep: run `python3 maestro/scripts/retention.py <each watched root>` (a dry run), show Griffin the output, and run it with `--apply` only on his yes.
