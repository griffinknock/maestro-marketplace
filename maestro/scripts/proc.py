"""Process helpers: find the Claude Code process a hook runs under, and check
that a recorded pid is still one. Used to tell live sessions from dead ones.
Also where Warp reads the tab configs a session is launched from, so the board
(which writes them) and the handoff hook (which removes one) share one answer
without the hook loading the board's web server.

Standard library only. No output and no side effects on import.
"""
import os
import subprocess
from pathlib import Path

MAX_LEVELS = 12


def warp_tab_configs():
    """Warp's tab-config directory: $MAESTRO_WARP_TAB_CONFIGS, else
    ~/.warp/tab_configs."""
    o = os.environ.get("MAESTRO_WARP_TAB_CONFIGS")
    return Path(o).expanduser() if o else Path.home() / ".warp" / "tab_configs"


def _ps_parent_of(pid):
    """(ppid, command) for `pid` itself, or None if it does not exist."""
    try:
        r = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(int(pid))],
                           capture_output=True, text=True, timeout=5)
        parts = r.stdout.strip().split(None, 1)
        if r.returncode != 0 or len(parts) != 2:
            return None
        return int(parts[0]), parts[1].strip()
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return None                 # TypeError: a pid that is a list or a dict


def _is_claude_cmd(cmd):
    return os.path.basename((cmd or "").strip()) == "claude"


def claude_pids():
    """Every pid whose command basename is `claude`, from one `ps` snapshot.
    None when the snapshot could not be taken (no `ps`, a failure, or an answer
    naming no process at all): that is "cannot tell", never "nothing runs".
    For checking many sessions at once."""
    try:
        r = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    out, seen = set(), 0
    for line in (r.stdout or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isascii() and parts[0].isdigit():
            seen += 1
            if _is_claude_cmd(parts[1]):
                out.add(int(parts[0]))
    return out if seen else None


def claude_pid(start=None, parent_of=None):
    """Nearest process, from `start` (default: this one) up through its
    parents, whose command basename is `claude`; None if there is none.
    MAESTRO_CLAUDE_PID, when an integer, is returned instead."""
    override = os.environ.get("MAESTRO_CLAUDE_PID")
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    parent_of = parent_of or _ps_parent_of
    pid = os.getpid() if start is None else start
    for _ in range(MAX_LEVELS):
        info = parent_of(pid)
        if not info:
            return None
        ppid, cmd = info
        if _is_claude_cmd(cmd):
            return pid
        if not ppid or ppid == pid:
            return None
        pid = ppid
    return None


def is_claude(pid):
    """True when `pid` exists and its command basename is `claude`."""
    info = _ps_parent_of(pid)
    return bool(info) and _is_claude_cmd(info[1])


def pid_alive(pid):
    """True if a process with this pid exists, False if it certainly does not,
    None when that cannot be told (or `pid` is not a positive int)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                 # it exists; it is just not ours
    except (OSError, OverflowError):
        return None
    return True
