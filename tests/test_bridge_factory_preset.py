import json
import os
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

STUB = """
ext_state = {}
clock = 1000
presets = {}
master, track = {count = 3}, {count = 3}
take, item = {count = 1}, {}
installed = true
has_eq = false
reaper = {
    GetResourcePath = function() return RESOURCE end,
    RecursiveCreateDirectory = function() return 1 end,
    ShowConsoleMsg = function() end,
    defer = function() end,
    GetExtState = function(section, key) return ext_state[section .. "/" .. key] or "" end,
    SetExtState = function(section, key, value) ext_state[section .. "/" .. key] = value end,
    DeleteExtState = function(section, key) ext_state[section .. "/" .. key] = nil end,
    time_precise = function() clock = clock + 0.01; return clock end,
    atexit = function() end,
    EnumerateFiles = function(dir, i) return list_dir(dir, i) end,
    GetMasterTrack = function() return master end,
    GetTrack = function() return track end,
    TrackFX_GetCount = function(t) return t.count end,
    TrackFX_AddByName = function(t, name, rec, instantiate)
        if not installed then return -1 end
        if instantiate == 1 then return 0 end
        t.count = t.count + 1
        return t.count - 1
    end,
    TrackFX_GetEQ = function(t, instantiate)
        if has_eq then return 0 end
        if not instantiate then return -1 end
        t.count = t.count + 1
        return t.count - 1
    end,
    TrackFX_SetPresetByIndex = function(t, fx, idx)
        presets[#presets + 1] = (t == master and "master" or "track") .. ":" .. fx .. ":" .. idx
        return true
    end,
    GetTrackMediaItem = function() return item end,
    GetTake = function() return take end,
    TakeFX_GetCount = function(tk) return tk.count end,
    TakeFX_AddByName = function(tk)
        if not installed then return -1 end
        tk.count = tk.count + 1
        return tk.count - 1
    end,
    TakeFX_SetPresetByIndex = function(tk, fx, idx)
        presets[#presets + 1] = "take:" .. fx .. ":" .. idx
        return true
    end,
}
"""


@pytest.fixture
def bridge(tmp_path):
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    mailbox = tmp_path / "Scripts" / "mcp_bridge_data"
    mailbox.mkdir(parents=True)
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)

    def list_dir(directory, index):
        names = sorted(os.listdir(mailbox))
        return names[index] if 0 <= index < len(names) else None

    lua.globals().list_dir = list_dir
    lua.globals().RESOURCE = str(tmp_path).replace("\\", "/")
    lua.execute(STUB)
    lua.execute(BRIDGE.read_text(encoding="utf-8"))

    def send(func, *args):
        (mailbox / "request_1.json").write_text(
            json.dumps({"func": func, "args": list(args), "id": "x"}), encoding="utf-8")
        lua.globals().main()
        answer = mailbox / "response_1.json"
        response = json.loads(answer.read_text(encoding="utf-8"))
        answer.unlink()
        return response

    send.lua = lua
    return send


def presets(bridge):
    return list(bridge.lua.globals().presets.values())


@pytest.mark.parametrize("track, name", [(-1, "master"), (0, "track")])
def test_the_factory_flag_resets_the_plugin_that_was_added(bridge, track, name):
    out = bridge("TrackFX_AddByName", track, "ReaEQ", False, -1, True)
    assert out["ok"] is True and out["ret"] == 3
    assert presets(bridge) == [f"{name}:3:-2"]


@pytest.mark.parametrize("extra", [(), (False,)])
def test_without_the_flag_the_users_default_preset_stays(bridge, extra):
    assert bridge("TrackFX_AddByName", 0, "ReaEQ", False, -1, *extra)["ret"] == 3
    assert presets(bridge) == []


def test_a_plugin_that_did_not_load_is_not_reset(bridge):
    bridge.lua.execute("installed = false")
    assert bridge("TrackFX_AddByName", 0, "Nope", False, -1, True)["ret"] == -1
    assert presets(bridge) == []


def test_an_existing_instance_is_never_reset(bridge):
    assert bridge("TrackFX_AddByName", 0, "ReaEQ", False, 1, True)["ret"] == 0
    assert presets(bridge) == []


def test_a_reaeq_that_find_eq_adds_starts_at_factory_settings(bridge):
    assert bridge("TrackFX_GetEQ", 0, True)["ret"] == 3
    assert presets(bridge) == ["track:3:-2"]


@pytest.mark.parametrize("instantiate", [True, False])
def test_find_eq_leaves_a_reaeq_already_on_the_track_alone(bridge, instantiate):
    bridge.lua.execute("has_eq = true")
    assert bridge("TrackFX_GetEQ", 0, instantiate)["ret"] == 0
    assert presets(bridge) == []


def test_find_eq_without_instantiate_adds_and_resets_nothing(bridge):
    assert bridge("TrackFX_GetEQ", 0, False)["ret"] == -1
    assert presets(bridge) == []


def test_a_take_plugin_starts_at_factory_settings(bridge):
    assert bridge("TakeFX_AddByName", 0, 0, 0, "ReaEQ", True)["ret"] == 1
    assert presets(bridge) == ["take:1:-2"]


@pytest.mark.parametrize("extra", [(), (False,)])
def test_a_take_plugin_without_the_flag_keeps_the_users_default(bridge, extra):
    assert bridge("TakeFX_AddByName", 0, 0, 0, "ReaEQ", *extra)["ret"] == 1
    assert presets(bridge) == []


def test_a_take_plugin_that_did_not_load_is_not_reset(bridge):
    bridge.lua.execute("installed = false")
    assert bridge("TakeFX_AddByName", 0, 0, 0, "Nope", True)["ret"] == -1
    assert presets(bridge) == []
