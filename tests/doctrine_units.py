#!/usr/bin/env python3
"""Contract test for the conductor's asking doctrine: a real AskUserQuestion
dialog when no agents are in flight, the printed NEED A CALL card when they
are. Keeps maestro/output-styles/maestro.md and the command files from
drifting back to the old always-print wording.

    python3 tests/doctrine_units.py

Exit code is 0 when every check passes.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


STYLE, CMD = REPO/"maestro"/"output-styles"/"maestro.md", REPO/"maestro"/"commands"
style = norm(STYLE.read_text())
check("the style names the dialog tool", "AskUserQuestion" in style)
check("dialog only when nothing is in flight", "no agents are in flight" in style)
check("card when agents are in flight", "Agents are in flight:" in style and "end your turn" in style)
check("a handoff file is not read just because it exists", "HANDOFF.md` exists, read it first" not in style and "MAESTRO HANDOFF" in style)
check("the question is still registered first", 0 <= style.find("question.json") < style.find("AskUserQuestion"))
check("the printed format is kept for the busy case and as fallback", "NEED A CALL FROM YOU" in style and "not available" in style)
check("recommended option goes first", "(Recommended)" in style)
for name in ("brainstorm.md", "orchestrate.md", "lessons.md", "handoff.md"):
    check(f"{name} asks through the dialog", "AskUserQuestion" in (CMD/name).read_text())
lessons = norm((CMD/"lessons.md").read_text())
check("lesson approvals mark no pick", "no option is pre-marked" in lessons or "no default pick" in lessons)
check("lesson approvals never carry (Recommended)", "never add \"(Recommended)\"" in lessons)
handoff_raw = (CMD/"handoff.md").read_text()
handoff = norm(handoff_raw)
check("no seed line to paste", "Read .claude/maestro/HANDOFF.md and continue from it." not in handoff_raw)
check("handoff uses the three commands", all(s in handoff_raw for s in ("handoff.py\" ready", "claim-here", "launch")))
check("orchestrate no longer ends on a typed approval", "Say exactly: `Approve, or tell me what to change.`" not in (CMD/"orchestrate.md").read_text())
fm = re.match(r"---\n(.*?)\n---", handoff_raw, re.S)
check("handoff description no longer hands over a /clear", bool(fm) and "hand the user the /clear" not in fm.group(1))
check("handoff treats a failed launch by exit code too", "If it fails (a non-zero exit" in handoff)

# -- fix round: dialog limits, ordering, and where the ask happens ----------
lraw = (CMD/"lessons.md").read_text()
m = re.search(r'"options": \[(.*?)\],\s*"blocking"', lraw, re.S)
labels = re.findall(r'"label": "([^"]+)"', m.group(1)) if m else []
check("lesson review question has at most 4 options", 0 < len(labels) <= 4, str(labels))
check("lesson review question has no Edit then approve option", "Edit then approve" not in labels)
check("lesson review options put the one that writes a rule last",
      labels == ["Not a lesson", "Reject", "Tweak maestro", "Approve"], str(labels))
check("lessons says why Approve is last",
      "the option that writes a rule is last, so a reflex Enter never approves" in lessons)
bullets = [lessons.find(f"- **{b}** →") for b in ("Not a lesson", "Reject", "Tweak maestro", "Approve")]
check("the review bullets follow the option order", 0 <= bullets[0] < bullets[1] < bullets[2] < bullets[3],
      str(bullets))
q = re.search(r'\{"question": "([^"]*)"', lraw)
check("the example question invites a typed edit", bool(q) and "(or type your edit)" in q.group(1),
      q.group(1) if q else "no question")
check("a typed answer is the edit", "typed answer" in lessons or "type your edit" in lessons)
check("lessons does not call plain /maestro:lessons an idle point", "a plain `/maestro:lessons`" not in lessons)
check("no-write option comes first in publish/trust/repair/consolidation",
      all(0 <= norm(a).find(x) < norm(a).find(y) for a, x, y in [
          (lraw, "**Do not publish**", "**Publish**"),
          (lraw, "**Leave untrusted**", "**Trust**"),
          (lraw, "**Leave as is**", "**Remove**"),
          (lraw, "**Do not apply**", "**Apply**")]))
brain = norm((CMD/"brainstorm.md").read_text())
check("brainstorm asks which approach after the caveats",
      0 <= brain.find("harder than it looks") < brain.find("ask which approach"))
check("brainstorm does not claim nothing is ever in flight",
      "nothing is in flight while brainstorming" not in brain)
check("brainstorm uses the dialog only when no agents are in flight, else the printed form",
      "when no agents are in flight" in brain and "if a scout is still out" in brain)
orch = norm((CMD/"orchestrate.md").read_text())
check("orchestrate step 5 lists the decisions in the plan", "as numbered options with your pick marked" in orch)
check("orchestrate asks the decisions after the whole score",
      "Once the whole score is printed, ask the decisions from step 5 through `AskUserQuestion`" in orch)
check("orchestrate falls back to the printed form when busy", "If agents are in flight, use the printed form" in orch)
sweep = norm((REPO/"maestro"/"skills"/"sweep"/"SKILL.md").read_text())
check("sweep intake asks through the dialog", "AskUserQuestion" in sweep)

# -- final fix wave: a hook cannot start a turn ------------------------------
readme = norm((REPO/"README.md").read_text())
CONTINUE_HERE = ("Type `/clear`, then send any message (for example `go`). The fresh session "
                 "reads the handoff as soon as you do. This works for the next 15 minutes, in "
                 "this terminal only.")
check("Continue here says to send a message after /clear", CONTINUE_HERE in handoff)
for where, text in (("handoff.md", handoff), ("the style", style), ("README", readme)):
    check(f"{where} never promises the handoff starts by itself after /clear",
          all(s not in text for s in ("picks up the handoff by itself", "picks the handoff up by itself",
                                      "picks it up by itself")))
tab = handoff[handoff.find("**Continue in a new tab**"):handoff.find("**Continue here**")]
check("Continue in a new tab: by itself in Warp, press Enter in Ghostty",
      "Warp" in tab and "by itself" in tab and "Ghostty" in tab and "press Enter" in tab, tab)
check("the style says /clear needs a message to start", "then any message" in style)
check("README says /clear needs a message to start", "then send any message" in readme)
check("style section 1 names whichever handoff was read",
      "Whichever handoff you read: its `Decisions` are settled" in style)

print()
if FAILURES:
    print(f"FAIL — {len(FAILURES)} check(s): " + "; ".join(FAILURES))
    sys.exit(1)
print("PASS")
sys.exit(0)
