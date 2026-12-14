# Maestro, board first — design

Date: 2026-12-08 · Status: awaiting approval · Applies to Maestro 0.7.0

## 1. Intent

Maestro today is a setup its author likes: a conductor, model-tiered agents,
rules, mockups, validated handoffs. Using it requires living in a terminal and
re-stating the rules to agents. This work brings the same setup to **someone
who does not want to learn the terminal and does not want to remind their
agents of the rules every time**, without taking anything away from the
author's own terminal workflow.

The board stops being a read-only side view that has to be opened with a
command. It becomes the place where that person works: they say what they
want, answer choices by clicking, look at mockups, watch parallel work, and
the rules, skills and context each agent needs are set up once and stick.

## 2. Who it is for

- **The new user.** Non-technical or terminal-averse. Works only in the
  board. Cannot judge a raw shell command. Installs Maestro alone.
- **The author (and users like him).** Keeps working in Warp. Gets real
  dialogs instead of printed lists, a better board to watch, smoother
  handoffs, and the same per-agent setup, because that part runs in hooks.

## 3. Goals, non-goals, anti-goals

**Goals**

1. After install, the new user never needs a terminal.
2. Every choice Maestro asks for is a click, in the terminal (a real dialog)
   and on the board (buttons).
3. Rules, skills and project knowledge load on their own for each kind of
   agent; skills adjust themselves from real use.
4. A large task can be followed as a thread map: what ran in parallel, what
   joined where, what failed, where a fresh session took over.
5. Mockups are first-class: requested with one click, picked with one click.
6. Handoff is agreed before development starts and then takes zero clicks
   (or one, if the user chose to be asked).
7. Existing terminal use keeps working throughout.

**Non-goals for this design**

- Windows or Linux launchers (the board itself stays portable).
- A signed, downloadable Mac app (comes after; the installer is built so an
  app can wrap it).
- Controlling a terminal session from the board. Terminal sessions are
  watch-only on the board.
- Control from a phone. `--lan` stays read-only.
- Teams or multi-user features.

**Anti-goals** (a failure even if it works)

- The board needing the terminal to recover from anything ordinary.
- A rule changing without a person's yes. (Skills may adjust themselves, but
  visibly and with undo.)
- New dependencies: no pip packages, no npm, no build step.
- Approval cards that show a raw command with no plain-language line.
- Any mutating endpoint reachable from another machine.
- Breaking or slowing terminal sessions.
- Anything on the board that does not say what the work is doing right now:
  stats, counters, or panels added for their own sake. (Added 2026-12-14.)

## 4. Constraints (checked during brainstorming)

- Maestro is Python standard library only, plus `git`. Keep that.
- The plugin cache is overwritten on update. Anything that adjusts itself
  lives under `~/.claude/maestro/`, never in the plugin's own files.
- `AskUserQuestion` is never available inside a subagent. Only the conductor
  asks.
- A background (`claude -p`) session is offered `AskUserQuestion` only when
  something is registered to answer prompts.
- Plugin-shipped agents support `skills:` frontmatter (full content preloaded,
  up to 32) but ignore `hooks`, `mcpServers` and `permissionMode`.
- Hook `additionalContext` is capped at 10,000 characters. `SubagentStart`
  can inject into the subagent being started. `SessionStart` fires with
  source `clear` after `/clear`.
- Hook payloads for a subagent's tool calls carry `agent_id` and
  `agent_type`; a Skill call's input is `{"skill": "<name>"}` (seen in this
  repo's ledger).
- `subagentStatusLine`, which draws the indented agent tree in the terminal,
  is reported by Claude Code as deprecated and due to stop working.
- A `-p` session renders no status line, so the status-line route to
  rate-limit usage is unavailable for board-run sessions.

## 5. Approaches considered

**Where the new user works.** (a) Only the board, which runs Claude in the
background. (b) The board plus terminal tabs it opens. (c) Claude's desktop
app plus the board. **Chosen: (a).** (b) hides the terminal but does not
remove it; (c) only serves people who have the desktop app and leans on
plugin features not yet tested here.

**How the board runs Claude.** (a) Start Claude Code's programmatic mode
directly and speak its stream protocol from Python. (b) Build on the Agent
SDK package. (c) Lean on Claude Code's built-in background sessions.
**Chosen: (a), after a throwaway test** (section 13). (b) is cleaner but adds
an install step and a dependency; (c) gives a custom page no documented live
stream and answers questions in Anthropic's UI, not ours.

**What the board is built around.** (a) An inbox of what needs you.
(b) A cockpit for one session. (c) One piece of work followed across
sessions. **Chosen: (a) as home, (b) when a session is opened, with (c)'s
progress strip across the top of (b).**

**Session navigation.** Tabs across the top, or a side rail. **Chosen: side
rail**, icons when collapsed, names grouped by project when expanded.

**Workflow view.** A thread map, or one column per stage. **Chosen: thread
map.**

**Approvals in board sessions.** Auto mode with plain cards; ask for
everything risky; a trust level per project. **Chosen: auto mode with plain
cards.**

**Install.** One pasted line; a signed Mac app; through the desktop app.
**Chosen: one pasted line now, app later.**

**Skill adjustment.** Adjust and tell after; suggest and wait; fixed sets.
**Chosen: adjust and tell after, with undo.**

## 6. Decisions, and whose they are

Decided by Griffin in conversation:

- The board answers questions, steers work, hands off and continues, and
  manages setup.
- Opening the board is offered when development starts, not a command.
- Questions are interactive multiple choice with room for free input.
- Handoff should be one click or agreed before development.
- Mockups should be easy to request.
- The new user installs alone.
- "Context" means all four: project knowledge, accounts and tools, memory
  between sessions, and the context budget.
- A real dialog when no agents are running; a non-blocking card when they
  are.
- A folder with no git history is set up only after the user says yes to a
  plain card.

Claude's calls (correct any of these):

- Terminal sessions stay watch-only on the board.
- A lane "Stop" goes through the conductor; the session "Stop" interrupts
  the process directly.
- Agents get plain display names on the board (builder, scout, checker,
  expert, visual check, writer, section lead). Internal names do not change.
- A "before we start" form holds the working agreement, saved per project.
- Rules stay human-approved; only skills adjust themselves.
- A handoff is claimed once, only by the session launched to continue it or
  by the same terminal after `/clear` (Stage 1).
- Learned skills are offered, pinned skills are instructed, so that a skill
  going unused can be detected (Stage 4).
- Mac first.
- One design, six stages, each planned and built separately. Stage 5 gets a
  short design pass of its own before it is planned.

## 7. Stage 1 — Real dialogs, smoother handoff, and three fixes

Benefits terminal sessions immediately. No board changes.

**Dialogs.** Everywhere Maestro tells the conductor to print a numbered
`✋ NEED A CALL FROM YOU` list, it instead registers `question.json` as now
and then calls `AskUserQuestion`: at most four options, the recommended one
first and marked, each option's description carrying the reason, the question
understandable without the surrounding text.

**Dialog when idle, card when busy.** A dialog holds the conductor's turn
open: agents keep running, but the conductor cannot act on a lane that
finishes, read a new message, or carry out a Stop until it is answered. So
the dialog is used only when no agents are in flight, which covers
brainstorming, plan approval and handoff. While agents are running, the
conductor registers the question and ends its turn as it does today: a
numbered list in the terminal, a card with buttons on the board, answered
whenever the user is ready, with finished work still being acted on. The
printed list is also the fallback when the tool is not available.

Places: the output style's brainstorm gate; `/brainstorm` step 2;
`/orchestrate` step 5 and its closing "Approve, or tell me what to change";
the lesson review in `/maestro:lessons` and `/handoff`. Lesson approvals keep
their existing rule: the exact entry is shown first and no option is marked
as the pick.

**Handoff.** `/handoff` ends with a dialog instead of two blocks to copy:
*Continue in a new tab* (uses the existing spawn code; the new session starts
from the handoff), *Continue here* (the user types `/clear`), *Not yet*.
Nobody pastes a seed line: a `SessionStart` hook injects "read the handoff
and continue from `Next`" into the session that is meant to continue.

A handoff belongs to one piece of work and is claimed once, and only by a
session entitled to it: one launched to continue it (*Continue in a new tab*,
or the board in Stage 3), or the same terminal after `/clear` (*Continue
here* leaves a short-lived claim tied to that running Claude process). A
session someone simply opens in the same project never picks one up, a
handoff written before this change is never injected automatically, and two
sessions handing off in one project must not overwrite each other. When a
handoff is claimed, record which session continues which; the thread map
needs it. Resuming by hand stays possible: `HANDOFF.md` holds the latest handoff and a
session reads it when the user tells it to. The output style no longer reads
it merely because the file exists, since it may belong to another session.

**Fixes.**

1. *Lane named after a command.* A node's `description` is overwritten by its
   latest tool call (the board showed a lane called `cd /private/tmp/…`).
   Keep the dispatch description; store current activity separately.
2. *A finished report that arrived far too late.* In this session a named
   background agent finished and the ledger recorded `report_status:
   delivered`, but its report sat in the mailbox and reached the conductor
   only when the conductor's own long turn ended, well after the work that
   needed it. The copy on disk was there the whole time. Reproduce it, then
   have the re-check hand over the digest and pointer mid-turn when a
   finished agent's report is on disk and the conductor has not yet received
   it, and stop the ledger calling that state delivered. Add a replay case.
3. *Stale "needs you" flags.* Finished sessions still show ✋. Clear the flag
   when a session ends or is no longer live.

**Done when:** a terminal brainstorm asks through the dialog; `/handoff`
followed by `/clear` resumes with no pasted text; the three fixes each have a
failing-then-passing check in `tests/`.

## 8. Stage 2 — The new board (watching)

Replace `dashboard/index.html`. Still static files served by `board.py`, no
build step. The look gets its own high-fidelity mockup, approved by Griffin
before it is built, and a `visual-reviewer` pass against that mockup after.
Light and dark.

**The board is a current view** (revised 2026-12-14, from Griffin's notes and
`2026-12-14-board-current-view-design.md`, which this stage builds on). It
shows the work in progress and nothing else: "keep it simple and insightful
and pertinent to what a user would be working on. No distractions." Every
element must answer "what is happening in my work right now". That design
lands first: it makes the rail live-only, gives each session one line saying
what it is working on, deletes ended sessions that can no longer be resumed,
and adds the separate History view. Stage 2 restyles what it leaves and adds
Home, the session view and the thread map.

**Side rail.** Live sessions only, any that need you first. Collapsed: a
strip of icons. Each project gets a colour and a two-letter icon, assigned
automatically and stably from its name; each session wears its project's icon
plus one marker: running, needs you (with a count), failed, ready to hand
off. Hover shows the session's name and its one line. Expanded: names grouped
under their project, each with its one line. At the foot: *History (N)*,
*New session*, *Setup*. Rename and recolour from the expanded list. When
nothing is live the rail says so and points at History.

**History.** A separate view, not part of the rail: the ended sessions that
can still be resumed, newest first, each with its name, project, when it
ended, its one line, and **Resume**. Selecting one shows its recorded thread
map.

**Home: Needs you.** One list across every live session: open questions,
plans awaiting approval, sessions ready to hand off, failures the re-check
has reported. Beside it, *Working now*: each live session with its one line.
No totals, token counts or timers. When nothing needs you, Home says so in
one line and shows only *Working now*. For terminal sessions a card shows the
question and says where to answer it.

**Session view.** Header with the progress strip (Spec, Plan, Build n of m,
Review, Ship). Tabs: *Conversation* (Stage 3; for a terminal session, a
read-only activity view), *Workflow*, *Mockups*. Right column: *The team*,
lanes with their agents and what each is doing, and what happens at the next
milestone. Token spend and elapsed time are not shown here; they are one
click away on an agent (its report) and belong to the Stage 5 budget page.

**Workflow: the thread map.** Time runs left to right. The top line is the
user and conductor. Each lane forks from it at dispatch, its agents are
segments coloured by tier, and it joins back when its last agent finishes.
Shown: failures and escalations, an open question on the main line while
threads continue, a "now" line, phase gates, and handoffs as a marker with
the next session continuing on the same map. A lane's sub-team branches off
that lane. Clicking a segment opens that agent's report. On a narrow window
it falls back to a stacked list.

This needs two things the ledger does not record today: the phase a session
is in (declared by the conductor at each boundary) and which session
continues which (written when a handoff is picked up).

**Opening.** The board server starts with the session if it is not running,
so its link always works. In a terminal session the conductor asks once, at
the first dispatch: open, not now, always for this project, never. The answer
is saved per project.

**Done when:** the capabilities the current-view design keeps still work
(live rail, History and Resume, questions, screenshots, spawning); nothing on
any screen fails the "what is happening in my work right now" test; the
thread map draws a recorded multi-lane session from `tests/` fixtures
correctly; the approved mockup and the built board match.

## 9. Stage 3 — Sessions run by the board

**Engine.** One background Claude process per board session, started in the
project folder with a clean environment, stream input and output, partial
messages, forwarded subagent text, auto permission mode, and the board
registered as the answerer for prompts. The process stays alive between
turns. Its stream is appended to a per-session log and pushed to the browser.
If the board or the process restarts, the session is resumed by id.

The answer link uses the same wire format the Agent SDK speaks. It worked in
the test but is not spelled out in the command-line documentation, so it
lives in one module, checks the capabilities the session reports at start,
and has the documented pause-and-resume route as its fallback.

**Conversation.** The middle of the session view: the user's messages, the
conductor's replies rendered as formatted text, and three kinds of card.

- *Question.* The conductor's options as buttons, recommended first, plus
  "Something else…". No timeout. The card looks the same either way, but
  follows the Stage 1 rule underneath: with nothing in flight it is a held
  dialog answered through the answer link; with agents running it is a
  registered question, and clicking a button sends the answer as a message,
  so the conductor is never frozen mid-wave.
- *Approval.* Only what auto mode will not decide. A plain-language line
  first ("Delete the folder `checkout-legacy/`, 41 files"), the raw detail
  folded underneath. *Allow once*, *Always allow in this project*, *No*.
- *Mockups.* Thumbnails that open full size, *Use A*, *Use B*,
  *Change something…*.

The message box has *Send*, *Show me a mockup* and *Stop*. A message sent
mid-turn is queued.

**Mockups.** The conductor already writes HTML mocks to
`.claude/maestro/mocks/`. It now also registers each one (title, file,
variants, the question it answers) the way it registers a question, so the
board can show the card and the *Mockups* tab can list every mock for the
session. With the agreement set to "always for visual work", a mock comes
before anything the user will look at is built.

**Before we start.** *New session* asks for the project folder (recent ones
first), what the user wants done, and the working agreement, with defaults:

| Rule | Default | Other choices |
|---|---|---|
| Questions | Only real choices | Ask more often · Decide everything |
| Mockups | Always for visual work | Only when I ask |
| Milestones | Carry on in a fresh session automatically | Ask me · Never |
| Rules & skills | This project's saved set | opens Setup |

It is saved per project and injected at session start as standing orders,
the way lessons are.

**Any folder.** A board user may pick any folder on their machine, not only
those under the watched roots; a picked folder is remembered. Builders work
in git worktrees, which need a repository with one commit. If the folder has
none, a plain card asks once: "Maestro keeps a history of this folder so
several agents can work at once and changes can be undone. Set that up?" On
yes, Maestro creates the repository and a first commit of what is there;
nothing is changed before the yes. *Start a new project* creates a fresh
folder under `~/Documents/Maestro/` and sets it up the same way.

**Milestones.** At a phase boundary, never mid-wave, the conductor writes and
validates the handoff as today and signals that it is ready. On *automatic*
the board ends that process when the turn completes and starts the next
session from the handoff, in the same conversation view, with a marker. On
*ask* it shows a card. The milestone box always says what will happen and
offers "Ask me instead".

**Also.** A *Open in terminal* command for anyone who wants to take a board
session into a terminal. A limit on how many board sessions run at once.

**Done when:** a new user can start a session, answer a question, approve a
card, pick a mockup, stop a turn, and watch a milestone carry on in a fresh
session, without a terminal, against a fixture project; a board restart
mid-question loses nothing.

## 10. Stage 4 — Setup: rules, skills, knowledge, memory

Runs in hooks, so it serves terminal sessions too. The board's *Setup* area
is its face.

**Profile.** One per project, under `~/.claude/maestro/`, plus global
defaults. Keyed so that two projects with the same folder name do not share
one (a known limit today). For each kind of agent it holds skills, rules and
knowledge.

**Delivery.** When a Maestro agent starts, a `SubagentStart` hook injects its
part of the profile: its rules, the skills to load before starting, and the
documents to read first, as pointers, inside the 10,000-character cap. The
conductor gets the agreement and project rules at session start.

**Skills adjust themselves.** At the end of a session Maestro tallies, per
project and per kind of agent, which skills were called. It adds a skill a
kind has reached for repeatedly across sessions, and drops a learned skill
that has gone unused.

So that "unused" stays a real signal, the two sorts of skill are worded
differently when injected. A *pinned* skill is an instruction: load it
before starting. A *learned* skill is an offer: "builders in this project
have found these useful: X, for <what it covers>; load the ones that fit
your task." A learned skill that keeps being offered and not called is the
one that gets dropped. It never drops a skill a person pinned and never
re-adds one a person removed. There is a cap per kind so context is not
eaten. Every change is logged with its reason and shown in Setup with *Undo*.

**Rules.** Three sources, all human-approved: lessons (unchanged), the
working agreement, and project rules. A project rule is typed into Setup, or
captured when the user corrects the conductor and answers yes to "Remember
this for this project?". Each rule names which kinds of agent receive it.

**Project knowledge.** Maestro finds the project's own guidance (CLAUDE.md,
AGENTS.md, README, design and convention documents, repo lessons) and lists
it in Setup with a switch per document and which kinds of agent are pointed
at it. Sensible defaults by kind.

**Memory between sessions.** One Setup page showing the current handoff, the
plan, active lessons and recorded decisions. The handoff and plan are
editable; lessons are not edited, only superseded, as today.

**Done when:** a rule added once reaches the right kind of agent in a later
session with nobody repeating it; a skill a builder calls repeatedly in a
fixture history appears in the builder's starting set with a logged reason;
*Undo* removes it and it does not come back.

## 11. Stage 5 — Setup: accounts and tools, and the budget (outline)

Designed in more detail just before it is planned.

**Accounts and tools.** Setup lists the connected tools and whether each is
signed in. Which kinds of agent may use which is enforced by Maestro's
existing tool hook, by agent type. Open: whether a sign-in can be started
from the board or must go through Claude's own screen.

**Budget.** How full each session and agent is, shown plainly. Maestro acts
on it: hands off at the next safe point when the conductor's context passes a
threshold, keeps report digests short, and pauses board sessions near a
rate limit. Open: how to read rate-limit usage in a session with no status
line.

## 12. Stage 6 — Installing alone

One line, copied from the Maestro page and pasted into Terminal once. The
installer: checks the Mac; makes sure Python and git exist (triggering
Apple's developer-tools install and waiting if not); installs Claude Code if
missing; adds the marketplace and plugin; creates a Maestro app in
Applications that starts the board and opens it; opens the board. It is safe
to run again and backs up anything it changes.

The board's first screen checks that Claude Code is present and signed in
and walks the user through signing in. Board sessions pass Maestro's
settings to each session themselves, so the installer does not have to edit
the user's Claude settings for them to work.

Open, to test first: completing a Claude sign-in with no terminal.

**Done when:** on a Mac account that has never had Claude Code, one pasted
line ends with the board open and a first session running, with no other
terminal use.

## 13. What the throwaway test showed

Run on 2026-12-08 with Claude Code 2.1.340, in a scratch folder, about two
cents of usage, nothing kept.

- A background session loaded Maestro: output style, plugins, agents.
- Without something registered to answer prompts, `AskUserQuestion` was not
  offered. With the board-style answerer registered, it was.
- A question arrived as a request, was held four seconds, was answered by the
  test script, and the session continued with that answer.
- A second message went into the same running process.
- A `scout` dispatch streamed its steps and its report as they happened, and
  Maestro's ledger recorded it as done and delivered.

## 14. Left to the builder

File layout of the new board; how formatted text is rendered without a
dependency; the thread map's layout rules; exact thresholds and caps for
skill adjustment; the per-project key; the wording of plain-language approval
lines; the concurrent-session limit; names of new files and state.

## 15. To verify during planning (each a small test before it is relied on)

1. A held question or approval that waits for hours.
2. Resuming a session after a board restart with a question pending.
3. Interrupting a turn from the board.
4. The reply shape for "Always allow in this project".
5. Whether a skill from another plugin can be named in an agent's starting
   set, and how.
6. Why the late report in Stage 1 was marked delivered before the conductor
   had it, and whether a mid-turn hand-over can be made without delivering
   it twice.
7. Signing in to Claude with no terminal.
8. Reading rate-limit usage in a board-run session.
