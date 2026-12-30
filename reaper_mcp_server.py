#!/usr/bin/env python3
"""
TwelveTake REAPER MCP Server

Model Context Protocol server for controlling REAPER DAW.
Communicates with REAPER through a file mailbox the bridge script polls.

A TwelveTake Studios project - https://twelvetake.com

Author: TwelveTake Studios LLC
License: MIT
"""

__version__ = "1.18.0"

import os
import asyncio
import base64
import contextlib
import contextvars
import functools
import inspect
import json
import math
import random
import re
import shutil
import struct
import sys
import time
import uuid
from pathlib import Path
from typing import List, Optional, Union
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations



def db_to_linear(db: float) -> float:
    """Convert decibels to linear amplitude."""
    return 10 ** (db / 20) if db > -150 else 0


def _validate_indices(**named) -> Optional[dict]:
    """Return a bridge-style error dict if any named index is negative, else None.

    Convention (from v1.3.0): tools validate their index arguments before reaching the
    bridge, turning bad calls into a clean ``{"ok": False, "error": ...}`` instead of an
    opaque bridge failure.
    """
    for name, value in named.items():
        if value < 0:
            return {"ok": False, "error": f"{name} must be >= 0 (got {value})"}
    return None


def _explain_failure(result, message: str):
    if isinstance(result, dict) and result.get("ok") is False and not result.get("error"):
        result["error"] = message
    return result


# Configuration

def reaper_resource_dir() -> Path:
    """REAPER's resource directory for this platform: the folder that holds Scripts/.

    This mirrors ``reaper.GetResourcePath()``, which is what the bridge half uses and
    which is correct on all three platforms.

    Before 1.6.1 this half hardcoded ``os.path.expandvars(r"%APPDATA%\\REAPER\\...")``.
    On macOS and Linux ``expandvars`` only understands ``$VAR`` and ``${VAR}``, so the
    string passed through untouched, and because a backslash is a legal filename
    character on POSIX the whole thing collapsed into ONE relative directory name,
    created in whatever working directory the MCP client happened to have. The server
    then talked to a folder REAPER had never heard of: every call sat out its timeout
    and the error blamed the bridge script, which was the one thing that was fine.

    Override with REAPER_BRIDGE_DIR for portable installs or a non-standard location.
    """
    if sys.platform == "win32":
        return Path(os.path.expandvars(r"%APPDATA%\REAPER"))
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "REAPER"
    config_dir = home / ".config" / "REAPER"
    legacy_dir = home / ".reaper"
    if not config_dir.exists() and legacy_dir.exists():
        return legacy_dir
    return config_dir


def default_bridge_dir() -> Path:
    """The bridge's data directory, matching the bridge script's own `bridge_dir`."""
    return reaper_resource_dir() / "Scripts" / "mcp_bridge_data"


def bridge_dir_problem(path: Path) -> Optional[str]:
    """Return a human-readable reason this bridge directory cannot work, else None.

    A path that still contains a '%' means a Windows-style variable was never expanded,
    which is precisely the failure that made the server silently unusable off Windows.
    Refusing loudly beats creating a junk directory and timing out forever.
    """
    text = str(path)
    if "%" in text:
        return (
            f"Bridge directory contains an unexpanded variable: {text!r}. "
            "A Windows-style %VAR% path does not expand on macOS or Linux. "
            "Set REAPER_BRIDGE_DIR to REAPER's Scripts/mcp_bridge_data folder."
        )
    if not os.path.isabs(text):
        return (
            f"Bridge directory is not an absolute path: {text!r}. "
            "Set REAPER_BRIDGE_DIR to REAPER's Scripts/mcp_bridge_data folder."
        )
    return None


BRIDGE_DIR = Path(os.getenv("REAPER_BRIDGE_DIR") or default_bridge_dir())
BRIDGE_DIR_PROBLEM = bridge_dir_problem(BRIDGE_DIR)

def min_bridge_version(platform: str = sys.platform) -> str:
    return "1.18.0"


MIN_BRIDGE_VERSION = min_bridge_version()

try:
    FILE_TIMEOUT = float(os.getenv("REAPER_FILE_TIMEOUT", "5.0"))
    if FILE_TIMEOUT <= 0:
        raise ValueError
except ValueError:
    FILE_TIMEOUT = 5.0
FILE_POLL_INTERVAL = 0.02
MALFORMED_REPLY_SECONDS = 0.5

try:
    RENDER_TIMEOUT = float(os.getenv("REAPER_RENDER_TIMEOUT", "600.0"))
    if RENDER_TIMEOUT <= 0:
        raise ValueError
except ValueError:
    RENDER_TIMEOUT = 600.0

try:
    FX_LOAD_TIMEOUT = float(os.getenv("REAPER_FX_LOAD_TIMEOUT", "60.0"))
    if FX_LOAD_TIMEOUT <= 0:
        raise ValueError
except ValueError:
    FX_LOAD_TIMEOUT = 60.0

try:
    BUSY_TIMEOUT = float(os.getenv("REAPER_BUSY_TIMEOUT", "90.0"))
    if not math.isfinite(BUSY_TIMEOUT) or BUSY_TIMEOUT < 0:
        raise ValueError
except ValueError:
    BUSY_TIMEOUT = 90.0
ALIVE_FILE = "bridge_alive"

try:
    MP3_KBPS = int(os.getenv("REAPER_MP3_KBPS", "320"))
    if MP3_KBPS not in (64, 80, 96, 112, 128, 160, 192, 224, 256, 320):
        raise ValueError
except ValueError:
    MP3_KBPS = 320

try:
    MEASURE_AUDIBLE_DB = float(os.getenv("REAPER_MEASURE_AUDIBLE_DB", "-60.0"))
    if not math.isfinite(MEASURE_AUDIBLE_DB):
        raise ValueError
except ValueError:
    MEASURE_AUDIBLE_DB = -60.0

RENDER_DELAY_START = 16 << 16
SLOW_RENDER_NOTE = (
    "The project's render speed is set to {speed}, which makes renders slower. For the fastest renders, "
    "choose 'Offline render, full speed' in REAPER's Render window (File > Render). A project that sends "
    "audio through hardware needs 'Online render'."
)
FX_OVERSAMPLING_MAX = 4


# Access settings

def setting_on(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def parse_allowed_paths(raw: Optional[str]) -> tuple:
    if raw is None or not raw.strip():
        return [], None
    folders = []
    for entry in raw.split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        if not Path(entry).is_absolute():
            return [], f"REAPER_MCP_ALLOWED_PATHS lists a folder that is not a full path: {entry!r}"
        folders.append(os.path.realpath(entry))
    if not folders:
        return [], "REAPER_MCP_ALLOWED_PATHS is set but lists no folders"
    return folders, None


def parse_tool_list(raw: Optional[str]) -> list:
    if raw is None:
        return []
    return [name.strip() for name in raw.split(",") if name.strip()]


def path_is_approved(path, folders: list) -> bool:
    if not folders:
        return True
    if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
        return False
    target = os.path.normcase(os.path.realpath(path))
    for folder in folders:
        root = os.path.normcase(folder)
        try:
            if os.path.commonpath([root, target]) == root:
                return True
        except ValueError:
            continue
    return False


ALLOWED_PATHS, ACCESS_PROBLEM = parse_allowed_paths(os.getenv("REAPER_MCP_ALLOWED_PATHS"))
ALLOW_UNSAVED = setting_on("REAPER_MCP_ALLOW_UNSAVED", True)
ALLOW_ACTIONS = setting_on("REAPER_MCP_ALLOW_ACTIONS", False)
DISABLED_TOOLS = parse_tool_list(os.getenv("REAPER_MCP_DISABLED_TOOLS"))
TOOL_GROUPS_SETTING = parse_tool_list(os.getenv("REAPER_MCP_TOOL_GROUPS"))

# Create MCP server
mcp = FastMCP(
    "twelvetake-reaper-mcp",
    instructions="""TwelveTake REAPER MCP Server - Controls REAPER DAW for mixing, mastering, and music production.

CONVENTIONS (apply to every tool unless its own description says otherwise):
- All *_index arguments are 0-based.
- track_index accepts -1 for the master track.
- item_index, take_index and fx_index are positions WITHIN their parent (item_index is the
  item's position on that track, not a project-wide item number).
- Every tool returns an object with an `ok` status; when `ok` is false an `error` explains
  why. Some tools report a REAPER return value as `ret`.
- MIDI tools that accept a note filter share it: pitch_low/pitch_high (0-127 inclusive),
  start_beat/end_beat, and channel (0-15, or -1 for every channel). start_beat/end_beat
  bound a note's ONSET, so a note that begins earlier and sustains into the range is NOT
  matched. Omitted filters match everything, and a filter matching no notes is a success
  with nothing changed.
- REAPER refuses notes placed before the item start, so timing tools clamp to it rather
  than failing, and report the count in `clamped`.
- MIDI transform tools answer with {ok, notes_changed, clamped, skipped,
  out_of_bounds, notes:[...]}.
- CC, pitch bend, program change and aftertouch tools share: beat (from the item start, 0 or
  later); channel (0-15); shape, the curve from an event to the next (square holds, linear,
  slow_start_end, fast_start, fast_end, bezier); replace (default true: clears the same kind of
  event at that spot, or across a ramp, since REAPER would stack them); and bend_range, the
  instrument's pitch bend range in semitones, which must match its own setting. They answer
  with events_added, replaced, past_item_end and events.
- MIDI note lists are large: a 256-note item is roughly 44,000 bytes, because each note
  carries index, pitch, velocity, channel, selected, muted and its timing in BOTH seconds
  (start_time/end_time) and beats (start_beat/end_beat). Two opt-outs, both defaulting to
  the full list: pass fields=["pitch","start_beat"] to keep only the keys you need (asking
  for beats and dropping selected/muted roughly halves it), or return_notes=False on a
  write you are not reading back. An unrecognized field name is reported in
  `fields_ignored` and changes nothing.
- Tools work on the project in front in REAPER. With several open (an album's songs), use
  list_open_projects and switch_project, which also keeps edits from landing in another tab;
  measure_projects and match_projects compare the songs and bring them to like levels.
- Markers and regions name a song's sections, with their times, in get_project_summary. Use them
  to mix and master by section (a louder chorus, a drier verse, automation that lands on the
  change). If a song has none, suggest marking its sections, or offer to add the markers.
- Every tool call that edits the project is ONE step in REAPER's undo history, labeled
  "MCP: <tool name>", so undo() reverses one tool call at a time; get_undo_state shows
  whether the next step is yours or the user's. Play, stop, pause, record and repeat,
  the edit cursor, zoom, selecting tracks, items or notes, the time selection, run_action
  and project open/save/render are not undo steps.

IMPORTANT: The REAPER bridge script must be running in REAPER for tools to work. If a tool returns a timeout error, ensure:
1. REAPER is running
2. The reaper_mcp_bridge.lua script is loaded and running in REAPER

Use get_project_summary() first to get complete project context in one call."""
)
mcp._mcp_server.version = __version__

request_counter = os.getpid() % 999

# --- Communication Layer ---



_RESPONSE_FILE_RE = re.compile(r"^response_\d+(?:_\d+)?\.json$")


def sweep_orphaned_responses(bridge_dir: Path, older_than: Optional[float] = None) -> int:
    """Delete orphaned response files no live caller can still be waiting on.

    A timed-out call unlinks only its request file; the response the bridge writes
    later is cleared by the claim-time unlink when its slot is next reused. Within a
    process that bounds the mailbox. Across processes it does not: request_counter
    restarts at 1, so a short session never revisits the high slots a dead process
    left behind, and the files accumulate forever. Startup, the moment the counter
    resets, is exactly when those slots become unreachable, so it is the right (and
    only needed) moment to sweep. Keeping the mailbox bounded is what makes the
    bridge's directory-enumeration poll safe (see the 331d12f revert).

    The age gate makes this safe with several servers sharing the directory: a
    response older than the transport timeout can have no live reader, because any
    client still waiting on it has already given up, and a slow operation's response
    is newly written when it finally lands. The extra 2s covers FAT32's 2-second
    mtime resolution.

    Returns the number of files removed. Never raises: a sweep failure must not
    stop the server from starting.
    """
    if older_than is None:
        older_than = FILE_TIMEOUT + 2.0
    try:
        entries = list(bridge_dir.iterdir())
    except OSError:
        return 0
    swept = 0
    now = time.time()
    for entry in entries:
        if not _RESPONSE_FILE_RE.match(entry.name):
            continue
        try:
            if abs(now - entry.stat().st_mtime) > older_than:
                entry.unlink()
                swept += 1
        except OSError:
            continue
    return swept


undo_label = contextvars.ContextVar("undo_label", default=None)

_held_project = {"id": None}
_project_for_call = contextvars.ContextVar("project_for_call", default=None)
ANY_PROJECT_CALLS = frozenset({"GetBridgeVersion", "ReloadBridge", "ListProjects", "SwitchProject", "OpenProjectTab"})
NO_UNDO_CALLS = ANY_PROJECT_CALLS | {"MeasureMix"}


def _wrong_project_error(response: dict) -> str:
    front = response.get("front_project") or "an unsaved project"
    if not response.get("still_open"):
        return (f"The project this session was working in is no longer open, and {front} is in front in REAPER. "
                "Nothing was changed. Call switch_project to choose the project to work in.")
    wanted = response.get("wanted_project") or "an unsaved project"
    return (f"This session is working in {wanted}, but {front} is in front in REAPER. Nothing was changed. "
            f"Call switch_project to go back to {wanted}, or to work in {front}.")

_call_locks = {}


def _bridge_call_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _call_locks.get(loop)
    if lock is None:
        for stale in [known for known in _call_locks if known.is_closed()]:
            del _call_locks[stale]
        lock = _call_locks[loop] = asyncio.Lock()
    return lock


def timeout_setting(timeout: Optional[float]) -> tuple:
    def multiple_of(value: float) -> bool:
        if timeout is None or value <= 0:
            return False
        ratio = timeout / value
        return ratio >= 1 and abs(ratio - round(ratio)) < 1e-9

    if timeout is not None and timeout == FILE_TIMEOUT and FILE_TIMEOUT >= FX_LOAD_TIMEOUT:
        return "REAPER_FILE_TIMEOUT", "5.0"
    if multiple_of(RENDER_TIMEOUT):
        return "REAPER_RENDER_TIMEOUT", "600"
    if multiple_of(FX_LOAD_TIMEOUT):
        return "REAPER_FX_LOAD_TIMEOUT", "60"
    return "REAPER_FILE_TIMEOUT", "5.0"


async def reaper_call_file(func: str, args: list, timeout: float = None, calls: list = None) -> dict:
    """Call a REAPER function via file-based bridge.

    `timeout` overrides the deadline for this one call. FILE_TIMEOUT is read here at call
    time rather than bound as a def-time default, because the test fixtures monkeypatch
    the module global and a bound default would stop seeing it.
    """
    async with _bridge_call_lock():
        response = await _send_and_wait(func, args, timeout, calls)
    if isinstance(response, dict) and response.get("wrong_project"):
        response["error"] = _wrong_project_error(response)
    return response


ALIVE_REFRESH_S = 5.0


def reaper_is_busy(asked_at: float) -> bool:
    """True when REAPER was running the bridge just before asked_at and has been held up since.

    The bridge refreshes ALIVE_FILE while REAPER runs it, after answering what is waiting, and removes it
    when REAPER closes. A recent file not refreshed since the request means REAPER is saving, loading or
    finishing other work.
    """
    try:
        refreshed = (BRIDGE_DIR / ALIVE_FILE).stat().st_mtime
    except OSError:
        return False
    return refreshed <= asked_at + 1.0 and time.time() - refreshed < BUSY_TIMEOUT + ALIVE_REFRESH_S


async def _send_and_wait(func: str, args: list, timeout: float, calls: list) -> dict:
    global request_counter
    deadline = FILE_TIMEOUT if timeout is None else timeout

    if BRIDGE_DIR_PROBLEM:
        return {"ok": False, "error": BRIDGE_DIR_PROBLEM}

    # Ensure bridge directory exists
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)

    request_id = uuid.uuid4().hex[:16]
    if calls is None:
        request = {"func": func, "args": args, "id": request_id}
    else:
        request = {"calls": calls, "id": request_id}
    undo = undo_label.get()
    if undo and func not in NO_UNDO_CALLS:
        request["undo"] = undo
    project = _project_for_call.get() or _held_project["id"]
    if project and func not in ANY_PROJECT_CALLS:
        request["project"] = project
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")

    request_file = None
    response_file = None
    claim_error = None

    if not _bridge_check["claims_ok"]:
        request_counter = (request_counter % 999) + 1
        request_file = BRIDGE_DIR / f"request_{request_counter}.json"
        response_file = BRIDGE_DIR / f"response_{request_counter}.json"
        try:
            response_file.unlink(missing_ok=True)
        except OSError:
            pass
        request_file.write_bytes(payload)

    for _ in range(999 if request_file is None else 0):
        request_counter = (request_counter % 999) + 1
        candidate = BRIDGE_DIR / f"request_{request_counter}.json"
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        except OSError as exc:
            claim_error = exc
            break
        request_file = candidate
        response_file = BRIDGE_DIR / f"response_{request_counter}.json"
        try:
            response_file.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        break

    if request_file is None:
        if claim_error is not None:
            return {
                "ok": False,
                "error": f"Cannot claim a bridge request slot: {claim_error}",
                "bridge_dir": str(BRIDGE_DIR),
                "hint": "The bridge directory above could not be written to. Check its "
                        "permissions and that the disk is neither full nor read-only.",
            }
        return {
            "ok": False,
            "error": "No free bridge request slot (all 999 in use)",
            "hint": "Stale request_*.json files in the bridge directory, or the "
                    "REAPER bridge script is not draining them",
        }

    try:
        # Wait for response
        start_time = time.time()
        malformed_text, malformed_since = None, 0.0
        busy, give_up_at = False, start_time + deadline
        while True:
            now = time.time()
            waited = now - start_time
            last_look = False
            if now >= give_up_at:
                was_busy, busy = busy, reaper_is_busy(start_time)
                if busy and waited < deadline + BUSY_TIMEOUT:
                    pass
                elif was_busy and not busy:
                    give_up_at = now + FILE_TIMEOUT
                else:
                    last_look = True
            if response_file.exists():
                response_text = None
                try:
                    response_text = response_file.read_text(encoding="utf-8")
                    if response_text.strip():
                        response_data = json.loads(response_text)
                        answered = response_data.get("id")
                        if answered is not None and answered != request_id:
                            if last_look:
                                break
                            await asyncio.sleep(FILE_POLL_INTERVAL)
                            continue
                        try:
                            request_file.unlink(missing_ok=True)
                            response_file.unlink(missing_ok=True)
                        except:
                            pass
                        return response_data
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if response_text is not None and response_text == malformed_text:
                        if time.time() - malformed_since >= MALFORMED_REPLY_SECONDS:
                            try:
                                request_file.unlink(missing_ok=True)
                                response_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                            return {
                                "ok": False,
                                "error": f"{func}: the bridge answered with text that is not valid JSON",
                                "reply_start": response_text[:200],
                            }
                    else:
                        malformed_text, malformed_since = response_text, time.time()
                except OSError:
                    pass
            if last_look:
                break
            await asyncio.sleep(FILE_POLL_INTERVAL)

        # Timeout
        try:
            request_file.unlink(missing_ok=True)
        except:
            pass

        if busy:
            return {
                "ok": False,
                "error": f"{func}: REAPER is running but has not answered for {waited:.0f}s",
                "busy": True,
                "bridge_dir": str(BRIDGE_DIR),
                "hint": (
                    "REAPER is busy: saving or loading a large project, finishing earlier work, or waiting on a "
                    "message on its screen. The bridge is installed and does not need to be set up again. The "
                    "work may still be done when REAPER is free, so check the result before trying again. "
                    "REAPER_BUSY_TIMEOUT sets how many extra seconds to wait for a busy REAPER; it defaults to 90."
                ),
            }

        setting, default = timeout_setting(timeout)
        return {
            "ok": False,
            "error": f"{func} timed out after {deadline:g}s",
            "bridge_dir": str(BRIDGE_DIR),
            "hint": (
                "This does NOT mean the work did not happen. The bridge answers only after "
                "the operation finishes, so anything slower than the timeout (rendering, "
                "freezing, glueing, normalizing, opening or saving a project) reports a "
                "timeout while REAPER completes it normally. Renders in particular run at "
                "close to realtime unless the project's render settings say otherwise. "
                f"Set {setting} to a number of seconds that covers the work you "
                f"are asking for; it defaults to {default}. "
                "Check the expected result before retrying. When retrying a render, do not "
                "pass overwrite=true to clear a 'target already exists' error: REAPER "
                "creates the target at zero bytes when a render starts, so that file is the "
                "render still in progress and overwrite deletes it. "
                "If nothing happened at all, check in order: (1) REAPER is running; "
                "(2) reaper_mcp_bridge.lua is loaded and running in REAPER; (3) the "
                "directory printed by the bridge on startup matches bridge_dir above; if it "
                "does not, set REAPER_BRIDGE_DIR to the bridge's directory. Deploy the "
                "bundled script with: twelvetake-reaper-mcp --install-bridge"
            ),
        }
    except Exception as e:
        return {"ok": False, "error": f"File request failed: {str(e)}"}


async def dispatch(func: str, args_list: list, timeout: float = None) -> dict:
    """Send one call over the file transport, with no version gate."""
    return await reaper_call_file(func, args_list, timeout=timeout)


def version_tuple(text: str) -> tuple:
    """Parse a dotted version into a comparable tuple, ignoring any suffix."""
    parts = []
    for chunk in str(text).split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


_bridge_check = {"done": False, "error": None, "claims_ok": False}

SLOT_CLAIM_BRIDGE_VERSION = "1.6.6"

_STALE_BRIDGE_HINT = (
    "REAPER is running a bridge script older than this server needs. Updating the Python "
    "package does not update the bridge script REAPER runs. Run "
    f"`uvx twelvetake-reaper-mcp@{__version__} --install-bridge`, or "
    "`twelvetake-reaper-mcp --install-bridge` for a pip install. Follow what the command "
    "prints, then retry the tool call."
)

_STALE_REAPACK_HINT = (
    "REAPER is running a bridge script from ReaPack that is older than this server needs. "
    "In REAPER, synchronize your packages (Extensions > ReaPack > Synchronize packages), "
    "then retry the tool call."
)


def runs_from_reapack(running_path: Optional[str]) -> bool:
    path = Path(running_path) if running_path else None
    return bool(path and path.name == BRIDGE_SCRIPT_NAME and path.parent.parent.parent.name.lower() == "scripts")


def stale_bridge_hint(running_path: Optional[str]) -> str:
    return _STALE_REAPACK_HINT if runs_from_reapack(running_path) else _STALE_BRIDGE_HINT


MEASURING_BRIDGE_VERSION = "1.9.5"
SILENCE_MIN_LENGTH_S = 0.05


def unmeasured_render_note(deployed: str, running_path: Optional[str]) -> str:
    if runs_from_reapack(running_path):
        return (
            f"REAPER is running bridge script {deployed} from ReaPack, which renders but does not "
            f"measure the file. Bridge {MEASURING_BRIDGE_VERSION} reports the file's peak level and "
            "when its sound starts. In REAPER, synchronize your packages (Extensions > ReaPack > "
            "Synchronize packages), then render again."
        )
    return (
        f"REAPER is running bridge script {deployed}, which renders but does not measure the file. "
        f"Bridge {MEASURING_BRIDGE_VERSION} reports the file's peak level and when its sound starts. "
        f"Run `uvx twelvetake-reaper-mcp@{__version__} --install-bridge`, or "
        "`twelvetake-reaper-mcp --install-bridge` for a pip install, then render again."
    )


async def ensure_bridge_current() -> Optional[dict]:
    """Probe the deployed bridge once; return an error dict if it is too old.

    Worth the single extra round trip: an older bridge carries JSON decoder bugs that
    drop a small float or split a name containing a comma, and both of those shorten
    the argument list rather than failing. A shortened argument list is a wrong edit to
    the user's project, so a stale bridge is refused rather than used.

    Only a pass is cached. A refusal is re-probed on the next call, so redeploying the
    bridge and re-running it in REAPER clears the refusal without reconnecting the server.
    A probe that merely times out (REAPER closed) is not a verdict at all.
    """
    if _bridge_check["done"]:
        return None

    result = await dispatch("GetBridgeVersion", [])

    if result.get("ok") and result.get("version"):
        deployed = str(result["version"])
        if version_tuple(deployed) < version_tuple(MIN_BRIDGE_VERSION) and result.get("can_reload"):
            reloaded = await reload_running_bridge()
            if reloaded.get("version"):
                deployed = str(reloaded["version"])
        _bridge_check["claims_ok"] = (
            version_tuple(deployed) >= version_tuple(SLOT_CLAIM_BRIDGE_VERSION)
        )
        if version_tuple(deployed) < version_tuple(MIN_BRIDGE_VERSION):
            _bridge_check["error"] = {
                "ok": False,
                "error": f"Bridge script is out of date (deployed {deployed}, need {MIN_BRIDGE_VERSION})",
                "hint": stale_bridge_hint(result.get("path")),
            }
            return _bridge_check["error"]
        _bridge_check["error"] = None
        _bridge_check["done"] = True
        return None

    if "Unknown function" in str(result.get("error", "")):
        _bridge_check["error"] = {
            "ok": False,
            "error": f"Bridge script is out of date (pre-{MIN_BRIDGE_VERSION}, cannot report its version)",
            "hint": _STALE_BRIDGE_HINT,
        }
        return _bridge_check["error"]

    return None


async def reload_running_bridge(probe_timeout: float = 2.0, settle_seconds: float = 4.0) -> dict:
    """Ask a running, reload-capable bridge to load its script file again.

    Returns {"state": ...} with one of: "not_running", "cannot_reload", "failed",
    "reloaded", "unchanged", plus "version", "previous", "path" and "error" where known.
    """
    probe = await dispatch("GetBridgeVersion", [], timeout=probe_timeout)
    if not probe.get("ok"):
        return {"state": "not_running", "error": probe.get("error")}
    previous = str(probe.get("version") or "")
    if not probe.get("can_reload"):
        return {"state": "cannot_reload", "version": previous}
    request = await dispatch("ReloadBridge", [], timeout=probe_timeout)
    if not request.get("ok"):
        return {"state": "failed", "version": previous, "error": request.get("error")}
    deadline = time.monotonic() + settle_seconds
    current = {}
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        current = await dispatch("GetBridgeVersion", [], timeout=probe_timeout)
        if current.get("ok"):
            break
    if not current.get("ok"):
        return {"state": "failed", "version": previous, "path": request.get("path"),
                "error": "the bridge did not answer after reloading"}
    version = str(current.get("version") or "")
    return {"state": "reloaded" if version != previous else "unchanged", "version": version,
            "previous": previous, "path": request.get("path")}


async def reaper_call(func: str, *args, timeout: float = None) -> dict:
    """
    Call a REAPER function via the bridge's file mailbox.

    `timeout` overrides the deadline for this call only (issue #11). Keyword-only, so
    every existing positional call site keeps passing REAPER arguments and cannot
    accidentally donate one to the deadline.
    """
    args_list = list(args)

    if func != "GetBridgeVersion":
        stale = await ensure_bridge_current()
        if stale:
            return stale

    return await dispatch(func, args_list, timeout=timeout)


async def reaper_batch(*calls, timeout: float = None) -> dict:
    """
    Run several bridge calls in one request, stopping at the first that fails.

    Each call is a tuple of (func, *args). The bridge runs them in one pass, so an edit
    made of several calls is a single step in REAPER's undo history. Answers
    {ok, results: [one response per call run], failed_at, error}.
    """
    stale = await ensure_bridge_current()
    if stale:
        return stale
    payload = [{"func": func, "args": list(args)} for func, *args in calls]
    return await reaper_call_file("batch", [], timeout=timeout, calls=payload)


# --- TRACK OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_count() -> dict:
    """Get the total number of tracks in the current REAPER project (excluding master track)."""
    return await reaper_call("CountTracks", 0)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track(track_index: int) -> dict:
    """
    Get information about a track.

    Returns:
        Object with 'info': guid, name, volume, volume_db, pan, muted, soloed,
        has_midi, has_audio, fx_names, role, channels, folder_depth (how many
        folders it sits inside, 0 at the top), is_folder (it starts a folder),
        parent_index (the folder track it sits directly in, only when it has one),
        and hidden_in (["arrange"], ["mixer"] or both) only for a hidden track.
    """
    return await reaper_call("GetTrackInfo", track_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_all_tracks() -> dict:
    """Get information about all tracks in the project, in get_track's shape plus index."""
    return await reaper_call("GetAllTracksInfo")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_master_track() -> dict:
    """Get information about the master track."""
    return await reaper_call("GetTrackInfo", -1)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def insert_track(index: Optional[int] = None, name: str = "") -> dict:
    """
    Insert a new track at the specified index.

    Args:
        index: Position to insert track (0-based). If not specified, adds at end.
        name: Optional name for the new track.

    Returns:
        Info about the created track.
    """
    if index is None:
        count_result = await reaper_call("CountTracks", 0)
        index = count_result.get("ret", 0)

    calls = [("InsertTrackAtIndex", index, True)]
    if name:
        calls.append(("GetSetMediaTrackInfo_String", index, "P_NAME", name, True))
    batch = await reaper_batch(*calls)
    if not batch.get("ok"):
        return {"ok": False, "error": batch.get("error", "unknown error")}
    return batch["results"][0]


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def create_click_track(start: float = 0.0, end: Optional[float] = None, name: str = "Click") -> dict:
    """
    Add a click track at the end of the track list. It holds REAPER's click source, which follows the tempo map and time signature changes and accents each downbeat.

    Args:
        start: Start in seconds.
        end: End in seconds (default: the end of the project).
        name: Track name.

    Returns:
        track_index, item_index, start, end.
    """
    return await reaper_call("CreateClickTrack", start, -1 if end is None else end, name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_track(track_index: int) -> dict:
    """
    Delete a track.

    Args:
        track_index: Track index to delete (0-based). Cannot delete master track (-1).
    """
    if track_index == -1:
        return {"ok": False, "error": "Cannot delete master track"}
    return await reaper_call("DeleteTrack", track_index, timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_name(track_index: int, name: str) -> dict:
    """
    Set the name of a track.

    Args:
        name: New name for the track.
    """
    return await reaper_call("GetSetMediaTrackInfo_String", track_index, "P_NAME", name, True)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_volume(track_index: int, volume_db: float) -> dict:
    """
    Set the volume of a track in decibels.

    Args:
        volume_db: Volume in dB (0 = unity gain, -inf to +12 typical range).
    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "D_VOL", db_to_linear(volume_db))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_pan(track_index: int, pan: float) -> dict:
    """
    Set the pan position of a track.

    Args:
        pan: Pan position from -1.0 (full left) to 1.0 (full right). 0 = center.
    """
    pan = max(-1.0, min(1.0, pan))
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "D_PAN", pan)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_mute(track_index: int, mute: bool) -> dict:
    """
    Set the mute state of a track.

    Args:
        mute: True to mute, False to unmute.
    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "B_MUTE", 1 if mute else 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_solo(track_index: int, solo: bool) -> dict:
    """
    Set the solo state of a track.

    Args:
        solo: True to solo, False to unsolo.
    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_SOLO", 1 if solo else 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def move_tracks(track_indices: List[int], before_index: int, into_folder: bool = False) -> dict:
    """
    Move tracks, in their current order, to just above before_index. A folder moves with its children.

    Args:
        before_index: Counted before the move; the track count moves them to the end.
        into_folder: Make them children of the track above the destination.

    Returns:
        tracks: [{from, to}], each listed track's index before and after.
    """
    if not track_indices:
        return {"ok": False, "error": "track_indices must list at least one track"}
    err = _validate_indices(before_index=before_index,
                            **{f"track_indices[{n}]": i for n, i in enumerate(track_indices)})
    if err:
        return err
    return await reaper_call("MoveTracks", list(track_indices), before_index, bool(into_folder))


def _display_flag(value: Optional[bool]) -> int:
    return -1 if value is None else int(bool(value))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_track_display(track_indices: List[int], show_in_arrange: Optional[bool] = None,
                            show_in_mixer: Optional[bool] = None, height: Optional[int] = None) -> dict:
    """
    Show or hide tracks in the arrange view and the mixer, and set track height. Settings left out stay as they are.

    Args:
        height: Pixels; 0 returns to REAPER's default. REAPER draws no track below its minimum height.

    Returns:
        tracks: [{index, hidden_in}], hidden_in only for a hidden track.
    """
    if not track_indices:
        return {"ok": False, "error": "track_indices must list at least one track"}
    if show_in_arrange is None and show_in_mixer is None and height is None:
        return {"ok": False, "error": "Nothing to change: give show_in_arrange, show_in_mixer or height"}
    if height is not None and height < 0:
        return {"ok": False, "error": f"height must be >= 0 (got {height})"}
    return await reaper_call("SetTrackDisplay", list(track_indices), _display_flag(show_in_arrange),
                             _display_flag(show_in_mixer), -1 if height is None else height)


# --- FX OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_count(track_index: int) -> dict:
    """
    Get the number of FX plugins on a track.

    Returns:
        Object with 'ret' field containing count.
    """
    return await reaper_call("TrackFX_GetCount", track_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_list(track_index: int) -> dict:
    """
    Get list of all FX plugins on a track.

    Returns:
        Object with 'fx' array, one entry per FX with index, name, enabled and offline,
        plus fx_count. 'enabled' is False when the FX is bypassed, and 'oversampling' is
        its level when on. chain_bypassed: only when the track's whole FX chain is switched off, so
        none of its plugins run. Normal FX chain only, not input/record FX or master monitoring FX.
    """
    return await reaper_call("GetTrackFXList", track_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def track_fx_add_by_name(track_index: int, fx_name: str, position: int = -1) -> dict:
    """
    Add an FX plugin to a track by name. It starts at the plugin's factory settings, not a default preset the user saved in REAPER.

    Args:
        fx_name: Name of the FX plugin to add (e.g., "ReaEQ", "ReaComp", "ReaLimit").
                 Use the exact plugin name as it appears in REAPER's FX browser.
        position: Optional insertion position (0-based) in the FX chain.
                  Default -1 adds at the end; 0 inserts at the beginning.

    Returns:
        Object with fx_index, the new plugin's index in the chain; ok is false if no plugin has that name.
    """
    instantiate = -1 if position < 0 else (-1000 - position)
    result = await _load_fx(("TrackFX_GetCount", track_index),
                            ("TrackFX_AddByName", track_index, fx_name, False, instantiate, True),
                            None if position < 0 else position)
    return _with_fx_index(result, fx_name)


def _with_fx_index(result: dict, fx_name: str) -> dict:
    if not result.get("ok"):
        return result
    index = result.get("ret")
    if not isinstance(index, (int, float)) or index < 0:
        return {**result, "ok": False,
                "error": f"No plugin named '{fx_name}' was found, so nothing was added. Use the name as REAPER's "
                         "FX browser shows it, for example 'VST3: Amped - Roots (ML Sound Lab)'; "
                         "list_installed_fx lists them."}
    return {**result, "fx_index": int(index)}


def _timed_out(result: dict) -> bool:
    return not result.get("ok") and "timed out after" in str(result.get("error", ""))


async def _load_fx(count_call: tuple, load_call: tuple, position: Optional[int]) -> dict:
    before = await reaper_call(*count_call)
    result = await reaper_call(*load_call, timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))
    if not _timed_out(result) or not before.get("ok"):
        return result
    after = await reaper_call(*count_call, timeout=RENDER_TIMEOUT)
    if not after.get("ok") or after.get("ret", 0) != before.get("ret", 0) + 1:
        return result
    index = before.get("ret", 0) if position is None else min(position, before.get("ret", 0))
    return {
        "ok": True,
        "ret": index,
        "note": f"The plugin took longer than {max(FILE_TIMEOUT, FX_LOAD_TIMEOUT):g}s to load, "
                "but it is in the FX chain now. Set REAPER_FX_LOAD_TIMEOUT to wait longer.",
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def track_fx_move(track_index: int, fx_index: int, new_position: int) -> dict:
    """
    Move an FX plugin to a new position within the same track's FX chain.

    Args:
        fx_index: Current FX index (0-based) in the FX chain.
        new_position: Target position (0-based). 0 = beginning of the chain.
    """
    err = _validate_indices(fx_index=fx_index, new_position=new_position)
    if err:
        return err
    return await reaper_call(
        "TrackFX_CopyToTrack", track_index, fx_index, track_index, new_position, True
    )


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=False))
async def track_fx_copy_to_track(
    src_track_index: int,
    fx_index: int,
    dest_track_index: int,
    position: int = -1,
    move: bool = False,
) -> dict:
    """
    Copy an FX with all its settings to another track. position -1 appends; move=True
    removes it from the source.
    """
    for name, value in (("src_track_index", src_track_index),
                        ("dest_track_index", dest_track_index)):
        if value < -1:
            return {"ok": False, "error": f"{name} must be >= -1 (got {value})"}
    err = _validate_indices(fx_index=fx_index)
    if err:
        return err
    if move and src_track_index == dest_track_index:
        return {"ok": False, "error": "move=True needs a different destination track; "
                                      "use track_fx_move to reorder within a track"}

    src_count = await reaper_call("TrackFX_GetCount", src_track_index)
    if not src_count.get("ok"):
        return src_count
    if fx_index >= src_count.get("ret", 0):
        return {"ok": False, "error": f"fx_index {fx_index} is out of range: source track "
                                      f"{src_track_index} has {src_count.get('ret', 0)} FX"}

    dest_count = await reaper_call("TrackFX_GetCount", dest_track_index)
    if not dest_count.get("ok"):
        return dest_count
    n = dest_count.get("ret", 0)
    dest_fx = n if position < 0 or position > n else position

    result = await reaper_call(
        "TrackFX_CopyToTrack", src_track_index, fx_index, dest_track_index, dest_fx, move,
        timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT),
    )
    if result.get("ok"):
        result["dest_fx_index"] = dest_fx
    return result


def _rpp_tokens(line: str) -> list:
    """Split one .RPP line into tokens; REAPER quotes with double quotes, single quotes or backticks."""
    tokens, i, n = [], 0, len(line)
    while i < n:
        if line[i].isspace():
            i += 1
        elif line[i] in "\"'`":
            end = line.find(line[i], i + 1)
            end = n if end < 0 else end
            tokens.append(line[i + 1:end])
            i = end + 1
        else:
            end = i
            while end < n and not line[end].isspace():
                end += 1
            tokens.append(line[i:end])
            i = end
    return tokens


def parse_rpp_fx(text: str) -> list:
    """Read each track's FX chain out of a saved .RPP project.

    Returns [{"index", "name", "fx": [{"name", "block", "oversampling"}]}], with index -1 for the master.
    "block" is the FX's own lines (BYPASS through WAK), ready for InsertFXFromChunk. Its
    FXID is dropped so REAPER assigns a new one, and its automation envelopes (PARMENV)
    are dropped because their points belong to the other project's timeline.
    """
    tracks, stack, chain_owner, chain_depth = [], [], None, 0
    oversample = 0
    master = {"index": -1, "name": "MASTER", "fx": []}
    entry, skip_depth = None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        opens = line.startswith("<")
        closes = line == ">"
        depth = len(stack)
        if chain_owner is not None and depth >= chain_depth:
            if skip_depth is not None:
                if opens:
                    stack.append("")
                elif closes:
                    stack.pop()
                    if len(stack) == skip_depth:
                        skip_depth = None
                continue
            if depth == chain_depth and not closes:
                head = _rpp_tokens(line)[0] if line else ""
                if head == "NEXT_FX_OVERSAMPLE":
                    level = _rpp_tokens(line)[1:]
                    oversample = int(level[0]) if level and level[0].isdigit() else 0
                    continue
                if head == "BYPASS":
                    entry = {"name": "", "lines": [], "oversampling": oversample}
                    oversample = 0
                if entry is not None:
                    if head == "<PARMENV":
                        skip_depth = depth
                        stack.append("PARMENV")
                        continue
                    if head != "FXID":
                        entry["lines"].append(line)
                    if opens and not entry["name"]:
                        toks = _rpp_tokens(line)
                        entry["name"] = toks[1] if len(toks) > 1 else toks[0][1:]
                    if head == "WAK":
                        chain_owner["fx"].append(
                            {"name": entry["name"], "block": "\n".join(entry["lines"]) + "\n",
                             "oversampling": entry["oversampling"]})
                        entry = None
            elif entry is not None:
                entry["lines"].append(line)
        if opens:
            tag = line[1:].split(None, 1)[0] if len(line) > 1 else ""
            stack.append(tag)
            if tag == "TRACK" and len(stack) == 2:
                tracks.append({"index": len(tracks), "name": "", "fx": []})
            elif tag == "FXCHAIN" and stack[-2:-1] == ["TRACK"] and len(stack) == 3:
                chain_owner, chain_depth = tracks[-1], len(stack)
            elif tag == "MASTERFXLIST" and len(stack) == 2:
                chain_owner, chain_depth = master, len(stack)
        elif closes:
            if chain_owner is not None and len(stack) == chain_depth:
                chain_owner, entry = None, None
            if stack:
                stack.pop()
        elif len(stack) == 2 and stack[-1] == "TRACK" and line.startswith("NAME"):
            toks = _rpp_tokens(line)
            tracks[-1]["name"] = toks[1] if len(toks) > 1 else ""
    return ([master] if master["fx"] else []) + tracks


def _read_rpp_fx(rpp_path: str):
    path = Path(rpp_path).expanduser()
    if path.suffix.lower() != ".rpp" or not path.is_file():
        return None, {"ok": False, "error": f"Not a .RPP project file: {path}"}
    return parse_rpp_fx(path.read_text(encoding="utf-8", errors="replace")), None


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_project_file_fx(rpp_path: str) -> dict:
    """List each track's FX in a saved .RPP project, for import_fx_from_project."""
    tracks, err = _read_rpp_fx(rpp_path)
    if err:
        return err
    return {"ok": True, "tracks": [
        {"index": t["index"], "name": t["name"], "fx": [f["name"] for f in t["fx"]]}
        for t in tracks if t["fx"]
    ]}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=False))
async def import_fx_from_project(
    rpp_path: str,
    src_track_index: int,
    fx_index: int,
    dest_track_index: int,
    position: int = -1,
) -> dict:
    """Copy an FX with its settings and oversampling from a saved .RPP into the open project.
    fx_index -1: whole chain. position -1 appends."""
    if dest_track_index < -1:
        return {"ok": False, "error": f"dest_track_index must be >= -1 (got {dest_track_index})"}
    tracks, err = _read_rpp_fx(rpp_path)
    if err:
        return err
    src = next((t for t in tracks if t["index"] == src_track_index), None)
    have = len(src["fx"]) if src else 0
    if fx_index == -1 and have:
        chosen = src["fx"]
    elif 0 <= fx_index < have:
        chosen = [src["fx"][fx_index]]
    else:
        return {"ok": False, "error": f"No FX {fx_index} on track {src_track_index} of that "
                                      f"project (it has {have}); see get_project_file_fx"}
    timeout = max(FILE_TIMEOUT, FX_LOAD_TIMEOUT * len(chosen))
    if len(chosen) == 1:
        result = await reaper_call("InsertFXFromChunk", dest_track_index, position,
                                   chosen[0]["block"], chosen[0]["oversampling"], timeout=timeout)
        results = [result]
    else:
        result = await reaper_batch(*[
            ("InsertFXFromChunk", dest_track_index, position + i if position >= 0 else -1, fx["block"],
             fx["oversampling"])
            for i, fx in enumerate(chosen)
        ], timeout=timeout)
        results = result.get("results", [])
    if len(chosen) == 1:
        if result.get("ok"):
            result["fx_name"] = chosen[0]["name"]
        return result
    imported = [{"fx_name": fx["name"], "dest_fx_index": r.get("dest_fx_index"),
                 **({"oversampling": r["oversampling"]} if r.get("oversampling") else {})}
                for fx, r in zip(chosen, results) if r.get("ok")]
    out = {"ok": bool(result.get("ok")), "imported": imported}
    if not result.get("ok"):
        out["error"] = (f"Stopped at {chosen[len(imported)]['name']}: {result.get('error')}. "
                        f"{len(imported)} FX before it were imported.")
    return out


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def track_fx_delete(track_index: int, fx_index: int) -> dict:
    """
    Remove an FX plugin from a track.

    """
    return await reaper_call("TrackFX_Delete", track_index, fx_index, timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_name(track_index: int, fx_index: int) -> dict:
    """
    Get the name of an FX plugin.

    """
    return await reaper_call("TrackFX_GetFXName", track_index, fx_index, "")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_enabled(track_index: int, fx_index: int) -> dict:
    """
    Get the enabled state of an FX plugin.

    Returns:
        Object with 'ret' field (boolean).
    """
    return await reaper_call("TrackFX_GetEnabled", track_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def track_fx_set_enabled(track_index: int, fx_index: int, enabled: bool) -> dict:
    """
    Enable or disable an FX plugin, or with fx_index -1 the track's whole FX chain.

    Args:
        enabled: True to enable, False to bypass.
    """
    if fx_index == -1:
        return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_FXEN", 1 if enabled else 0)
    return await reaper_call("TrackFX_SetEnabled", track_index, fx_index, enabled)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def track_fx_set_offline(track_index: int, fx_index: int, offline: bool = True) -> dict:
    """
    Take an FX plugin offline, or bring it back. Offline it keeps its place and settings but is
    unloaded, which frees its memory and CPU: use it on a drum sampler once its outputs are rendered.
    """
    if track_index < -1 or fx_index < 0:
        return {"ok": False, "error": f"track_index must be >= -1 and fx_index >= 0 (got {track_index}, {fx_index})"}
    result = await reaper_call("TrackFX_SetOffline", track_index, fx_index, offline,
                               timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))
    if not result.get("ok"):
        return result
    listed = await reaper_call("GetTrackFXList", track_index)
    fx = next((f for f in listed.get("fx") or [] if f.get("index") == fx_index), None)
    if fx is None or bool(fx.get("offline")) != offline:
        return {"ok": False, "error": f"No plugin {fx_index} on that track" if fx is None else
                f"REAPER kept {fx.get('name')} {'online' if offline else 'offline'}"}
    return {"ok": True, "fx_name": fx.get("name"), "offline": offline}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def track_fx_set_oversampling(track_index: int, fx_index: int, level: int) -> dict:
    """
    Set an FX plugin's oversampling. It reduces aliasing, and helps a limiter hold true peaks
    near its ceiling.

    Args:
        level: 0 = off, 1 = about 96 kHz, 2 = 192 kHz, 3 = 384 kHz, 4 = 768 kHz. Each step uses
            more CPU. During playback, it takes effect at the next stop and start.
    """
    if not 0 <= level <= FX_OVERSAMPLING_MAX:
        return {"ok": False, "error": f"level must be 0 to {FX_OVERSAMPLING_MAX} (got {level})"}
    return await reaper_call("SetFXOversampling", track_index, fx_index, level)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_num_params(track_index: int, fx_index: int) -> dict:
    """
    Get the number of parameters for an FX plugin.

    """
    return await reaper_call("TrackFX_GetNumParams", track_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_param_name(track_index: int, fx_index: int, param_index: int) -> dict:
    """
    Get the name of an FX parameter.

    """
    return await reaper_call("TrackFX_GetParamName", track_index, fx_index, param_index, "")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def track_fx_get_param(track_index: int, fx_index: int, param_index: int) -> dict:
    """
    Get a specific parameter value of an FX plugin.

    Returns:
        Object with value, min, max for the parameter.
    """
    return await reaper_call("TrackFX_GetParam", track_index, fx_index, param_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def track_fx_set_param(track_index: int, fx_index: int, param_index: int, value: float) -> dict:
    """
    Set a parameter value on an FX plugin.

    Args:
        value: New value for the parameter (typically normalized 0-1, check min/max).
    """
    return await reaper_call("TrackFX_SetParam", track_index, fx_index, param_index, value)



@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_count(track_index: int, item_index: int, take_index: int) -> dict:
    """
    Get the number of FX plugins on a take.

    Returns:
        Object with 'ret' field containing the FX count.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index, take_index=take_index)
    if err:
        return err
    return await reaper_call("TakeFX_GetCount", track_index, item_index, take_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_list(track_index: int, item_index: int, take_index: int) -> dict:
    """
    Get a list of all FX plugins on a take.

    Returns:
        Object with 'fx' array, each entry having index, name, and enabled state.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index, take_index=take_index)
    if err:
        return err
    return await reaper_call("TakeFX_GetList", track_index, item_index, take_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def take_fx_add_by_name(
    track_index: int, item_index: int, take_index: int, fx_name: str
) -> dict:
    """
    Add an FX plugin to a take by name. It starts at the plugin's factory settings, not a default preset the user saved in REAPER.

    Args:
        fx_name: Name of the FX plugin to add (e.g., "ReaEQ", "ReaComp"). Use the exact
                 plugin name as it appears in REAPER's FX browser.

    Returns:
        Object with fx_index, the new plugin's index in the take's chain; ok is false if no plugin has that name.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index, take_index=take_index)
    if err:
        return err
    result = await _load_fx(("TakeFX_GetCount", track_index, item_index, take_index),
                            ("TakeFX_AddByName", track_index, item_index, take_index, fx_name, True), None)
    return _with_fx_index(result, fx_name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def take_fx_delete(
    track_index: int, item_index: int, take_index: int, fx_index: int
) -> dict:
    """
    Remove an FX plugin from a take.

    Args:
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index, fx_index=fx_index
    )
    if err:
        return err
    return await reaper_call("TakeFX_Delete", track_index, item_index, take_index, fx_index,
                             timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_name(
    track_index: int, item_index: int, take_index: int, fx_index: int
) -> dict:
    """
    Get the name of an FX plugin on a take.

    Args:
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index, fx_index=fx_index
    )
    if err:
        return err
    return await reaper_call("TakeFX_GetFXName", track_index, item_index, take_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_enabled(
    track_index: int, item_index: int, take_index: int, fx_index: int
) -> dict:
    """
    Get the enabled (not bypassed) state of an FX plugin on a take.

    Args:

    Returns:
        Object with 'ret' field (boolean).
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index, fx_index=fx_index
    )
    if err:
        return err
    return await reaper_call("TakeFX_GetEnabled", track_index, item_index, take_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def take_fx_set_enabled(
    track_index: int, item_index: int, take_index: int, fx_index: int, enabled: bool
) -> dict:
    """
    Enable or bypass an FX plugin on a take.

    Args:
        enabled: True to enable, False to bypass.
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index, fx_index=fx_index
    )
    if err:
        return err
    return await reaper_call(
        "TakeFX_SetEnabled", track_index, item_index, take_index, fx_index, enabled
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_num_params(
    track_index: int, item_index: int, take_index: int, fx_index: int
) -> dict:
    """
    Get the number of parameters for an FX plugin on a take.

    Args:
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index, fx_index=fx_index
    )
    if err:
        return err
    return await reaper_call("TakeFX_GetNumParams", track_index, item_index, take_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_param_name(
    track_index: int, item_index: int, take_index: int, fx_index: int, param_index: int
) -> dict:
    """
    Get the name of a parameter on a take's FX plugin.

    Args:
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index,
        fx_index=fx_index, param_index=param_index,
    )
    if err:
        return err
    return await reaper_call(
        "TakeFX_GetParamName", track_index, item_index, take_index, fx_index, param_index
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def take_fx_get_param(
    track_index: int, item_index: int, take_index: int, fx_index: int, param_index: int
) -> dict:
    """
    Get a parameter value on a take's FX plugin.

    Args:

    Returns:
        Object with 'value', 'min', and 'max' for the parameter.
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index,
        fx_index=fx_index, param_index=param_index,
    )
    if err:
        return err
    return await reaper_call(
        "TakeFX_GetParam", track_index, item_index, take_index, fx_index, param_index
    )


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def take_fx_set_param(
    track_index: int, item_index: int, take_index: int,
    fx_index: int, param_index: int, value: float,
) -> dict:
    """
    Set a parameter value on a take's FX plugin.

    Args:
        value: New value (typically normalized 0-1; check min/max via take_fx_get_param).
    """
    err = _validate_indices(
        track_index=track_index, item_index=item_index, take_index=take_index,
        fx_index=fx_index, param_index=param_index,
    )
    if err:
        return err
    return await reaper_call(
        "TakeFX_SetParam", track_index, item_index, take_index, fx_index, param_index, value
    )



@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_takes(track_index: int, item_index: int) -> dict:
    """
    List all takes of a media item.

    Returns:
        Object with 'takes' array (each entry: index, name, is_active) and 'ret' = take count.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index)
    if err:
        return err
    return await reaper_call("GetTakes", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_active_take(track_index: int, item_index: int) -> dict:
    """
    Get the index of the active take of a media item.

    Returns:
        Object with 'ret' = active take index (-1 if the item has no active take).
    """
    err = _validate_indices(track_index=track_index, item_index=item_index)
    if err:
        return err
    return await reaper_call("GetActiveTakeIndex", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_active_take(track_index: int, item_index: int, take_index: int) -> dict:
    """
    Set the active take of a media item (which take plays).

    Args:
    """
    err = _validate_indices(track_index=track_index, item_index=item_index, take_index=take_index)
    if err:
        return err
    return await reaper_call("SetActiveTakeByIndex", track_index, item_index, take_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_take_name(track_index: int, item_index: int, name: str, take_index: Optional[int] = None) -> dict:
    """
    Rename a take, the active one when take_index is left out. An item shows its active take's name.

    Returns:
        take_index, name.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index,
                            **({} if take_index is None else {"take_index": take_index}))
    if err:
        return err
    return await reaper_call("SetTakeName", track_index, item_index,
                             -1 if take_index is None else take_index, name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def explode_takes(track_index: int, item_index: int) -> dict:
    """
    Explode all takes of a media item in place (each take becomes its own overlapping item).

    """
    err = _validate_indices(track_index=track_index, item_index=item_index)
    if err:
        return err
    return await reaper_call("ExplodeTakes", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def crop_to_active_take(track_index: int, item_index: int) -> dict:
    """
    Crop a media item to its active take, discarding all other takes.

    """
    err = _validate_indices(track_index=track_index, item_index=item_index)
    if err:
        return err
    return await reaper_call("CropToActiveTake", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_take(track_index: int, item_index: int, take_index: int) -> dict:
    """
    Delete a specific take from a media item.

    Args:
        take_index: Take index to delete (0-based). The take is activated first, then removed.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index, take_index=take_index)
    if err:
        return err
    return await reaper_call("DeleteTakeByIndex", track_index, item_index, take_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def select_comp_lane(track_index: int, lane_index: int) -> dict:
    """
    Make a fixed lane play exclusively on a track (REAPER 7 lane-based comping).

    The track must be in fixed-lane mode (right-click track -> Track lanes). Returns a clear
    error if it is not, or if the lane index is out of range.

    Args:
        lane_index: Fixed lane index to play exclusively (0-based).
    """
    err = _validate_indices(track_index=track_index, lane_index=lane_index)
    if err:
        return err
    return await reaper_call("SelectCompLane", track_index, lane_index)


# --- ROUTING OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def create_send(src_track: int, dest_track: int) -> dict:
    """
    Create a send from one track to another.

    Args:
        src_track: Source track index (0-based).
        dest_track: Destination track index (0-based).

    Returns:
        Object with send_index. REAPER numbers a track's sends in the order of their
        destination tracks, so a new send can renumber the track's other sends.
    """
    return await reaper_call("CreateTrackSend", src_track, dest_track)


def _no_send(track_index: int, send_index: int) -> str:
    return f"Track {track_index} has no send with index {send_index}"


async def _set_send(track_index: int, send_index: int, key: str, value: float) -> dict:
    return _explain_failure(await reaper_call("SetTrackSendInfo_Value", track_index, 0, send_index, key, value),
                            _no_send(track_index, send_index))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_send(track_index: int, send_index: int) -> dict:
    """
    Delete a send from a track.

    Args:
        track_index: Source track index (0-based).
        send_index: Send index (0-based) to delete.
    """
    return _explain_failure(await reaper_call("RemoveTrackSend", track_index, 0, send_index),
                            _no_send(track_index, send_index))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_send_volume(track_index: int, send_index: int, volume_db: float) -> dict:
    """
    Set the volume of a track send.

    Args:
        track_index: Source track index (0-based).
        volume_db: Send volume in dB.
    """
    return await _set_send(track_index, send_index, "D_VOL", db_to_linear(volume_db))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_num_sends(track_index: int) -> dict:
    """
    Get the number of sends from a track.

    """
    return await reaper_call("GetTrackNumSends", track_index, 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_send_dest_channels(track_index: int, send_index: int, dest_chan: int) -> dict:
    """
    Set the destination channels for a send (used for sidechain routing).

    Args:
        track_index: Source track index (0-based).
        dest_chan: Destination channel pair (0=1-2 main, 2=3-4 sidechain, 4=5-6, etc.).
                   For sidechain compression, use 2 to route to channels 3-4.

    """
    return await _set_send(track_index, send_index, "I_DSTCHAN", dest_chan)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_send_source_channels(track_index: int, send_index: int, src_chan: int) -> dict:
    """
    Set the source channels for a send.

    Args:
        track_index: Source track index (0-based).
        src_chan: Source channel (-1=none, 0=stereo 1-2, 1024+n=mono from channel n).

    """
    return await _set_send(track_index, send_index, "I_SRCCHAN", src_chan)


def _bus_batch_failure(batch: dict, bus_track_index: int) -> dict:
    error = batch.get("error", "unknown error")
    failed_at = batch.get("failed_at")
    if failed_at is None or failed_at < 1:
        return {"ok": False, "error": error, "failed_at": failed_at}
    step = "naming it" if failed_at == 1 else "routing it"
    return {
        "ok": False,
        "error": f"Bus track was created at index {bus_track_index} but {step} failed: {error}",
        "bus_track_index": bus_track_index,
        "failed_at": failed_at,
    }


async def _source_problem(track_index: int) -> Optional[dict]:
    sends = await reaper_call("GetTrackNumSends", track_index, 0)
    if sends.get("ok"):
        return None
    return {"ok": False, "error": sends.get("error", "Track not found")}


REACOMP_DETECTOR_PARAM = 8
REACOMP_DETECTOR_MAIN = 0.0
REACOMP_DETECTOR_AUX = 2 / 1084


async def _create_sidechain_send(src: int, dest: int, volume_db: float, *more_calls) -> dict:
    problem = await _source_problem(src)
    if problem:
        return problem
    nchan = await reaper_call("GetMediaTrackInfo_Value", dest, "I_NCHAN")
    if not nchan.get("ok"):
        return {"ok": False, "error": nchan.get("error", "Destination track not found")}
    widen = []
    if (nchan.get("ret") or 2) < 4:
        widen = [("SetMediaTrackInfo_Value", dest, "I_NCHAN", 4)]
    batch = await reaper_batch(
        *widen,
        ("CreateTrackSend", src, dest, {"I_DSTCHAN": 2, "D_VOL": db_to_linear(volume_db)}),
        *more_calls,
    )
    if not batch.get("ok"):
        return {"ok": False, "error": batch.get("error", "unknown error"),
                "failed_at": batch.get("failed_at")}
    return {"ok": True, "send_index": batch["results"][len(widen)].get("ret")}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def setup_sidechain_send(src_track: int, dest_track: int, volume_db: float = 0.0) -> dict:
    """
    Create a sidechain send from one track to another track's FX sidechain input.

    This creates a send routed to channels 3-4 of the destination track,
    which is the standard sidechain input for compressors like ReaComp.

    Args:
        src_track: Source/trigger track index (e.g., kick drum).
        dest_track: Destination track index (e.g., bass with compressor).
        volume_db: Send volume in dB (default 0dB = unity).

    Returns:
        Object with send_index and routing info.
    """
    batch = await _create_sidechain_send(src_track, dest_track, volume_db)
    if not batch.get("ok"):
        return batch
    send_index = batch["send_index"]

    return {
        "ok": True,
        "src_track": src_track,
        "dest_track": dest_track,
        "send_index": send_index,
        "dest_channels": "3-4 (sidechain)",
        "volume_db": volume_db,
        "note": "Send created to sidechain input. Configure compressor to use aux/sidechain input."
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def configure_reacomp_sidechain(track_index: int, fx_index: int, use_sidechain: bool = True) -> dict:
    """
    Configure ReaComp to use sidechain input for detection.

    Args:
        track_index: Track index (0-based) where ReaComp is located.
        fx_index: FX index (0-based) of ReaComp in the FX chain.
        use_sidechain: True to use auxiliary input (channels 3-4), False for main input.

    Returns:
        Object with configuration status.
    """
    value = REACOMP_DETECTOR_AUX if use_sidechain else REACOMP_DETECTOR_MAIN
    result = await reaper_call("TrackFX_SetParam", track_index, fx_index, REACOMP_DETECTOR_PARAM, value)

    return {
        "ok": result.get("ok", False),
        "track_index": track_index,
        "fx_index": fx_index,
        "detector_input": "auxiliary (sidechain)" if use_sidechain else "main input",
        "note": "ReaComp now listening to " + ("sidechain input (channels 3-4)" if use_sidechain else "main input")
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def setup_sidechain_compression(
    trigger_track: int,
    target_track: int,
    compressor_fx_index: int,
    send_volume_db: float = 0.0
) -> dict:
    """
    Complete sidechain compression setup: creates send and configures compressor.

    This is the all-in-one function for setting up sidechain compression.
    It creates a send from the trigger track to the target track's sidechain input
    and configures ReaComp to listen to that sidechain.

    Args:
        trigger_track: Track that triggers compression (e.g., kick drum = track 0).
        target_track: Track to be compressed (e.g., bass = track 1).
        compressor_fx_index: Index of ReaComp in target track's FX chain.
        send_volume_db: Sidechain send volume in dB (default 0dB).

    Returns:
        Object with complete setup info.

    Example:
        For kick-triggered bass compression where:
        - Drums are on track 0
        - Bass is on track 1 with ReaComp at FX index 2
        Call: setup_sidechain_compression(0, 1, 2)
    """
    batch = await _create_sidechain_send(
        trigger_track, target_track, send_volume_db,
        ("TrackFX_SetParam", target_track, compressor_fx_index, REACOMP_DETECTOR_PARAM,
         REACOMP_DETECTOR_AUX),
    )
    if not batch.get("ok"):
        return {"ok": False, "error": "Failed to set up sidechain compression", "details": batch}
    send_index = batch["send_index"]

    return {
        "ok": True,
        "trigger_track": trigger_track,
        "target_track": target_track,
        "send_index": send_index,
        "compressor_fx_index": compressor_fx_index,
        "send_volume_db": send_volume_db,
        "routing": "Trigger -> Target channels 3-4 (sidechain)",
        "compressor": "ReaComp detector set to auxiliary input",
        "note": "Sidechain compression fully configured. Adjust compressor threshold/ratio as needed."
    }


# --- TRANSPORT OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def play() -> dict:
    """Start playback in REAPER."""
    return await reaper_call("OnPlayButton")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def stop() -> dict:
    """Stop playback in REAPER."""
    return await reaper_call("OnStopButton")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_play_state() -> dict:
    """
    Get the current playback state.

    Returns:
        Object with play state info.
    """
    return await reaper_call("GetPlayState")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_cursor_position() -> dict:
    """
    Get the edit cursor position.

    Returns:
        Object with cursor position in seconds.
    """
    return await reaper_call("GetCursorPosition")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_cursor_position(position: float) -> dict:
    """
    Set the edit cursor position.

    Args:
        position: Position in seconds from project start.
    """
    return await reaper_call("SetEditCurPos", position, True, False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_play_rate() -> dict:
    """Get the project playback rate as `rate` (1.0 is normal speed)."""
    return await reaper_call("GetPlayRate")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_play_rate(rate: float) -> dict:
    """
    Set the project playback rate, 0.25 to 4 (1.0 is normal speed).

    """
    if not math.isfinite(rate) or not 0.25 <= rate <= 4:
        return {"ok": False, "error": f"rate must be between 0.25 and 4 (got {rate})"}
    return await reaper_call("SetPlayRate", rate)


# --- PROJECT OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def save_project() -> dict:
    """Save the current REAPER project."""
    return await reaper_call("Main_SaveProject", 0, False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_project_path() -> dict:
    """Get the project path."""
    return await reaper_call("GetProjectPath", "")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_project_name() -> dict:
    """Get the project name."""
    return await reaper_call("GetProjectName", 0, "")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_tempo() -> dict:
    """Get the tempo at project start as `ret`, and every tempo marker as `tempo_markers`
    ({index, position, bar, beat, bpm, ramp, numerator and denominator where the time signature changes;
    time and linear repeat position and ramp}), the same fields add_tempo_marker returns."""
    return await reaper_call("GetTempoMap")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_time_signature() -> dict:
    """Get the project time signature."""
    return await reaper_call("GetTimeSignature")


# --- MIXING/MASTERING HELPERS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_mastering_chain() -> dict:
    """
    Add a standard mastering chain to the master track.

    Adds the following plugins in order:
    1. ReaEQ (corrective EQ)
    2. ReaComp (glue compression)
    3. ReaEQ (tonal shaping)
    4. ReaLimit (brickwall limiter)

    They start at factory settings, not the user's default presets, and change little until set.

    Returns:
        Object with added_fx, and fx_indices: each plugin's index in the master's chain, in order.
    """
    results = []
    fx_chain = ["ReaEQ", "ReaComp", "ReaEQ", "ReaLimit"]

    for fx_name in fx_chain:
        result = _with_fx_index(await reaper_call("TrackFX_AddByName", -1, fx_name, False, -1, True), fx_name)
        if not result.get("ok"):
            return result
        results.append(result)

    return {
        "ok": True,
        "track": "master",
        "added_fx": results,
        "fx_indices": [r["fx_index"] for r in results],
        "chain": fx_chain,
        "note": "Adjust parameters as needed. For streaming, set ReaLimit's ceiling to about -1 dB so true peaks stay "
                "at or under -1 dBTP, the level most streaming services ask for; measure_loudness reports true peak. "
                "Without oversampling, true peaks can pass ReaLimit's ceiling by more than 1 dB; "
                "track_fx_set_oversampling on ReaLimit brings them down."
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_parallel_compression(track_index: int, blend_db: float = -6.0) -> dict:
    """
    Set up New York style parallel compression for a track.

    Creates a new bus track with ReaComp at factory settings, fed by a send from the source track.

    Args:
        track_index: Source track index (0-based).
        blend_db: Send level in dB for the compressed signal (default -6dB).

    Returns:
        Object with bus_track_index, send_index, and compressor_fx_index.
    """
    count_result = await reaper_call("CountTracks", 0)
    new_track_index = count_result.get("ret", 0)
    problem = await _source_problem(track_index)
    if problem:
        return problem

    batch = await reaper_batch(
        ("InsertTrackAtIndex", new_track_index, True),
        ("GetSetMediaTrackInfo_String", new_track_index, "P_NAME", "Parallel Comp Bus", True),
        ("CreateTrackSend", track_index, new_track_index, {"D_VOL": db_to_linear(blend_db)}),
        ("TrackFX_AddByName", new_track_index, "ReaComp", False, -1, True),
    )
    if not batch.get("ok"):
        return _bus_batch_failure(batch, new_track_index)
    results = batch["results"]

    return {
        "ok": True,
        "source_track": track_index,
        "bus_track_index": new_track_index,
        "send_index": results[2].get("ret"),
        "compressor_fx_index": results[3].get("ret"),
        "blend_db": blend_db,
        "note": "Configure compressor for heavy compression. Adjust send level to taste."
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def create_bus(name: str, source_track_indices: list[int], keep_direct: bool = False) -> dict:
    """
    Create a submix/stem bus and route specified tracks to it. Each source's master/parent send is
    turned off, so it plays only through the bus.

    Args:
        name: Name for the bus track.
        source_track_indices: List of track indices to route to this bus.
        keep_direct: True leaves the sources' master/parent sends as they are, for a parallel bus.

    Returns:
        Object with bus_track_index and routing info.
    """
    count_result = await reaper_call("CountTracks", 0)
    new_track_index = count_result.get("ret", 0)

    batch = await reaper_batch(
        ("InsertTrackAtIndex", new_track_index, True),
        ("GetSetMediaTrackInfo_String", new_track_index, "P_NAME", name, True),
        *[("CreateTrackSend", src_idx, new_track_index) for src_idx in source_track_indices],
        *[("SetMediaTrackInfo_Value", src_idx, "B_MAINSEND", 0)
          for src_idx in source_track_indices if not keep_direct],
    )
    if not batch.get("ok"):
        return _bus_batch_failure(batch, new_track_index)

    sends_created = [
        {"source_track": src_idx, "send_index": result.get("ret")}
        for src_idx, result in zip(source_track_indices, batch["results"][2:])
    ]

    return {
        "ok": True,
        "bus_track_index": new_track_index,
        "bus_name": name,
        "sends": sends_created,
        "sources_play_direct": keep_direct,
        "note": f"Created bus '{name}' with {len(sends_created)} sends. "
                + ("The sources also keep their own master/parent sends." if keep_direct
                   else "The sources now play only through the bus.")
    }


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_eq(track_index: int) -> dict:
    """
    Add ReaEQ to a track. It starts at factory settings, not a default preset the user saved in REAPER.

    Returns:
        Object with fx_index.
    """
    return _with_fx_index(await reaper_call("TrackFX_AddByName", track_index, "ReaEQ", False, -1, True), "ReaEQ")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_compressor(track_index: int) -> dict:
    """
    Add ReaComp to a track. It starts at factory settings, not a default preset the user saved in REAPER.

    Returns:
        Object with fx_index.
    """
    return _with_fx_index(await reaper_call("TrackFX_AddByName", track_index, "ReaComp", False, -1, True), "ReaComp")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_limiter(track_index: int) -> dict:
    """
    Add ReaLimit (brickwall limiter) to a track. It starts at factory settings, not a default preset the user saved in REAPER.

    Returns:
        Object with fx_index.
    """
    return _with_fx_index(await reaper_call("TrackFX_AddByName", track_index, "ReaLimit", False, -1, True), "ReaLimit")


# --- MIDI OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def create_midi_item(track_index: int, position: float, length: float) -> dict:
    """
    Create an empty MIDI item on a track.

    Args:
        position: Start position in seconds.
        length: Length in seconds.

    Returns:
        Object with item info including the new item_index.
    """
    return await reaper_call("CreateMIDIItem", track_index, position, position + length)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_midi_item(track_index: int, item_index: int) -> dict:
    """
    Get information about a MIDI item.

    Returns:
        Object with item info including position, length, note count.
    """
    return await reaper_call("GetMIDIItemInfo", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_midi_note(
    track_index: int,
    item_index: int,
    pitch: int,
    velocity: int,
    start_beat: float,
    length_beats: float,
    channel: int = 0
) -> dict:
    """
    Add a MIDI note to an item using musical timing (beats).

    Args:
        pitch: MIDI note number (0-127, 60 = middle C).
        velocity: Note velocity (1-127).
        start_beat: Start position in beats from the item start (0 = first beat).
        length_beats: Note length in beats (0.25 = sixteenth, 0.5 = eighth, 1.0 = quarter).

    Example:
        Four-on-the-floor kick: add_midi_note(0, 0, 36, 110, start_beat=0, length_beats=0.25)
        then start_beat=1, 2, 3.
    """
    return await reaper_call(
        "InsertMIDINoteBeats", track_index, item_index, pitch, start_beat, length_beats,
        velocity, channel
    )


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_midi_notes_batch(
    track_index: int,
    item_index: int,
    notes: list
) -> dict:
    """
    Add multiple MIDI notes to an item in one call, using musical timing (beats).

    Args:
        notes: List of note dicts with keys: pitch, velocity, start_beat, length_beats,
               channel (optional).

    Returns:
        Object with count of notes added.
    """
    calls = []
    for note in notes:
        calls.append((
            "InsertMIDINoteBeats",
            track_index,
            item_index,
            note.get("pitch", 60),
            note.get("start_beat", 0),
            note.get("length_beats", 1.0),
            note.get("velocity", 100),
            note.get("channel", 0)
        ))
    if not calls:
        return {"ok": True, "notes_added": 0, "results": []}
    batch = await reaper_batch(*calls)
    results = batch.get("results", [])
    if not batch.get("ok"):
        return {"ok": False, "error": batch.get("error", "unknown error"),
                "failed_at": batch.get("failed_at"),
                "notes_added": max(len(results) - 1, 0), "results": results}
    return {"ok": True, "notes_added": len(results), "results": results}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_midi_notes(track_index: int, item_index: int, fields: Optional[List[str]] = None) -> dict:
    """
    Get all MIDI notes from an item.

    Returns:
        Object with list of notes.
    """
    return _shape_notes(await reaper_call("GetMIDINotes", track_index, item_index),
                        fields=fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_midi_note(track_index: int, item_index: int, note_index: int) -> dict:
    """
    Delete a MIDI note from an item.

    """
    return await reaper_call("MIDI_DeleteNote", track_index, item_index, note_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def clear_midi_item(track_index: int, item_index: int) -> dict:
    """
    Delete all MIDI notes from an item.

    Returns:
        Object with count of notes deleted.
    """
    return await reaper_call("ClearMIDIItem", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_midi_note_velocity(
    track_index: int,
    item_index: int,
    note_index: int,
    velocity: int
) -> dict:
    """
    Set the velocity of a MIDI note.

    Args:
        velocity: New velocity (1-127).

    """
    return await reaper_call("SetMIDINoteVelocity", track_index, item_index, note_index, velocity)


# --- MIDI controller events (1.14.0) ---

CC_SHAPES = ("square", "linear", "slow_start_end", "fast_start", "fast_end", "bezier")
MIDI_STATUS = {"poly": 0xA0, "cc": 0xB0, "program_change": 0xC0, "pressure": 0xD0, "pitch_bend": 0xE0}
EVENT_TYPES = {
    "cc": (MIDI_STATUS["cc"],),
    "pitch_bend": (MIDI_STATUS["pitch_bend"],),
    "program_change": (MIDI_STATUS["program_change"],),
    "aftertouch": (MIDI_STATUS["pressure"], MIDI_STATUS["poly"]),
}
EVENT_VALUE_KEYS = {
    "cc": {"cc", "value"},
    "pitch_bend": {"semitones"},
    "program_change": {"program", "bank_msb", "bank_lsb"},
    "aftertouch": {"pressure", "pitch"},
}
EVENT_REQUIRED_KEYS = {
    "cc": ("cc", "value"),
    "pitch_bend": ("semitones",),
    "program_change": ("program",),
    "aftertouch": ("pressure",),
}
EVENT_FIELDS = ("index", "type", "beat", "time", "channel", "cc", "value", "semitones", "program",
                "pressure", "pitch", "shape", "tension", "selected", "muted")
BANK_MSB_CC = 0
BANK_LSB_CC = 32
BEND_CENTER = 8192
BEND_MAX = 16383


def _number(name, value, low, high, whole=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number")
    if not low <= value <= high or (whole and value != int(value)):
        kind = "a whole number " if whole else ""
        raise ValueError(f"{name} must be {kind}from {low:g} to {high:g} (got {value:g})")
    return int(value) if whole else float(value)


def _event_beat(name, beat):
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or not math.isfinite(beat) or beat < 0:
        raise ValueError(f"{name} must be 0 or later, counted from the item start (got {beat!r})")
    return float(beat)


def _bend_range(bend_range):
    if isinstance(bend_range, bool) or not isinstance(bend_range, (int, float)) \
            or not math.isfinite(bend_range) or bend_range <= 0:
        raise ValueError("bend_range must be more than 0 semitones")
    return float(bend_range)


def _shape_number(shape):
    if shape not in CC_SHAPES:
        raise ValueError(f"shape must be one of {', '.join(CC_SHAPES)} (got {shape!r})")
    return CC_SHAPES.index(shape)


def _wire_events(event, bend_range=2.0):
    kind = event.get("type")
    if kind not in EVENT_VALUE_KEYS:
        raise ValueError(f"type must be one of {', '.join(EVENT_VALUE_KEYS)} (got {kind!r})")
    unknown = set(event) - EVENT_VALUE_KEYS[kind] - {"type", "beat", "channel", "shape", "tension"}
    if unknown:
        raise ValueError(f"unknown key for {kind}: {', '.join(sorted(map(str, unknown)))}")
    missing = [k for k in ("beat", *EVENT_REQUIRED_KEYS[kind]) if event.get(k) is None]
    if missing:
        raise ValueError(f"{kind} needs {', '.join(missing)}")
    shape = event.get("shape") or "square"
    common = {"beat": _event_beat("beat", event["beat"]),
              "channel": _number("channel", event.get("channel") or 0, 0, 15),
              "shape": _shape_number(shape),
              "tension": _number("tension", event.get("tension") or 0, -1, 1, whole=False)}

    def wire(status, m2, m3):
        return {"status": MIDI_STATUS[status], "m2": m2, "m3": m3, **common}

    if kind == "cc":
        return [wire("cc", _number("cc", event["cc"], 0, 127), _number("value", event["value"], 0, 127))]
    if kind == "pitch_bend":
        limit = _bend_range(bend_range)
        semitones = _number("semitones", event["semitones"], -limit, limit, whole=False)
        raw = min(math.floor(semitones / limit * BEND_CENTER + 0.5) + BEND_CENTER, BEND_MAX)
        return [wire("pitch_bend", raw % 128, raw // 128)]
    if kind == "aftertouch":
        pressure = _number("pressure", event["pressure"], 0, 127)
        if event.get("pitch") is None:
            return [wire("pressure", pressure, 0)]
        return [wire("poly", _number("pitch", event["pitch"], 0, 127), pressure)]
    if shape != "square":
        raise ValueError("a program change has no shape")
    out = [wire("cc", number, _number(name, event[name], 0, 127))
           for name, number in (("bank_msb", BANK_MSB_CC), ("bank_lsb", BANK_LSB_CC))
           if event.get(name) is not None]
    return [*out, wire("program_change", _number("program", event["program"], 0, 127), 0)]


def _named_event(raw, bend_range=2.0):
    status, m2, m3 = raw["status"], raw["m2"], raw["m3"]
    event = {"index": raw["index"], "beat": raw["beat"], "time": raw["time"], "channel": raw["channel"]}
    if status == MIDI_STATUS["cc"]:
        event.update(type="cc", cc=m2, value=m3)
    elif status == MIDI_STATUS["pitch_bend"]:
        event.update(type="pitch_bend",
                     semitones=round((m3 * 128 + m2 - BEND_CENTER) / BEND_CENTER * bend_range, 3))
    elif status == MIDI_STATUS["program_change"]:
        event.update(type="program_change", program=m2)
    elif status == MIDI_STATUS["pressure"]:
        event.update(type="aftertouch", pressure=m2)
    else:
        event.update(type="aftertouch", pressure=m3, pitch=m2)
    if event["type"] != "program_change":
        shape = raw.get("shape") or 0
        event["shape"] = CC_SHAPES[shape] if shape < len(CC_SHAPES) else shape
        if raw.get("tension") is not None:
            event["tension"] = raw["tension"]
    event.update(selected=raw["selected"], muted=raw["muted"])
    return event


def _shape_events(res, bend_range=2.0, fields=None):
    if not isinstance(res, dict) or "events" not in res:
        return res
    res["events"] = [_named_event(e, bend_range) for e in res["events"] or []]
    if fields:
        wanted = {f for f in fields if f in EVENT_FIELDS}
        unknown = [f for f in fields if f not in EVENT_FIELDS]
        if unknown:
            res["fields_ignored"] = unknown
        if wanted:
            res["events"] = [{k: v for k, v in e.items() if k in wanted} for e in res["events"]]
    return res


def _midi_item_problem(track_index, item_index):
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    return None


async def _add_events(track_index, item_index, events, replace=True, bend_range=2.0, span=False):
    problem = _midi_item_problem(track_index, item_index)
    if problem:
        return problem
    try:
        wire = [w for event in events for w in _wire_events(event, bend_range)]
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if span and wire[0]["beat"] >= wire[-1]["beat"]:
        return {"ok": False, "error": "end_beat must be later than start_beat"}
    return _shape_events(await reaper_call("AddMIDIEvents", track_index, item_index, wire, bool(replace), span),
                         bend_range)


def _event_filter(type, cc, channel, start_beat, end_beat):
    if type != "all" and type not in EVENT_TYPES:
        raise ValueError(f"type must be all or one of {', '.join(EVENT_TYPES)} (got {type!r})")
    filt = {}
    if type != "all":
        filt["statuses"] = list(EVENT_TYPES[type])
    if cc is not None:
        if type not in ("all", "cc"):
            raise ValueError("cc only applies to type cc")
        filt["cc"] = _number("cc", cc, 0, 127)
    if channel != -1:
        filt["channel"] = _number("channel", channel, 0, 15)
    if start_beat is not None:
        filt["start_beat"] = start_beat
    if end_beat is not None:
        filt["end_beat"] = end_beat
    return filt


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_midi_cc(track_index: int, item_index: int, cc: int, value: int, beat: float,
                      channel: int = 0, shape: str = "square", replace: bool = True) -> dict:
    """
    Add one MIDI CC (controller) event: sustain pedal (cc 64, 127 down, 0 up), mod wheel (1),
    volume (7), pan (10), expression (11) and so on.

    Args:
        cc: Controller number (0-127).
        value: 0-127.
    """
    return await _add_events(track_index, item_index, [
        {"type": "cc", "cc": cc, "value": value, "beat": beat, "channel": channel, "shape": shape}], replace)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_midi_cc_ramp(track_index: int, item_index: int, cc: int, start_value: int, end_value: int,
                           start_beat: float, end_beat: float, channel: int = 0, shape: str = "linear",
                           tension: float = 0.0, replace: bool = True) -> dict:
    """
    Move a MIDI CC smoothly from one value to another: a swell, fade or filter sweep. Written as two
    events joined by a REAPER curve; the last value holds afterward.

    Args:
        cc: Controller number (0-127).
        tension: Bezier only, -1 to 1.
    """
    ends = {"type": "cc", "cc": cc, "channel": channel}
    return await _add_events(track_index, item_index, [
        {**ends, "value": start_value, "beat": start_beat, "shape": shape, "tension": tension},
        {**ends, "value": end_value, "beat": end_beat}], replace, span=True)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_pitch_bend(track_index: int, item_index: int, semitones: float, beat: float,
                         bend_range: float = 2.0, channel: int = 0, shape: str = "square",
                         replace: bool = True) -> dict:
    """
    Add one pitch bend event. It holds until the next one, so add 0 to return to center.

    Args:
        semitones: Signed, within bend_range.
    """
    return await _add_events(track_index, item_index, [
        {"type": "pitch_bend", "semitones": semitones, "beat": beat, "channel": channel, "shape": shape}],
        replace, bend_range)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_pitch_bend_ramp(track_index: int, item_index: int, start_semitones: float, end_semitones: float,
                              start_beat: float, end_beat: float, bend_range: float = 2.0, channel: int = 0,
                              shape: str = "linear", tension: float = 0.0, replace: bool = True) -> dict:
    """
    Bend the pitch smoothly from one point to another: a scoop, fall or guitar-style bend. The last
    bend holds afterward, so add_pitch_bend 0 to return to center.

    Args:
        start_semitones, end_semitones: Signed, within bend_range.
        tension: Bezier only, -1 to 1.
    """
    ends = {"type": "pitch_bend", "channel": channel}
    return await _add_events(track_index, item_index, [
        {**ends, "semitones": start_semitones, "beat": start_beat, "shape": shape, "tension": tension},
        {**ends, "semitones": end_semitones, "beat": end_beat}], replace, bend_range, span=True)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_program_change(track_index: int, item_index: int, program: int, beat: float = 0.0,
                             bank_msb: Optional[int] = None, bank_lsb: Optional[int] = None,
                             channel: int = 0, replace: bool = True) -> dict:
    """
    Add a program change, which picks an instrument's sound, with an optional bank select before it.

    Args:
        program: 0-127. Lists numbered from 1, such as General MIDI's, are one higher.
        bank_msb, bank_lsb: Bank select, 0-127 (CC 0 and CC 32).
    """
    return await _add_events(track_index, item_index, [
        {"type": "program_change", "program": program, "beat": beat, "bank_msb": bank_msb,
         "bank_lsb": bank_lsb, "channel": channel}], replace)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_aftertouch(track_index: int, item_index: int, pressure: int, beat: float,
                         pitch: Optional[int] = None, channel: int = 0, shape: str = "square",
                         replace: bool = True) -> dict:
    """
    Add an aftertouch event: channel pressure, or poly aftertouch for one note when pitch is given.

    Args:
        pressure: 0-127.
        pitch: The note to press (0-127).
    """
    return await _add_events(track_index, item_index, [
        {"type": "aftertouch", "pressure": pressure, "pitch": pitch, "beat": beat, "channel": channel,
         "shape": shape}], replace)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_midi_events_batch(track_index: int, item_index: int, events: List[dict],
                                bend_range: float = 2.0, replace: bool = True) -> dict:
    """
    Add many CC, pitch bend, program change and aftertouch events in one call, such as a whole sustain
    pedal part. Every event is checked first; one bad event means none are added.

    Args:
        events: Dicts with type, beat and the type's values: cc (cc, value), pitch_bend (semitones),
            program_change (program, optional bank_msb, bank_lsb), aftertouch (pressure, optional
            pitch). Optional on each: channel, shape, tension.
    """
    for i, event in enumerate(events):
        try:
            if not isinstance(event, dict):
                raise ValueError("must be an object")
            _wire_events(event, bend_range)
        except ValueError as exc:
            return {"ok": False, "error": f"events[{i}]: {exc}", "events_added": 0}
    if not events:
        return {"ok": True, "events_added": 0, "replaced": 0, "past_item_end": 0}
    res = await _add_events(track_index, item_index, events, replace, bend_range)
    res.pop("events", None)
    return res


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_midi_events(track_index: int, item_index: int, type: str = "all", cc: Optional[int] = None,
                          channel: int = -1, start_beat: Optional[float] = None,
                          end_beat: Optional[float] = None, bend_range: float = 2.0,
                          fields: Optional[List[str]] = None) -> dict:
    """
    List an item's CC, pitch bend, program change and aftertouch events (notes: get_midi_notes).
    A bank select is listed as CC 0 and CC 32.

    Args:
        type: cc, pitch_bend, program_change, aftertouch or all.
        cc: Only this controller number.
    """
    problem = _midi_item_problem(track_index, item_index)
    if problem:
        return problem
    try:
        filt = _event_filter(type, cc, channel, start_beat, end_beat)
        limit = _bend_range(bend_range)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return _shape_events(await reaper_call("GetMIDIEvents", track_index, item_index, filt), limit, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_midi_event(track_index: int, item_index: int, event_index: int, value: Optional[float] = None,
                         beat: Optional[float] = None, channel: Optional[int] = None,
                         shape: Optional[str] = None, tension: Optional[float] = None,
                         bend_range: float = 2.0, replace: bool = True) -> dict:
    """
    Change one event from get_midi_events. Only what you pass changes. Indexes can shift after an edit.

    Args:
        value: CC value, program or pressure (0-127), or semitones for a pitch bend.
        tension: Bezier only, -1 to 1.
    """
    problem = _midi_item_problem(track_index, item_index)
    if problem:
        return problem
    edits = {}
    try:
        limit = _bend_range(bend_range)
        if value is not None:
            if isinstance(value, bool) or not math.isfinite(value):
                raise ValueError("value must be a number")
            edits.update(value=value, bend_range=limit)
        if beat is not None:
            edits["beat"] = _event_beat("beat", beat)
        if channel is not None:
            edits["channel"] = _number("channel", channel, 0, 15)
        if shape is not None:
            edits["shape"] = _shape_number(shape)
        if tension is not None:
            edits["tension"] = _number("tension", tension, -1, 1, whole=False)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not edits:
        return {"ok": False, "error": "Nothing to change: pass value, beat, channel, shape or tension"}
    return _shape_events(await reaper_call("SetMIDIEvent", track_index, item_index, event_index, edits,
                                           bool(replace)), limit)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_midi_events(track_index: int, item_index: int, type: str, cc: Optional[int] = None,
                             channel: int = -1, start_beat: Optional[float] = None,
                             end_beat: Optional[float] = None) -> dict:
    """
    Delete the CC, pitch bend, program change or aftertouch events that match. Notes are never touched.

    Args:
        type: cc, pitch_bend, program_change, aftertouch, or all for every one of them.
        cc: Only this controller number.
    """
    problem = _midi_item_problem(track_index, item_index)
    if problem:
        return problem
    try:
        filt = _event_filter(type, cc, channel, start_beat, end_beat)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return await reaper_call("DeleteMIDIEvents", track_index, item_index, filt)



NOTE_FIELDS = ("index", "pitch", "velocity", "channel", "selected", "muted",
               "start_time", "end_time", "start_beat", "end_beat")


def _shape_notes(res, return_notes: bool = True, fields=None):
    """Trim the echoed note list to what the caller actually asked for.

    Full Shape H is 172 bytes a note, so a 256-note item (eight bars of sixteenths, an
    ordinary part) answers in about 43,000 bytes, roughly 11,700 tokens, for ONE call.
    Measured against REAPER 2026-08-21.

    Both knobs are opt-in and default to the existing response, so no caller changes:
      return_notes=False   drop the list entirely
      fields=[...]         keep only these keys. start_time/end_time duplicate
                           start_beat/end_beat in the other unit, and selected/muted are
                           almost always false, so dropping those five halves the payload.

    An unknown field name is REPORTED in `fields_ignored`, never fatal. These wrap write
    tools: the edit has already happened by the time this runs, and turning a successful
    edit into a reported failure over a typo in an output filter would be a lie about
    what REAPER did.
    """
    if not isinstance(res, dict) or "notes" not in res:
        return res
    if not return_notes:
        res.pop("notes", None)
        return res
    if fields:
        keep = [f for f in fields if f in NOTE_FIELDS]
        unknown = [f for f in fields if f not in NOTE_FIELDS]
        if unknown:
            res["fields_ignored"] = unknown
        if keep:
            wanted = set(keep)
            res["notes"] = [{k: v for k, v in n.items() if k in wanted}
                            for n in res["notes"] or []]
    return res




def _midi_note_filter(
    pitch_low: Optional[int] = 0,
    pitch_high: Optional[int] = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: Optional[int] = -1,
) -> dict:
    """Build the shared v1.6.0 note-filter object, omit-when-unbounded.

    Only constraining values are included; a missing key means "unbounded/all" on the
    bridge side. This avoids positional nulls and sentinel magic numbers - a real
    negative ``start_beat`` stays expressible, and all-defaults sends ``{}``.
    """
    filt: dict = {}
    if pitch_low is not None and pitch_low != 0:
        filt["pitch_low"] = pitch_low
    if pitch_high is not None and pitch_high != 127:
        filt["pitch_high"] = pitch_high
    if start_beat is not None:
        filt["start_beat"] = start_beat
    if end_beat is not None:
        filt["end_beat"] = end_beat
    if channel is not None and channel != -1:
        filt["channel"] = channel
    return filt


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def transpose_midi_notes(
    track_index: int,
    item_index: int,
    semitones: int,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Transpose MIDI notes by a number of semitones (12 = an octave).

    A note that would land outside pitch 0-127 keeps its original pitch and is counted in
    `skipped` instead.

    Args:
        semitones: Signed shift; positive is up, negative is down. 0 = no-op.

    Returns:
        {ok, notes_changed, clamped, skipped, out_of_bounds, notes:[...]}, where `notes` is
        the full note list after the transform, re-indexed.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("TransposeMIDINotes", track_index, item_index, int(round(semitones)), filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def nudge_midi_notes(
    track_index: int,
    item_index: int,
    amount_beats: float,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Shift MIDI notes in time by a number of beats (+ = later, - = earlier).

    Start and end move together, so note lengths are preserved. A note pushed before the
    item start clamps to it and one pushed past the item end is left there; both count in
    `out_of_bounds`, not `clamped`.

    Args:
        amount_beats: Signed beat shift (0.25 = a 16th later, -1.0 = a beat earlier). 0 = no-op.

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("NudgeMIDINotes", track_index, item_index, float(amount_beats), filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_selected_midi_notes(track_index: int, item_index: int, fields: Optional[List[str]] = None) -> dict:
    """
    Read the MIDI notes currently SELECTED in REAPER's editor for the active take.

    The escape hatch for "operate on what I've selected": select notes by hand in REAPER,
    call this to see which they are, then translate that into an explicit value filter
    (pitch range / beat window / channel) for the transform tools. Read-only, no undo.

    Returns:
        {ok, notes:[...], ret} - the selected notes, same shape as get_midi_notes (each note
        carries item-relative start_beat/end_beat). `index` is REAPER's absolute PPQ-sorted
        note index, so a partial selection is non-contiguous. Empty selection -> notes:[].
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    return _shape_notes(await reaper_call("GetSelectedMIDINotes", track_index, item_index),
                        fields=fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def select_midi_notes(
    track_index: int,
    item_index: int,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    selected: bool = True,
    exclusive: bool = True,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """
    Select the MIDI notes matching the filter, as if clicked in REAPER's MIDI editor.

    Args:
        selected: False deselects the matching notes instead; with no filter, clears the selection.
        exclusive: When selecting, deselect every note that does not match.

    `notes_changed` counts notes whose selection flipped.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("SelectMIDINotes", track_index, item_index, filt,
                                          bool(selected), bool(exclusive)), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_midi_note(
    track_index: int,
    item_index: int,
    note_index: int,
    pitch: Optional[int] = None,
    start_beat: Optional[float] = None,
    length_beats: Optional[float] = None,
    channel: Optional[int] = None,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Edit one existing MIDI note in place: pitch, start, length and/or channel. Only the
    fields you pass change, and at least one is required. (Velocity: set_midi_note_velocity.)

    note_index is REAPER's PPQ-sorted index from get_midi_notes / get_selected_midi_notes and
    is unstable - re-read after the edit, since the returned list reflects the new order.

    Args:
        pitch: New pitch (0-127).
        start_beat: New start in beats from item start; length is preserved. A start before
            the item start clamps there and is counted in out_of_bounds, not clamped.
        length_beats: New length in beats (> 0), resized from the current start.
        channel: New MIDI channel (0-15).

    Returns:
        {ok, notes_changed, clamped, skipped, out_of_bounds, notes:[...]}, or {ok:false, error}
        for a bad index, an empty edit, or an out-of-range value (nothing is written).
    """
    if track_index < 0 or item_index < 0 or note_index < 0:
        return {"ok": False, "error": "track_index, item_index, note_index must be >= 0"}
    if pitch is not None and not (0 <= pitch <= 127):
        return {"ok": False, "error": "pitch must be 0-127"}
    if channel is not None and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be 0-15"}
    if length_beats is not None and not (math.isfinite(length_beats) and length_beats > 0):
        return {"ok": False, "error": "length_beats must be a finite number > 0"}
    if start_beat is not None and not math.isfinite(start_beat):
        return {"ok": False, "error": "start_beat must be a finite number of beats"}
    edits: dict = {}
    if pitch is not None:
        edits["pitch"] = pitch
    if start_beat is not None:
        edits["start_beat"] = start_beat
    if length_beats is not None:
        edits["length_beats"] = length_beats
    if channel is not None:
        edits["channel"] = channel
    if not edits:
        return {"ok": False, "error": "set_midi_note needs at least one of pitch/start_beat/length_beats/channel"}
    return _shape_notes(await reaper_call("SetMIDINote", track_index, item_index, note_index, edits), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def ramp_midi_note_velocities(
    track_index: int,
    item_index: int,
    start_velocity: int,
    end_velocity: int,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Apply a linear velocity ramp (crescendo / decrescendo) across MIDI notes.

    Velocities interpolate by onset: the earliest note in the filtered set gets
    start_velocity, the latest gets end_velocity, everything between is linear. Notes
    sharing an onset (a chord) get the same velocity. Results clamp to 1-127.

    Args:
        start_velocity: Velocity at the earliest onset (1-127; out of range clamps, not an error).
        end_velocity: Velocity at the latest onset (1-127).

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("RampMIDINoteVelocities", track_index, item_index,
                             int(start_velocity), int(end_velocity), filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def scale_midi_note_velocities(
    track_index: int,
    item_index: int,
    mode: str = "multiply",
    ratio: float = 1.0,
    value: int = 100,
    pivot: int = -1,
    pitch_low: Optional[int] = None,
    pitch_high: Optional[int] = None,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: Optional[int] = None,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Scale MIDI note velocities: multiply, set to a fixed value, or compress toward a pivot.
    Results clamp to 1-127.

    Args:
        mode: "multiply" (velocity * ratio), "set" (velocity becomes `value`), or "compress"
            (pivot + (velocity - pivot) * ratio).
        ratio: Multiply factor (>= 0, no upper cap), or compress amount (0.0-1.0, where 0
            collapses every note onto the pivot and 1.0 changes nothing).
        value: Target velocity for "set" mode (1-127).
        pivot: What compress pulls toward (1-127), or -1 for the rounded mean of the matched
            notes' velocities (reported as pivot_used).

    Returns:
        {ok, notes_changed, clamped, skipped, out_of_bounds, pivot_used, notes:[...]}.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if mode not in ("multiply", "set", "compress"):
        return {"ok": False, "error": "mode must be 'multiply', 'set', or 'compress'"}
    if mode == "multiply" and not (math.isfinite(ratio) and ratio >= 0):
        return {"ok": False, "error": "multiply ratio must be a finite number >= 0"}
    if mode == "compress" and not (math.isfinite(ratio) and 0.0 <= ratio <= 1.0):
        return {"ok": False, "error": "compress ratio must be in [0.0, 1.0] (use multiply to boost)"}
    if mode == "set" and not (1 <= value <= 127):
        return {"ok": False, "error": "set value must be 1-127"}
    if pivot != -1 and not (1 <= pivot <= 127):
        return {"ok": False, "error": "pivot must be 1-127 or -1 (auto)"}
    if channel is not None and channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    pl = 0 if pitch_low is None else pitch_low
    ph = 127 if pitch_high is None else pitch_high
    if not (0 <= pl <= 127) or not (0 <= ph <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("ScaleMIDINoteVelocities", track_index, item_index,
                             mode, float(ratio), int(value), int(pivot), filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def strum_midi_notes(
    track_index: int,
    item_index: int,
    spread_beats: float,
    direction: str = "up",
    chord_window_beats: float = 0.0,
    pitch_low: Optional[int] = None,
    pitch_high: Optional[int] = None,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: Optional[int] = None,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Strum chords: stagger the onsets of simultaneous notes so each chord rolls out.

    Only onsets move; note lengths are preserved.

    Args:
        spread_beats: Total first-to-last onset span within each chord (>= 0; 0 = no-op).
        direction: "up" strikes the lowest note of a chord first, "down" the highest.
        chord_window_beats: Onset tolerance for grouping notes into one chord (0 = exact
            same onset).

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if direction not in ("up", "down"):
        return {"ok": False, "error": "direction must be 'up' or 'down'"}
    if not (math.isfinite(spread_beats) and spread_beats >= 0):
        return {"ok": False, "error": "spread_beats must be a finite number >= 0"}
    if not (math.isfinite(chord_window_beats) and chord_window_beats >= 0):
        return {"ok": False, "error": "chord_window_beats must be a finite number >= 0"}
    if channel is not None and channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    pl = 0 if pitch_low is None else pitch_low
    ph = 127 if pitch_high is None else pitch_high
    if not (0 <= pl <= 127) or not (0 <= ph <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("StrumMIDINotes", track_index, item_index,
                             float(spread_beats), direction, float(chord_window_beats), filt), return_notes, fields)


_SCALE_MODES = ("major", "minor", "harmonic_minor", "melodic_minor", "dorian", "phrygian",
                "lydian", "mixolydian", "locrian", "major_pentatonic", "minor_pentatonic",
                "blues", "whole_tone", "chromatic", "ionian", "aeolian", "natural_minor")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def snap_midi_notes_to_scale(
    track_index: int,
    item_index: int,
    root: int,
    mode: Union[str, List[int]] = "major",
    direction: str = "nearest",
    pitch_low: Optional[int] = None,
    pitch_high: Optional[int] = None,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Snap off-key MIDI notes onto a scale (fix a wrong note, force a part into a key).

    Notes already in the scale are left alone; each off-scale note moves to the nearest
    in-scale pitch, and under `nearest` a tie resolves toward the middle of the selection.
    A note with no in-scale pitch left inside 0-127 stays put and is counted in `skipped`.

    Args:
        root: Root pitch class, 0-11 (0=C, 1=C#, 2=D ... 11=B).
        mode: Scale name: major, minor, harmonic_minor, melodic_minor, dorian, phrygian,
            lydian, mixolydian, locrian, major_pentatonic, minor_pentatonic, blues,
            whole_tone, chromatic (aliases: ionian, aeolian, natural_minor). Or a custom
            list of semitone intervals from the root, each 0-11 (e.g. [0,2,4,7,9]).
        direction: "nearest" (closest scale tone), "up" or "down" (that way only, skipping
            a note rather than falling back to the other direction).

    Returns:
        {ok, notes_changed, clamped, skipped, out_of_bounds, notes:[...]}; `notes` is the
        post-transform list, with indices re-synced after the sort.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if not isinstance(root, int) or isinstance(root, bool) or not (0 <= root <= 11):
        return {"ok": False, "error": "root must be a pitch class 0-11 (0=C, 1=C#, ... 11=B)"}
    if direction not in ("nearest", "up", "down"):
        return {"ok": False, "error": "direction must be 'nearest', 'up' or 'down'"}
    if isinstance(mode, list):
        if not mode:
            return {"ok": False, "error": "mode list must not be empty"}
        for iv in mode:
            if not isinstance(iv, int) or isinstance(iv, bool) or not (0 <= iv <= 11):
                return {"ok": False, "error": "mode list entries must be integers 0-11 (semitones from root)"}
    elif not isinstance(mode, str):
        return {"ok": False, "error": "mode must be a scale name or a list of intervals 0-11"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if pitch_low is not None and not (0 <= pitch_low <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    if pitch_high is not None and not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("SnapMIDINotesToScale", track_index, item_index,
                             int(root), mode, direction, filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def quantize_midi_notes(
    track_index: int,
    item_index: int,
    grid: float = 0.25,
    strength: float = 1.0,
    swing: float = 0.0,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Quantize MIDI note onsets onto the grid (tighten sloppy timing, add swing).

    Onsets snap to the PROJECT bar/beat grid, not to an offset from the item's own start,
    and note lengths are preserved: start and end move together. Notes that land past the
    item end are kept, and one that would land before the item start is placed at it; both
    are counted in `out_of_bounds` (`clamped` stays 0 here).

    Args:
        grid: Grid spacing in beats: 0.25 = 1/16, 0.5 = 1/8, 1.0 = 1/4. Must be > 0.
        strength: 0.0-1.0. 1.0 snaps exactly onto the grid, 0.5 moves each note halfway
            there, 0.0 is a no-op.
        swing: 0.0-1.0. 0.0 = straight, 1.0 = full triplet feel (off-beats at 66.7%),
            scaling linearly between. Only the off-beat (odd) grid cells are delayed.

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if not (math.isfinite(grid) and grid > 0):
        return {"ok": False, "error": "grid must be a finite number > 0 (beats; 0.25 = 1/16)"}
    if not (math.isfinite(strength) and 0.0 <= strength <= 1.0):
        return {"ok": False, "error": "strength must be 0.0-1.0"}
    if not (math.isfinite(swing) and 0.0 <= swing <= 1.0):
        return {"ok": False, "error": "swing must be 0.0-1.0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("QuantizeMIDINotes", track_index, item_index,
                             float(grid), float(strength), float(swing), filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def stretch_midi_notes(
    track_index: int,
    item_index: int,
    factor: float,
    pivot_beat: Optional[float] = None,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Stretch or compress MIDI timing (half-time, double-time, or any ratio).

    Each targeted note scales as a rigid unit about one fixed pivot: its distance from the
    pivot and its own length both multiply by `factor`, so the rhythm is preserved and only
    the speed changes. Notes that land past the item end are kept as-is; one pushed before
    the item start begins at the item start but keeps its scaled end, so it comes out
    shorter. Both are counted in `out_of_bounds` (`clamped` stays 0 here).

    Args:
        factor: Time scale ratio, must be > 0. 2.0 = twice as long (half-time), 0.5 = half
            as long (double-time).
        pivot_beat: The fixed point, in beats from the item start; may be negative. None =
            the earliest targeted onset.

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if not (math.isfinite(factor) and factor > 0):
        return {"ok": False, "error": "factor must be a finite number > 0 (2.0 = twice as long)"}
    if pivot_beat is not None and not math.isfinite(pivot_beat):
        return {"ok": False, "error": "pivot_beat must be a finite number of beats, or omitted"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    opts = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    if pivot_beat is not None:
        opts["pivot_beat"] = float(pivot_beat)
    return _shape_notes(await reaper_call("StretchMIDINotes", track_index, item_index, float(factor), opts), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def legato_midi_notes(
    track_index: int,
    item_index: int,
    mode: str = "connect",
    voice: str = "chordal",
    max_gap_beats: float = 4.0,
    length_beats: float = 1.0,
    pitch_low: Optional[int] = None,
    pitch_high: Optional[int] = None,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Close the gaps in a MIDI line (legato), or set every note to one length.

    Only note ends move; starts are never touched. "connect" extends each note's end to the
    next onset and never shortens anything; a gap wider than max_gap_beats is left as a rest
    and counted in gaps_preserved, and the last note is left alone. "fixed" instead sets every
    targeted note's length to length_beats. Notes whose new end passes the item end are kept
    and reported in out_of_bounds.

    Args:
        mode: "connect" (extend each end to the next onset) or "fixed" (set every length).
        voice: connect only. "chordal" extends to the next onset of any note, so a chord's
            notes move together; "per_pitch" extends to the next note of the SAME pitch and
            channel, keeping interleaved voices independent.
        max_gap_beats: connect only. Gaps wider than this are left as rests (>= 0).
        length_beats: fixed only. The length every targeted note is set to (> 0).

    Returns:
        {ok, notes_changed, clamped, skipped, out_of_bounds, gaps_preserved, notes:[...]}.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if mode not in ("connect", "fixed"):
        return {"ok": False, "error": "mode must be 'connect' or 'fixed'"}
    if voice not in ("chordal", "per_pitch"):
        return {"ok": False, "error": "voice must be 'chordal' or 'per_pitch'"}
    if not (math.isfinite(max_gap_beats) and max_gap_beats >= 0):
        return {"ok": False, "error": "max_gap_beats must be a finite number >= 0"}
    if not (math.isfinite(length_beats) and length_beats > 0):
        return {"ok": False, "error": "length_beats must be a finite number > 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    pl = 0 if pitch_low is None else pitch_low
    ph = 127 if pitch_high is None else pitch_high
    if not (0 <= pl <= 127) or not (0 <= ph <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("LegatoMIDINotes", track_index, item_index, mode, voice,
                             float(max_gap_beats), float(length_beats), filt), return_notes, fields)


_WIRE_DECIMALS = 4


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def humanize_midi_notes(
    track_index: int,
    item_index: int,
    timing: float = 0.02,
    velocity: float = 8.0,
    seed: int = 0,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    max_sigma: float = 2.0,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Humanize MIDI: nudge timing and velocity by small random amounts, reproducibly.

    Each note gets its own timing and velocity offset drawn from a bell curve. Note lengths
    are preserved (start and end move together) and pitches are never touched. The randomness
    is seeded, so the same take with the same seed and settings gives identical results every
    time. Velocities are clamped to 1-127 and counted in clamped; notes pushed past the item
    end are kept and reported in out_of_bounds.

    Unlike the other timing tools, a note pushed before the item start is placed at the
    item start and counted in out_of_bounds, not clamped; clamped here counts only the
    velocity clamp.

    Args:
        timing: Timing spread in beats (standard deviation); 0.02 is a subtle human feel,
            0.0 leaves timing alone.
        velocity: Velocity spread (standard deviation, in velocity units); 0.0 leaves
            velocity alone.
        seed: Any integer. The same seed, settings and take give the same result.
        max_sigma: Cap on how far one note may stray, in multiples of the spread.

    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if not (math.isfinite(timing) and timing >= 0):
        return {"ok": False, "error": "timing must be a finite number >= 0 (beats)"}
    if not (math.isfinite(velocity) and velocity >= 0):
        return {"ok": False, "error": "velocity must be a finite number >= 0"}
    if not (math.isfinite(max_sigma) and max_sigma >= 0):
        return {"ok": False, "error": "max_sigma must be a finite number >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}

    read = await reaper_call("GetMIDINotes", track_index, item_index)
    if not read.get("ok"):
        return read
    count = len(read.get("notes") or [])

    rng = random.Random(seed)
    t_lim, v_lim = max_sigma * timing, max_sigma * velocity
    timing_offsets, velocity_offsets = [], []
    for _ in range(count):
        t = rng.gauss(0.0, timing)
        v = rng.gauss(0.0, velocity)
        timing_offsets.append(round(max(-t_lim, min(t_lim, t)), _WIRE_DECIMALS))
        velocity_offsets.append(round(max(-v_lim, min(v_lim, v)), _WIRE_DECIMALS))

    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("HumanizeMIDINotes", track_index, item_index,
                             timing_offsets, velocity_offsets, filt), return_notes, fields)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def remove_overlapping_midi_notes(
    track_index: int,
    item_index: int,
    mode: str = "trim",
    min_length_beats: float = 0.0078125,
    pitch_low: int = 0,
    pitch_high: int = 127,
    start_beat: Optional[float] = None,
    end_beat: Optional[float] = None,
    channel: int = -1,
    return_notes: bool = True,
    fields: Optional[List[str]] = None
) -> dict:
    """    Clean up overlapping MIDI notes (same pitch stacked on itself).

    Two notes conflict only if they share a pitch AND a channel AND overlap in time, so a
    chord is never a conflict and notes that merely touch are left alone. "trim" shortens the
    earlier note to stop where the next begins, losing nothing; "delete" drops one note of
    each overlapping pair, keeping the louder (ties go to the longer note).

    Either mode can remove notes: notes stacked on the exact same onset collapse to the
    loudest, since there is nothing to trim between them, and a trim left shorter than
    min_length_beats is removed rather than left as a click.

    Args:
        mode: "trim" (shorten the earlier note) or "delete" (drop the quieter note).
        min_length_beats: A trimmed note left shorter than this is removed instead. Default
            1/128 of a beat; 0 disables it.
        pitch_low, pitch_high: Notes outside the filter are invisible: never touched,
            and never counted as an overlap partner.

    Returns:
        {ok, mode, notes_changed, clamped, skipped, out_of_bounds, notes_removed, trimmed,
        deduped, deleted, notes:[...]} where notes_removed = deduped + deleted.
    """
    if track_index < 0 or item_index < 0:
        return {"ok": False, "error": "track_index and item_index must be >= 0"}
    if mode not in ("trim", "delete"):
        return {"ok": False, "error": "mode must be 'trim' or 'delete'"}
    if not (math.isfinite(min_length_beats) and min_length_beats >= 0):
        return {"ok": False, "error": "min_length_beats must be a finite number >= 0"}
    if channel != -1 and not (0 <= channel <= 15):
        return {"ok": False, "error": "channel must be -1 (all) or 0-15"}
    if not (0 <= pitch_low <= 127) or not (0 <= pitch_high <= 127):
        return {"ok": False, "error": "pitch_low and pitch_high must be 0-127"}
    filt = _midi_note_filter(pitch_low, pitch_high, start_beat, end_beat, channel)
    return _shape_notes(await reaper_call("RemoveOverlappingMIDINotes", track_index, item_index,
                             mode, float(min_length_beats), filt), return_notes, fields)


# --- AUDIO ITEM OPERATIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def insert_audio_file(track_index: int, file_path: str, position: float) -> dict:
    """
    Insert an audio file onto a track.

    Args:
        file_path: Full path to the audio file.
        position: Position in seconds.

    Returns:
        Object with track_index, item_index of the created item, and position.
    """
    problem = _validate_indices(track_index=track_index)
    if problem:
        return problem
    return await reaper_call("InsertAudioFile", track_index, file_path, position)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_items(track_index: int) -> dict:
    """
    Get all media items on a track.

    Returns:
        Object with list of items.
        Audio takes add the source fields get_item_info describes.
    """
    return await reaper_call("GetTrackItems", track_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_item_info(track_index: int, item_index: int) -> dict:
    """
    Get information about a media item.

    Returns:
        Object with item properties (position, length, take info, etc.).
        Audio takes also give source_file (the recorded file, before FX/volume/fades),
        source_offset (file time at item start; plays back from there if reversed),
        playrate, pitch, reversed, stretch_markers (count), source_offline (offline or
        missing), and loop_start/loop_end (file range repeated) if the item plays past it.
    """
    return await reaper_call("GetItemInfo", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_position(track_index: int, item_index: int, position: float) -> dict:
    """
    Set the position of a media item.

    Args:
        position: New position in seconds.

    """
    return await reaper_call("SetMediaItemInfo_Value", track_index, item_index, "D_POSITION", position)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_length(track_index: int, item_index: int, length: float) -> dict:
    """
    Set the length of a media item.

    Args:
        length: New length in seconds.

    """
    return await reaper_call("SetMediaItemInfo_Value", track_index, item_index, "D_LENGTH", length)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_item(track_index: int, item_index: int) -> dict:
    """
    Delete a media item.

    """
    return await reaper_call("DeleteTrackMediaItem", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def duplicate_item(track_index: int, item_index: int) -> dict:
    """
    Duplicate a media item.

    Returns:
        Object with new item info.
    """
    return await reaper_call("DuplicateItem", track_index, item_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def split_item(track_index: int, item_index: int, position: Optional[float] = None,
                     positions: Optional[List[float]] = None) -> dict:
    """
    Split a media item at a position, or at every time in positions in one call.

    Args:
        position: Split position in seconds (absolute project time).

    Returns:
        Object with info about both resulting items; with positions, items: every piece in order.
    """
    if (position is None) == (positions is None):
        return {"ok": False, "error": "Give either position or positions"}
    if positions is not None:
        err = _validate_indices(track_index=track_index, item_index=item_index)
        if err:
            return err
        return await reaper_call("SplitItemAt", track_index, item_index, list(positions))
    return await reaper_call("SplitMediaItem", track_index, item_index, position)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_mute(track_index: int, item_index: int, mute: bool) -> dict:
    """
    Mute or unmute a media item.

    Args:
        mute: True to mute, False to unmute.

    """
    return await reaper_call("SetMediaItemInfo_Value", track_index, item_index, "B_MUTE", 1 if mute else 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_volume(track_index: int, item_index: int, volume_db: float) -> dict:
    """
    Set the volume of a media item.

    Args:
        volume_db: Volume in dB.

    """
    return await reaper_call("SetMediaItemInfo_Value", track_index, item_index, "D_VOL", db_to_linear(volume_db))


FADE_SHAPES = {
    "linear": (0, 0), "slight_convex": (1, 0), "slight_concave": (2, 1), "sharp_convex": (3, -1),
    "sharp_concave": (4, 1), "slight_s_curve": (5, 0), "sharp_s_curve": (6, 0),
}


async def _set_item_fade(track_index: int, item_index: int, which: str, length: Optional[float],
                         shape: Optional[str], curve: Optional[float]) -> dict:
    if length is None and shape is None and curve is None:
        return {"ok": False, "error": "Nothing to change: give length, shape or curve"}
    if length is not None and (not math.isfinite(length) or length < 0):
        return {"ok": False, "error": f"length must be 0 or more seconds (got {length!r})"}
    if shape is not None and shape not in FADE_SHAPES:
        return {"ok": False, "error": f"shape must be one of {', '.join(FADE_SHAPES)} (got {shape!r})"}
    if curve is not None and (not math.isfinite(curve) or not -1 <= curve <= 1):
        return {"ok": False, "error": f"curve must be between -1 and 1 (got {curve!r})"}
    calls = []
    if length is not None:
        calls.append(("SetMediaItemInfo_Value", track_index, item_index, f"D_FADE{which}LEN", length))
    if shape is not None:
        number, bend = FADE_SHAPES[shape]
        calls.append(("SetMediaItemInfo_Value", track_index, item_index, f"C_FADE{which}SHAPE", number))
        if curve is None:
            curve = bend if which == "IN" else -bend
    if curve is not None:
        calls.append(("SetMediaItemInfo_Value", track_index, item_index, f"D_FADE{which}DIR", curve))
    if len(calls) == 1:
        return await reaper_call(*calls[0])
    result = await reaper_batch(*calls)
    if result.get("ok"):
        return {"ok": True, "length": length, "shape": shape, "curve": curve}
    return result


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_fade_in(track_index: int, item_index: int, length: Optional[float] = None,
                           shape: Optional[str] = None, curve: Optional[float] = None) -> dict:
    """
    Set the fade-in of a media item: its length, its shape, or both.

    Args:
        length: Fade-in length in seconds.
        shape: linear, slight_convex, slight_concave, sharp_convex, sharp_concave, slight_s_curve or
            sharp_s_curve, as REAPER's fade menu names them.
        curve: -1 to 1, bends the shape further.
    """
    return await _set_item_fade(track_index, item_index, "IN", length, shape, curve)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_fade_out(track_index: int, item_index: int, length: Optional[float] = None,
                           shape: Optional[str] = None, curve: Optional[float] = None) -> dict:
    """
    Set the fade-out of a media item: its length, its shape, or both.

    Args:
        length: Fade-out length in seconds.
        shape: linear, slight_convex, slight_concave, sharp_convex, sharp_concave, slight_s_curve or
            sharp_s_curve, as REAPER's fade menu names them.
        curve: -1 to 1, bends the shape further.
    """
    return await _set_item_fade(track_index, item_index, "OUT", length, shape, curve)


# --- PROJECT OPERATIONS (Extended) ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_tempo(bpm: float) -> dict:
    """
    Set the project tempo.

    Args:
        bpm: Tempo in beats per minute.

    """
    return await reaper_call("SetCurrentBPM", 0, bpm, True)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_time_signature(numerator: int, denominator: int) -> dict:
    """
    Set the project time signature.

    Args:
        numerator: Beats per measure (e.g., 4 for 4/4).
        denominator: Beat unit (e.g., 4 for quarter note).

    """
    return await reaper_call("SetTimeSignature", numerator, denominator)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def create_project() -> dict:
    """
    Create a new REAPER project.

    Note: REAPER has no API to name a project that has never been saved, so this server
    has no way to name one either. The removed `name` parameter never took effect.

    """
    result = await reaper_call("Main_OnCommand", 40023, 0)
    if result.get("ok"):
        await _follow_front_project()
    return result


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def open_project(path: str) -> dict:
    """
    Open a REAPER project file.

    Args:
        path: Full path to the .rpp file.

    """
    result = await reaper_call("Main_openProject", path)
    if result.get("ok"):
        await _follow_front_project()
    return result


def mp3_render_format(kbps: int) -> str:
    """REAPER's MP3 render setting for a constant bit rate, as RENDER_FORMAT takes it."""
    constant, best_quality, not_used, stereo_auto = 1, 10, -1, 4
    return base64.b64encode(b"l3pm" + struct.pack("<iiiiiii", kbps, constant, best_quality, not_used,
                                                 stereo_auto, kbps, 0)).decode("ascii")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def render_project(
    output_path: str,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    tail_seconds: float = 0,
    overwrite: bool = False,
    skip_postprocessing: bool = False,
    delay_seconds: Optional[float] = None,
    sound_threshold_db: float = -60,
) -> dict:
    """
    Render the project's master mix to an audio file. A path ending in .mp3 makes an MP3 and .wav
    a WAV; for any other ending the project must be set to that format. Apart from the path, source
    and range, the project's own render settings apply: its normalization, limiter, fades, trim and pad, which the response lists in
    `processing` (empty when none applies).

    If the target file already exists, this returns an error unless overwrite=True
    (which deletes the existing file first), as REAPER's overwrite prompt would block.

    A plugin still loading samples can render silence, or sound that starts later than the
    music (`sound_starts_s`); delay_seconds waits before the render, like REAPER's "Delay
    render start" but without its prompt.

    Args:
        output_path: Full path for output file (extension determines format).
        start_time: Start time in seconds (None = project start).
        end_time: End time in seconds (None = project end).
        tail_seconds: Extra seconds to render at end for reverb tails.
        overwrite: True to replace an existing file at output_path.
        skip_postprocessing: True to render without the project's normalization, limiter,
            fades, trim and pad, for a file you will measure or compare.
        delay_seconds: Seconds to wait before rendering (None = the project's setting,
            0 = no wait).
        sound_threshold_db: Level (dBFS) the file must exceed to count as sound.

    Returns:
        Object with render status, REAPER's computed output target(s), `processing`,
        `delay_seconds` waited, the file's `peak_dbfs`, `silent` (no signal at all), and
        `sound_starts_s` (seconds into the file, None if never); a `note` says what to try.
        `render_speed` appears when the project's render speed setting slows the render.
        `missing_files` lists audio files REAPER could not find, when there are any.
    """
    if delay_seconds is not None and not (math.isfinite(delay_seconds) and delay_seconds >= 0):
        return {"ok": False, "error": f"delay_seconds must be 0 or more, got {delay_seconds!r}"}
    if not math.isfinite(sound_threshold_db):
        return {"ok": False, "error": f"sound_threshold_db must be a number of dBFS, got {sound_threshold_db!r}"}
    if start_time is None and end_time is not None:
        start_time = 0.0
    elif start_time is not None and end_time is None:
        length = await reaper_call("GetProjectLength", 0)
        if not length.get("ok"):
            return length
        end_time = length.get("ret") or 0
        if end_time <= start_time:
            return {"ok": False, "error": f"start_time {start_time:g} is not before the end of the "
                                          f"project ({end_time:g} s)"}
    if start_time is not None and end_time <= start_time:
        return {"ok": False, "error": f"end_time {end_time:g} must be later than start_time {start_time:g}"}
    if delay_seconds is None:
        settings = await reaper_call("GetSetProjectInfo", 0, "RENDER_SETTINGS", 0, False)
        if not settings.get("ok"):
            return settings
        delay_seconds = 0.0
        if int(settings.get("ret") or 0) & RENDER_DELAY_START:
            delay = await reaper_call("GetSetProjectInfo", 0, "RENDER_DELAY", 0, False)
            if not delay.get("ok"):
                return delay
            delay_seconds = max(float(delay.get("ret") or 0), 0.0)
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)
    result = await reaper_call(
        "RenderProject",
        output_path,
        -1 if start_time is None else start_time,
        -1 if end_time is None else end_time,
        tail_seconds or 0,
        bool(overwrite),
        bool(skip_postprocessing),
        sound_threshold_db,
        mp3_render_format(MP3_KBPS),
        timeout=RENDER_TIMEOUT,
    )
    if result.get("ok"):
        result["delay_seconds"] = delay_seconds
        if "silent" not in result:
            bridge = await reaper_call("GetBridgeVersion")
            deployed = str(bridge.get("version") or "")
            if (bridge.get("ok") and deployed
                    and version_tuple(deployed) < version_tuple(MEASURING_BRIDGE_VERSION)):
                result["note"] = unmeasured_render_note(deployed, bridge.get("path"))
            return result
        if result.get("silent"):
            heard = "The rendered file is silent"
        elif "sound_starts_s" in result and result["sound_starts_s"] is None:
            heard = f"Nothing in the rendered file rises above {sound_threshold_db:g} dBFS"
        else:
            heard = None
        if heard and delay_seconds > 0:
            result["note"] = (
                f"{heard} even after waiting {delay_seconds:g} s. If the project uses plugins that load "
                "samples, try a longer delay_seconds; otherwise check for muted tracks or a range with "
                "nothing in it."
            )
        elif heard:
            result["note"] = (
                f"{heard}. If the project uses plugins that load samples or take time to start, render "
                "again with delay_seconds to give them time to load; otherwise check for muted tracks or "
                "a range with nothing in it."
            )
        missing = result.get("missing_files")
        if missing:
            result["note"] = (
                f"REAPER could not find {len(missing)} of the project's audio files (missing_files), so "
                "items that use them are silent in the render."
            )
        if result.get("render_speed"):
            result["note"] = " ".join(filter(None, [result.get("note"), SLOW_RENDER_NOTE.format(speed=result["render_speed"])]))
    return result


def _measure_args(track_index, item_index, start_time, end_time):
    return [
        track_index,
        -1 if item_index is None else item_index,
        -1 if start_time is None else start_time,
        -1 if end_time is None else end_time,
        MEASURE_AUDIBLE_DB,
    ]


REVERSE_REVERB_HANDOFF = [[0.0, 0.0], [0.033, -4.0], [0.083, -9.0], [0.167, -17.0], [0.278, -30.0], [0.361, None]]


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_reverse_reverb(track_index: int, words: List[float], lead_in_s: Optional[float] = None,
                             phrase_s: float = 0.25, length_s: Optional[float] = None, level_db: float = -2.5,
                             center_db: float = -6.0, room_size: Optional[float] = None, dampening: float = 5.0,
                             highpass_hz: float = 100.0, lowpass_from_hz: float = 2500.0,
                             lowpass_to_hz: float = 16000.0, lowpass_curve: float = 1.0,
                             handoff: Optional[List[List[Optional[float]]]] = None, phrase_fade_s: float = 0.06,
                             center_fall_s: float = 0.1, snap_s: float = 1.0, threshold_db: Optional[float] = None,
                             min_silence_s: float = 0.05, output_folder: Optional[str] = None,
                             rise_db: float = 22.0, fade_in_s: Optional[float] = None, search_s: float = 0.4,
                             opening_db: float = -4.0, quiet_db: float = 20.0) -> dict:
    """
    Add a reverse reverb swell that builds into the first word of each listed line, ends where the singing
    starts and fades under it. Works on any part, such as a guitar coming in. words: about when each line
    starts, in seconds; the exact start is found in the track's finished sound, FX included, within snap_s.
    Defaults fit the song: a swell lasts one bar, builds rise_db over it and sits level_db from the level of
    the line's first second. A faint pickup, more than opening_db under the line, is passed over. handoff
    shapes the fade: [seconds after the word, dB], null for silence. Stock REAPER plugins only. Adds an
    "RR Source" track (not sent to the master; keep it to rebuild) and a "Reverse Reverb" track.

    Returns:
        words: [{asked, word_start, made_from}], track_index, source_track_index, files, lead_in_s, length_s,
        room_size, and checks per word: swell_under_voice_db, rise_db, loudest_s (from the word),
        drop_after_word_db, silent_after; a note names a swell to listen to again.
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    if not words:
        return {"ok": False, "error": "words must list at least one time in seconds"}
    settings = {
        "track_index": track_index, "words": list(words), "phrase_s": phrase_s, "level_db": level_db,
        "center_db": center_db, "dampening": dampening, "highpass_hz": highpass_hz,
        "lowpass_from_hz": lowpass_from_hz, "lowpass_to_hz": lowpass_to_hz, "lowpass_curve": lowpass_curve,
        "phrase_fade_s": phrase_fade_s, "center_fall_s": center_fall_s, "snap_s": snap_s,
        "min_silence_s": min_silence_s, "rise_db": rise_db, "search_s": search_s, "opening_db": opening_db,
        "quiet_db": quiet_db, "audible_db": MEASURE_AUDIBLE_DB, "voice_name": "RR Voice",
        "source_name": "RR Source", "track_name": "Reverse Reverb",
        **_given(lead_in_s=lead_in_s, length_s=length_s, room_size=room_size, threshold_db=threshold_db,
                 fade_in_s=fade_in_s, handoff=handoff, folder=output_folder or None),
    }
    if handoff is None:
        settings["handoff_shape"] = REVERSE_REVERB_HANDOFF
    return await reaper_call("AddReverseReverb", settings, timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def find_silence(
    track_index: int,
    item_index: Optional[int] = None,
    threshold_db: float = -40,
    min_length_s: float = 0.5,
) -> dict:
    """
    Find the quiet stretches in one item's audio, or in every audio item on a track: where no
    sample peaks above threshold_db (dBFS) for at least min_length_s seconds. It reads the take's
    source before item and take volume, fades and FX; take offset, play rate, reversed takes and
    looped items are mapped to project time, and each edge is measured to the sample. Gaps between
    items are not audio and are not reported. min_length_s is at least 0.05.

    Returns:
        silences: [{item_index, start, end, length, at_item_start, at_item_end, beyond_source}]
        in project seconds (beyond_source: the item runs past its source and plays nothing there);
        items_scanned; skipped: MIDI and empty items with a reason; scan_ms.
    """
    err = _validate_indices(track_index=track_index,
                            **({} if item_index is None else {"item_index": item_index}))
    if err:
        return err
    if not math.isfinite(threshold_db):
        return {"ok": False, "error": f"threshold_db must be a number of dBFS (got {threshold_db!r})"}
    if not math.isfinite(min_length_s) or min_length_s < SILENCE_MIN_LENGTH_S:
        return {"ok": False, "error": f"min_length_s must be at least {SILENCE_MIN_LENGTH_S} seconds (got {min_length_s!r})"}
    return await reaper_call("FindSilence", track_index, -1 if item_index is None else item_index,
                             threshold_db, min_length_s, timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def measure_loudness(
    track_index: int = -1,
    item_index: Optional[int] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
) -> dict:
    """
    Measure loudness as REAPER's loudness window does: integrated LUFS, short-term and
    momentary max, loudness range, sample peak, plus true peak.

    Target: the master (default), a track, or one item (its track's output over the item,
    other items muted). start_time/end_time limit it to a range. It runs a render dry run, so
    it writes no files, puts selections back and adds no undo step. Measuring the master marks
    the project as modified, even though nothing in it changes.

    Returns:
        integrated_lufs, short_term_max_lufs, momentary_max_lufs, loudness_range_lu,
        sample_peak_dbfs, true_peak_dbtp, samples_over_0dbfs, duration; audible_seconds, how
        long the target plays above REAPER_MEASURE_AUDIBLE_DB; silent: true when nothing at the
        output rises above that level (sample_peak_dbfs still shows any noise); a note when a figure is approximate or unavailable, or when the
        target plays for under half the range; missing_files as in render_project.
    """
    return await reaper_call("MeasureLoudness", *_measure_args(track_index, item_index, start_time, end_time),
                             timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def measure_spectrum(
    track_index: int = -1,
    item_index: Optional[int] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
) -> dict:
    """
    Measure tonal balance and stereo image: octave-band levels (31.5 Hz to 16 kHz),
    spectral centroid, tilt in dB per octave, stereo correlation overall and below 150 Hz,
    side-to-mid level and left/right balance.

    Same targets and range as measure_loudness, with its audible_seconds, silent and notes;
    a note also says when only one channel carries sound, where correlation and balance do
    not apply. Levels are dBFS with a full-scale sine at 0, as in REAPER. Needs the
    TwelveTake MCP Analyzer, which --install-bridge installs.
    """
    return await reaper_call("MeasureSpectrum", *_measure_args(track_index, item_index, start_time, end_time),
                             timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def render_region(
    region_index: int,
    output_path: str,
    tail_seconds: float = 0,
    overwrite: bool = False,
    skip_postprocessing: bool = False,
    delay_seconds: Optional[float] = None,
    sound_threshold_db: float = -60,
) -> dict:
    """
    Render the master mix over the region get_regions numbers region_index, from its start to its end. render_project's other options and its response apply, plus `region` {index, name, start, end}.
    """
    regions = await reaper_call("GetProjectRegions")
    if not regions.get("ok"):
        return regions
    region = next((r for r in regions.get("regions") or [] if r.get("index") == region_index), None)
    if region is None:
        return {"ok": False, "error": f"No region numbered {region_index}"}
    result = await render_project(
        output_path,
        start_time=region["start"],
        end_time=region["end"],
        tail_seconds=tail_seconds,
        overwrite=overwrite,
        skip_postprocessing=skip_postprocessing,
        delay_seconds=delay_seconds,
        sound_threshold_db=sound_threshold_db,
    )
    result["region"] = {k: region.get(k) for k in ("index", "name", "start", "end")}
    return result


# --- MIXING AND EDITING ---

SEND_MODES = ("post-fader", "pre-fx", "post-fx", "pre-receive")
NORMALIZE_TARGETS = ("peak", "true_peak", "rms", "lufs_i", "lufs_m_max", "lufs_s_max")
RIPPLE_MODES = ("none", "track", "all")
FX_PARAMS_LIMIT = 100


def _fx_location(item_index: Optional[int], take_index: Optional[int]) -> tuple:
    if item_index is None:
        return -1, -1
    return item_index, -1 if take_index is None else take_index


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_sends(track_index: int) -> dict:
    """
    Read a track's routing: every send, receive and hardware output.

    Returns:
        sends: [{send_index, dest_track, dest_name, volume_db, pan, mute, mode, phase_inverted, mono,
        src_channels, dest_channels}]; receives: the same with receive_index, src_track, src_name;
        hardware_outputs: [{index, output_channels, volume_db, pan, mute, mode}]. mode is post-fader,
        pre-fx, post-fx or pre-receive (REAPER 7.78+, used for MIDI to a drum or sampler plugin). Channel
        values are REAPER's, as set_send_source_channels takes them; src_channels -1 is a send with no audio.
    """
    if track_index < -1:
        return {"ok": False, "error": f"track_index must be >= -1 (got {track_index})"}
    return await reaper_call("GetTrackSends", track_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_send(track_index: int, send_index: int, volume_db: Optional[float] = None,
                   pan: Optional[float] = None, mute: Optional[bool] = None, mode: Optional[str] = None,
                   phase_inverted: Optional[bool] = None, mono: Optional[bool] = None) -> dict:
    """
    Change a send's settings; settings left out stay as they are.

    Args:
        pan: -1 (left) to 1 (right).
        mode: post-fader, pre-fx, post-fx or pre-receive.

    Returns:
        The send as get_track_sends reports it.
    """
    err = _validate_indices(track_index=track_index, send_index=send_index)
    if err:
        return err
    if mode is not None and mode not in SEND_MODES:
        return {"ok": False, "error": f"mode must be one of {', '.join(SEND_MODES)} (got {mode!r})"}
    settings = {k: v for k, v in {"volume_db": volume_db, "pan": pan, "mute": mute, "mode": mode,
                                  "phase_inverted": phase_inverted, "mono": mono}.items() if v is not None}
    if not settings:
        return {"ok": False, "error": "Nothing to change: give volume_db, pan, mute, mode, phase_inverted or mono"}
    return await reaper_call("SetSend", track_index, send_index, settings)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_fx_params(track_index: int, fx_index: int, item_index: Optional[int] = None,
                        take_index: Optional[int] = None, name_contains: Optional[str] = None,
                        offset: int = 0, limit: int = FX_PARAMS_LIMIT) -> dict:
    """
    Read a plugin's controls with their values as the plugin shows them ("-6.0 dB", "4:1", "On").
    Works for any plugin. Give item_index (and take_index, default the active take) for an FX on
    an item instead of the track. Instruments can have thousands of controls: filter by name and page
    with offset and limit.

    Returns:
        fx_name; params: [{index, name, display, normalized, toggle, steps}] (steps: how many settings
        a stepped control has); total matching; truncated.
    """
    err = _validate_indices(fx_index=fx_index, offset=offset,
                            **({} if item_index is None else {"item_index": item_index}),
                            **({} if take_index is None else {"take_index": take_index}))
    if err:
        return err
    if limit < 1:
        return {"ok": False, "error": f"limit must be at least 1 (got {limit})"}
    item, take = _fx_location(item_index, take_index)
    return await reaper_call("GetFXParams", track_index, fx_index, item, take, name_contains or "", offset, limit)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_fx_param(track_index: int, fx_index: int, param: Union[str, int], value: Union[str, float],
                       item_index: Optional[int] = None, take_index: Optional[int] = None) -> dict:
    """
    Set a plugin control the way the plugin shows it, for any plugin. param is the control's name
    (or part of it) or its index; value is what the control should read: "-6 dB", "4:1", "120 ms",
    "Vintage", "On", or a number in the control's own units. The change is read back; a name that
    matches several controls is refused with the matches listed.

    Returns:
        param_index, name, display_before, display, normalized, exact (display matches value).
    """
    err = _validate_indices(fx_index=fx_index,
                            **({} if item_index is None else {"item_index": item_index}),
                            **({} if take_index is None else {"take_index": take_index}))
    if err:
        return err
    if isinstance(value, float) and not math.isfinite(value):
        return {"ok": False, "error": f"value must be a finite number or text (got {value!r})"}
    item, take = _fx_location(item_index, take_index)
    return await reaper_call("SetFXParam", track_index, fx_index, item, take, param, value)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_installed_fx(name_contains: Optional[str] = None, kind: Optional[str] = None) -> dict:
    """
    List the plugins installed in REAPER, so only ones the user owns are suggested or added. Names
    are as track_fx_add_by_name takes them.

    Args:
        kind: VST3, VST, CLAP, JS, AU, LV2, DX or REAPER.

    Returns:
        plugins: [{name, kind, instrument}]; total.
    """
    return await reaper_call("ListInstalledFX", name_contains or "", kind or "")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def glue_items(track_index: int, item_indices: List[int]) -> dict:
    """
    Glue items on a track into one new item and audio file (take FX included), ignoring the time
    selection. Gaps between the items become silence in the new file.

    Returns:
        items: the new item(s) [{item_index, position, length, take_index, file}].
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    return await reaper_call("GlueItems", track_index, list(item_indices), timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def reverse_items(track_index: int, item_indices: List[int], reversed: bool = True) -> dict:
    """
    Play audio items backwards (reversed=True) or forwards again. Sets the state, so repeating a call
    changes nothing.

    Returns:
        items: [{item_index, reversed}]; changed.
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    return await reaper_call("ReverseItems", track_index, list(item_indices), reversed)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def normalize_items(track_index: int, item_indices: List[int], target: str = "peak",
                          level_db: float = -1.0, together: bool = False, dry_run: bool = False) -> dict:
    """
    Bring audio items to a level by setting their take volume; the audio files are not changed.
    Measured from the item's audio before item volume, fades and FX.

    Args:
        target: peak, true_peak, rms, lufs_i (integrated loudness, as streaming services measure),
            lufs_m_max or lufs_s_max.
        level_db: dBFS for peak and rms, LUFS for the loudness targets (streaming services play at
            about -14 LUFS).
        together: one gain for all, so the loudest reaches level_db and the balance between them stays.
        dry_run: report the volumes without changing anything.

    Returns:
        items: [{item_index, take_volume_db_before, take_volume_db}]; applied.
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    if target not in NORMALIZE_TARGETS:
        return {"ok": False, "error": f"target must be one of {', '.join(NORMALIZE_TARGETS)} (got {target!r})"}
    if not math.isfinite(level_db):
        return {"ok": False, "error": f"level_db must be a number (got {level_db!r})"}
    return await reaper_call("NormalizeItems", track_index, list(item_indices), target, level_db, together,
                             dry_run, timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_item_rate(track_index: int, item_index: int, rate: Optional[float] = None,
                        pitch_semitones: Optional[float] = None, preserve_pitch: Optional[bool] = None,
                        keep_length: bool = False) -> dict:
    """
    Change an audio item's speed and pitch. A rate change also changes the item's length so the same
    audio plays (0.5 is half speed and twice as long) unless keep_length. preserve_pitch keeps the
    pitch while the speed changes; pitch_semitones shifts the pitch.

    Returns:
        rate, pitch_semitones, preserve_pitch, length.
    """
    err = _validate_indices(track_index=track_index, item_index=item_index)
    if err:
        return err
    settings = {k: v for k, v in {"rate": rate, "pitch_semitones": pitch_semitones,
                                  "preserve_pitch": preserve_pitch}.items() if v is not None}
    if not settings:
        return {"ok": False, "error": "Nothing to change: give rate, pitch_semitones or preserve_pitch"}
    settings["keep_length"] = keep_length
    return await reaper_call("SetItemRate", track_index, item_index, settings)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def render_item_fx(track_index: int, item_indices: List[int], include_track_fx: bool = False) -> dict:
    """
    Print items' FX into a new active take; the original take stays. By default only the item's own
    FX; include_track_fx also prints the track's FX, which stay on the track.

    Returns:
        items: [{item_index, position, length, take_index, file}]; with include_track_fx, a note when
        the track's FX would now process the audio a second time.
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    return await reaper_call("RenderItemFX", track_index, list(item_indices), include_track_fx,
                             timeout=RENDER_TIMEOUT)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def remove_silence(track_index: int, item_index: Optional[int] = None, threshold_db: float = -40,
                         min_length_s: float = 0.5, padding_s: float = 0.1, fade_s: float = 0.01,
                         ripple: str = "none") -> dict:
    """
    Cut the quiet stretches out of one item or every audio item on a track, as find_silence finds
    them. padding_s of each quiet stretch is kept next to the sound so breaths and tails survive, and
    the new edges get fade_s fades. ripple: none leaves gaps; track moves the rest of this track
    earlier; all moves everything later in the project, markers included, and is refused if another
    track has audio during a cut. Automation does not move.

    Returns:
        removed: [{start, end, length}] in the original timeline; removed_s; items_deleted; skipped.
    """
    err = _validate_indices(track_index=track_index,
                            **({} if item_index is None else {"item_index": item_index}))
    if err:
        return err
    if ripple not in RIPPLE_MODES:
        return {"ok": False, "error": f"ripple must be one of {', '.join(RIPPLE_MODES)} (got {ripple!r})"}
    if not math.isfinite(min_length_s) or min_length_s < SILENCE_MIN_LENGTH_S:
        return {"ok": False, "error": f"min_length_s must be at least {SILENCE_MIN_LENGTH_S} seconds (got {min_length_s!r})"}
    for name, v in (("padding_s", padding_s), ("fade_s", fade_s)):
        if not math.isfinite(v) or v < 0:
            return {"ok": False, "error": f"{name} must be 0 or more (got {v!r})"}
    return await reaper_call("RemoveSilence", track_index, -1 if item_index is None else item_index,
                             threshold_db, min_length_s, padding_s, fade_s, ripple, timeout=RENDER_TIMEOUT)


# --- TIMING AND DELIVERY ---

RIPPLE_MODES_EDITING = ("off", "track", "all")
DRUM_NAME_MODES = ("auto", "gm", "none")
METADATA_FIELDS = ("title", "artist", "album", "year", "genre", "track_number", "isrc", "comment")


def _given(**values) -> dict:
    return {key: value for key, value in values.items() if value is not None}


def _finite_or_error(**values) -> Optional[dict]:
    for name, value in values.items():
        if value is not None and not (isinstance(value, (int, float)) and math.isfinite(value)):
            return {"ok": False, "error": f"{name} must be a number (got {value!r})"}
    return None


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_tempo_marker(bpm: Optional[float] = None, bar: Optional[int] = None, position: Optional[float] = None,
                           numerator: Optional[int] = None, denominator: Optional[int] = None, ramp: bool = False,
                           keep_audio_in_place: bool = False, ramp_to_bpm: Optional[float] = None,
                           ramp_to_bar: Optional[int] = None) -> dict:
    """
    Add a tempo and/or time signature change at a bar (as REAPER numbers them) or a position in
    seconds. A change already at that spot is edited instead. ramp: the tempo moves gradually to
    the next marker's tempo; a marker given only a time signature keeps following the tempo before
    it and has no tempo to ramp to. ramp_to_bpm with ramp_to_bar makes a whole gradual change in one
    step ("speed up from bar 5 to 160 by bar 9"): the tempo starts at bpm (default: the tempo already
    playing there) and reaches ramp_to_bpm on the downbeat of ramp_to_bar, keeping any time signature
    there; refused if a tempo marker lies in between. Audio and MIDI after the change move and change
    speed as the project's timebase says, as when done by hand; keep_audio_in_place keeps audio items'
    time, length and speed (MIDI still follows).

    Returns:
        tempo_markers, marker_index, ramp_end_index (with ramp_to_bar), moved (items whose position,
        length or rate changed), kept_in_place (count).
    """
    err = _finite_or_error(bpm=bpm, position=position, ramp_to_bpm=ramp_to_bpm)
    if err:
        return err
    return await reaper_call("AddTempoMarker", _given(bpm=bpm, bar=bar, position=position, numerator=numerator,
                                                      denominator=denominator, ramp=ramp,
                                                      keep_audio_in_place=keep_audio_in_place,
                                                      ramp_to_bpm=ramp_to_bpm, ramp_to_bar=ramp_to_bar))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_tempo_marker(marker_index: int, bpm: Optional[float] = None, bar: Optional[int] = None,
                           position: Optional[float] = None, numerator: Optional[int] = None,
                           denominator: Optional[int] = None, ramp: Optional[bool] = None,
                           keep_audio_in_place: bool = False) -> dict:
    """
    Change a tempo marker (index from get_tempo): only the given values change; bar or position
    moves it. Same response and keep_audio_in_place as add_tempo_marker.
    """
    err = _validate_indices(marker_index=marker_index) or _finite_or_error(bpm=bpm, position=position)
    if err:
        return err
    return await reaper_call("SetTempoMarker", marker_index,
                             _given(bpm=bpm, bar=bar, position=position, numerator=numerator,
                                    denominator=denominator, ramp=ramp, keep_audio_in_place=keep_audio_in_place))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_tempo_marker(marker_index: int, keep_audio_in_place: bool = False) -> dict:
    """Delete a tempo marker (index from get_tempo). Same response as add_tempo_marker."""
    err = _validate_indices(marker_index=marker_index)
    if err:
        return err
    return await reaper_call("DeleteTempoMarker", marker_index, keep_audio_in_place)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def convert_position(seconds: Optional[float] = None, bar: Optional[int] = None, beat: float = 1.0) -> dict:
    """
    Convert seconds to bar and beat, or a bar (and beat, 1 = the downbeat) to seconds, through
    every tempo and time signature change. Bars are numbered as REAPER shows them.

    Returns:
        seconds, bar, beat, numerator, denominator, bpm (at that point).
    """
    err = _finite_or_error(seconds=seconds, beat=beat)
    if err:
        return err
    return await reaper_call("ConvertPosition", _given(seconds=seconds, bar=bar, beat=None if seconds is not None else beat))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_metronome(enabled: Optional[bool] = None) -> dict:
    """Turn REAPER's metronome on or off; with no argument, report whether it is on."""
    return await reaper_call("SetMetronome", _given(enabled=enabled))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_ripple_editing(mode: Optional[str] = None) -> dict:
    """
    Set ripple editing: off, track (moves later items on the same track) or all (every track).
    With no argument, report the mode.
    """
    if mode is not None and mode not in RIPPLE_MODES_EDITING:
        return {"ok": False, "error": f"mode must be one of {', '.join(RIPPLE_MODES_EDITING)} (got {mode!r})"}
    return await reaper_call("SetRippleEditing", _given(mode=mode))


async def _region_bounds(region_index: int):
    regions = await reaper_call("GetProjectRegions")
    if not regions.get("ok"):
        return None, regions
    region = next((r for r in regions.get("regions") or [] if r.get("index") == region_index), None)
    if region is None:
        return None, {"ok": False, "error": f"No region numbered {region_index}"}
    return region, None


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def render_stems(output_folder: str, track_indices: Optional[List[int]] = None, through_master: bool = False,
                       start_time: Optional[float] = None, end_time: Optional[float] = None,
                       region_index: Optional[int] = None, name_pattern: str = "$track", overwrite: bool = False,
                       skip_postprocessing: bool = False) -> dict:
    """
    Render one WAV file per track into output_folder. Default tracks: every track with its own
    items; a folder track renders its whole folder. Each stem has the track's FX, volume and pan;
    through_master adds the master's FX and fader (one render per track). Range: the whole project,
    start_time/end_time, or a region. name_pattern uses REAPER's wildcards ($track, $tracknumber,
    $project); repeated track names get the track number. Existing files are refused unless
    overwrite.

    Returns:
        stems: [{track_index, track_name, file, peak_dbfs, silent}], folder; a note names silent stems.
    """
    err = _finite_or_error(start_time=start_time, end_time=end_time)
    if err:
        return err
    if region_index is not None:
        if start_time is not None or end_time is not None:
            return {"ok": False, "error": "Give region_index or start_time and end_time, not both"}
        region, err = await _region_bounds(region_index)
        if err:
            return err
        start_time, end_time = region["start"], region["end"]
    if track_indices is not None:
        err = _validate_indices(**{f"track_indices[{i}]": t for i, t in enumerate(track_indices)})
        if err:
            return err
    passes = 1
    if through_master:
        count = len(track_indices) if track_indices is not None else None
        if count is None:
            tracks = await reaper_call("CountTracks", 0)
            count = int(tracks.get("ret") or 1) if tracks.get("ok") else 1
        passes = max(1, count)
    return await reaper_call("RenderStems",
                             _given(folder=output_folder, tracks=track_indices, through_master=through_master,
                                    start_time=start_time, end_time=end_time, pattern=name_pattern,
                                    overwrite=overwrite, skip_postprocessing=skip_postprocessing),
                             timeout=RENDER_TIMEOUT * passes)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def render_regions(output_folder: str, region_indices: Optional[List[int]] = None,
                         name_pattern: Optional[str] = None, tail_seconds: float = 0, overwrite: bool = False,
                         skip_postprocessing: bool = False) -> dict:
    """
    Render the master mix of each region (numbers from get_regions; default all) to its own WAV
    file in output_folder, named after the region, with the region number added when names
    repeat. name_pattern may use $region and $regionnumber. Existing files are refused unless
    overwrite.

    Returns:
        files: [{region_index, name, start, end, file, peak_dbfs, silent}], folder.
    """
    err = _finite_or_error(tail_seconds=tail_seconds)
    if err:
        return err
    count = len(region_indices) if region_indices is not None else None
    if count is None:
        regions = await reaper_call("GetProjectRegions")
        count = len(regions.get("regions") or []) if regions.get("ok") else 1
    return await reaper_call("RenderRegions",
                             _given(folder=output_folder, regions=region_indices, pattern=name_pattern,
                                    tail=tail_seconds, overwrite=overwrite, skip_postprocessing=skip_postprocessing),
                             timeout=RENDER_TIMEOUT * max(1, count))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_render_metadata() -> dict:
    """The title, artist and other details written into rendered files, and whether embedding is on."""
    return await reaper_call("GetRenderMetadata")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_render_metadata(title: Optional[str] = None, artist: Optional[str] = None,
                              album: Optional[str] = None, year: Optional[str] = None,
                              genre: Optional[str] = None, track_number: Optional[str] = None,
                              isrc: Optional[str] = None, comment: Optional[str] = None) -> dict:
    """
    Set the details written into rendered WAV, MP3 and FLAC files; "" clears one. Setting any
    turns on the project's "Embed metadata" render option (embed_turned_on).
    """
    fields = _given(title=title, artist=artist, album=album, year=year, genre=genre, track_number=track_number,
                    isrc=isrc, comment=comment)
    if not fields:
        return {"ok": False, "error": "Nothing to change: give title, artist, album, year, genre, track_number, "
                                      "isrc or comment"}
    return await reaper_call("SetRenderMetadata", {key: str(value) for key, value in fields.items()})


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def save_fx_chain(track_index: int, name: str, fx_indices: Optional[List[int]] = None,
                        item_index: Optional[int] = None, take_index: Optional[int] = None,
                        overwrite: bool = False) -> dict:
    """
    Save a track's FX (or an item's take FX), all or fx_indices, with their settings as an FX
    chain in REAPER's FX chains folder, by name.
    """
    err = _validate_indices(**_given(item_index=item_index, take_index=take_index))
    if err:
        return err
    location = _fx_location(item_index, take_index)
    return await reaper_call("SaveFXChain", track_index, name, list(fx_indices or []),
                             location[0], location[1], overwrite)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def load_fx_chain(track_index: int, name: str, position: Optional[int] = None,
                        item_index: Optional[int] = None, take_index: Optional[int] = None) -> dict:
    """
    Add a saved FX chain to a track (or an item's take), at the end or at position.

    Returns:
        fx: [{fx_index, name}] added.
    """
    err = _validate_indices(**_given(position=position, item_index=item_index, take_index=take_index))
    if err:
        return err
    location = _fx_location(item_index, take_index)
    return await reaper_call("LoadFXChain", track_index, name, -1 if position is None else position,
                             location[0], location[1],
                             timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_fx_chains(name_contains: str = "") -> dict:
    """List saved FX chains. loadable is false for chains in subfolders, which REAPER loads only by hand."""
    return await reaper_call("ListFXChains", name_contains)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def save_track_template(track_indices: List[int], name: str, include_items: bool = False,
                              overwrite: bool = False) -> dict:
    """
    Save tracks as a REAPER track template by name ("Guitars/Rhythm" saves in a subfolder). A
    folder track brings its children. Items are left out unless include_items.
    """
    err = _validate_indices(**{f"track_indices[{i}]": t for i, t in enumerate(track_indices)})
    if err:
        return err
    return await reaper_call("SaveTrackTemplate", list(track_indices), name, include_items, overwrite)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def apply_track_template(name: str, after_track_index: Optional[int] = None) -> dict:
    """
    Add the tracks of a saved track template after after_track_index (-1 = at the top; default
    at the end).

    Returns:
        tracks: [{track_index, name}] added.
    """
    return await reaper_call("ApplyTrackTemplate", name, -2 if after_track_index is None else after_track_index,
                             timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_track_templates(name_contains: str = "") -> dict:
    """List saved track templates by name."""
    return await reaper_call("ListTrackTemplates", name_contains)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def measure_tracks(track_indices: Optional[List[int]] = None, start_time: Optional[float] = None,
                         end_time: Optional[float] = None, spectrum: bool = False) -> dict:
    """
    Measure many tracks (default every track) in one pass: measure_loudness's figures for each,
    and with spectrum also measure_spectrum's. Each track is measured at its output, after its FX
    and fader; a folder track includes its children. List -1 for the master.

    Returns:
        tracks: [{track_index, name, ...measure_loudness fields}], missing_files.
    """
    err = _finite_or_error(start_time=start_time, end_time=end_time)
    if err:
        return err
    if track_indices is not None:
        err = _validate_indices(**{f"track_indices[{i}]": t for i, t in enumerate(track_indices) if t != -1})
        if err:
            return err
    return await reaper_call("MeasureTracks",
                             _given(tracks=track_indices, start_time=start_time, end_time=end_time,
                                    spectrum=spectrum, audible_db=MEASURE_AUDIBLE_DB),
                             timeout=RENDER_TIMEOUT)


REGION_KEYS = frozenset({"name", "start", "end", "start_bar", "end_bar", "color"})


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_regions(regions: List[dict]) -> dict:
    """
    Add many regions in one step, for marking a song's sections. Each region: {name, start, end}
    in seconds, or {name, start_bar, end_bar} with end_bar included; optional color.

    Returns:
        regions: [{index, name, start, end}].
    """
    if not regions:
        return {"ok": False, "error": "regions must list at least one region"}
    cleaned = []
    for number, region in enumerate(regions, 1):
        if not isinstance(region, dict):
            return {"ok": False, "error": f"Region {number} must be an object"}
        unknown = sorted(set(region) - REGION_KEYS)
        if unknown:
            return {"ok": False, "error": f"Region {number} has unknown keys: {', '.join(unknown)}"}
        cleaned.append({key: value for key, value in region.items() if value is not None})
    return await reaper_call("AddRegions", cleaned)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def summarize_midi_by_bar(track_index: int, item_index: Optional[int] = None,
                                start_bar: Optional[int] = None, end_bar: Optional[int] = None,
                                drum_names: str = "auto") -> dict:
    """
    Summarize a MIDI part bar by bar, to find a song's sections: per bar the notes played with
    counts, lowest and highest note and average velocity; changes lists the bars where the set of
    notes changes, where sections usually start. Default every MIDI item on the track. drum_names:
    auto (the track's note names, else General MIDI drum names on channel 10), gm, or none.

    Returns:
        bars: [{bar, notes, pitches: [{pitch, name, count}], low, high, low_name, high_name,
        velocity}], changes: [{bar, added, removed}], notes.
    """
    if drum_names not in DRUM_NAME_MODES:
        return {"ok": False, "error": f"drum_names must be one of {', '.join(DRUM_NAME_MODES)} (got {drum_names!r})"}
    err = _validate_indices(track_index=track_index, **_given(item_index=item_index))
    if err:
        return err
    return await reaper_call("MidiByBar", track_index,
                             _given(item_index=item_index, start_bar=start_bar, end_bar=end_bar, drum_names=drum_names))


# --- OPEN PROJECTS ---

PROJECT_SET_SUFFIX = ".RPL"
MATCH_LEVELS = {"loudest_passage": "short_term_max_lufs", "whole_song": "integrated_lufs"}
_mix_cache = {}


def _public_project(project: dict) -> dict:
    return {key: value for key, value in project.items() if key not in ("id", "changes")}


async def _open_projects() -> tuple:
    listed = await reaper_call("ListProjects")
    if not listed.get("ok"):
        return [], 0, listed
    every = listed.get("projects") or []
    allowed = [p for p in every
               if not ALLOWED_PATHS or (path_is_approved(p["path"], ALLOWED_PATHS) if p["path"] else ALLOW_UNSAVED)]
    return allowed, len(every) - len(allowed), None


def _find_project(projects: list, wanted) -> tuple:
    if isinstance(wanted, bool) or not isinstance(wanted, (int, str)):
        return None, "Give a project's index or name"
    if isinstance(wanted, int):
        match = next((p for p in projects if p["index"] == wanted), None)
        return match, None if match else f"No open project has index {wanted}"
    text = wanted.strip()
    if not text:
        return None, "Give a project's index or name"
    path = os.path.normcase(os.path.normpath(text))
    folded = text.casefold()
    for test in (
        lambda p: p["path"] and os.path.normcase(os.path.normpath(p["path"])) == path,
        lambda p: p["name"].casefold() == folded,
        lambda p: folded in p["name"].casefold(),
    ):
        matches = [p for p in projects if test(p)]
        if len(matches) == 1:
            return matches[0], None
        if matches:
            return None, (f"{text!r} matches {len(matches)} open projects; use an index: "
                          + ", ".join(f"{p['index']} {p['name'] or '(unsaved)'}" for p in matches))
    return None, f"No open project matches {text!r}"


async def _chosen_projects(projects: Optional[list]) -> tuple:
    every, _, err = await _open_projects()
    if err:
        return [], [], err
    if projects is None:
        return every, every, None
    chosen = []
    for wanted in projects:
        match, problem = _find_project(every, wanted)
        if problem:
            return [], every, {"ok": False, "error": problem}
        if match["id"] not in [p["id"] for p in chosen]:
            chosen.append(match)
    if not chosen:
        return [], every, {"ok": False, "error": "projects must list at least one project"}
    return chosen, every, None


@contextlib.contextmanager
def _working_in(project: dict):
    token = _project_for_call.set(project["id"])
    try:
        yield
    finally:
        _project_for_call.reset(token)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_open_projects() -> dict:
    """
    List every project open in REAPER's tabs. The other tools work on the one in front.

    Returns:
        projects: [{index, name, path, front, unsaved_changes, length, tempo, track_count}];
        working_in, the project switch_project holds this session to.
    """
    projects, hidden, err = await _open_projects()
    if err:
        return err
    held = next((p["name"] for p in projects if p["id"] == _held_project["id"]), None)
    result = {"ok": True, "projects": [_public_project(p) for p in projects], "working_in": held}
    if hidden:
        result["note"] = f"{hidden} open project(s) are outside the folders in REAPER_MCP_ALLOWED_PATHS and are not listed."
    return result


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def switch_project(project: Union[int, str], hold: bool = True) -> dict:
    """
    Bring an open project to the front by index or name (part of a name is enough), so the other
    tools work on it. hold keeps this session to it: if the user brings another tab to the front,
    calls are refused instead of changing the wrong song. hold=False ends that.
    """
    projects, _, err = await _open_projects()
    if err:
        return err
    match, problem = _find_project(projects, project)
    if problem:
        return {"ok": False, "error": problem}
    result = await reaper_call("SwitchProject", match["id"])
    if not result.get("ok"):
        return result
    _held_project["id"] = match["id"] if hold else None
    return {"ok": True, "project": _public_project(result["project"]), "held": hold}


async def _follow_front_project() -> None:
    if not _held_project["id"]:
        return
    listed = await reaper_call("ListProjects")
    front = next((p for p in listed.get("projects") or [] if p.get("front")), None)
    if front:
        _held_project["id"] = front["id"]


async def _measure_mixes(chosen: list, every: list) -> tuple:
    front = next((p for p in every if p.get("front")), None)
    measured, problem = [], None
    for project in chosen:
        cached = _mix_cache.get(project["id"])
        if cached and cached["changes"] == project["changes"]:
            measured.append((project, cached["mix"]))
            continue
        switched = await reaper_call("SwitchProject", project["id"])
        if not switched.get("ok"):
            problem = switched
            break
        with _working_in(project):
            mix = await reaper_call("MeasureMix", -1, -1, MEASURE_AUDIBLE_DB, timeout=RENDER_TIMEOUT)
        if not mix.get("ok") and mix.get("wrong_project"):
            problem = mix
            break
        after = await reaper_call("ListProjects")
        changes = next((p["changes"] for p in after.get("projects") or [] if p["id"] == project["id"]), None)
        if mix.get("ok") and changes is not None:
            _mix_cache[project["id"]] = {"changes": changes, "mix": mix}
        measured.append((project, mix))
    if front:
        await reaper_call("SwitchProject", front["id"])
    return measured, problem


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def measure_projects(projects: Optional[List[Union[int, str]]] = None, bands: bool = False) -> dict:
    """
    Measure the whole master mix of every open project, or the ones listed, the same way, to
    compare the songs of an album: measure_loudness's figures, centroid, tilt and stereo figures
    for each. bands adds measure_spectrum's octave bands. Songs that have not changed since they
    were last measured are not measured again. Long: one render dry run per song.

    Returns:
        projects: [{index, name, ...}], spread_lu: {loudest_passage, whole_song}.
    """
    chosen, every, err = await _chosen_projects(projects)
    if err:
        return err
    measured, problem = await _measure_mixes(chosen, every)
    songs = []
    for project, mix in measured:
        skip = {"ok", "id", "target"} | (set() if bands else {"bands"})
        songs.append({"index": project["index"], "name": project["name"],
                      **{key: value for key, value in mix.items() if key not in skip}})
    result = {"ok": problem is None, "projects": songs}
    spread = {}
    for basis, field in MATCH_LEVELS.items():
        levels = [s[field] for s in songs if s.get(field) is not None and not s.get("silent")]
        if len(levels) > 1:
            spread[basis] = round(max(levels) - min(levels), 2)
    result["spread_lu"] = spread
    if problem:
        result["error"] = problem.get("error") or "Measuring stopped before the last project"
    return result


def plan_level_match(songs: list, basis: str, target_lufs: Optional[float], max_true_peak_db: float) -> dict:
    field = MATCH_LEVELS[basis]
    usable, skipped = [], []
    for song in songs:
        peak = song.get("true_peak_dbtp")
        if peak is None:
            peak = song.get("sample_peak_dbfs")
        if song.get("silent") or song.get(field) is None or peak is None:
            skipped.append(song["name"])
        else:
            usable.append((song, song[field], peak))
    if not usable:
        return {"target_lufs": None, "limited_by": None, "projects": [], "skipped": skipped}
    limited_by = None
    if target_lufs is None:
        reach = [(level + max_true_peak_db - peak, song["name"]) for song, level, peak in usable]
        target_lufs, limited_by = min(reach)
    plan = []
    for song, level, peak in usable:
        wanted = target_lufs - level
        gain = min(wanted, max_true_peak_db - peak)
        entry = {"index": song["index"], "name": song["name"], "level_lufs": round(level, 2),
                 "true_peak_dbtp": round(peak, 2), "gain_db": round(gain, 2),
                 "new_true_peak_dbtp": round(peak + gain, 2)}
        if wanted - gain > 0.005:
            entry["short_of_target_db"] = round(wanted - gain, 2)
        plan.append(entry)
    return {"target_lufs": round(target_lufs, 2), "limited_by": limited_by, "projects": plan, "skipped": skipped}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def match_projects(target_lufs: Optional[float] = None, basis: str = "loudest_passage",
                         max_true_peak_db: float = -1.0, projects: Optional[List[Union[int, str]]] = None,
                         apply: bool = False) -> dict:
    """
    Work out the master fader change that brings the open projects to like levels, and with apply
    make it. basis: loudest_passage (short-term max, so quiet songs stay quiet) or whole_song
    (integrated). Without target_lufs, the highest level every song reaches with true peaks at or
    under max_true_peak_db; limited_by names the song that sets it. Preview first.

    Returns:
        target_lufs, limited_by, projects: [{index, name, level_lufs, true_peak_dbtp, gain_db,
        new_true_peak_dbtp, short_of_target_db, applied}], skipped (silent songs).
    """
    if basis not in MATCH_LEVELS:
        return {"ok": False, "error": f"basis must be one of {', '.join(MATCH_LEVELS)} (got {basis!r})"}
    err = _finite_or_error(target_lufs=target_lufs, max_true_peak_db=max_true_peak_db)
    if err:
        return err
    chosen, every, err = await _chosen_projects(projects)
    if err:
        return err
    measured, problem = await _measure_mixes(chosen, every)
    if problem:
        return problem
    failed = [f"{p['name']}: {mix.get('error')}" for p, mix in measured if not mix.get("ok")]
    if failed:
        return {"ok": False, "error": "These projects could not be measured: " + "; ".join(failed)}
    plan = plan_level_match([{**mix, "index": p["index"], "name": p["name"]} for p, mix in measured],
                            basis, target_lufs, max_true_peak_db)
    result = {"ok": True, "basis": basis, **plan}
    if not apply:
        return result
    front = next((p for p in every if p.get("front")), None)
    by_index = {p["index"]: p for p, _ in measured}
    for entry in plan["projects"]:
        project = by_index[entry["index"]]
        entry["applied"] = False
        if abs(entry["gain_db"]) < 0.005:
            entry["applied"] = True
            continue
        step = await reaper_call("SwitchProject", project["id"])
        if step.get("ok"):
            with _working_in(project):
                step = await reaper_call("GetMediaTrackInfo_Value", -1, "D_VOL")
                if step.get("ok"):
                    step = await reaper_call("SetMediaTrackInfo_Value", -1, "D_VOL",
                                             step["ret"] * db_to_linear(entry["gain_db"]))
        if not step.get("ok"):
            result["ok"] = False
            result["error"] = f"Stopped at {entry['name']}: {step.get('error')}"
            break
        entry["applied"] = True
    if front:
        await reaper_call("SwitchProject", front["id"])
    return result


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def split_instrument_outputs(track_index: int, outputs: Optional[List[dict]] = None,
                                   bus_name: Optional[str] = None, fx_index: Optional[int] = None,
                                   measure: bool = True, drop_silent: bool = True,
                                   start_time: Optional[float] = None, end_time: Optional[float] = None) -> dict:
    """
    Put a multi-output instrument's stereo outputs (a drum plugin's kick, snare, toms) on their own
    tracks inside a new bus folder. The plugin must already send each piece to its own output, which
    is set in its own mixer. outputs names them: [{channel: 3, name: "Kick"}], channel being the
    first of the pair; default every pair. measure plays them once (start_time/end_time limits it)
    to report levels and find silent ones; drop_silent leaves out unnamed outputs with no sound.

    Returns:
        bus_track_index, outputs: [{track_index, name, channels, integrated_lufs, sample_peak_dbfs,
        centroid_hz, silent}], silent_outputs_removed. A low centroid is a kick, a high one cymbals.
    """
    err = _validate_indices(track_index=track_index, **_given(fx_index=fx_index)) \
        or _finite_or_error(start_time=start_time, end_time=end_time)
    if err:
        return err
    if (start_time is None) != (end_time is None):
        return {"ok": False, "error": "Give start_time and end_time together"}
    for number, output in enumerate(outputs or [], 1):
        if not isinstance(output, dict) or set(output) != {"channel", "name"} \
                or not isinstance(output["name"], str) or not output["name"].strip():
            return {"ok": False, "error": f"Output {number} must be {{channel, name}}"}
    return await reaper_call("SplitInstrument",
                             _given(track_index=track_index, outputs=outputs, bus_name=bus_name, fx_index=fx_index,
                                    measure=measure, drop_silent=drop_silent, start_time=start_time,
                                    end_time=end_time, audible_db=MEASURE_AUDIBLE_DB),
                             timeout=RENDER_TIMEOUT if measure else None)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def save_project_set(path: str, overwrite: bool = False) -> dict:
    """
    Save the list of open projects, such as an album's songs, to one .RPL file that
    open_project_set opens again. The list holds the projects' paths, not copies of them; save the
    projects themselves with save_project.
    """
    target = Path(path)
    if not target.is_absolute():
        return {"ok": False, "error": "path must be a full path"}
    if target.suffix.lower() != PROJECT_SET_SUFFIX.lower():
        target = target.with_name(target.name + PROJECT_SET_SUFFIX)
    projects, _, err = await _open_projects()
    if err:
        return err
    saved = [p["path"] for p in projects if p["path"]]
    if not saved:
        return {"ok": False, "error": "No open project has been saved yet"}
    if target.exists() and not overwrite:
        return {"ok": False, "error": f"{target} already exists. Pass overwrite=true to replace it."}
    try:
        target.write_text("\n".join(saved) + "\n", encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"Could not write {target}: {exc}"}
    result = {"ok": True, "path": str(target), "projects": saved}
    if len(saved) < len(projects):
        result["note"] = f"{len(projects) - len(saved)} open project(s) have never been saved, so they are not in the set."
    return result


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def open_project_set(path: str) -> dict:
    """
    Open every project in a .RPL list, each in its own tab. Projects already open are left as they are.

    Returns:
        opened, already_open and failed: project paths.
    """
    try:
        lines = Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError as exc:
        return {"ok": False, "error": f"Could not read {path}: {exc}"}
    wanted = [line.strip() for line in lines if line.strip()]
    if not wanted:
        return {"ok": False, "error": f"{path} lists no projects"}
    result = {"ok": True, "opened": [], "already_open": [], "failed": []}
    for project in wanted:
        full = str(Path(path).parent / project)
        if not path_is_approved(full, ALLOWED_PATHS):
            result["failed"].append({"path": full, "error": "Outside the folders in REAPER_MCP_ALLOWED_PATHS"})
            continue
        opened = await reaper_call("OpenProjectTab", full, timeout=max(FILE_TIMEOUT, RENDER_TIMEOUT))
        if not opened.get("ok"):
            result["failed"].append({"path": full, "error": opened.get("error")})
        else:
            result["already_open" if opened.get("already_open") else "opened"].append(full)
    await _follow_front_project()
    if result["failed"]:
        result["ok"] = False
        result["error"] = f"{len(result['failed'])} of {len(wanted)} projects could not be opened"
    return result


# --- MARKERS AND REGIONS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_marker(position: Optional[float] = None, name: str = "", color: int = 0,
                     bar: Optional[int] = None) -> dict:
    """
    Add a marker at a position.

    Args:
        position: Position in seconds.
        name: Marker name.
        color: Marker color (0 = default).
        bar: Instead of position, the start of a bar as REAPER numbers them.

    Returns:
        Object with marker index.
    """
    if (position is None) == (bar is None):
        return {"ok": False, "error": "Give position or bar"}
    if bar is not None:
        converted = await reaper_call("ConvertPosition", {"bar": bar})
        if not converted.get("ok"):
            return converted
        position = converted["seconds"]
    return await reaper_call("AddProjectMarker2", 0, False, position, 0, name, -1, color)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_region(start: Optional[float] = None, end: Optional[float] = None, name: str = "", color: int = 0,
                     start_bar: Optional[int] = None, end_bar: Optional[int] = None) -> dict:
    """
    Add a region.

    Args:
        start: Start position in seconds.
        end: End position in seconds.
        name: Region name.
        color: Region color (0 = default).
        start_bar, end_bar: Instead of start and end, bars as REAPER numbers them (end_bar included).

    Returns:
        Object with region index.
    """
    if start_bar is not None or end_bar is not None:
        if start is not None or end is not None:
            return {"ok": False, "error": "Give start and end, or start_bar and end_bar, not both"}
        result = await reaper_call("AddRegions", [_given(name=name, start_bar=start_bar, end_bar=end_bar, color=color)])
        if result.get("ok") and result.get("regions"):
            result["ret"] = result["regions"][0].get("index")
        return result
    if start is None or end is None:
        return {"ok": False, "error": "Give start and end, or start_bar and end_bar"}
    return await reaper_call("AddProjectMarker2", 0, True, start, end, name, -1, color)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_markers() -> dict:
    """
    Get all markers in the project.

    Returns:
        Object with list of markers (position, name, index).
    """
    return await reaper_call("GetProjectMarkers")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_regions() -> dict:
    """
    Get all regions in the project.

    Returns:
        Object with list of regions (start, end, name, index).
    """
    return await reaper_call("GetProjectRegions")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_marker(marker_index: int) -> dict:
    """
    Delete a marker by index.

    """
    return _explain_failure(await reaper_call("DeleteProjectMarker", 0, marker_index, False),
                            f"No marker numbered {marker_index}")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_region(region_index: int) -> dict:
    """
    Delete a region by index.

    """
    return _explain_failure(await reaper_call("DeleteProjectMarker", 0, region_index, True),
                            f"No region numbered {region_index}")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def rename_marker(marker_index: int, name: str) -> dict:
    """
    Rename the marker get_markers numbers marker_index, keeping its position and color. An empty name clears it.

    """
    return await reaper_call("RenameMarker", marker_index, False, name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def rename_region(region_index: int, name: str) -> dict:
    """
    Rename the region get_regions numbers region_index, keeping its bounds and color. An empty name clears it.

    """
    return await reaper_call("RenameMarker", region_index, True, name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def go_to_marker(marker_index: int) -> dict:
    """
    Move the edit cursor to a marker.

    """
    return await reaper_call("GoToMarker", 0, marker_index, False)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def go_to_region(region_index: int) -> dict:
    """
    Move the edit cursor to a region start.

    """
    return await reaper_call("GoToRegion", 0, region_index, False)


# --- AUTOMATION ---

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_envelope(track_index: int, envelope_name: str) -> dict:
    """
    Get a track envelope by name.

    Args:
        envelope_name: Envelope name (e.g., "Volume", "Pan", "Mute").

    Returns:
        Object with envelope info.
    """
    return await reaper_call("GetTrackEnvelopeByName", track_index, envelope_name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_envelope_point_count(track_index: int, envelope_name: str) -> dict:
    """
    Get the number of points in an envelope.

    Args:
        envelope_name: Envelope name.

    Returns:
        Object with point count.
    """
    return await reaper_call("CountEnvelopePoints", track_index, envelope_name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_envelope_point(
    track_index: int,
    envelope_name: str,
    time: float,
    value: Optional[float] = None,
    shape: int = 0,
    value_db: Optional[float] = None
) -> dict:
    """
    Add a point to an envelope. A missing Volume, Pan, Width, Mute or Trim Volume envelope
    (or a Pre-FX one) is created first: REAPER starts it with a point at 0:00 holding the
    track's current value, and the response has envelope_created. If REAPER moved the track's
    own volume, pan or width into that point, moved_from_track and a note say so.

    Args:
        envelope_name: Envelope name.
        time: Time position in seconds.
        value: Raw value. Pan -1..1 with +1 = LEFT (the reverse of set_track_pan); Width -1..1; Mute 0 = muted, 1 = unmuted. A raw volume value depends on the envelope's scaling, so use value_db there.
        shape: Point shape (0=linear, 1=square, 2=slow start/end, 3=fast start, 4=fast end, 5=bezier).
        value_db: Level in dB for Volume, Volume (Pre-FX) and Trim Volume; -150 is silence. Pass this or value.

    Returns:
        point_index, value, and shown: the value as REAPER displays it ("-6.00dB", "50%L").
    """
    if (value is None) == (value_db is None):
        return {"ok": False, "error": "Pass exactly one of value or value_db"}
    return await reaper_call("InsertEnvelopePoint", track_index, envelope_name, time, value, shape, 0, False, False, value_db)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_envelope_points(track_index: int, envelope_name: str) -> dict:
    """
    Get all points from an envelope.

    Args:
        envelope_name: Envelope name.

    Returns:
        points (time, value, shape, shown). A volume envelope adds value_db to each point, and scaling.
    """
    return await reaper_call("GetEnvelopePoints", track_index, envelope_name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_envelope_point(track_index: int, envelope_name: str, point_index: int) -> dict:
    """
    Delete an envelope point.

    Args:
        envelope_name: Envelope name.

    """
    return await reaper_call("DeleteEnvelopePoint", track_index, envelope_name, point_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def clear_envelope(track_index: int, envelope_name: str) -> dict:
    """
    Delete all points from an envelope.

    Args:
        envelope_name: Envelope name.

    """
    return await reaper_call("ClearEnvelope", track_index, envelope_name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_automation_mode(track_index: int, mode: int) -> dict:
    """
    Set the automation mode for a track.

    Args:
        mode: 0=trim/read, 1=read, 2=touch, 3=write, 4=latch.

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_AUTOMODE", mode)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def arm_track_envelope(track_index: int, envelope_name: str, arm: bool = True) -> dict:
    """
    Arm or disarm an envelope for recording.

    Args:
        envelope_name: Envelope name.
        arm: True to arm, False to disarm.

    """
    return await reaper_call("SetEnvelopeArm", track_index, envelope_name, arm)


# --- FX PARAMETER AUTOMATION ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def get_fx_envelope(track_index: int, fx_index: int, param_index: int) -> dict:
    """
    Get or create an automation envelope for an FX parameter.

    This enables automation of any FX parameter (e.g., a flanger knob in Guitar Rig).
    The envelope is created if it doesn't exist.

    Args:
        param_index: Parameter index (0-based). Use track_fx_get_num_params() to find available parameters.

    Returns:
        Object with envelope_name, param_name, point_count, and indices.
    """
    return await reaper_call("GetFXEnvelope", track_index, fx_index, param_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def add_fx_envelope_point(
    track_index: int,
    fx_index: int,
    param_index: int,
    time: float,
    value: float,
    shape: int = 0
) -> dict:
    """
    Add an automation point to an FX parameter envelope.

    Args:
        time: Time position in seconds.
        value: The parameter's own value, within the min..max track_fx_get_param reports (a JSFX dB slider takes dB).
        shape: Point shape (0=linear, 1=square, 2=slow start/end, 3=fast start, 4=fast end, 5=bezier).

    Returns:
        point_index, value, and shown: the value as REAPER displays it.
    """
    return await reaper_call("AddFXEnvelopePoint", track_index, fx_index, param_index, time, value, shape)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_fx_envelope_points(track_index: int, fx_index: int, param_index: int) -> dict:
    """
    Get all automation points from an FX parameter envelope.

    Returns:
        Object with list of points (time, value, shown, shape, tension, selected).
    """
    return await reaper_call("GetFXEnvelopePoints", track_index, fx_index, param_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_fx_envelope_point(
    track_index: int,
    fx_index: int,
    param_index: int,
    point_index: int
) -> dict:
    """
    Delete an automation point from an FX parameter envelope.

    Args:
        point_index: Point index (0-based) to delete.

    """
    return await reaper_call("DeleteFXEnvelopePoint", track_index, fx_index, param_index, point_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def clear_fx_envelope(track_index: int, fx_index: int, param_index: int) -> dict:
    """
    Clear all automation points from an FX parameter envelope.

    Returns:
        Object with deleted_count.
    """
    return await reaper_call("ClearFXEnvelope", track_index, fx_index, param_index)


# --- SELECTION AND EDITING ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def undo() -> dict:
    """
    Undo the last action in REAPER.

    Returns:
        Object with undo description.
    """
    return await reaper_call("Undo_DoUndo2", 0, timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def redo() -> dict:
    """
    Redo the last undone action in REAPER.

    Returns:
        Object with redo description.
    """
    return await reaper_call("Undo_DoRedo2", 0, timeout=max(FILE_TIMEOUT, FX_LOAD_TIMEOUT))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_undo_state() -> dict:
    """
    Get the current undo/redo state.

    Returns:
        Object with undo and redo descriptions.
    """
    return await reaper_call("GetUndoState")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def select_track(track_index: int, exclusive: bool = True) -> dict:
    """
    Select a track.

    Args:
        exclusive: If True, deselect other tracks first.

    """
    if exclusive:
        await reaper_call("Main_OnCommand", 40297, 0)  # Unselect all tracks
    return await reaper_call("SetTrackSelected", track_index, True)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def select_all_tracks() -> dict:
    """
    Select all tracks.

    """
    return await reaper_call("Main_OnCommand", 40296, 0)  # Select all tracks


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def unselect_all_tracks() -> dict:
    """
    Unselect all tracks.

    """
    return await reaper_call("Main_OnCommand", 40297, 0)  # Unselect all tracks


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_selected_tracks() -> dict:
    """
    Get indices of all selected tracks.

    Returns:
        Object with list of selected track indices.
    """
    return await reaper_call("GetSelectedTracks")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def select_all_items() -> dict:
    """
    Select all media items.

    """
    return await reaper_call("Main_OnCommand", 40182, 0)  # Select all items


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def unselect_all_items() -> dict:
    """
    Unselect all media items.

    """
    return await reaper_call("Main_OnCommand", 40289, 0)  # Unselect all items


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_selected_items() -> dict:
    """
    Get all selected media items.

    Returns:
        Object with list of selected items, with get_item_info's source fields.
    """
    return await reaper_call("GetSelectedItems")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def copy_selected_items() -> dict:
    """
    Copy selected items to clipboard.

    """
    return await reaper_call("Main_OnCommand", 40057, 0)  # Copy items


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def cut_selected_items() -> dict:
    """
    Cut selected items to clipboard.

    """
    return await reaper_call("Main_OnCommand", 40059, 0)  # Cut items


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def paste_items() -> dict:
    """
    Paste items from clipboard at edit cursor.

    """
    return await reaper_call("Main_OnCommand", 40058, 0)  # Paste items


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_selected_items() -> dict:
    """
    Delete all selected items.

    """
    return await reaper_call("Main_OnCommand", 40006, 0)  # Remove items


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_time_selection(start: float, end: float) -> dict:
    """
    Set the time selection.

    Args:
        start: Start time in seconds.
        end: End time in seconds.

    """
    return await reaper_call("SetTimeSelection", start, end)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_time_selection() -> dict:
    """
    Get the current time selection.

    Returns:
        Object with start and end times.
    """
    return await reaper_call("GetSet_LoopTimeRange", False, False, 0, 0, False)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def clear_time_selection() -> dict:
    """
    Clear the time selection.

    """
    return await reaper_call("Main_OnCommand", 40635, 0)  # Remove time selection


# --- MIXER ENHANCEMENTS ---

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_phase(track_index: int, invert: bool) -> dict:
    """
    Set the phase inversion of a track.

    Args:
        invert: True to invert phase, False for normal.

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "B_PHASE", 1 if invert else 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_track_channels(track_index: int, channels: int) -> dict:
    """
    Set how many channels a track carries, for example 32 for a drum plugin's separate outputs,
    so its sends can pick them up. Use an even number, 2 or more; REAPER's default is 2.

    Returns:
        channels as REAPER now reports them.
    """
    err = _validate_indices(track_index=track_index)
    if err:
        return err
    if channels < 2 or channels % 2:
        return {"ok": False, "error": f"channels must be an even number, 2 or more (got {channels})"}
    result = await reaper_call("SetMediaTrackInfo_Value", track_index, "I_NCHAN", channels)
    if not result.get("ok"):
        return result
    now = await reaper_call("GetMediaTrackInfo_Value", track_index, "I_NCHAN")
    if not now.get("ok"):
        return now
    got = int(now.get("ret", 0))
    if got != channels:
        return {"ok": False, "error": f"REAPER kept the track at {got} channels instead of {channels}", "channels": got}
    return {"ok": True, "channels": got}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_width(track_index: int, width: float) -> dict:
    """
    Set the stereo width of a track.

    Args:
        width: Width value (0=mono, 1=stereo, 2=200% width).

    """
    width = max(0.0, min(2.0, width))
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "D_WIDTH", width)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_as_folder(track_index: int, folder_depth: int) -> dict:
    """
    Set a track as a folder parent or child.

    Args:
        folder_depth: 0=normal, 1=folder parent, -1=end of folder.

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_FOLDERDEPTH", folder_depth)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def arm_track(track_index: int, arm: bool = True) -> dict:
    """
    Arm or disarm a track for recording.

    Args:
        arm: True to arm, False to disarm.

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_RECARM", 1 if arm else 0)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_input(track_index: int, input_index: int) -> dict:
    """
    Set the record input for a track.

    Args:
        input_index: Input index (-1=no input, 0+=hardware inputs, 4096+=virtual MIDI).

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_RECINPUT", input_index)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_monitor(track_index: int, monitor: int) -> dict:
    """
    Set the monitor mode for a track.

    Args:
        monitor: 0=off, 1=normal, 2=not when playing.

    """
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_RECMON", monitor)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_track_color(track_index: int, r: int, g: int, b: int) -> dict:
    """
    Set the color of a track.

    Args:
        r: Red component (0-255).
        g: Green component (0-255).
        b: Blue component (0-255).

    """
    color = (r | (g << 8) | (b << 16)) | 0x1000000
    return await reaper_call("SetMediaTrackInfo_Value", track_index, "I_CUSTOMCOLOR", color)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_peak(track_index: int, channel: int = 0) -> dict:
    """
    Get the current peak level of a track.

    Args:
        channel: Channel (0=left, 1=right).

    Returns:
        Object with peak value in dB.
    """
    return await reaper_call("Track_GetPeakInfo", track_index, channel)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_peak_hold(track_index: int, channel: int = 0) -> dict:
    """
    Get the peak hold level of a track (highest peak since meters were last reset).

    Returns the max peak from a previous playback without needing to be actively
    playing - play the project, stop, then call this for gain staging.

    Args:
        channel: Channel (0=left, 1=right).

    Returns:
        Object with peak hold value in dB.
    """
    return await reaper_call("Track_GetPeakHoldDB", track_index, channel)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def clear_all_peak_indicators() -> dict:
    """
    Clear the peak hold indicators on all tracks (including master).

    Resets the held peak values that accumulate during playback. Use before a
    fresh playback pass when you want clean readings for gain staging.
    """
    return await reaper_call("ClearAllPeakIndicators")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_master_send(track_index: int) -> dict:
    """
    Get the master/parent send state of a track.

    Returns:
        Object with 'ret' field (1 = enabled, 0 = disabled).
    """
    return await reaper_call("GetMediaTrackInfo_Value", track_index, "B_MAINSEND")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_track_master_send(track_index: int, enabled: bool) -> dict:
    """
    Enable or disable the master/parent send on a track.

    When enabled, the track's audio routes to its parent folder track (or the
    master if it has no parent). Disable it when a track should only output
    through its sends (e.g., routed exclusively to a bus).

    Args:
        enabled: True to enable, False to disable.
    """
    return await reaper_call(
        "SetMediaTrackInfo_Value", track_index, "B_MAINSEND", 1 if enabled else 0
    )


# --- ADVANCED FEATURES ---

def _windows_message_title() -> Optional[str]:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    main = user32.FindWindowW("REAPERwnd", None)
    if not main or user32.IsWindowEnabled(main):
        return None
    found = []
    GW_OWNER = 4

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindow(hwnd, GW_OWNER) == main:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            found.append(buf.value)
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else "a REAPER dialog"


async def reaper_message_title() -> Optional[str]:
    if sys.platform == "win32":
        try:
            return _windows_message_title()
        except (OSError, AttributeError):
            return None
    state = await reaper_call("MessageOpen")
    if state.get("ok") and state.get("known") and state.get("open"):
        return "a REAPER message"
    return None


async def _run_action(command: int) -> dict:
    info = await reaper_call("GetActionInfo", command)
    if not info.get("ok"):
        return info
    if info.get("closes_project"):
        title = await reaper_message_title()
        if title is not None:
            return {"ok": False, "error": f"REAPER is showing a message ({title!r}). Closing a project while a "
                    "REAPER message is open can crash REAPER; the message has to be closed first."}
    return await reaper_call("RunAction", command, timeout=RENDER_TIMEOUT if info.get("renders") else None)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def run_action(action_id: int) -> dict:
    """
    Run a REAPER action by command ID. Offline audio files are brought online first, since REAPER
    would render them as silence and gluing or freezing them would remove the items.

    Args:
        action_id: REAPER action/command ID number.

    Returns:
        missing_files lists audio files REAPER could not find, when a render, glue or freeze needs them.
    """
    return await _run_action(action_id)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def run_action_by_name(action_name: str) -> dict:
    """
    Run a REAPER action by its named command id.

    Named commands (e.g. ReaScripts "_RS12345" or SWS "_SWS_...") are resolved
    to a numeric command id via NamedCommandLookup before firing. A purely numeric
    string (e.g. "40297") is treated as a built-in command id and run directly;
    prefer run_action(action_id) for built-ins.

    Args:
        action_name: Named command id (e.g. "_RS12345") or a numeric command id string.

    Returns:
        As run_action. If the named command cannot be resolved,
        returns {"ok": False, "error": ...} without firing any action.
    """
    name = action_name.strip()

    if name.lstrip("-").isdigit():
        return await _run_action(int(name))

    lookup = await reaper_call("NamedCommandLookup", name)
    cmd_id = lookup.get("ret", 0) or 0
    try:
        cmd_id = int(cmd_id)
    except (TypeError, ValueError):
        cmd_id = 0
    if cmd_id == 0:
        return {"ok": False, "error": f"Action not found: {action_name!r}"}

    return await _run_action(cmd_id)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_fx_presets(track_index: int, fx_index: int) -> dict:
    """
    Get list of presets available for an FX.

    Returns:
        Object with list of preset names.
    """
    return await reaper_call("TrackFX_GetPresetList", track_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_fx_preset(track_index: int, fx_index: int) -> dict:
    """
    Get the current preset name of an FX.

    Returns:
        Object with current preset name.
    """
    return await reaper_call("TrackFX_GetPreset", track_index, fx_index, "")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_fx_preset(track_index: int, fx_index: int, preset_name: str) -> dict:
    """
    Set the preset of an FX.

    Args:
        preset_name: Preset name.

    """
    return await reaper_call("TrackFX_SetPreset", track_index, fx_index, preset_name)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def save_fx_preset(track_index: int, fx_index: int, preset_name: str) -> dict:
    """
    Not supported: REAPER's API cannot save a named FX preset, so this tool always returns
    an error. Use get_track_fx_chunk to capture the current FX state.
    """
    return await reaper_call("TrackFX_SavePreset", track_index, fx_index, preset_name)



_EQ_GAIN_AMP_MAX = 10.0 ** (12.0 / 20.0)


def _db_to_eq_norm(db: float) -> float:
    """Convert a ReaEQ band gain in dB to its normalized (0-1) value."""
    amp = 10.0 ** (db / 20.0)
    if amp <= 1.0:
        return max(0.0, amp / 2.0)
    return min(1.0, 0.5 + (amp - 1.0) / (2.0 * (_EQ_GAIN_AMP_MAX - 1.0)))


def _eq_norm_to_db(norm: float) -> float:
    """Convert a ReaEQ band normalized (0-1) gain value to dB."""
    if norm <= 0.0:
        return -150.0
    amp = (2.0 * norm) if norm <= 0.5 else (1.0 + (norm - 0.5) * 2.0 * (_EQ_GAIN_AMP_MAX - 1.0))
    return 20.0 * math.log10(amp)


def _shown_db(text) -> Optional[float]:
    """Read the number out of a gain as REAPER shows it ("-6.0", "+3.0 dB", "-inf")."""
    word = str(text).split()[0].lower() if str(text).split() else ""
    if word == "-inf":
        return -150.0
    try:
        return float(word)
    except ValueError:
        return None


async def _eq_band_count(track_index: int, fx_index: int) -> tuple:
    states = await reaper_call("GetEQBandStates", track_index, fx_index)
    return (len(states.get("bands") or []), None) if states.get("ok") else (0, states)


async def _set_eq_master_gain(track_index: int, fx_index: int, db: float) -> dict:
    count, failed = await _eq_band_count(track_index, fx_index)
    if failed:
        return failed
    res = await reaper_call("SetFXParam", track_index, fx_index, -1, -1, count * 3, f"{db:g} dB")
    if not res.get("ok"):
        return res
    return {"ok": True, "ret": True, "gain_db": _shown_db(res.get("display")), "display": res.get("display")}


_EQ_BANDTYPE_NAMES = {
    -1: "master gain", 0: "hipass", 1: "loshelf", 2: "band", 3: "notch",
    4: "hishelf", 5: "lopass", 6: "bandpass", 7: "parallel bandpass",
}
_EQ_PARAMTYPE_NAMES = {0: "freq", 1: "gain", 2: "Q"}
_REAEQ_BAND_TYPES = {
    0: "Low Shelf", 1: "High Shelf", 2: "Band (alt 2)", 3: "Low Pass", 4: "High Pass", 5: "All Pass",
    6: "Notch", 7: "Band Pass", 8: "Band", 9: "Band (alt)", 10: "Parallel Band Pass",
}


def _band_type_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


_REAEQ_BAND_CODES = {_band_type_key(name): code for code, name in _REAEQ_BAND_TYPES.items()}


def _band_state(state: dict) -> dict:
    return {"band": state.get("band"), "type": _REAEQ_BAND_TYPES.get(state.get("type"), "unknown"),
            "enabled": state.get("enabled"), "bandtype": state.get("bandtype"), "bandidx": state.get("bandidx")}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_eq_bands(track_index: int, fx_index: int) -> dict:
    """
    Get all ReaEQ band settings in one structured call.

    Args:
        fx_index: FX index (0-based) of ReaEQ in the FX chain.

    Returns:
        Object with a 'bands' list. Each band has band_index, bandtype,
        bandtype_name, bandidx, paramtype, paramtype_name, normval, the
        REAPER-formatted value, and (for gain params) the computed gain_db.
        A parameter of a ReaEQ band also has band (its position in ReaEQ, as
        set_eq_band_type takes it), type (as ReaEQ names it) and enabled.
    """
    states = await reaper_call("GetEQBandStates", track_index, fx_index)
    by_address = {(b.get("bandtype"), b.get("bandidx")): b for b in states.get("bands") or []} \
        if states.get("ok") else {}
    count_result = await reaper_call("TrackFX_GetNumParams", track_index, fx_index)
    num_params = count_result.get("ret", 0)

    master_gain_at = 3 * len(by_address)
    bands = []
    for i in range(num_params):
        result = await reaper_call("TrackFX_GetEQParam", track_index, fx_index, i)
        if result.get("ok"):
            bt = result.get("bandtype", -99)
            pt = result.get("paramtype", -1)
            normval = result.get("normval", 0)
            band_data = {
                "band_index": i,
                "bandtype": bt,
                "bandtype_name": "unknown" if bt == -1 and by_address and i != master_gain_at
                else _EQ_BANDTYPE_NAMES.get(bt, "unknown"),
                "bandidx": result.get("bandidx", 0),
                "paramtype": pt,
                "paramtype_name": _EQ_PARAMTYPE_NAMES.get(pt, "unknown"),
                "normval": normval,
            }
            if pt == 1 and normval is not None:
                band_data["gain_db"] = round(_eq_norm_to_db(normval), 2)
            state = by_address.get((bt, band_data["bandidx"])) if bt != -1 else None
            if state:
                band_data.update({k: v for k, v in _band_state(state).items() if k in ("band", "type", "enabled")})
            bands.append(band_data)

    for band in bands:
        fmt = await reaper_call("TrackFX_GetFormattedParamValue", track_index, fx_index, band["band_index"])
        if fmt.get("ok"):
            band["formatted"] = fmt.get("ret", "")
            if band["bandtype_name"] == "master gain":
                band["gain_db"] = _shown_db(band["formatted"])

    return {"ok": True, "bands": bands, "param_count": num_params}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_eq_band(track_index: int, fx_index: int, bandtype: int, bandidx: int,
                      paramtype: int, value: float, is_normalized: bool = False) -> dict:
    """
    Set a ReaEQ band parameter.

    Pass real values by default: frequency in Hz (paramtype 0), gain in dB
    (paramtype 1), or bandwidth in octaves (paramtype 2, ReaEQ's BW, not Q:
    larger is wider; a high or low pass is flat at about 1.9 and peaks at its cutoff below that). Gain is
    converted to ReaEQ's normalized curve internally; freq and bandwidth are sent raw.
    set_eq_band_type changes what type a band is.

    Args:
        fx_index: FX index (0-based) of ReaEQ.
        bandtype: -1=master gain, 0=hipass, 1=loshelf, 2=band, 3=notch,
                  4=hishelf, 5=lopass, 6=bandpass, 7=parallel bandpass.
        bandidx: Band index within that type (0=first). Ignored for master gain.
        paramtype: 0=frequency (Hz), 1=gain (dB), 2=bandwidth (octaves). Ignored for master gain.
        value: The value, in real units unless is_normalized=True.
        is_normalized: If True, value is a raw 0-1 normalized value written directly.

    """
    if is_normalized:
        return await reaper_call("TrackFX_SetEQParam", track_index, fx_index,
                                 bandtype, bandidx, paramtype, value, True)
    if bandtype == -1:
        return await _set_eq_master_gain(track_index, fx_index, value)
    if paramtype == 1:
        norm_value = _db_to_eq_norm(value)
        return await reaper_call("TrackFX_SetEQParam", track_index, fx_index,
                                 bandtype, bandidx, paramtype, norm_value, True)
    return await reaper_call("TrackFX_SetEQParam", track_index, fx_index,
                             bandtype, bandidx, paramtype, value, False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_eq_band_enabled(track_index: int, fx_index: int, bandtype: int,
                              bandidx: int = 0) -> dict:
    """
    Check whether a ReaEQ band is enabled.

    Args:
        fx_index: FX index (0-based) of ReaEQ.
        bandtype: Band type, numbered as set_eq_band takes it.
        bandidx: Band index within that type (0=first).

    Returns:
        Object with 'ret' boolean (true=enabled).
    """
    return await reaper_call("TrackFX_GetEQBandEnabled", track_index, fx_index, bandtype, bandidx)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def set_eq_band_enabled(track_index: int, fx_index: int, bandtype: int,
                              bandidx: int = 0, enabled: bool = True) -> dict:
    """
    Enable or disable a ReaEQ band.

    Args:
        fx_index: FX index (0-based) of ReaEQ.
        bandtype: Band type, numbered as set_eq_band takes it.
        bandidx: Band index within that type (0=first).
        enabled: True to enable, False to disable.

    """
    return await reaper_call("TrackFX_SetEQBandEnabled", track_index, fx_index, bandtype, bandidx, enabled)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True))
async def set_eq_band_type(track_index: int, fx_index: int, band: int, band_type: str,
                           enabled: bool = True) -> dict:
    """
    Change a ReaEQ band's type, for example to High Pass or Low Pass, and switch it on or off.
    A factory ReaEQ has five bands: Low Shelf, Band, Band, High Shelf, and a High Pass that is off.

    Args:
        fx_index: FX index of ReaEQ.
        band: The band's position in ReaEQ, as get_eq_bands lists it.
        band_type: Low Shelf, High Shelf, Band, Band (alt), Band (alt 2), Low Pass, High Pass,
                   All Pass, Notch, Band Pass or Parallel Band Pass.
        enabled: Switch the band on (default) or off.

    Returns:
        The band's type and enabled state as REAPER now reports them, and the bandtype and
        bandidx that set_eq_band and set_eq_band_enabled take to reach it.
    """
    err = _validate_indices(fx_index=fx_index, band=band)
    if err:
        return err
    code = _REAEQ_BAND_CODES.get(_band_type_key(band_type))
    if code is None:
        return {"ok": False, "error": f"Unknown band type '{band_type}'. Use one of: "
                                      + ", ".join(_REAEQ_BAND_TYPES.values())}
    result = await reaper_call("SetEQBandType", track_index, fx_index, band, code, enabled)
    if not result.get("ok"):
        if isinstance(result.get("now"), dict):
            return {**result, "now": _band_state(result["now"])}
        return result
    return {"ok": True, **_band_state(result)}


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def find_eq(track_index: int, instantiate: bool = False) -> dict:
    """
    Find ReaEQ on a track, optionally adding it if absent. A ReaEQ it adds starts at factory settings,
    not a default preset the user saved in REAPER.

    Args:
        instantiate: If True and ReaEQ is not present, add it.

    Returns:
        Object with 'ret' = the FX index of ReaEQ, or -1 if not found.
    """
    return await reaper_call("TrackFX_GetEQ", track_index, instantiate)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_track_fx_chunk(track_index: int, fx_index: int) -> dict:
    """
    Get the raw state chunk from an FX plugin (includes preset/state data).

    Useful for reading VSTi state data like Toontrack EZkeys chord progressions.
    The chunk contains the full serialized state of the plugin.

    Returns:
        Object with 'chunk' containing the FX state data string.
    """
    return await reaper_call("GetFXChunk", track_index, fx_index)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_project_length() -> dict:
    """
    Get the length of the project (end of last item).

    Returns:
        Object with project length in seconds.
    """
    return await reaper_call("GetProjectLength", 0)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_project_summary() -> dict:
    """
    Get a comprehensive summary of the current REAPER project.

    Returns everything needed to understand the project state and give
    useful mixing/production advice in a single call.

    Returns:
        Object with:
        - project_name: Name of the project file
        - project_path: Full path to the project
        - tempo: Project tempo in BPM
        - time_signature: {numerator, denominator}
        - project_length: Length in seconds
        - track_count: Total number of tracks
        - tracks: List of track info objects, each containing:
            - index: Track index (0-based)
            - name: Track name
            - volume_db: Volume in decibels
            - pan: Pan position (-1 to 1)
            - mute: Boolean mute state
            - solo: Boolean solo state
            - fx_count: Number of FX plugins
            - fx_names: List of FX plugin names
            - chain_bypassed: only when the track's whole FX chain is switched off
            - folder_depth, parent_index: only for a track inside a folder, as in get_track
            - is_folder: only for a track that starts a folder
            - hidden_in: only for a hidden track, as in get_track
        - master: Master track info {volume_db, fx_count, fx_names, hidden_in}
        - markers: List of {index, position, name}
        - regions: List of {index, start, end, name}
    """
    return await reaper_call("GetProjectSummary")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_play_position() -> dict:
    """
    Get the current playback position.

    Returns:
        Object with play position in seconds.
    """
    return await reaper_call("GetPlayPosition")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def record() -> dict:
    """
    Start recording in REAPER.

    """
    return await reaper_call("OnRecordButton")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def pause() -> dict:
    """
    Pause playback in REAPER.

    """
    return await reaper_call("OnPauseButton")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def toggle_repeat() -> dict:
    """
    Toggle repeat/loop mode.

    Returns:
        Object with new repeat state.
    """
    return await reaper_call("Main_OnCommand", 1068, 0)  # Toggle repeat


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_repeat_state() -> dict:
    """
    Get the current repeat state.

    Returns:
        Object with repeat state (true/false).
    """
    return await reaper_call("GetSetRepeat", -1)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def zoom_to_selection() -> dict:
    """
    Zoom the arrange view to the time selection.

    """
    return await reaper_call("Main_OnCommand", 40031, 0)  # Zoom to time selection


@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def zoom_to_project() -> dict:
    """
    Zoom the arrange view to show the entire project.

    """
    return await reaper_call("Main_OnCommand", 40295, 0)  # Zoom to project


# --- SCHEMA SLIMMING ---

_SCHEMA_CHILD_MAPS = ("properties", "$defs", "definitions", "patternProperties")
_SCHEMA_CHILD_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SCHEMA_CHILD_VALUES = ("items", "additionalProperties", "not", "contains", "propertyNames")


def _strip_titles(schema) -> None:
    """Remove JSON Schema 'title' annotations from a schema tree, in place."""
    if not isinstance(schema, dict):
        return
    schema.pop("title", None)
    for key in _SCHEMA_CHILD_MAPS:
        child_map = schema.get(key)
        if isinstance(child_map, dict):
            for child in child_map.values():
                _strip_titles(child)
    for key in _SCHEMA_CHILD_LISTS:
        child_list = schema.get(key)
        if isinstance(child_list, list):
            for child in child_list:
                _strip_titles(child)
    for key in _SCHEMA_CHILD_VALUES:
        _strip_titles(schema.get(key))


def slim_tool_schemas() -> int:
    """
    Strip auto-generated 'title' annotations from every registered tool's input schema.

    Pydantic emits a title for every parameter ("Track Index" sitting next to track_index)
    plus a root title per tool. They are annotation-only: they constrain nothing and say
    strictly less than the key beside them. Across the tool list they cost ~16KB, which
    every client pays on every turn.

    Returns the number of bytes removed. Safe to call more than once.
    """
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return 0
    saved = 0
    for tool in manager.list_tools():
        params = getattr(tool, "parameters", None)
        if not isinstance(params, dict):
            continue
        before = len(json.dumps(params))
        _strip_titles(params)
        saved += before - len(json.dumps(params))
    return saved


def normalize_tool_descriptions() -> int:
    """Strip the leading indentation Python leaves in docstrings before 3.13.

    Python 3.13 removes each docstring's common leading whitespace at compile time.
    3.10 through 3.12 do not. Tool descriptions come straight from docstrings, so on
    those versions every tool ships its own indentation to the model on every turn:
    measured at 5,364 bytes across this surface, carrying no information at all.

    That also made the payload size differ by interpreter, which is how this was found:
    the tools/list byte-ceiling test passed on 3.13 and failed on 3.10.

    Returns the number of bytes removed. Safe to call more than once.
    """
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return 0
    saved = 0
    for tool in manager.list_tools():
        description = getattr(tool, "description", None)
        if not isinstance(description, str) or not description:
            continue
        cleaned = inspect.cleandoc(description)
        if cleaned != description:
            saved += len(description) - len(cleaned)
            try:
                tool.description = cleaned
            except (AttributeError, ValueError):
                return saved
    return saved


_SCHEMA_BYTES_SAVED = slim_tool_schemas()
_DESCRIPTION_BYTES_SAVED = normalize_tool_descriptions()


UNDO_EXEMPT_TOOLS = frozenset({
    "undo", "redo",
    "play", "stop", "pause", "record", "toggle_repeat",
    "set_cursor_position", "go_to_marker", "go_to_region",
    "zoom_to_selection", "zoom_to_project",
    "select_track", "select_all_tracks", "unselect_all_tracks",
    "select_all_items", "unselect_all_items", "copy_selected_items", "select_midi_notes",
    "set_time_selection", "clear_time_selection", "clear_all_peak_indicators",
    "create_project", "open_project", "save_project",
    "render_project", "render_region", "save_fx_preset",
    "render_stems", "render_regions", "save_fx_chain", "save_track_template",
    "set_metronome", "set_ripple_editing", "set_render_metadata",
    "run_action", "run_action_by_name",
    "switch_project", "save_project_set", "open_project_set",
})


def undo_step_label(tool_name: str) -> str:
    return "MCP: " + tool_name.replace("_", " ")


def _in_undo_step(fn, label):
    @functools.wraps(fn)
    async def step(*args, **kwargs):
        token = undo_label.set(undo_label.get() or label)
        try:
            return await fn(*args, **kwargs)
        finally:
            undo_label.reset(token)
    return step


def wrap_tools_in_undo_steps() -> list:
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return []
    wrapped = []
    for tool in manager.list_tools():
        annotations = tool.annotations
        if annotations is not None and annotations.readOnlyHint:
            continue
        if tool.name in UNDO_EXEMPT_TOOLS or getattr(tool.fn, "__wrapped__", None):
            continue
        tool.fn = _in_undo_step(tool.fn, undo_step_label(tool.name))
        globals()[tool.name] = tool.fn
        wrapped.append(tool.name)
    return wrapped


UNDO_STEP_TOOLS = wrap_tools_in_undo_steps()


def _with_failure_reason(fn, name):
    @functools.wraps(fn)
    async def call(*args, **kwargs):
        return _explain_failure(await fn(*args, **kwargs), f"{name} did not succeed; REAPER reported no reason")
    return call


def require_failure_reasons() -> list:
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return []
    for tool in manager.list_tools():
        tool.fn = _with_failure_reason(tool.fn, tool.name)
        globals()[tool.name] = tool.fn
    return [tool.name for tool in manager.list_tools()]


FAILURE_REASON_TOOLS = require_failure_reasons()


PATH_ARGUMENTS = {
    "open_project": "path",
    "insert_audio_file": "file_path",
    "render_project": "output_path",
    "render_region": "output_path",
    "render_stems": "output_folder",
    "render_regions": "output_folder",
    "get_project_file_fx": "rpp_path",
    "import_fx_from_project": "rpp_path",
    "save_project_set": "path",
    "open_project_set": "path",
}
ACTION_TOOLS = frozenset({"run_action", "run_action_by_name"})
PROJECT_CHECK_EXEMPT = frozenset({"open_project", "create_project", "list_open_projects", "switch_project",
                                  "measure_projects", "match_projects", "save_project_set", "open_project_set"})
_access_checked = contextvars.ContextVar("access_checked", default=False)


def _refusal(error: str) -> dict:
    return {"ok": False, "error": error, "allowed_paths": list(ALLOWED_PATHS)}


async def access_refusal(name: str, fn, args: tuple, kwargs: dict) -> Optional[dict]:
    if ACCESS_PROBLEM:
        return {"ok": False, "error": ACCESS_PROBLEM}
    if not ALLOWED_PATHS:
        return None
    if name in ACTION_TOOLS and not ALLOW_ACTIONS:
        return _refusal(
            f"{name} is turned off while REAPER_MCP_ALLOWED_PATHS is set, because a REAPER "
            "action can open, save or render any file. Set REAPER_MCP_ALLOW_ACTIONS=1 to allow it."
        )
    argument = PATH_ARGUMENTS.get(name)
    if argument:
        try:
            path = inspect.signature(fn).bind_partial(*args, **kwargs).arguments.get(argument)
        except TypeError:
            path = None
        if not path_is_approved(path, ALLOWED_PATHS):
            refusal = _refusal(
                f"{argument} is not a full path inside a folder listed in REAPER_MCP_ALLOWED_PATHS. "
                "Give a full path inside one of the allowed_paths."
            )
            refusal[argument] = path
            return refusal
    if name == "create_project" and not ALLOW_UNSAVED:
        return _refusal(
            "create_project makes an unsaved project, and REAPER_MCP_ALLOW_UNSAVED is off. "
            "Open a saved project inside the allowed_paths with open_project."
        )
    if name in PROJECT_CHECK_EXEMPT:
        return None
    current = await reaper_call("GetProjectFileName")
    if not current.get("ok"):
        return current
    project = current.get("ret") or ""
    if not project:
        if ALLOW_UNSAVED:
            return None
        return _refusal(
            "The project open in REAPER has not been saved, and REAPER_MCP_ALLOW_UNSAVED is off. "
            "Open a saved project inside the allowed_paths with open_project."
        )
    if not path_is_approved(project, ALLOWED_PATHS):
        refusal = _refusal(
            "The project open in REAPER is not inside a folder listed in REAPER_MCP_ALLOWED_PATHS. "
            "Open a project inside the allowed_paths with open_project."
        )
        refusal["project"] = project
        return refusal
    return None


def _within_allowed_paths(fn, name):
    @functools.wraps(fn)
    async def call(*args, **kwargs):
        if _access_checked.get():
            return await fn(*args, **kwargs)
        refusal = await access_refusal(name, fn, args, kwargs)
        if refusal is not None:
            return refusal
        token = _access_checked.set(True)
        try:
            return await fn(*args, **kwargs)
        finally:
            _access_checked.reset(token)
    call.limits_access = True
    return call


def restrict_tools_to_allowed_paths() -> list:
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return []
    for tool in manager.list_tools():
        tool.fn = _within_allowed_paths(tool.fn, tool.name)
        globals()[tool.name] = tool.fn
    return [tool.name for tool in manager.list_tools()]


ACCESS_CHECKED_TOOLS = restrict_tools_to_allowed_paths()


def remove_disabled_tools(names: list, server=None) -> tuple:
    manager = getattr(server or mcp, "_tool_manager", None)
    if manager is None or not callable(getattr(manager, "list_tools", None)):
        return [], list(names)
    registered = {tool.name for tool in manager.list_tools()}
    removed, unknown = [], []
    for name in names:
        if name not in registered:
            unknown.append(name)
            continue
        if callable(getattr(manager, "remove_tool", None)):
            manager.remove_tool(name)
        else:
            manager._tools.pop(name, None)
        registered.discard(name)
        removed.append(name)
    return removed, unknown


TOOL_GROUPS = {
    "core": (
        "get_project_summary", "get_project_name", "get_project_path", "get_project_length", "save_project",
        "open_project", "create_project", "list_open_projects", "switch_project", "save_project_set",
        "open_project_set", "undo", "redo", "get_undo_state", "run_action", "run_action_by_name",
        "play", "stop", "pause", "record", "get_play_state", "get_play_position", "get_cursor_position",
        "set_cursor_position", "get_play_rate", "set_play_rate", "toggle_repeat", "get_repeat_state",
        "zoom_to_selection", "zoom_to_project", "get_track_count", "get_track", "get_all_tracks", "get_master_track",
    ),
    "tracks": (
        "insert_track", "create_click_track", "delete_track", "set_track_name", "set_track_volume", "set_track_pan",
        "set_track_mute", "set_track_solo", "move_tracks", "set_track_display", "set_track_phase", "set_track_width", "set_track_channels",
        "set_track_as_folder", "arm_track", "set_track_input", "set_track_monitor", "set_track_color",
        "get_track_peak", "get_track_peak_hold", "clear_all_peak_indicators", "get_track_master_send",
        "set_track_master_send", "select_track", "select_all_tracks", "unselect_all_tracks", "get_selected_tracks",
        "save_track_template", "apply_track_template", "list_track_templates",
    ),
    "mixing": (
        "track_fx_get_count", "track_fx_get_list", "track_fx_add_by_name", "track_fx_move", "track_fx_copy_to_track",
        "get_project_file_fx", "import_fx_from_project", "track_fx_delete", "track_fx_get_name",
        "track_fx_get_enabled", "track_fx_set_enabled", "track_fx_set_offline", "track_fx_set_oversampling", "track_fx_get_num_params",
        "track_fx_get_param_name", "track_fx_get_param", "track_fx_set_param", "take_fx_get_count",
        "take_fx_get_list", "take_fx_add_by_name", "take_fx_delete", "take_fx_get_name", "take_fx_get_enabled",
        "take_fx_set_enabled", "take_fx_get_num_params", "take_fx_get_param_name", "take_fx_get_param",
        "take_fx_set_param", "create_send", "delete_send", "set_send_volume", "get_track_num_sends",
        "set_send_dest_channels", "set_send_source_channels", "setup_sidechain_send", "configure_reacomp_sidechain",
        "setup_sidechain_compression", "add_mastering_chain", "add_parallel_compression", "add_reverse_reverb",
        "create_bus", "split_instrument_outputs", "add_eq",
        "add_compressor", "add_limiter", "get_fx_presets", "get_fx_preset", "set_fx_preset", "save_fx_preset",
        "get_eq_bands", "set_eq_band", "get_eq_band_enabled", "set_eq_band_enabled", "set_eq_band_type", "find_eq",
        "get_track_fx_chunk", "get_track_sends", "set_send", "get_fx_params", "set_fx_param", "list_installed_fx",
        "save_fx_chain", "load_fx_chain", "list_fx_chains",
    ),
    "midi": (
        "create_midi_item", "get_midi_item", "add_midi_note", "add_midi_notes_batch", "get_midi_notes",
        "delete_midi_note", "clear_midi_item", "set_midi_note_velocity", "add_midi_cc", "add_midi_cc_ramp",
        "add_pitch_bend", "add_pitch_bend_ramp", "add_program_change", "add_aftertouch", "add_midi_events_batch",
        "get_midi_events", "set_midi_event", "delete_midi_events", "transpose_midi_notes", "nudge_midi_notes",
        "get_selected_midi_notes", "select_midi_notes", "set_midi_note", "ramp_midi_note_velocities",
        "scale_midi_note_velocities", "strum_midi_notes", "snap_midi_notes_to_scale", "quantize_midi_notes",
        "stretch_midi_notes", "legato_midi_notes", "humanize_midi_notes", "remove_overlapping_midi_notes",
        "summarize_midi_by_bar",
    ),
    "editing": (
        "insert_audio_file", "get_track_items", "get_item_info", "set_item_position", "set_item_length",
        "delete_item", "duplicate_item", "split_item", "set_item_mute", "set_item_volume", "set_item_fade_in",
        "set_item_fade_out", "get_takes", "get_active_take", "set_active_take", "set_take_name", "explode_takes",
        "crop_to_active_take", "delete_take", "select_comp_lane", "select_all_items", "unselect_all_items",
        "get_selected_items", "copy_selected_items", "cut_selected_items", "paste_items", "delete_selected_items",
        "set_time_selection", "get_time_selection", "clear_time_selection", "glue_items", "reverse_items",
        "normalize_items", "set_item_rate", "render_item_fx", "remove_silence", "find_silence",
        "set_ripple_editing",
    ),
    "markers": (
        "add_marker", "add_region", "get_markers", "get_regions", "delete_marker", "delete_region", "rename_marker",
        "rename_region", "go_to_marker", "go_to_region", "add_regions", "get_tempo", "get_time_signature",
        "set_tempo", "set_time_signature", "add_tempo_marker", "set_tempo_marker", "delete_tempo_marker",
        "convert_position", "set_metronome",
    ),
    "automation": (
        "get_track_envelope", "get_envelope_point_count", "add_envelope_point", "get_envelope_points",
        "delete_envelope_point", "clear_envelope", "set_track_automation_mode", "arm_track_envelope",
        "get_fx_envelope", "add_fx_envelope_point", "get_fx_envelope_points", "delete_fx_envelope_point",
        "clear_fx_envelope",
    ),
    "delivery": (
        "render_project", "render_region", "render_stems", "render_regions", "get_render_metadata",
        "set_render_metadata", "measure_loudness", "measure_spectrum", "measure_tracks", "measure_projects",
        "match_projects",
    ),
}


def tools_outside_groups(groups: list) -> tuple:
    if not groups:
        return [], [], []
    unknown = [g for g in groups if g not in TOOL_GROUPS]
    wanted = {"core"} | {g for g in groups if g in TOOL_GROUPS}
    off = [g for g in TOOL_GROUPS if g not in wanted]
    names = [name for g in off for name in TOOL_GROUPS[g]]
    return names, off, unknown


GROUP_TOOLS_OFF, TOOL_GROUPS_OFF, TOOL_GROUPS_UNKNOWN = tools_outside_groups(TOOL_GROUPS_SETTING)
DISABLED_TOOLS_REMOVED, DISABLED_TOOLS_UNKNOWN = remove_disabled_tools(DISABLED_TOOLS)
remove_disabled_tools(GROUP_TOOLS_OFF)
if TOOL_GROUPS_OFF:
    mcp._mcp_server.instructions = (mcp._mcp_server.instructions or "") + (
        "\n\nThese tool groups are turned off by the user's REAPER_MCP_TOOL_GROUPS setting: "
        + ", ".join(TOOL_GROUPS_OFF)
        + ". If a request needs one, tell the user which group to add to that setting."
    )


def access_summary() -> list:
    lines = []
    if ACCESS_PROBLEM:
        lines.append(f"access: error: {ACCESS_PROBLEM}")
    elif ALLOWED_PATHS:
        lines.append("access: limited to " + os.pathsep.join(ALLOWED_PATHS))
        lines.append("access: unsaved projects " + ("allowed" if ALLOW_UNSAVED else "refused"))
        lines.append("access: run_action and run_action_by_name "
                     + ("allowed" if ALLOW_ACTIONS else "refused"))
    else:
        lines.append("access: not limited (REAPER_MCP_ALLOWED_PATHS is not set)")
    if DISABLED_TOOLS_REMOVED:
        lines.append("disabled tools: " + ", ".join(DISABLED_TOOLS_REMOVED))
    if DISABLED_TOOLS_UNKNOWN:
        lines.append("REAPER_MCP_DISABLED_TOOLS names no such tool: " + ", ".join(DISABLED_TOOLS_UNKNOWN))
    if TOOL_GROUPS_OFF:
        lines.append("tool groups off: " + ", ".join(TOOL_GROUPS_OFF))
    if TOOL_GROUPS_UNKNOWN:
        lines.append("REAPER_MCP_TOOL_GROUPS names no such group: " + ", ".join(TOOL_GROUPS_UNKNOWN)
                     + " (groups: " + ", ".join(g for g in TOOL_GROUPS if g != "core") + ")")
    return lines


# --- MAIN ---

BRIDGE_SCRIPT_NAME = "reaper_mcp_bridge.lua"
ANALYZER_NAME = "twelvetake_mcp_analyzer.jsfx"

USAGE = f"""twelvetake-reaper-mcp {__version__}

  twelvetake-reaper-mcp                      Run the MCP server (stdio).
  twelvetake-reaper-mcp --install-bridge     Copy {BRIDGE_SCRIPT_NAME} into REAPER's
                                             Scripts folder, backing up a different copy,
                                             and {ANALYZER_NAME} into Effects/TwelveTake.
  twelvetake-reaper-mcp --install-bridge DIR Install into an explicit folder instead
                                             (portable installs, non-standard locations).
  twelvetake-reaper-mcp --install-bridge --autostart
                                             Also have REAPER start the bridge by itself at
                                             launch (adds a marked block to __startup.lua).
  twelvetake-reaper-mcp --autostart [PATH]   Only set up auto-start, for a bridge that is
                                             already installed (a ReaPack copy is preferred).
  twelvetake-reaper-mcp --remove-autostart   Remove that block, leaving the rest of the file.
  twelvetake-reaper-mcp --reload-bridge      Ask the running bridge to reload its script.
  twelvetake-reaper-mcp --show-access        Print the folder limits, disabled tools and tool groups in force.
  twelvetake-reaper-mcp --version            Print the version.

If REAPER is running a bridge from 1.7.8 on, --install-bridge reloads it for you.
Otherwise load it once in REAPER: Actions > Show action list > Load ReaScript, select
{BRIDGE_SCRIPT_NAME}, then run it.

Environment:
  REAPER_BRIDGE_DIR       Override the bridge data directory.
  REAPER_RENDER_TIMEOUT   Seconds to wait for a render or a measurement to finish,
                          for each file with stems through the master and region
                          files (default 600).
  REAPER_BUSY_TIMEOUT     Extra seconds to wait when REAPER is running but held up,
                          for example while it saves a large project (default 90).
  REAPER_MP3_KBPS         Bit rate of an MP3 made with render_project or
                          render_region, in kbps (default 320).
  REAPER_FX_LOAD_TIMEOUT  Seconds to wait for a plugin to load or unload when one is
                          added, copied or removed, when an undo brings one back,
                          when an FX chain or track template is loaded, and for
                          each FX import_fx_from_project loads (default 60).
  REAPER_MEASURE_AUDIBLE_DB
                          Level in dBFS above which measure_loudness and
                          measure_spectrum count a track as playing (default -60).
  REAPER_MCP_ALLOWED_PATHS
                          Folders the assistant may work in, separated by {os.pathsep!r}.
                          When set, every tool is refused unless the open project
                          is saved inside one of them, and file paths given to
                          open_project, insert_audio_file, render_project and
                          render_region must be inside one of them (default: unset,
                          no limit).
  REAPER_MCP_ALLOW_UNSAVED
                          With folder limits on, 0 refuses work on a project that has
                          never been saved (default 1).
  REAPER_MCP_ALLOW_ACTIONS
                          With folder limits on, 1 allows run_action and
                          run_action_by_name (default 0).
  REAPER_MCP_DISABLED_TOOLS
                          Comma-separated tool names the server does not offer
                          (default: none).
  REAPER_MCP_TOOL_GROUPS  Comma-separated groups of tools to offer: tracks, mixing,
                          midi, editing, markers, automation, delivery. The core tools
                          (project, transport, undo, actions) are always offered
                          (default: unset, every group).
"""


def bundled_bridge_script() -> Optional[Path]:
    """The bridge script shipped alongside this module, if it is there."""
    candidate = Path(__file__).resolve().parent / BRIDGE_SCRIPT_NAME
    return candidate if candidate.is_file() else None


def bundled_analyzer() -> Optional[Path]:
    candidate = Path(__file__).resolve().parent / ANALYZER_NAME
    return candidate if candidate.is_file() else None


def install_analyzer(scripts_dir: Path) -> None:
    source = bundled_analyzer()
    if source is None:
        print(f"warning: {ANALYZER_NAME} was not found next to {Path(__file__).name}; "
              "measure_spectrum and true peak will be unavailable.", file=sys.stderr)
        return
    target = Path(scripts_dir).parent / "Effects" / "TwelveTake" / ANALYZER_NAME
    if target.is_file() and target.read_bytes() == source.read_bytes():
        print(f"{ANALYZER_NAME} is already this version in: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    print(f"Installed {ANALYZER_NAME} to: {target}")


def install_bridge(dest_dir: Optional[Path] = None, autostart: bool = False) -> int:
    """Copy the bundled bridge script into REAPER's Scripts folder. Returns an exit code.

    Deliberately an explicit command rather than something the server does on startup:
    writing into a user's REAPER installation must never be a hidden side effect. Any
    existing script is backed up before it is replaced.
    """
    source = bundled_bridge_script()
    if source is None:
        print(f"error: {BRIDGE_SCRIPT_NAME} was not found next to {Path(__file__).name}.", file=sys.stderr)
        print("Install version 1.6.1 or newer, or copy the script from the repository.", file=sys.stderr)
        return 1

    scripts_dir = Path(dest_dir) if dest_dir else reaper_resource_dir() / "Scripts"
    problem = bridge_dir_problem(scripts_dir)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    if dest_dir is None and not scripts_dir.parent.exists():
        print(f"error: REAPER resource directory not found: {scripts_dir.parent}", file=sys.stderr)
        print("If REAPER is installed elsewhere or portable, pass the folder explicitly:", file=sys.stderr)
        print("  twelvetake-reaper-mcp --install-bridge <path to REAPER's Scripts folder>", file=sys.stderr)
        return 1

    scripts_dir.mkdir(parents=True, exist_ok=True)
    target = scripts_dir / BRIDGE_SCRIPT_NAME
    if target.is_file() and target.read_bytes() == source.read_bytes():
        print(f"{BRIDGE_SCRIPT_NAME} is already this version in: {target}")
    else:
        if target.exists():
            backup = target.parent / f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
            shutil.copy2(target, backup)
            print(f"Backed up existing script to: {backup}")
        shutil.copy2(source, target)
        print(f"Installed {BRIDGE_SCRIPT_NAME} to: {target}")
    install_analyzer(scripts_dir)
    print(f"Bridge data directory: {BRIDGE_DIR}")
    if autostart:
        enable_autostart(scripts_dir, target, explicit_dir=dest_dir is not None)
    print("")
    report_reload(asyncio.run(reload_running_bridge()), target,
                  autostart or autostart_enabled(scripts_dir))
    return 0


AUTOSTART_BEGIN = "-- TwelveTake REAPER MCP bridge: start"
AUTOSTART_END = "-- TwelveTake REAPER MCP bridge: end"


def _lua_string(text: str) -> str:
    return '"' + text.replace("\\", "/").replace('"', '\\"') + '"'


def autostart_block(target: Path, explicit_dir: bool) -> str:
    if explicit_dir:
        path_expr = _lua_string(str(target.resolve()))
    else:
        path_expr = f'reaper.GetResourcePath() .. "/Scripts/{BRIDGE_SCRIPT_NAME}"'
    return (
        f"{AUTOSTART_BEGIN}\n"
        "do\n"
        f"    local ok, err = pcall(dofile, {path_expr})\n"
        "    if not ok then\n"
        '        reaper.ShowConsoleMsg("TwelveTake REAPER MCP bridge did not start: " .. tostring(err) .. "\\n")\n'
        "    end\n"
        "end\n"
        f"{AUTOSTART_END}\n"
    )


def _without_autostart(text: str) -> str:
    begin = text.find(AUTOSTART_BEGIN)
    if begin == -1:
        return text
    end = text.find(AUTOSTART_END, begin)
    if end == -1:
        return text
    end += len(AUTOSTART_END)
    if text[end:end + 1] == "\n":
        end += 1
    return text[:begin] + text[end:]


def find_bridge_copies(scripts_dir: Path) -> dict:
    scripts_dir = Path(scripts_dir)
    default = scripts_dir / BRIDGE_SCRIPT_NAME
    reapack = sorted(p for p in scripts_dir.glob(f"*/*/{BRIDGE_SCRIPT_NAME}") if p.is_file())
    return {"default": default if default.is_file() else None, "reapack": reapack}


def autostart_command(path: Optional[Path] = None, scripts_dir: Optional[Path] = None) -> int:
    scripts_dir = Path(scripts_dir) if scripts_dir else reaper_resource_dir() / "Scripts"
    if path is not None:
        target = Path(path)
        if not target.is_file():
            print(f"error: no bridge script at {target}", file=sys.stderr)
            return 1
        enable_autostart(scripts_dir, target, explicit_dir=True)
        return 0
    copies = find_bridge_copies(scripts_dir)
    if copies["reapack"]:
        target = copies["reapack"][0]
        enable_autostart(scripts_dir, target, explicit_dir=True)
        print(f"Using the ReaPack copy, which ReaPack keeps up to date: {target}")
        return 0
    if copies["default"]:
        enable_autostart(scripts_dir, copies["default"], explicit_dir=False)
        return 0
    print(f"error: no {BRIDGE_SCRIPT_NAME} found in {scripts_dir}.", file=sys.stderr)
    print("Install it first: twelvetake-reaper-mcp --install-bridge --autostart", file=sys.stderr)
    return 1


def autostart_enabled(scripts_dir: Path) -> bool:
    startup = Path(scripts_dir) / "__startup.lua"
    return startup.is_file() and AUTOSTART_BEGIN in startup.read_text(encoding="utf-8", errors="replace")


def _backup_startup(startup: Path) -> None:
    if startup.exists():
        backup = startup.parent / f"{startup.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(startup, backup)
        print(f"Backed up {startup.name} to: {backup}")


def enable_autostart(scripts_dir: Path, target: Path, explicit_dir: bool = False) -> None:
    startup = Path(scripts_dir) / "__startup.lua"
    existing = startup.read_text(encoding="utf-8", errors="replace") if startup.exists() else ""
    remaining = _without_autostart(existing)
    if remaining and not remaining.endswith("\n"):
        remaining += "\n"
    updated = remaining + ("\n" if remaining.strip() else "") + autostart_block(target, explicit_dir)
    if updated == existing:
        print(f"Auto-start already set up in: {startup}")
        return
    _backup_startup(startup)
    startup.write_text(updated, encoding="utf-8", newline="\n")
    print(f"Auto-start {'updated' if AUTOSTART_BEGIN in existing else 'added'} in: {startup}")
    print("REAPER will start the bridge by itself every time it launches.")


def disable_autostart(scripts_dir: Path) -> int:
    startup = Path(scripts_dir) / "__startup.lua"
    if not autostart_enabled(scripts_dir):
        print(f"Auto-start is not set up in: {startup}")
        return 0
    existing = startup.read_text(encoding="utf-8", errors="replace")
    updated = _without_autostart(existing).rstrip("\n")
    updated = updated + "\n" if updated else ""
    _backup_startup(startup)
    startup.write_text(updated, encoding="utf-8", newline="\n")
    print(f"Auto-start removed from: {startup}")
    print("Anything else in that file was left as it was.")
    return 0


def report_reload(result: dict, target: Path, autostart: bool) -> None:
    state = result.get("state")
    if state == "reloaded":
        print(f"The running bridge reloaded itself: {result.get('previous')} -> {result.get('version')}.")
        return
    if state == "unchanged":
        loaded = result.get("path")
        if loaded and Path(loaded).resolve() != target.resolve():
            print(f"The running bridge reloaded, but it was loaded from {loaded},")
            print(f"not from {target}, so it is still {result.get('version')}.")
        else:
            print(f"The running bridge reloaded its script (version {result.get('version')}).")
        return
    if state == "cannot_reload":
        print(f"REAPER is running bridge {result.get('version')}, which predates hot reload.")
        print("Re-run it in REAPER once (Actions > Show action list > Load ReaScript, or run it")
        print("from the list). From 1.7.8 on, installing an update reloads it automatically.")
        return
    if state == "failed":
        print(f"The running bridge could not reload: {result.get('error')}")
        print("Re-run it in REAPER to load the new version.")
        return
    if autostart:
        print("REAPER is not running the bridge right now. It starts by itself the next time")
        print("REAPER launches.")
    else:
        print("REAPER is not running the bridge right now. To start it: Actions > Show action")
        print("list > Load ReaScript, select the file above, then run it. To have REAPER start it")
        print("by itself every time, run: twelvetake-reaper-mcp --install-bridge --autostart")


def main():
    """Entry point for the MCP server."""
    argv = sys.argv[1:]

    if argv and argv[0] in ("--install-bridge", "install-bridge"):
        rest = argv[1:]
        dirs = [a for a in rest if not a.startswith("--")]
        raise SystemExit(install_bridge(Path(dirs[0]) if dirs else None,
                                        autostart="--autostart" in rest))
    if argv and argv[0] == "--autostart":
        raise SystemExit(autostart_command(Path(argv[1]) if len(argv) > 1 else None))
    if argv and argv[0] == "--remove-autostart":
        scripts_dir = Path(argv[1]) if len(argv) > 1 else reaper_resource_dir() / "Scripts"
        raise SystemExit(disable_autostart(scripts_dir))
    if argv and argv[0] == "--reload-bridge":
        report_reload(asyncio.run(reload_running_bridge()),
                      reaper_resource_dir() / "Scripts" / BRIDGE_SCRIPT_NAME,
                      autostart_enabled(reaper_resource_dir() / "Scripts"))
        raise SystemExit(0)
    if argv and argv[0] == "--show-access":
        for line in access_summary():
            print(line)
        raise SystemExit(1 if ACCESS_PROBLEM else 0)
    if argv and argv[0] in ("--version", "-V"):
        print(__version__)
        raise SystemExit(0)
    if argv and argv[0] in ("--help", "-h", "help"):
        print(USAGE)
        raise SystemExit(0)
    if argv and argv[0].startswith("-"):
        print(f"error: unknown option: {argv[0]}\n", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)

    if BRIDGE_DIR_PROBLEM:
        print(f"error: {BRIDGE_DIR_PROBLEM}", file=sys.stderr)
        raise SystemExit(1)
    if ACCESS_PROBLEM:
        print(f"error: {ACCESS_PROBLEM}", file=sys.stderr)
        raise SystemExit(1)

    swept = sweep_orphaned_responses(BRIDGE_DIR)
    if swept:
        print(f"swept {swept} orphaned bridge response file(s) from {BRIDGE_DIR}",
              file=sys.stderr)

    print(f"twelvetake-reaper-mcp {__version__} | bridge dir: {BRIDGE_DIR}",
          file=sys.stderr)
    for line in access_summary():
        print(line, file=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
