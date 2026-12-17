#!/usr/bin/env python3
"""Checks for a board that never needs a restart (maestro/scripts/board.py):
its settings file, read live.

    python3 tests/board_live_units.py

Every config folder here is a temp one. Exit code is 0 when every check passes.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay
from replay import PLUGIN, REPO

# This run's own config folder: the board in this process reads its settings
# here, never under the real ~/.claude.
CFG = Path(tempfile.mkdtemp(prefix="maestro-board-live-cfg-")).resolve()
os.environ["CLAUDE_CONFIG_DIR"] = str(CFG)

sys.path.insert(0, str(PLUGIN))
import board

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f" — {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def guard(name, fn):
    """check(name, fn() is True), where an exception is a failure, not a crash."""
    try:
        ok, detail = fn(), ""
    except Exception as ex:             # noqa: BLE001
        ok, detail = False, f"{type(ex).__name__}: {ex}"
    check(name, ok is True, detail)


TMP = Path(tempfile.gettempdir()).resolve()
check("D: this process reads a temp config folder, never the real one",
      CFG.is_relative_to(TMP) and CFG != (Path.home() / ".claude").resolve()
      and Path(replay.ENV["CLAUDE_CONFIG_DIR"]).resolve().is_relative_to(TMP))


# ── 1. settings ─────────────────────────────────────────────────────────
print("\n  settings: <config>/maestro/settings.json, read live")
SETTINGS = CFG / "maestro" / "settings.json"
WS = Path(tempfile.mkdtemp(prefix="maestro-board-live-ws-"))
SESS = WS / ".claude" / "maestro" / "aaaa0001"
SESS.mkdir(parents=True)
NOW = time.time()
IDLE = {"session_id": "aaaa0001-0000-0000-0000-000000000000", "turn_open": False,
        "needs_input": False, "updated": NOW, "nodes": {"root": {"id": "root", "status": "idle"}}}
(SESS / "state.json").write_text(json.dumps(IDLE))


def hand(s=IDLE, alive=True):
    return board._row(WS, SESS, s, alive, NOW)["needsInput"]


def write(text):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    if SETTINGS.is_symlink() or SETTINGS.exists():
        SETTINGS.unlink()
    SETTINGS.write_text(text)


guard("the settings file is <config>/maestro/settings.json",
      lambda: board.settings_path() == SETTINGS)
guard("no file: the defaults, idle hand off", lambda: board.settings() == {"idle_hand": False} and hand() is False)
write('{"idle_hand": true}')
guard("idle_hand true: an idle live session asks for you", lambda: board.settings()["idle_hand"] is True and hand() is True)
guard("but not while its turn is open", lambda: hand({**IDLE, "turn_open": True}) is False)
guard("nor while an agent is running", lambda: hand({**IDLE, "nodes": {
    **IDLE["nodes"], "a": {"id": "a", "status": "running"}}}) is False)
guard("nor once the session is not live", lambda: hand(alive=False) is False)
write('{"idle_hand": false}')
guard("edited to false: off on the next call, same process, no reload", lambda: hand() is False)
write('{"idle_hand": true, "unknown": 3}')
guard("and back on; an unknown key is ignored", lambda: board.settings() == {"idle_hand": True})

reads = []
_real_read = board._read_settings


def _counting(*a, **k):
    reads.append(1)
    return _real_read(*a, **k)


board._read_settings = _counting
try:
    board.settings(); board.settings(); board.settings()
    check("an unchanged file is not read again", len(reads) == 0, len(reads))
    write('{"idle_hand": false, "x": 1}')
    board.settings(); board.settings()
    check("a changed file is read once", len(reads) == 1, len(reads))
finally:
    board._read_settings = _real_read

for label, text in (("garbage", "{not json"), ("a list", "[true]"), ("a number", "1"),
                    ("a string value", '{"idle_hand": "true"}'), ("an integer value", '{"idle_hand": 1}'),
                    ("null", '{"idle_hand": null}'), ("bad utf-8", b"\xff\xfe{")):
    write('{"idle_hand": true}'); board.settings()
    if isinstance(text, bytes):
        SETTINGS.unlink(); SETTINGS.write_bytes(text)
    else:
        write(text)
    guard(f"{label}: the defaults", lambda: board.settings() == {"idle_hand": False} and hand() is False)

target = CFG / "elsewhere.json"
target.write_text('{"idle_hand": true}')
write('{"idle_hand": true}'); board.settings()
SETTINGS.unlink(); SETTINGS.symlink_to(target)
guard("a symlink is never followed: the defaults", lambda: board.settings() == {"idle_hand": False})
SETTINGS.unlink(); SETTINGS.mkdir()
guard("a folder: the defaults", lambda: board.settings() == {"idle_hand": False})
SETTINGS.rmdir(); os.mkfifo(SETTINGS)
guard("a FIFO: the defaults, without hanging", lambda: board.settings() == {"idle_hand": False})
SETTINGS.unlink()
write("{" + '"idle_hand": true, "pad": "' + "x" * 70000 + '"}')
guard("a file too large to be settings: the defaults", lambda: board.settings() == {"idle_hand": False})
SETTINGS.unlink()
guard("missing again: the defaults", lambda: board.settings() == {"idle_hand": False} and hand() is False)

os.environ["MAESTRO_IDLE_HAND"] = "1"
try:
    guard("the old MAESTRO_IDLE_HAND env var has no effect", lambda: hand() is False)
finally:
    os.environ.pop("MAESTRO_IDLE_HAND", None)
check("nothing reads MAESTRO_IDLE_HAND any more",
      "MAESTRO_IDLE_HAND" not in (PLUGIN / "board.py").read_text()
      and "MAESTRO_IDLE_HAND" not in (REPO / "README.md").read_text())

other = Path(tempfile.mkdtemp(prefix="maestro-board-live-cfg2-"))
(other / "maestro").mkdir()
(other / "maestro" / "settings.json").write_text('{"idle_hand": true}')
os.environ["CLAUDE_CONFIG_DIR"] = str(other)
try:
    guard("CLAUDE_CONFIG_DIR is honoured on every call", lambda: hand() is True)
finally:
    os.environ["CLAUDE_CONFIG_DIR"] = str(CFG)
guard("and switching back reads this run's folder again", lambda: hand() is False)
a_file = CFG / "a-file"
a_file.write_text("x")
os.environ["CLAUDE_CONFIG_DIR"] = str(a_file / "under-a-file")
try:
    guard("an unusable config path: the defaults, never an error", lambda: board.settings() == {"idle_hand": False})
finally:
    os.environ["CLAUDE_CONFIG_DIR"] = str(CFG)

readme = (REPO / "README.md").read_text()
check("the README has a Board settings note naming the file, its key and that edits apply live",
      "Board settings" in readme and "maestro/settings.json" in readme and "`idle_hand`" in readme
      and "few seconds" in readme)


print()
if FAILURES:
    print(f"{len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("all board-live checks passed")
