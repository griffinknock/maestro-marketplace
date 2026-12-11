---
description: Close out this conductor session at a phase boundary — write a validated handoff, then ask how to continue (a new tab, or /clear here).
argument-hint: [optional note on where the next session should pick up]
---

End this conductor session cleanly: **$ARGUMENTS**

A conductor's transcript is re-read on every remaining turn, so its cost grows
with the square of its length. The cheap move at a phase boundary is a fresh
session seeded with a handoff — but only if the handoff is correct, concise,
and points at the right places. That is what you produce now.

1. **Refuse mid-wave.** If any subagent is still in flight, stop and say which.
   The ledger and re-check state are keyed to this session id; clearing now
   orphans them and strands the wave. Offer to wait or to stop the agents.

2. **Settle the record.** Update `.claude/maestro/PLAN.md` — decisions since
   the last update, wave status, anything you would hate to lose.

3. **Review pending lessons.**

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/lessons.py" candidates --pending
   ```

   If that lists any candidates, run the `/maestro:lessons` review flow now,
   before writing the handoff — a candidate carries this session's id, and
   this session is about to end. It asks through the dialog, since no agents
   are in flight here. Skip only if the user says skip. The
   deadline never licenses an approval: run `accept` (or `publish`/`trust`)
   only on the user's explicit yes to that exact entry — anything they have not
   answered stays pending for the next session.

   If this session hit friction from Maestro itself — a wrong nudge, a hook
   or rule that cost turns — offer **Tweak maestro** for it (`lessons.py
   tweak --note "..."`) rather than a lesson.

4. **Write the handoff.** Get its path, which belongs to this session:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" path --session "$CLAUDE_CODE_SESSION_ID"
   ```

   Write the handoff to that path. Pointers and decisions, never payloads —
   the next session reads files itself. Exactly these sections:

   ```markdown
   # Handoff — <one-line goal>
   ## Goal
   <one line: what done looks like>
   ## Decisions
   - <decision> — <one-line rationale>
   ## World state
   - branch: <name>
   - worktree: <path>            (one line per live worktree, omit if none)
   - merged: <what landed where>
   - pr: <url>                   (omit if none)
   - key files: `path/to/file.ts:42` — <why it matters, half a line>
   - reports: `.claude/maestro/<sid>/reports/` (only if a next step needs one)
   ## Open questions
   - <anything unresolved, with your recommendation>
   ## Next
   1. <first action the fresh session takes>
   2. <second>
   3. <third>
   ```

   Hard rules: ≤120 lines; no fenced block over 20 lines; every path, branch,
   and worktree you name must exist right now. No transcript quotes, no code.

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
     Say which terminal it opened (the `terminal` field of its output): in
     Warp the new tab starts from the handoff by itself; in Ghostty its
     prompt is typed for the user to read, and they press Enter to send it.
     Say this tab can be closed. If it fails (a non-zero exit, or
     `"ok": false` in its output), show the error and offer the other two
     options.
   - **Continue here** — run
     `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/handoff.py" claim-here --session "$CLAUDE_CODE_SESSION_ID"`,
     then print only this, and stop: "Type `/clear`, then send any message
     (for example `go`). The fresh session reads the handoff as soon as you
     do. This works for the next 15 minutes, in this terminal only." If that
     command refuses, tell the user to type `/clear` and then send:
     `Read <path> and continue from it.` (with the real handoff path filled
     in).
   - **Not yet** — say where the handoff is and that
     `Read <path> and continue from it.` resumes it by hand in any session.

   If `AskUserQuestion` is not available, print the three options as a
   numbered list and act on the reply.

Phase boundaries where this is the right move: spec approved, plan approved, a
wave-set merged with checks green, review done, PR opened. Between those, keep
the session — a handoff mid-thought loses more than it saves.
