# Board as a current view — design (2026-12-14)

## Why
The board's rail listed 250 sessions, and only 2 of them were live. 227 hadn't changed in over 30 days. 13 dead sessions still had agents marked "running", so they sorted to the top, and the board opened on one that had been dead for 109 days. Maestro also keeps event logs that nothing reads once a session ends: 588 MB in MintSplice alone.

Griffin: *"keep it simple and insightful and pertinent to what a user would be working on. No distractions needed to be added in."* and *"We do not need to keep so much history there, though a separate history view to resume old sessions might also be nice."*

## Goals
- The rail lists live sessions only, with any that need you first. A dead session never shows agents as running. The board opens on a session that needs you, else a live one.
- Each item says what the session is working on, in one line.
- Maestro keeps an ended session only while it can still be resumed (Griffin's option 1). Its event log goes 7 days after it ends.
- A separate History view lists the ended sessions you can still resume. **Resume** opens a terminal tab running `claude --resume <id>`.

## Non-goals
- The Stage 2 board redesign: icons, project grouping, Home.
- Paging and search. About 45 sessions qualify for History.
- Getting deleted data back.

## Anti-goals (a failure even if it works)
- Deleting anything Maestro didn't write. `.claude/maestro/` also holds the user's work: mocks, plans, handoffs, and reports and HTML inside session folders.
- Touching a live session, or the one `current` points to.
- Slowing down the start of a session.
- Adding stats, counters or panels that don't say what the work is doing.

## Approaches
- **A. Cleanup when a session starts, in that repo (picked).** It follows the session registry's existing 30-day cleanup (`ledger.py` `_register`), runs in the background, and works whether or not the board is open. Repos you never open again need a one-time sweep.
- B. Cleanup in the board, on start and then hourly, across all repos. Rejected: nothing gets cleaned while the board is closed, and a viewer would start deleting files.
- C. A manual `/maestro:prune` command. Rejected: nothing happens on its own, so the clutter comes back.

## Design
1. **`maestro/scripts/retention.py`** (new, standard library only) holds the one rule, shared by the session hook, the sweep and the board.
   - Maestro's files: `events.jsonl`, `state.json`, `meta.json`, `question.json`, `recheck.json`, `caffeinate.pid`, `.llm-last`, `verdict.txt`, `.lock`, `.recheck.lock`.
   - **Can still be resumed:** the transcript exists, read from the state's `transcript`. Older ledgers have no `transcript`; for those it's `~/.claude/projects/<cwd with every non-alphanumeric character turned into "-">/<session_id>.jsonl`.
   - **The rule:** for each `<repo>/.claude/maestro/<dir>/` that holds a `state.json`, skip the dir if it is live (the board's `session_live`) or is the target of `current`. If it can't be resumed, delete Maestro's files in it, then remove the folder only if it is now empty. If it can be resumed and its last update is over 7 days old, delete only `events.jsonl`. Nothing else is touched and no symlink is followed.
   - **CLI:** `retention.py [--apply] ROOT...` makes a dry run by default and reports what it would remove per repo, in sessions and MB.
2. **Session start** (`ledger.py`, the root `SessionStart` with `source` = `startup`): it starts `retention.py --apply <project root>` as a detached process, at most once a day per repo (stamp `.claude/maestro/.pruned-at`). The hook never waits for it, and never fails because of it.
3. **Board API** (`board.py`)
   - `/api/orchestrations` returns live sessions only, plus `historyCount`. Running agents are counted only for a live session.
   - New `GET /api/history`: the ended sessions that can still be resumed, newest first, each with name, repo, when it ended, its one line, and the session id.
   - New `POST /api/resume {id}`: the same guards as the existing spawn POST (loopback, same-origin JSON, a repo within the watched roots). It opens a tab in the session's `cwd` running `claude --resume <session_id>`, using the existing `spawn` path.
4. **The one line per session** (rail and History): your own name for it if you gave one. Otherwise, for a live session, its running agents' dispatch labels, else its latest one. For an ended session, the title of the handoff it wrote, else its latest dispatch label. Else "no agents dispatched". Each item also shows its repo.
5. **Dashboard** (`index.html`)
   - The rail shows live items only. When nothing is live: "Nothing running." with a link to History.
   - "History (N)" sits at the foot of the rail. It opens a list in the main pane: name · repo · when it ended · the one line · **Resume**. Selecting a row shows its recorded tree, using the existing view.
6. **One-time sweep:** after this lands, run `retention.py` across all watched roots. The dry run goes to Griffin first, then `--apply`.

## Tests
- **Retention:** a dead session that can't be resumed is removed. Your own files in its folder stay, and so does the folder. A live session is untouched, and so is the `current` target. A resumable session loses only `events.jsonl`, and only after 7 days. A dry run deletes nothing. The session hook returns at once and only once a day.
- **Board:** a dead session with stale running agents is left off the rail and never opened by default. History lists only sessions that can be resumed. Resume is guarded and builds `claude --resume <id>` in the session's `cwd`.
- The whole suite stays green, and the live board is checked by eye.

## Left to the builder
How the History list is laid out, within the anti-goals; the sweep's output format; and the internal structure of `retention.py`.

## Supersedes
The Stage 1/2 spec (`2026-12-08-maestro-board-first-design.md`) put History in the rail as a folded list ("finished sessions, folded, paged"). It is now a separate view of sessions that can be resumed. The spec's "the 246 existing sessions load" criterion no longer applies, since those sessions are deleted.
