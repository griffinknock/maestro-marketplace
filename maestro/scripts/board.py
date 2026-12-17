#!/usr/bin/env python3
"""Maestro board — a tiny local server for the agent tree dashboard.

  python3 board.py [--port 7717] [--no-open] [--lan] [project_dir]

Serves the dashboard, each watched session's state.json, and any screenshots the
visual-reviewer produced. Binds to 127.0.0.1 by default; `--lan` also listens on
the local network so a phone or iPad can reach it. Every GET only reads. Every
route that changes something (spawn, resume, rename, dismiss a question) is a
POST, answered only for a same-origin JSON request from loopback: read-only to
every other device and every other web page.
"""
import argparse
import fcntl
import json
import math
import mimetypes
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import proc
from retention import (SESSION_DIR, _read_state, config_dir, last_update, resumable,  # noqa: F401
                       session_live)  # (board.session_live stays a name)

HERE = Path(__file__).resolve().parent
INDEX = HERE.parent / "dashboard" / "index.html"


def lan_ip():
    """The address this machine actually answers on, without touching the net."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 1))       # TEST-NET-1: routed nowhere, never sends
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def tailnet_name():
    """MagicDNS name, if Tailscale is up. Reachable from anywhere, not just Wi-Fi."""
    for exe in ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            r = subprocess.run([exe, "status", "--json"], capture_output=True,
                               text=True, timeout=3)
            if r.returncode == 0:
                d = json.loads(r.stdout)
                dns = (d.get("Self") or {}).get("DNSName", "").rstrip(".")
                if dns:
                    return dns
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            continue
    return None


def icon_png(size=180):
    """The mascot as a home-screen icon. Pure stdlib so there is nothing to install."""
    import struct
    import zlib
    bg, ink, body, baton = (18, 21, 27), (233, 236, 241), (162, 171, 189), (249, 156, 0)
    c, rows = size / 180.0, b""
    for y in range(size):
        row = b"\x00"
        for x in range(size):
            px, py = x / c, y / c
            p = bg
            # torso: a rounded trapezoid
            if 96 <= py <= 150 and abs(px - 90) <= 26 + (py - 96) * 0.42:
                p = body
            # arm + baton
            if abs((py - 96) + (px - 104) * 0.9) < 6 and 104 <= px <= 146:
                p = body
            if (px - 150) ** 2 + (py - 56) ** 2 <= 130:
                p = baton
            # head
            if (px - 90) ** 2 + (py - 66) ** 2 <= 34 ** 2:
                p = ink
                for ex in (77, 103):
                    if (px - ex) ** 2 + (py - 62) ** 2 <= 36:
                        p = bg
            row += bytes(p)
        rows += row

    def chunk(t, d):
        c_ = t + d
        return struct.pack(">I", len(d)) + c_ + struct.pack(">I", zlib.crc32(c_))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


ROOTS_ENV = "MAESTRO_ROOTS"
DEFAULT_ROOTS = ["~/Documents/Development", "~/Development", "~/code", "~/src"]


def search_roots(extra=None):
    """Directories to scan for repos. One board, every project."""
    raw = os.environ.get(ROOTS_ENV, "")
    paths = [p for p in raw.split(os.pathsep) if p.strip()] or DEFAULT_ROOTS
    out = []
    for p in ([str(extra)] if extra else []) + paths:
        d = Path(p).expanduser()
        if d.is_dir() and d not in out:
            out.append(d)
    return out


def repos(extra=None):
    """Every project with a Maestro ledger, plus every git repo we could start one in."""
    found, seen = [], set()
    for root in search_roots(extra):
        candidates = [root] + sorted(c for c in root.iterdir() if c.is_dir()) \
            if root.is_dir() else []
        for c in candidates:
            try:
                if c in seen or c.name.startswith("."):
                    continue
                if (c / ".git").exists() or (c / ".claude").is_dir():
                    seen.add(c)
                    found.append(c)
            except OSError:
                continue
    return found


def sessions_in(repo):
    """Folders under <repo>/.claude/maestro holding a state.json, newest first.
    Each one's time is read once, as it is listed: a ledger deleted mid-poll
    is left out, never an error."""
    base = repo / ".claude" / "maestro"
    try:
        if not base.is_dir():
            return []
        entries = list(base.iterdir())
    except OSError:
        return []
    out = []
    for d in entries:
        try:
            if d.is_dir() and (d / "state.json").is_file():
                out.append((d, (d / "state.json").stat().st_mtime))
        except OSError:
            continue
    return [d for d, _ in sorted(out, key=lambda x: x[1], reverse=True)]


# History's transcript lookup, remembered per session folder while its
# state.json is unchanged: the rail polls every few seconds, and a ledger with
# no recorded transcript costs a listing of every project folder.
RESUMABLE_TTL = 60.0
_RESUMABLE = {}
_RESUMABLE_LOCK = threading.Lock()


def _resumable_cached(d, state, home=None):
    """resumable(state, home), remembered for RESUMABLE_TTL seconds, keyed by
    the folder and its state.json mtime."""
    try:
        m = os.stat(Path(d) / "state.json").st_mtime_ns
    except (OSError, ValueError):
        return resumable(state, home)
    key, t = (str(d), str(home)), time.monotonic()
    with _RESUMABLE_LOCK:
        hit = _RESUMABLE.get(key)
    if hit and hit[0] == m and t - hit[2] < RESUMABLE_TTL:
        return hit[1]
    v = resumable(state, home)
    with _RESUMABLE_LOCK:
        if len(_RESUMABLE) > 4096:
            _RESUMABLE.clear()
        _RESUMABLE[key] = (m, v, t)
    return v


def meta_of(d):
    try:
        m = json.loads((d / "meta.json").read_text())
        return m if isinstance(m, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def liveness(state, now, is_claude):
    """True live, False certainly ended, None cannot tell. `is_claude(pid)`
    answers from one process snapshot (True, False, or None for unknown);
    `is_claude` itself None means no snapshot could be taken. A session with no
    id is never live, and one whose root has ended has ended, whatever its pid
    (after /clear the same process runs a new session). A recorded pid that is
    not a usable pid, or that the snapshot cannot answer for, is doubt. With no
    pid recorded, a ledger is live for a day after its last event."""
    sid = state.get("session_id")
    if not isinstance(sid, str) or not sid:
        return False
    root = (state.get("nodes") or {}).get("root")
    if isinstance(root, dict) and root.get("status") == "done":
        return False
    pid = state.get("pid")
    if pid is None:
        return session_live(state, now, lambda p: False)
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or is_claude is None:
        return None
    r = is_claude(pid)
    return None if r is None else bool(r)


def _snapshot_judge(snap):
    """An is_claude for liveness() from one claude_pids() snapshot; None when
    the snapshot could not be taken."""
    return None if snap is None else (lambda p: p in snap)


def _same_folder(a, b):
    try:
        sa, sb = os.lstat(a), os.lstat(b)
    except (OSError, ValueError):
        return False
    return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)


def running_elsewhere(sid, d, roots, now, is_claude):
    """Is session `sid` live in a session folder of a watched repo other than
    `d`? True when one is live, None when one records it and cannot be judged,
    else False. Resuming a session that is running in another folder (it was
    resumed from another directory) would open a second copy of it."""
    result = False
    for r in roots:
        for other in sessions_in(Path(r)):
            if not SESSION_DIR.fullmatch(other.name) or other.is_symlink() or _same_folder(other, d):
                continue
            try:
                s = json.loads((other / "state.json").read_text())
                if not isinstance(s, dict) or s.get("session_id") != sid:
                    continue
                v = liveness(s, now, is_claude)
            except (OSError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
                continue            # unreadable: it names no session, so it runs none
            if v is True:
                return True
            if v is None:
                result = None
    return result


def served_state(state, now, is_claude=proc.is_claude):
    """A copy of `state` for the dashboard: marked with liveSession, and never
    asking for the user when the session is not live. Nothing is written back."""
    if not state or state.get("empty"):
        return state
    out = dict(state)
    out["liveSession"] = session_live(state, now, is_claude)
    if not out["liveSession"]:
        out["needs_input"] = False
        nodes = state.get("nodes")
        if isinstance(nodes, dict):
            # A dead session has no running agents: show the ledger's own word
            # for a node whose stop never arrived. Copies only; nothing is written.
            out["nodes"] = {k: ({**n, "status": "orphaned"} if isinstance(n, dict)
                                and n.get("status") in ("running", "spawning") else n)
                            for k, n in nodes.items()}
    return out


def open_question(d, state, now, is_claude=proc.is_claude):
    """The text of the session's open question, or None when there is none or
    the session is not live."""
    if not session_live(state, now, is_claude):
        return None
    try:
        return (Path(d) / "question.json").read_text()
    except OSError:
        return None


def _agents(state):
    """Every node but root, as dicts, in start order. Odd data is dropped."""
    nodes = state.get("nodes")
    if not isinstance(nodes, dict):
        return []
    out = [n for k, n in nodes.items() if k != "root" and isinstance(n, dict)
           and n.get("id") != "root"]

    def started(n):
        v = n.get("started")
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    return sorted(out, key=started)


def _desc(n):
    v = n.get("description")
    return v.strip() if isinstance(v, str) else ""


def handoff_title(d):
    """The text after '# Handoff — ' on the first line of this session's
    handoff file, or None."""
    fd = None
    try:
        fd = os.open(Path(d).parent / "handoffs" / f"{Path(d).name}.md",
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        line = os.read(fd, 4097).split(b"\n", 1)[0]
        if len(line) > 4096:
            return None
        first = line.decode("utf-8").strip()
    except (OSError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
    prefix = "# Handoff \u2014 "
    if first.startswith(prefix) and first[len(prefix):].strip():
        return first[len(prefix):].strip()
    return None


def one_line(state, meta, d, alive):
    """One line saying what a session is working on, at most 120 characters."""
    def cap(t):
        return t if len(t) <= 120 else t[:119] + "\u2026"
    agents = [n for n in _agents(state) if _desc(n)]
    latest = _desc(agents[-1]) if agents else ""
    if alive:
        running = [_desc(n) for n in agents if n.get("status") in ("running", "spawning")]
        if running:
            text = ", ".join(running[:2])
            if len(running) > 2:
                text += f" +{len(running) - 2} more"
            return cap(text)
        if latest:
            return cap(latest)
    else:
        title = handoff_title(d)
        if title:
            return cap(title)
        if latest:
            return cap(latest)
    return "no agents dispatched"


def _finite(v):
    """v as a finite float, or None for anything else (a bool, a string, NaN,
    an infinity, an integer too large for a float)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (OverflowError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ── preferences ────────────────────────────────────────────────────────
# The board's own settings, in <config>/maestro/settings.json. Read while the
# board runs, so an edit applies on the next poll with no restart.
SETTINGS_DEFAULTS = {"idle_hand": False}
SETTINGS_MAX = 65536                # bytes; a larger file is not settings
_SETTINGS = [None, None]            # [the file's identity when last read, its values]
_SETTINGS_LOCK = threading.Lock()


def settings_path():
    """<config>/maestro/settings.json, where <config> is $CLAUDE_CONFIG_DIR when
    set, else ~/.claude."""
    return config_dir() / "maestro" / "settings.json"


def _read_settings(fd):
    """The JSON value in the open settings file `fd`, or None."""
    chunks, n = [], 0
    while n <= SETTINGS_MAX:
        b = os.read(fd, SETTINGS_MAX + 1 - n)
        if not b:
            break
        chunks.append(b)
        n += len(b)
    if n > SETTINGS_MAX:
        return None
    return json.loads(b"".join(chunks).decode("utf-8"))


def settings():
    """The board's preferences: each known key of settings.json over its
    default. The file is read again only when it changes (its inode, mtime or
    size), so an edit takes effect on the next call. A file that is missing,
    unreadable, not a plain file (a symlink, a folder, a FIFO), too large or
    not a JSON object gives the defaults, and so does a key whose value is not
    of the default's type. Never raises."""
    out = dict(SETTINGS_DEFAULTS)
    fd = None
    try:
        p = settings_path()
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode):
            return out
        with _SETTINGS_LOCK:
            if _SETTINGS[0] == (str(p), st.st_ino, st.st_mtime_ns, st.st_size):
                return dict(_SETTINGS[1])
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return out
        key = (str(p), st.st_ino, st.st_mtime_ns, st.st_size)
        data = _read_settings(fd)
    except (OSError, ValueError, RuntimeError, KeyError, RecursionError):
        return out                  # ValueError: bad JSON, bad UTF-8, a NUL in the path
    finally:
        if fd is not None:
            os.close(fd)
    if isinstance(data, dict):
        for k, default in SETTINGS_DEFAULTS.items():
            v = data.get(k)
            if type(v) is type(default):
                out[k] = v
    with _SETTINGS_LOCK:
        _SETTINGS[:] = [key, dict(out)]
    return out


def idle_hand():
    """settings.json's `idle_hand`: a live session whose turn has ended, with
    no agent running, also asks for you (it is waiting for your next message)."""
    return settings()["idle_hand"]


def _row(repo, d, s, alive, now):
    """One rail item for a session already read and judged live or not. A
    session that is not live shows no running agents and never asks for you."""
    nodes = [n for n in _agents(s)]
    running = [n for n in nodes if n.get("status") in ("running", "spawning")] if alive else []
    m = meta_of(d)
    q = (d / "question.json").is_file()
    updated = _finite(s.get("updated"))
    if not updated:
        updated = (d / "state.json").stat().st_mtime      # the rail sorts on it
    depth = [n.get("depth", 0) for n in running]
    return {
        "id": str(d), "repo": str(repo), "repoName": repo.name,
        "session": s.get("session_id"),
        "name": m["name"].strip() if isinstance(m.get("name"), str) and m["name"].strip() else repo.name,
        "color": m.get("color") or "blue",
        "createdAt": m.get("createdAt"),
        "agents": len(nodes), "live": len(running),
        "done": sum(1 for n in nodes if n.get("status") == "done"),
        "failed": sum(1 for n in nodes if n.get("status") == "failed"),
        "depth": max([x for x in depth if isinstance(x, (int, float))], default=0),
        "lanes": len({n.get("lane") or n.get("id") for n in nodes}),
        "liveSession": alive,
        "needsInput": alive and (bool(s.get("needs_input")) or q
                                 or (idle_hand() and not s.get("turn_open") and not running)),
        "updated": updated,
        "conductor": (s.get("nodes") or {}).get("root", {}).get("status"),
        "line": one_line(s, m, d, alive),
    }


def summarise(repo, d, is_claude=proc.is_claude):
    """One rail item: what it is, who named it, and how it is doing.
    `is_claude` decides liveness; the rail passes one built from a single
    `ps` snapshot rather than paying a `ps` per session."""
    try:
        s = json.loads((d / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None
    now = time.time()
    return _row(repo, d, s, session_live(s, now, is_claude), now)


def _scan(extra=None, now=None, home=None, want_history=True):
    """Walk every session folder once with one process snapshot: (the live
    rows, the history rows). History holds only sessions that have certainly
    ended: none at all without a snapshot, none whose liveness cannot be told,
    and none whose session id is live (or cannot be judged) in another folder.
    It needs a transcript lookup per ended session, so it is built only when
    asked for."""
    now = time.time() if now is None else now
    snap = proc.claude_pids()
    judge = _snapshot_judge(snap)
    live, ended, busy = [], [], set()
    for repo in repos(extra):
        for d in sessions_in(repo):
            if not SESSION_DIR.fullmatch(d.name) or d.is_symlink():
                continue
            try:
                s = json.loads((d / "state.json").read_text())
                if not isinstance(s, dict):
                    continue
                sid = s.get("session_id")
            except (OSError, ValueError, RecursionError):
                continue
            try:
                v = liveness(s, now, judge)
            except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
                v = None
            if v is not False and isinstance(sid, str) and sid:
                busy.add(sid)       # running, or cannot tell: never offered for resume
            try:
                if v is True:
                    live.append(_row(repo, d, s, True, now))
                elif (v is False and want_history and judge is not None
                      and isinstance(sid, str) and sid and _resumable_cached(d, s, home)):
                    row = _row(repo, d, s, False, now)
                    root = (s.get("nodes") or {}).get("root")
                    e = _finite(root.get("ended") if isinstance(root, dict) else None)
                    if e is None:
                        e = _finite(last_update(s, d)) or 0
                    ended.append({
                        "id": str(d), "session": s.get("session_id"),
                        "name": row["name"], "repo": str(repo), "repoName": repo.name,
                        "endedAt": e, "line": row["line"]})
            except (OSError, ValueError, AttributeError, TypeError, ArithmeticError, RecursionError):
                continue            # a hand-edited ledger must not empty the rail
    ended = [e for e in ended if e["session"] not in busy]
    live.sort(key=lambda r: (not r["needsInput"], -(r["updated"] or 0)))
    ended.sort(key=lambda r: -r["endedAt"])
    return live, ended


def all_orchestrations(extra=None):
    """The rail: live sessions only, needs-you first, then newest update."""
    return _scan(extra, want_history=False)[0]


def history(extra=None, now=None, home=None):
    """Ended sessions that can still be resumed, newest first."""
    return _scan(extra, now, home)[1]


def state_by_id(sid):
    d = Path(sid)
    if not (d / "state.json").is_file():
        return {"empty": True}
    try:
        s = json.loads((d / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {"empty": True}
    repo = d.parent.parent.parent          # <repo>/.claude/maestro/<id>
    s["root"] = str(repo)
    s["stateDir"] = str(d)
    s["meta"] = meta_of(d)
    return s


# ── spawning ───────────────────────────────────────────────────────────
def osa_str(s):
    """Quote a Python string as an AppleScript literal.

    AppleScript string literals cannot span lines, so newlines and tabs have to
    become escapes rather than raw characters.
    """
    out = (str(s).replace("\\", "\\\\").replace('"', '\\"')
           .replace("\r", "").replace("\n", "\\n").replace("\t", "\\t"))
    return '"' + out + '"'


# Terminal colour names differ; Warp takes the 8 ANSI names.
WARP_COLOR = {"blue": "blue", "emerald": "green", "amber": "yellow",
              "violet": "magenta", "red": "red", "zinc": "white"}


_TOML_ESC = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n",
             "\f": "\\f", "\r": "\\r"}


def toml_str(s):
    """`s` as a TOML basic string: a quote, a backslash and control characters
    escaped, everything else (an emoji included) written as itself. JSON's
    surrogate-pair escapes for a character outside the Basic Multilingual Plane
    are not valid TOML."""
    out = []
    for ch in str(s):
        o = ord(ch)
        if ch in _TOML_ESC:
            out.append(_TOML_ESC[ch])
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{o:04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def slugify(name):
    out = "".join(c if (c.isalnum() or c in "-_") else "-" for c in str(name).lower())
    return ("maestro-" + out.strip("-"))[:60] or "maestro-session"


def warp_installed():
    return Path("/Applications/Warp.app").is_dir() or (Path.home() / ".warp").is_dir()


def claude_bin():
    """Absolute path to the `claude` CLI.

    Ghostty runs `command` as `login -flp <user> /bin/bash --noprofile --norc`,
    which inherits Ghostty.app's own GUI environment — on macOS that is the bare
    launchd PATH (`/usr/bin:/bin:/usr/sbin:/sbin`). With no profile and no rc
    file, nothing puts `~/.local/bin` back, so a bare `claude` is not found and
    the surface dies with "Ghostty failed to launch the requested command".
    Resolving it here, in a process that does have the user's PATH, is the fix.
    """
    found = shutil.which("claude")
    if found:
        return found
    for c in (Path.home() / ".local" / "bin" / "claude",
              Path("/opt/homebrew/bin/claude"),
              Path("/usr/local/bin/claude")):
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return "claude"


def claude_command(prompt, env=None, binary="claude", args=()):
    """One shell line: `K=V` pairs (sorted, quoted), the binary, the quoted
    arguments, the quoted prompt."""
    parts = [f"{k}={shlex.quote(str(v))}" for k, v in sorted((env or {}).items())]
    parts.append(binary)
    parts.extend(shlex.quote(str(a)) for a in (args or ()))
    if prompt:
        parts.append(shlex.quote(" ".join(str(prompt).split())))
    return " ".join(parts)


def spawn_warp(repo, prompt, title=None, color="blue", new_window=False, env=None,
               slug=None, args=None):
    """Open a Warp tab via a Tab Config + the warp:// URI scheme.

    More robust than driving a terminal with AppleScript: Warp reads a TOML file
    we own, so there is no scripting dictionary to guess at. Parameters cannot
    be passed through the URI, so the prompt is baked into the command. The
    config is named from `slug` when given, else from the title, so a caller
    can own its file without changing the tab's visible title.
    """
    if sys.platform != "darwin":
        return {"ok": False, "error": "Warp spawning is macOS only"}
    slug = slugify(slug or title or Path(repo).name)
    d = proc.warp_tab_configs()
    cmd = claude_command(prompt, env, args=args)
    toml = [
        f'name = {toml_str(title or Path(repo).name)}',
        f'color = {toml_str(WARP_COLOR.get(color, "blue"))}',
        f'title = {toml_str(title or Path(repo).name)}',
        "",
        "[[panes]]",
        'id = "main"',
        'type = "terminal"',
        f'directory = {toml_str(repo)}',
        f'commands = [{toml_str(cmd)}]',
        "is_focused = true",
        "",
    ]
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{slug}.toml").write_text("\n".join(toml), encoding="utf-8")
    except (OSError, UnicodeError) as e:
        return {"ok": False, "error": f"could not write tab config: {e}"}
    uri = f"warp://tab_config/{slug}" + ("?new_window=true" if new_window else "")
    try:
        r = subprocess.run(["open", uri], capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or "open failed").strip()[:300],
                    "uri": uri}
        return {"ok": True, "uri": uri, "config": str(d / f"{slug}.toml")}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)[:300], "uri": uri}


def pick_terminal():
    """warp | ghostty. Explicit env wins; otherwise prefer whatever is installed."""
    want = (os.environ.get("MAESTRO_TERMINAL") or "auto").lower()
    if want in ("warp", "ghostty"):
        return want
    if warp_installed():
        return "warp"
    return "ghostty"


def spawn(repo, prompt, title=None, color="blue", new_window=False, env=None, slug=None,
          args=None):
    which = pick_terminal()
    if which == "warp":
        res = spawn_warp(repo, prompt, title, color, new_window, env, slug, args)
        if res.get("ok"):
            return {**res, "terminal": "warp"}
        # Warp is the default but should never be a dead end.
        alt = spawn_ghostty(repo, prompt, title, new_window, env, args)
        return {**alt, "terminal": "ghostty",
                "note": "Warp spawn failed, fell back to Ghostty: " + str(res.get("error"))}
    res = spawn_ghostty(repo, prompt, title, new_window, env, args)
    return {**res, "terminal": "ghostty"}


def spawn_ghostty(repo, prompt, title=None, new_window=False, env=None, args=None):
    """Open a Ghostty tab in `repo` running `claude`, with `prompt` pre-typed.

    Ghostty 1.3+ AppleScript. `initial input` types the prompt but does NOT send
    it — you read it and hit enter. That is deliberate: a prompt you never saw
    is exactly the kind of thing this whole setup exists to prevent.
    """
    if sys.platform != "darwin":
        return {"ok": False, "error": "AppleScript spawning is macOS only"}
    # The command stays the bare binary; with env it runs under /usr/bin/env.
    command = claude_bin()
    if env or args:
        command = claude_command(None, env, command, args)
        if env:
            command = "/usr/bin/env " + command
    body = [
        'tell application "Ghostty"',
        "  activate",
        "  set cfg to new surface configuration",
        f"  set initial working directory of cfg to {osa_str(repo)}",
        f"  set command of cfg to {osa_str(command)}",
    ]
    if prompt:
        # One line, deliberately. `initial input` types into the prompt without
        # sending, but an embedded newline WOULD send it — and a prompt that
        # submits before you have read it defeats the point of the review step.
        body.append(f"  set initial input of cfg to {osa_str(' '.join(prompt.split()))}")
    if new_window:
        body.append("  set t to new window with configuration cfg")
    else:
        body += [
            "  set t to missing value",
            "  try",
            "    set w to first window",
            "    set t to new tab in w with configuration cfg",
            "  on error",
            "    set t to new window with configuration cfg",
            "  end try",
        ]
    if title:
        # `perform action` only accepts a *terminal* target. Handing it the
        # window or tab that `new window` / `new tab` returns fails with
        # -1715 "Missing terminal target" — which the outer `try` then swallowed,
        # leaving every tab untitled. The `set_tab_title:<arg>` syntax itself is
        # fine; `name` on window/tab/terminal is read-only (-10006), so this is
        # the only route.
        body += ["  try",
                 "    try",
                 "      set surf to focused terminal of (selected tab of t)",
                 "    on error",
                 "      set surf to focused terminal of t",
                 "    end try",
                 f'    perform action {osa_str("set_tab_title:" + str(title))} on surf',
                 "  end try"]
    body.append("end tell")
    script = "\n".join(body)
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True,
                           text=True, timeout=20)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or "osascript failed").strip()[:400],
                    "script": script}
        return {"ok": True}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)[:300], "script": script}


SESSION_ID = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{7,63}$")


def _refuse(code, error):
    return code, {"ok": False, "error": error}


def session_folder(body_id, roots):
    """The session folder `body_id` names, if the board may act on it: an
    absolute path to a real (not symlinked) `<repo>/.claude/maestro/<session
    name>` of a watched repo, holding a ledger-shaped state.json. A pure check:
    ((folder, repo, state), None) when it is, else (None, (HTTP status,
    payload)). Every route that changes a session folder asks this first."""
    if not isinstance(body_id, str) or not body_id or "\0" in body_id:
        return None, _refuse(400, "no session given")
    try:
        d = Path(body_id)
        if not d.is_absolute() or ".." in d.parts:
            return None, _refuse(404, "unknown session")
        if d.is_symlink() or not d.is_dir():
            return None, _refuse(404, "unknown session")
        repo = d.parent.parent.parent                  # <repo>/.claude/maestro/<id>
        if d.parent.name != "maestro" or d.parent.parent.name != ".claude":
            return None, _refuse(403, "that folder is outside the watched roots")
        real_repo = repo.resolve()
        watched = {Path(r).resolve() for r in roots}
        if real_repo not in watched or d.resolve() != real_repo / ".claude" / "maestro" / d.name:
            return None, _refuse(403, "that folder is outside the watched roots")
        if not SESSION_DIR.fullmatch(d.name):
            return None, _refuse(404, "unknown session")
        state = _read_state(d)
        if state is None:
            return None, _refuse(404, "unknown session")
        return (d, repo, state), None
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, RecursionError):
        return None, _refuse(404, "unknown session")


def _ledger_lock(d, wait=2.0):
    """The ledger hook's own lock on this session folder (never through a
    link), or None if it cannot be had within `wait` seconds."""
    try:
        fd = os.open(Path(d) / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                     | getattr(os, "O_CLOEXEC", 0), 0o644)
    except (OSError, ValueError):
        return None
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() > end:
                os.close(fd)
                return None
            time.sleep(0.05)
        except OSError:
            os.close(fd)
            return None


def dismiss(d):
    """Clear a session's open question: remove its question.json and mark its
    ledger as no longer needing you. Only for a folder session_folder()
    accepted. The ledger is rewritten under the hook's lock and replaced whole
    (never truncated in place, never through a link), so a hook running at the
    same moment never reads half of it."""
    d = Path(d)
    try:
        os.unlink(d / "question.json")             # a link is removed, never followed
    except OSError:
        pass
    fd = _ledger_lock(d)
    if fd is None:
        return
    try:
        s = _read_state(d)
        if s is None:
            return
        s["needs_input"] = False
        s.pop("alert", None)
        s.pop("waiting_on", None)
        tmp = d / "state.tmp"
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
                      | getattr(os, "O_CLOEXEC", 0), 0o644)
        try:
            data = memoryview(json.dumps(s, default=str).encode())
            while data:
                data = data[os.write(out, data):]
        finally:
            os.close(out)
        os.replace(tmp, d / "state.json")
    except (OSError, ValueError, TypeError):
        pass
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


CANNOT_TELL = "cannot tell whether that session is still running"


def resume_target(body_id, roots, now, is_claude, home=None):
    """May this session folder be resumed, and where? A pure check: (HTTP status,
    payload). Only a folder session_folder() accepts, whose session id is plain
    hex, that has certainly ended, is not running in another folder, and whose
    transcript is still there. `is_claude` answers True, False or None per pid
    from one process snapshot; None in its place means no snapshot could be
    taken, and then nothing can be shown to have ended: 409."""
    found, refused = session_folder(body_id, roots)
    if refused:
        return refused
    d, repo, state = found
    try:
        sid = state.get("session_id")
        if d.name == "nosessio" or not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            return _refuse(400, "that session has no usable session id")
        if is_claude is None:
            return _refuse(409, CANNOT_TELL)
        try:
            live = liveness(state, now, is_claude)
        except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError, OSError):
            live = None                                # in doubt: do not open a second copy
        if live is None:
            return _refuse(409, CANNOT_TELL)
        if live:
            return _refuse(409, "that session is still running")
        elsewhere = running_elsewhere(sid, d, roots, now, is_claude)
        if elsewhere is None:
            return _refuse(409, CANNOT_TELL)
        if elsewhere:
            return _refuse(409, "that session is still running")
        try:
            can = resumable(state, home)
        except (ValueError, TypeError, ArithmeticError, RecursionError, OSError):
            can = False
        if not can:
            return _refuse(410, "its transcript is gone; it can no longer be resumed")
        cwd = repo
        c = state.get("cwd")
        if isinstance(c, str) and c and "\0" not in c and os.path.isabs(c) \
                and os.path.isdir(c) and not os.path.islink(c):
            cwd = Path(c)
        return 200, {"ok": True, "repo": repo, "cwd": cwd, "session": sid,
                     "name": _row(repo, d, state, False, now)["name"]}
    except (OSError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
        return _refuse(404, "unknown session")


def find_root(start):
    p = Path(start).resolve()
    for parent in [p, *p.parents]:
        if (parent / ".claude" / "maestro").is_dir():
            return parent
        if (parent / ".git").exists():
            return parent
    return p


def state_dir(root):
    ptr = root / ".claude" / "maestro" / "current"
    if ptr.is_file():
        d = Path(ptr.read_text().strip())
        if d.is_dir():
            return d
    base = root / ".claude" / "maestro"
    dirs = [d for d in base.glob("*") if d.is_dir() and (d / "state.json").exists()] if base.is_dir() else []
    return max(dirs, key=lambda d: (d / "state.json").stat().st_mtime) if dirs else None


def read_state(root):
    d = state_dir(root)
    if not d:
        return {"empty": True, "root": str(root)}
    try:
        s = json.loads((d / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {"empty": True, "root": str(root)}
    s["root"] = str(root)
    s["stateDir"] = str(d)
    return s


LOOPBACK = ("127.0.0.1", "::1")


def post_allowed(headers, client_ip: str, port: int) -> bool:
    """May this POST change anything? Only from loopback, only as JSON, and
    only from the board's own origin or from no browser page at all (curl).

    Loopback alone is not enough: any web page open in the user's browser can
    POST to 127.0.0.1. A cross-origin page cannot send `application/json`
    without a preflight this server never answers, and its `Origin` names it.
    """
    if client_ip not in LOOPBACK:
        return False
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return False
    origin = headers.get("Origin")
    return origin is None or origin in (f"http://127.0.0.1:{port}",
                                        f"http://localhost:{port}")


class Handler(BaseHTTPRequestHandler):
    root = Path(".")

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode()
        headers = {"Content-Type": ctype, "Content-Length": str(len(body)),
                   "Cache-Control": "no-store", **(extra or {})}
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _not_allowed(self):
        return self._send(405, json.dumps(
            {"ok": False, "error": "this changes something: send it as a same-origin JSON POST"}),
            extra={"Allow": "POST"})

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)

        if u.path in ("/", "/index.html"):
            try:
                return self._send(200, INDEX.read_text(), "text/html; charset=utf-8")
            except OSError:
                return self._send(500, "dashboard/index.html missing", "text/plain")

        if u.path == "/api/state":
            sid = q.get("id", [""])[0]
            data = state_by_id(sid) if sid else read_state(self.root)
            return self._send(200, json.dumps(served_state(data, time.time()), default=str))

        if u.path == "/api/orchestrations":
            rail, ended = _scan(self.root)
            return self._send(200, json.dumps(
                {"orchestrations": rail, "historyCount": len(ended),
                 "repos": [{"path": str(r), "name": r.name} for r in repos(self.root)]},
                default=str))

        if u.path == "/api/history":
            return self._send(200, json.dumps({"history": history(self.root)}, default=str))

        if u.path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            sid = q.get("id", [""])[0]
            last = None
            try:
                while True:
                    d = Path(sid) if sid else state_dir(self.root)
                    try:
                        m = (d / "state.json").stat().st_mtime if d else 0
                    except OSError:
                        m = 0
                    if m != last:
                        last = m
                        payload = json.dumps(served_state(
                            state_by_id(sid) if sid else read_state(self.root),
                            time.time()), default=str)
                        self.wfile.write(f"data: {payload}\n\n".encode())
                        self.wfile.flush()
                    else:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    time.sleep(1.0)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        if u.path == "/api/shot":
            p = Path(q.get("p", [""])[0]).resolve()
            ok = any((r / ".claude" / "maestro").resolve() in p.parents
                     for r in repos(self.root) + [self.root])
            if not ok or not p.is_file():
                return self._send(404, "no", "text/plain")
            ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            return self._send(200, p.read_bytes(), ctype)

        if u.path == "/manifest.webmanifest":
            return self._send(200, json.dumps({
                "name": "Maestro", "short_name": "Maestro",
                "start_url": "/", "display": "standalone",
                "background_color": "#0c0e12", "theme_color": "#0c0e12",
                "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"},
                          {"src": "/icon.png?size=512", "sizes": "512x512",
                           "type": "image/png", "purpose": "any maskable"}],
            }), "application/manifest+json")

        if u.path == "/icon.png":
            try:
                size = max(64, min(512, int(q.get("size", ["180"])[0])))
            except ValueError:
                size = 180
            return self._send(200, icon_png(size), "image/png",
                              {"Cache-Control": "public, max-age=86400"})

        if u.path == "/api/net":
            host = self.headers.get("Host", "").split(":")[0]
            port = self.server.server_address[1]
            urls = []
            tn = tailnet_name()
            if tn:
                urls.append({"kind": "tailnet", "url": f"http://{tn}:{port}/",
                             "note": "works anywhere, private to your tailnet"})
            ip = lan_ip()
            if ip:
                urls.append({"kind": "lan", "url": f"http://{ip}:{port}/",
                             "note": "same Wi-Fi only"})
            return self._send(200, json.dumps({
                "urls": urls, "port": port, "host": host,
                "bound": self.server.server_address[0],
                "localOnly": self.server.server_address[0] in ("127.0.0.1", "localhost"),
            }))

        if u.path == "/api/question":
            sid = q.get("id", [""])[0]
            d = Path(sid) if sid else state_dir(self.root)
            try:
                s = json.loads((d / "state.json").read_text()) if d else {}
            except (OSError, json.JSONDecodeError):
                s = {}
            text = open_question(d, s, time.time()) if d and s else None
            return self._send(200, text if text is not None else "null")

        if u.path == "/api/dismiss":
            return self._not_allowed()             # it changes files: POST only

        if u.path == "/api/events":
            d = state_dir(self.root)
            f = (d / "events.jsonl") if d else None
            if not f or not f.is_file():
                return self._send(200, "[]")
            lines = f.read_text(errors="replace").splitlines()[-400:]
            rows = []
            for l in lines:
                try:
                    rows.append(json.loads(l))
                except json.JSONDecodeError:
                    pass
            return self._send(200, json.dumps(rows, default=str))

        return self._send(404, "not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        # Everything below changes state on this machine. When the board is
        # served over --lan, only loopback may do it — a read-only dashboard on
        # the Wi-Fi is fine, a remote "run this command" endpoint is not. And
        # only the board's own page (or curl) may: see post_allowed.
        if not post_allowed(self.headers, self.client_address[0],
                            self.server.server_address[1]):
            return self._send(403, json.dumps(
                {"ok": False, "error": "control actions are loopback-only, "
                                       "same-origin JSON requests"}))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or "{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, json.dumps({"ok": False, "error": "bad json"}))

        if u.path == "/api/spawn":
            repo = Path(str(body.get("repo") or "")).expanduser()
            if not repo.is_dir():
                return self._send(400, json.dumps(
                    {"ok": False, "error": f"no such directory: {repo}"}))
            known = {str(r) for r in repos(self.root)} | {str(self.root)}
            if str(repo.resolve()) not in {str(Path(k).resolve()) for k in known}:
                return self._send(403, json.dumps(
                    {"ok": False, "error": "repo is outside the watched roots"}))
            name = (body.get("name") or repo.name)[:60]
            prompt = body.get("prompt") or ""
            res = spawn(repo, prompt, title=name,
                        color=body.get("color") or "blue",
                        new_window=bool(body.get("newWindow")))
            # Stamp the name/colour onto whichever session appears next, so the
            # rail item is already yours before the first tool call lands.
            if res.get("ok"):
                pend = repo / ".claude" / "maestro"
                try:
                    pend.mkdir(parents=True, exist_ok=True)
                    (pend / "pending-meta.json").write_text(json.dumps({
                        "name": name, "color": body.get("color") or "blue",
                        "createdAt": time.time()}))
                except OSError:
                    pass
            return self._send(200 if res.get("ok") else 500, json.dumps(res))

        if u.path == "/api/resume":
            roots = [*repos(self.root), self.root]
            code, t = resume_target(body.get("id") if isinstance(body, dict) else None,
                                    roots, time.time(), _snapshot_judge(proc.claude_pids()))
            if code != 200:
                return self._send(code, json.dumps(t, default=str))
            res = spawn(t["cwd"], None, title=t["name"][:60], slug=f"resume-{t['session'][:8]}",
                        args=["--resume", t["session"]])
            return self._send(200 if res.get("ok") else 500, json.dumps(res, default=str))

        if u.path == "/api/dismiss":
            found, refused = session_folder(body.get("id") if isinstance(body, dict) else None,
                                            [*repos(self.root), self.root])
            if refused:
                return self._send(refused[0], json.dumps(refused[1]))
            dismiss(found[0])
            return self._send(200, json.dumps({"ok": True}))

        if u.path == "/api/meta":
            d = Path(str(body.get("id") or ""))
            if not (d / "state.json").is_file():
                return self._send(404, json.dumps({"ok": False, "error": "unknown id"}))
            m = meta_of(d)
            for k in ("name", "color"):
                if body.get(k):
                    m[k] = str(body[k])[:60]
            try:
                (d / "meta.json").write_text(json.dumps(m))
            except OSError as e:
                return self._send(500, json.dumps({"ok": False, "error": str(e)}))
            return self._send(200, json.dumps({"ok": True, "meta": m}))

        return self._send(404, json.dumps({"ok": False, "error": "not found"}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?", default=os.getcwd())
    ap.add_argument("--port", type=int, default=int(os.environ.get("MAESTRO_PORT", 7717)))
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--lan", action="store_true",
                    help="also listen on the local network so a phone or iPad can reach it")
    ap.add_argument("--host", default=None, help="explicit bind address (implies --lan)")
    a = ap.parse_args()

    bind = a.host or ("0.0.0.0" if a.lan or os.environ.get("MAESTRO_LAN") == "1"
                      else "127.0.0.1")
    Handler.root = find_root(a.project)
    try:
        srv = ThreadingHTTPServer((bind, a.port), Handler)
    except OSError:
        print(f"maestro board: port {a.port} is already in use — "
              f"it is probably already running at http://127.0.0.1:{a.port}/")
        return

    url = f"http://127.0.0.1:{a.port}/"
    print(f"maestro board  →  {url}\n  watching {Handler.root}")

    if bind != "127.0.0.1":
        others = []
        tn = tailnet_name()
        if tn:
            others.append((f"http://{tn}:{a.port}/", "tailnet — works anywhere"))
        ip = lan_ip()
        if ip:
            others.append((f"http://{ip}:{a.port}/", "same Wi-Fi"))
        for u, note in others:
            print(f"  {u}   ({note})")
        if others and shutil.which("qrencode"):
            print()
            subprocess.run(["qrencode", "-t", "ANSIUTF8", "-m", "2", others[0][0]])
        elif others:
            print("  (brew install qrencode to get a scannable code here)")
        print("\n  Read-only from other devices: spawning, resuming, renaming and\n"
              "  dismissing a question work only from this Mac. Anyone on this\n"
              "  network can see the board while it is bound this way.")

    if not a.no_open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
