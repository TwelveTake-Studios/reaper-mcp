"""Tests for the server/bridge contract: path resolution and the version handshake.

Both were unguarded before 1.6.1, and both failed silently rather than loudly:

* The bridge directory was hardcoded to a Windows ``%APPDATA%`` string. Off Windows it
  never expanded, became one relative directory name, and the server spent every call
  talking to a folder REAPER had never heard of.
* Nothing checked that the deployed Lua matched the server. REAPER runs the copy in its
  own Scripts folder, which is deployed by hand, so upgrading the package left the two
  halves silently mismatched.
"""

import sys
from pathlib import Path

import pytest

import reaper_mcp_server as srv


def run(coro):
    import asyncio
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def reset_version_cache():
    """The probe verdict is cached module-wide; each test needs a clean slate."""
    srv._bridge_check["done"] = False
    srv._bridge_check["error"] = None
    yield
    srv._bridge_check["done"] = False
    srv._bridge_check["error"] = None


# --- version parsing --------------------------------------------------------

def test_version_tuple_orders_correctly():
    assert srv.version_tuple("1.6.1") > srv.version_tuple("1.6.0")
    assert srv.version_tuple("1.10.0") > srv.version_tuple("1.9.9")
    assert srv.version_tuple("1.6.1") == srv.version_tuple("1.6.1")


def test_version_tuple_tolerates_suffixes():
    # A hand-edited bridge might carry "1.6.1-dave" and must not crash the probe.
    assert srv.version_tuple("1.6.1-dave") == (1, 6, 1)
    assert srv.version_tuple("") == (0,)


# --- bridge directory resolution -------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows path shape")
def test_windows_path_is_byte_identical_to_pre_161():
    """Existing Windows installs must resolve to EXACTLY the same directory.

    This is the one regression that would break working setups, so it is asserted
    against the literal pre-1.6.1 expression rather than a re-derivation.
    """
    import os
    legacy = Path(os.path.expandvars(r"%APPDATA%\REAPER\Scripts\mcp_bridge_data"))
    assert srv.default_bridge_dir() == legacy
    assert str(srv.default_bridge_dir()) == str(legacy)


def test_macos_path(monkeypatch, tmp_path):
    monkeypatch.setattr(srv.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert srv.default_bridge_dir() == (
        tmp_path / "Library" / "Application Support" / "REAPER" / "Scripts" / "mcp_bridge_data"
    )


def test_linux_path_prefers_xdg_config(monkeypatch, tmp_path):
    monkeypatch.setattr(srv.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert srv.default_bridge_dir() == (
        tmp_path / ".config" / "REAPER" / "Scripts" / "mcp_bridge_data"
    )


def test_linux_falls_back_to_legacy_dotreaper(monkeypatch, tmp_path):
    # Older and portable installs keep the resource dir at ~/.reaper.
    (tmp_path / ".reaper").mkdir()
    monkeypatch.setattr(srv.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert srv.default_bridge_dir() == (
        tmp_path / ".reaper" / "Scripts" / "mcp_bridge_data"
    )


def test_resolved_path_is_absolute_and_has_no_percent(monkeypatch, tmp_path):
    """The exact shape that broke macOS and Linux, asserted directly."""
    for platform in ("darwin", "linux"):
        monkeypatch.setattr(srv.sys, "platform", platform)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        resolved = str(srv.default_bridge_dir())
        assert "%" not in resolved
        assert Path(resolved).is_absolute()


# --- the refuse-to-run guard ------------------------------------------------

def test_unexpanded_variable_is_rejected():
    problem = srv.bridge_dir_problem(Path(r"%APPDATA%\REAPER\Scripts\mcp_bridge_data"))
    assert problem is not None
    assert "REAPER_BRIDGE_DIR" in problem


def test_relative_path_is_rejected():
    assert srv.bridge_dir_problem(Path("mcp_bridge_data")) is not None


def test_good_path_is_accepted(tmp_path):
    assert srv.bridge_dir_problem(tmp_path) is None


def test_file_transport_refuses_a_broken_bridge_dir(monkeypatch):
    """It must refuse rather than mkdir a junk folder and time out against it forever."""
    monkeypatch.setattr(srv, "BRIDGE_DIR_PROBLEM", "bad bridge dir")
    result = run(srv.reaper_call_file("CountTracks", [0]))
    assert result == {"ok": False, "error": "bad bridge dir"}


# --- what a timeout is allowed to claim -------------------------------------
#
# The bridge answers only after the operation finishes, and Main_OnCommand(42230)
# blocks the whole defer loop for the length of a render, which on a live 7.77 ran
# at roughly realtime. So a render longer than FILE_TIMEOUT times out on the client
# while REAPER writes a correct file. The old payload asserted the opposite ("REAPER
# never answered", check that REAPER is running), which is wrong in exactly the case
# where the work succeeded.

@pytest.fixture
def timing_out_mailbox(tmp_path, monkeypatch):
    """A bridge directory that nothing is draining, so every call times out fast."""
    monkeypatch.setattr(srv, "BRIDGE_DIR_PROBLEM", None, raising=False)
    monkeypatch.setattr(srv, "BRIDGE_DIR", tmp_path)
    monkeypatch.setattr(srv, "FILE_TIMEOUT", 0.05)
    return tmp_path


def test_timeout_names_the_call_that_timed_out(timing_out_mailbox):
    """'File request timed out' told the caller nothing about which call it lost."""
    result = run(srv.reaper_call_file("RenderProject", ["/tmp/x.wav"]))
    assert result["ok"] is False
    assert "RenderProject" in result["error"]


def test_timeout_does_not_claim_the_work_did_not_happen(timing_out_mailbox):
    """A timeout here can mean 'everything happened', so it must not assert otherwise."""
    hint = run(srv.reaper_call_file("RenderProject", ["/tmp/x.wav"]))["hint"]
    assert "does NOT mean the work did not happen" in hint
    assert "never answered" not in hint


def test_timeout_warns_against_the_destructive_retry(timing_out_mailbox):
    """REAPER creates the render target at zero bytes, so the 'target already exists'
    refusal after a timeout points at the render still in flight. Clearing it with
    overwrite=true deletes it and starts another full realtime render."""
    hint = run(srv.reaper_call_file("RenderProject", ["/tmp/x.wav"]))["hint"]
    assert "overwrite=true" in hint
    assert "zero bytes" in hint


def test_timeout_still_explains_a_genuinely_dead_bridge(timing_out_mailbox):
    """The original diagnostic ladder is still the right answer when nothing ran."""
    hint = run(srv.reaper_call_file("CountTracks", [0]))["hint"]
    assert "REAPER is running" in hint
    assert "REAPER_BRIDGE_DIR" in hint
    assert "--install-bridge" in hint


# --- the version handshake --------------------------------------------------

def _fake_dispatch(response):
    # `timeout` is accepted (and recorded) because reaper_call forwards a per-call
    # deadline through dispatch since #11; a signature without it fails every caller.
    async def _dispatch(func, args, timeout=None):
        _dispatch.calls.append((func, args))
        _dispatch.timeouts.append(timeout)
        return response
    _dispatch.calls = []
    _dispatch.timeouts = []
    return _dispatch


def test_current_bridge_passes(monkeypatch):
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": srv.MIN_BRIDGE_VERSION}))
    assert run(srv.ensure_bridge_current()) is None


def test_newer_bridge_passes(monkeypatch):
    major, minor, patch = srv.version_tuple(srv.MIN_BRIDGE_VERSION)
    newer = f"{major}.{minor}.{patch + 1}"
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": newer}))
    assert run(srv.ensure_bridge_current()) is None


def test_the_minimum_bridge_passes(monkeypatch):
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": srv.MIN_BRIDGE_VERSION}))
    assert run(srv.ensure_bridge_current()) is None


def test_older_bridge_reporting_its_version_is_refused(monkeypatch):
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": "1.6.0"}))
    verdict = run(srv.ensure_bridge_current())
    assert verdict["ok"] is False
    assert "out of date" in verdict["error"]
    assert "--install-bridge" in verdict["hint"]


def test_pre_handshake_bridge_is_refused(monkeypatch):
    """A bridge older than 1.6.1 has no GetBridgeVersion handler at all."""
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch(
        {"ok": False, "error": "Unknown function: GetBridgeVersion"}
    ))
    verdict = run(srv.ensure_bridge_current())
    assert verdict["ok"] is False
    assert "out of date" in verdict["error"]


def test_timeout_is_not_a_version_verdict(monkeypatch):
    """REAPER being closed must not be misreported as a stale bridge.

    It also must not be cached, or one call made before REAPER started would poison
    the verdict for the rest of the session.
    """
    fake = _fake_dispatch({"ok": False, "error": "File request timed out after 5s"})
    monkeypatch.setattr(srv, "dispatch", fake)
    assert run(srv.ensure_bridge_current()) is None
    assert srv._bridge_check["done"] is False

    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": srv.MIN_BRIDGE_VERSION}))
    assert run(srv.ensure_bridge_current()) is None


def test_a_pass_is_probed_once_then_cached(monkeypatch):
    fake = _fake_dispatch({"ok": True, "version": srv.MIN_BRIDGE_VERSION})
    monkeypatch.setattr(srv, "dispatch", fake)
    run(srv.ensure_bridge_current())
    run(srv.ensure_bridge_current())
    run(srv.ensure_bridge_current())
    assert len(fake.calls) == 1


@pytest.mark.parametrize("stale", [
    {"ok": True, "version": "1.6.0"},
    {"ok": False, "error": "Unknown function: GetBridgeVersion"},
])
def test_a_redeployed_bridge_clears_the_refusal_without_a_reconnect(monkeypatch, stale):
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch(stale))
    assert run(srv.reaper_call("CountTracks", 0))["ok"] is False
    assert run(srv.reaper_call("CountTracks", 0))["ok"] is False

    current = {"ok": True, "version": srv.MIN_BRIDGE_VERSION}

    async def redeployed(func, args, timeout=None):
        redeployed.calls.append(func)
        return current if func == "GetBridgeVersion" else {"ok": True, "ret": 3}
    redeployed.calls = []
    monkeypatch.setattr(srv, "dispatch", redeployed)

    assert run(srv.reaper_call("CountTracks", 0)) == {"ok": True, "ret": 3}
    assert run(srv.reaper_call("CountTracks", 0)) == {"ok": True, "ret": 3}
    assert redeployed.calls == ["GetBridgeVersion", "CountTracks", "CountTracks"]


def test_stale_bridge_short_circuits_a_real_tool_call(monkeypatch):
    """The gate must actually stop the call, not just report alongside it."""
    fake = _fake_dispatch({"ok": False, "error": "Unknown function: GetBridgeVersion"})
    monkeypatch.setattr(srv, "dispatch", fake)
    result = run(srv.reaper_call("DeleteTrack", 0))
    assert result["ok"] is False
    assert "out of date" in result["error"]
    # Only the probe went out. The DeleteTrack never reached REAPER.
    assert [c[0] for c in fake.calls] == ["GetBridgeVersion"]


def test_version_probe_itself_is_not_gated(monkeypatch):
    """Guards against infinite recursion in the gate."""
    fake = _fake_dispatch({"ok": True, "version": "1.6.1"})
    monkeypatch.setattr(srv, "dispatch", fake)
    run(srv.reaper_call("GetBridgeVersion"))
    assert [c[0] for c in fake.calls] == ["GetBridgeVersion"]


# --- REAPER_FILE_TIMEOUT ---
#
# The bridge answers only after the work finishes, so the deadline has to be raisable:
# at the 5.0 default any render longer than five seconds reports a failure that did not
# happen. FILE_TIMEOUT is read at import, so these reload the module.

def _reload_with(monkeypatch, value):
    import importlib
    if value is None:
        monkeypatch.delenv("REAPER_FILE_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("REAPER_FILE_TIMEOUT", value)
    return importlib.reload(srv)


@pytest.fixture(autouse=False)
def restore_srv():
    yield
    import importlib
    import os
    os.environ.pop("REAPER_FILE_TIMEOUT", None)
    importlib.reload(srv)


def test_file_timeout_defaults_to_five(monkeypatch, restore_srv):
    assert _reload_with(monkeypatch, None).FILE_TIMEOUT == 5.0


def test_file_timeout_is_configurable(monkeypatch, restore_srv):
    """A render longer than five seconds is the whole reason this knob exists."""
    assert _reload_with(monkeypatch, "900").FILE_TIMEOUT == 900.0


@pytest.mark.parametrize("bad", ["", "soon", "-1", "0"])
def test_nonsense_file_timeout_falls_back_to_the_default(monkeypatch, restore_srv, bad):
    """A typo must not disable the deadline or make every call fail instantly."""
    assert _reload_with(monkeypatch, bad).FILE_TIMEOUT == 5.0


def test_startup_banner_names_the_bridge_version():
    """REAPER runs the DEPLOYED copy and no package upgrade updates it.

    Without the version in the banner there is no way to see which bridge is actually
    running short of opening the file. That is the same blind spot that let the server's
    own version sit two releases stale (#15), and it is worse here because the deployed
    script routinely differs from the one in the repo.

    Asserted against the source rather than a running REAPER: the banner is in the main
    chunk, so importing it would start a defer loop.
    """
    bridge = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"
    src = bridge.read_text(encoding="utf-8")
    banner = [ln for ln in src.splitlines()
              if "ShowConsoleMsg" in ln and "Bridge" in ln and "started" in ln]
    assert banner, "the startup banner line is gone or was reworded past recognition"
    assert any("BRIDGE_VERSION" in ln for ln in banner), (
        "the startup banner no longer names BRIDGE_VERSION, so a user cannot tell which "
        "bridge REAPER is running without opening the deployed file"
    )


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux", "cygwin", "msys"])
def test_every_platform_requires_the_1_13_0_bridge_with_the_project_file_check(platform):
    assert srv.min_bridge_version(platform) == "1.13.0"


def test_the_stale_bridge_hint_names_this_server_version():
    assert f"uvx twelvetake-reaper-mcp@{srv.__version__} --install-bridge" in srv._STALE_BRIDGE_HINT
    assert "re-run" not in srv._STALE_BRIDGE_HINT


@pytest.mark.parametrize("path", [
    r"C:\Users\u\AppData\Roaming\REAPER/Scripts/TwelveTake REAPER MCP/TwelveTake/reaper_mcp_bridge.lua",
    "/Users/u/Library/Application Support/REAPER/Scripts/TwelveTake REAPER MCP/TwelveTake/reaper_mcp_bridge.lua",
    "/home/u/.config/REAPER/Scripts/TwelveTake REAPER MCP/TwelveTake/reaper_mcp_bridge.lua",
])
def test_a_bridge_running_from_reapack_is_told_to_sync(path):
    hint = srv.stale_bridge_hint(path)
    assert "Synchronize packages" in hint
    assert "--install-bridge" not in hint


@pytest.mark.parametrize("path", [
    r"C:\Users\u\AppData\Roaming\REAPER/Scripts/reaper_mcp_bridge.lua",
    "/home/u/.config/REAPER/Scripts/reaper_mcp_bridge.lua",
    "/home/u/Downloads/reaper_mcp_bridge.lua",
    None,
    "",
])
def test_any_other_bridge_is_given_the_install_command(path):
    assert srv.stale_bridge_hint(path) == srv._STALE_BRIDGE_HINT


def test_the_refusal_picks_the_hint_from_the_running_bridge_path(monkeypatch):
    reapack = "/home/u/.config/REAPER/Scripts/TwelveTake REAPER MCP/TwelveTake/reaper_mcp_bridge.lua"
    monkeypatch.setattr(srv, "dispatch", _fake_dispatch({"ok": True, "version": "1.0.0", "path": reapack}))
    verdict = run(srv.ensure_bridge_current())
    assert verdict["ok"] is False
    assert verdict["hint"] == srv._STALE_REAPACK_HINT


# --- the dispatch chain ------------------------------------------------------

BRIDGE_SOURCE = (Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua").read_text(encoding="utf-8")


def _dispatch_branches():
    import re
    chain = BRIDGE_SOURCE[BRIDGE_SOURCE.index("local function dispatch_call("):]
    return re.findall(r'^\s*elseif fname == "([A-Za-z_0-9]+)" then', chain, re.M)


def _dsl_names():
    import re
    table = BRIDGE_SOURCE[BRIDGE_SOURCE.index("DSL_FUNCTIONS = {"):]
    table = table[:table.index("\n}")]
    names = set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", table, re.M))
    return names | set(re.findall(r"DSL_FUNCTIONS\.([A-Za-z_0-9]+)\s*=", BRIDGE_SOURCE))


def test_every_dispatch_branch_handles_a_name_no_earlier_branch_took():
    branches = _dispatch_branches()
    assert len(branches) > 200
    assert sorted({n for n in branches if branches.count(n) > 1}) == []


def test_no_dispatch_branch_is_shadowed_by_a_dsl_function():
    dsl = _dsl_names()
    assert {"GetBridgeVersion", "FindSilence", "MoveTracks"} <= dsl
    assert sorted(dsl & set(_dispatch_branches())) == []
