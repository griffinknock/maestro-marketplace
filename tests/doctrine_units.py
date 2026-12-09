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

print()
if FAILURES:
    print(f"FAIL — {len(FAILURES)} check(s): " + "; ".join(FAILURES))
    sys.exit(1)
print("PASS")
sys.exit(0)
