"""Sends, buses, oversampling and run_action through the real bridge, against a REAPER stand-in."""
import asyncio
import json
import math
import os
from pathlib import Path

import pytest

import reaper_mcp_server as srv

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

STUB = """
ext_state = {}
clock = 1000
tracks = {}
media = {}
actions = {}
events = {}
undo_steps = {}
config = {}

local function position(track)
    for i, t in ipairs(tracks) do if t == track then return i end end
end

function add_reaeq(t)
    t.fx[#t.fx + 1] = {name = "ReaEQ", config = {
        BANDTYPE0 = "0", BANDTYPE1 = "8", BANDTYPE2 = "8", BANDTYPE3 = "1", BANDTYPE4 = "4",
        BANDENABLED0 = "1", BANDENABLED1 = "1", BANDENABLED2 = "1", BANDENABLED3 = "1", BANDENABLED4 = "0"}}
end

function add_track(name)
    local t = {name = name, I_NCHAN = 2, B_MAINSEND = 1, sends = {}, hardware = {}, fx = {}}
    tracks[#tracks + 1] = t
    return t
end

local function send_list(track, category)
    if category == 1 then return track.hardware end
    table.sort(track.sends, function(a, b)
        local x, y = position(a.dest), position(b.dest)
        if x ~= y then return x < y end
        return a.made < b.made
    end)
    return track.sends
end

local made = 0
function add_hardware_output(index)
    local t = tracks[index]
    t.hardware[#t.hardware + 1] = {D_VOL = 1}
end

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
    Undo_BeginBlock = function() end,
    Undo_EndBlock = function(label) undo_steps[#undo_steps + 1] = label end,
    UpdateArrange = function() end,
    CountTracks = function() return #tracks end,
    GetTrack = function(_, i) return tracks[i + 1] end,
    GetMasterTrack = function() return tracks[1] end,
    InsertTrackAtIndex = function(i) add_track("") end,
    GetSetMediaTrackInfo_String = function(t, key, value, set)
        if set then t.name = value end
        return true, t.name
    end,
    GetMediaTrackInfo_Value = function(t, key) return t[key] end,
    SetMediaTrackInfo_Value = function(t, key, value) t[key] = value return true end,
    GetTrackNumSends = function(t, category) return #send_list(t, category) end,
    CreateTrackSend = function(t, dest)
        if refuse_sends then return -1 end
        made = made + 1
        local send = {dest = dest, made = made, D_VOL = 1, I_DSTCHAN = 0, I_SRCCHAN = 0}
        t.sends[#t.sends + 1] = send
        for i, s in ipairs(send_list(t, 0)) do if s == send then return i - 1 end end
    end,
    SetTrackSendInfo_Value = function(t, category, i, key, value)
        local send = send_list(t, category)[i + 1]
        if not send then return false end
        send[key] = value
        return true
    end,
    SetTrackSendUIVol = function(t, i, volume)
        local send = t.hardware[i + 1] or send_list(t, 0)[i + 1 - #t.hardware]
        if not send then return false end
        send.D_VOL = volume
        return true
    end,
    TrackFX_AddByName = function(t, name) t.fx[#t.fx + 1] = {name = name, config = {}} return #t.fx - 1 end,
    TrackFX_SetPresetByIndex = function() return true end,
    TrackFX_SetParam = function(t, fx, param, value)
        if t.fx[fx + 1] then t.fx[fx + 1].touched = param end
        return true
    end,
    TrackFX_GetParam = function() return 0.25, 0, 1 end,
    TrackFX_GetCount = function(t) return #t.fx end,
    TrackFX_GetFXName = function(t, i)
        local fx = t.fx[i + 1]
        return fx ~= nil, fx and fx.name or ""
    end,
    TrackFX_GetEnabled = function() return true end,
    TrackFX_GetOffline = function() return false end,
    TrackFX_GetNamedConfigParm = function(t, i, key)
        local fx = t.fx[i + 1]
        if not fx or too_old then return false, "" end
        if key:find("^BAND") then
            if fx.config[key] == nil then return false, "" end
            return true, fx.config[key]
        end
        return true, fx.config[key] or "0"
    end,
    TrackFX_SetNamedConfigParm = function(t, i, key, value)
        local fx = t.fx[i + 1]
        if not fx or too_old then return false end
        if key:find("^BAND") then
            if not frozen_eq and fx.config[key] ~= nil then fx.config[key] = value end
            return false
        end
        fx.config[key] = value
        return true
    end,
    TrackFX_GetNumParams = function(t, i)
        local fx = t.fx[i + 1]
        local n = 0
        while fx and fx.config["BANDTYPE" .. n] do n = n + 1 end
        return n * 3 + 4
    end,
    TrackFX_GetEQParam = function(t, i, param)
        local fx = t.fx[i + 1]
        local api = {[0] = 1, 4, 2, 5, 0, 2, 3, 6, 2, 2, 7}
        local band = math.floor(param / 3)
        local code = fx and tonumber(fx.config["BANDTYPE" .. band])
        if not code then return true, -1, 0, 0, 0.5 end
        local idx = 0
        for b = 0, band - 1 do
            if api[tonumber(fx.config["BANDTYPE" .. b])] == api[code] then idx = idx + 1 end
        end
        return true, api[code], idx, param % 3, 0.5
    end,
    TrackFX_GetFormattedParamValue = function() return true, "x" end,
    CountMediaItems = function() return #media end,
    GetMediaItem = function(_, i) return media[i + 1] end,
    CountTakes = function() return 1 end,
    GetTake = function(item) return item end,
    GetActiveTake = function(item) return item end,
    TakeIsMIDI = function() return false end,
    GetMediaItemTake_Source = function(item) return item end,
    GetMediaSourceFileName = function(item) return item.file end,
    GetMediaSourceSampleRate = function(item) return item.rate end,
    file_exists = function(file) return not file:find("gone", 1, true) end,
    kbd_getTextFromCmd = function(id) return actions[id] or "" end,
    NamedCommandLookup = function(name) return name == "_RS1" and 55001 or 0 end,
    Main_OnCommand = function(id)
        local rates = {}
        for i, item in ipairs(media) do rates[i] = item.rate end
        events[#events + 1] = {id = id, rate = rates[1]}
        if id == 40101 then for _, item in ipairs(media) do item.rate = 48000 end end
    end,
}
"""


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def rig(tmp_path, monkeypatch):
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
    timeouts = {}

    def send(request, name, timeout):
        timeouts[name] = timeout
        (mailbox / "request_1.json").write_text(json.dumps({**request, "id": "x"}), encoding="utf-8")
        lua.globals().main()
        answer = mailbox / "response_1.json"
        response = json.loads(answer.read_text(encoding="utf-8"))
        answer.unlink()
        return response

    async def reaper_call(func, *args, timeout=None):
        return send({"func": func, "args": list(args)}, func, timeout)

    async def reaper_batch(*calls, timeout=None):
        return send({"calls": [{"func": f, "args": list(a)} for f, *a in calls], "undo": "step"}, "batch", timeout)

    monkeypatch.setattr(srv, "reaper_call", reaper_call)
    monkeypatch.setattr(srv, "reaper_batch", reaper_batch)

    class Rig:
        g = lua.globals()
        waits = timeouts

        @staticmethod
        def tracks(*names):
            for name in names:
                lua.globals().add_track(name)

        @staticmethod
        def sends(track):
            listed = lua.globals().tracks[track + 1].sends
            return {s.dest.name: (round(20 * math.log10(s.D_VOL), 2), s.I_DSTCHAN)
                    for s in listed.values()}

        @staticmethod
        def hardware(track):
            return [h.D_VOL for h in lua.globals().tracks[track + 1].hardware.values()]

        @staticmethod
        def events():
            return [(e.id, e.rate) for e in lua.globals().events.values()]

    return Rig


# Sends

def test_a_sidechain_send_to_an_earlier_track_gets_its_own_settings(rig):
    rig.tracks("bass", "kick", "bus1", "bus2")
    run(srv.create_send(1, 3))
    run(srv.create_send(1, 2))
    out = run(srv.setup_sidechain_compression(1, 0, 0, -3))
    assert out["ok"] is True, out
    assert out["send_index"] == 0
    assert rig.sends(1) == {"bass": (-3.0, 2), "bus1": (0.0, 0), "bus2": (0.0, 0)}


def test_create_send_returns_the_index_reaper_gave_it(rig):
    rig.tracks("a", "src", "b")
    assert run(srv.create_send(1, 2))["send_index"] == 0
    assert run(srv.create_send(1, 0))["send_index"] == 0


def test_send_levels_leave_the_hardware_output_alone(rig):
    rig.tracks("src", "bus")
    rig.g.add_hardware_output(1)
    run(srv.create_send(0, 1))
    assert run(srv.set_send_volume(0, 0, -9))["ok"] is True
    assert rig.sends(0)["bus"] == (-9.0, 0)
    out = run(srv.add_parallel_compression(0, -5))
    assert rig.sends(0)["Parallel Comp Bus"] == (-5.0, 0)
    assert (out["bus_track_index"], out["send_index"], out["compressor_fx_index"]) == (2, 1, 0)
    assert rig.hardware(0) == [1]


@pytest.mark.parametrize("change", [
    lambda: srv.set_send_volume(0, 4, -6), lambda: srv.set_send_dest_channels(0, 4, 2),
    lambda: srv.set_send_source_channels(0, 4, 0)])
def test_changing_a_send_that_does_not_exist_is_an_error(rig, change):
    rig.tracks("src", "bus")
    out = run(change())
    assert out["ok"] is False
    assert out["error"] == "Track 0 has no send with index 4"


def test_a_send_reaper_refuses_is_an_error(rig):
    rig.tracks("src", "bus")
    rig.g.refuse_sends = True
    out = run(srv.create_send(0, 1))
    assert out["ok"] is False
    assert out["error"] == "REAPER did not create the send"


# Buses

def test_a_bus_takes_its_sources_off_the_master(rig):
    rig.tracks("kick", "snare", "vocal")
    out = run(srv.create_bus("Drums", [0, 1]))
    assert out["ok"] is True, out
    assert out["sends"] == [{"source_track": 0, "send_index": 0}, {"source_track": 1, "send_index": 0}]
    assert out["sources_play_direct"] is False
    assert [t.B_MAINSEND for t in rig.g.tracks.values()] == [0, 0, 1, 1]
    assert len(list(rig.g.undo_steps.values())) == 1


def test_a_parallel_bus_leaves_its_sources_on_the_master(rig):
    rig.tracks("kick", "snare")
    out = run(srv.create_bus("Crush", [0, 1], keep_direct=True))
    assert out["sources_play_direct"] is True
    assert [t.B_MAINSEND for t in rig.g.tracks.values()] == [1, 1, 1]


def test_a_bus_with_a_missing_source_takes_nothing_off_the_master(rig):
    rig.tracks("kick")
    out = run(srv.create_bus("Drums", [0, 9]))
    assert out["ok"] is False
    assert rig.g.tracks[1].B_MAINSEND == 1


# Oversampling

def test_oversampling_is_set_and_listed(rig):
    rig.tracks("mix")
    rig.g.reaper.TrackFX_AddByName(rig.g.tracks[1], "ReaLimit")
    assert run(srv.track_fx_set_oversampling(0, 0, 2))["oversampling"] == 2
    assert run(srv.track_fx_get_list(0))["fx"][0]["oversampling"] == 2
    assert run(srv.track_fx_set_oversampling(0, 0, 0))["oversampling"] == 0
    assert "oversampling" not in run(srv.track_fx_get_list(0))["fx"][0]


@pytest.mark.parametrize("level", [-1, 5])
def test_an_oversampling_level_out_of_range_is_refused(rig, level):
    rig.tracks("mix")
    out = run(srv.track_fx_set_oversampling(0, 0, level))
    assert out == {"ok": False, "error": f"level must be 0 to 4 (got {level})"}


def test_oversampling_names_what_is_missing(rig):
    rig.tracks("mix")
    assert run(srv.track_fx_set_oversampling(0, 3, 1))["error"] == "No FX with index 3 on track 0"
    assert run(srv.track_fx_set_oversampling(7, 0, 1))["error"] == "Track not found"
    rig.g.reaper.TrackFX_AddByName(rig.g.tracks[1], "ReaLimit")
    rig.g.too_old = True
    assert "too old" in run(srv.track_fx_set_oversampling(0, 0, 1))["error"]


# ReaEQ band types

@pytest.fixture
def eq_rig(rig):
    rig.tracks("bass")
    rig.g.add_reaeq(rig.g.tracks[1])
    return rig


def eq_config(rig):
    return dict(rig.g.tracks[1].fx[1].config.items())


def test_the_factory_high_pass_band_is_switched_on(eq_rig):
    out = run(srv.set_eq_band_type(0, 0, 4, "High Pass"))
    assert out == {"ok": True, "band": 4, "type": "High Pass", "enabled": True, "bandtype": 0, "bandidx": 0}
    assert eq_config(eq_rig)["BANDENABLED4"] == "1"


@pytest.mark.parametrize("name", ["Low Pass", "low pass", "low-pass", "LOW_PASS", "lowpass"])
def test_a_band_is_retyped_by_its_name_however_it_is_written(eq_rig, name):
    out = run(srv.set_eq_band_type(0, 0, 3, name))
    assert out["ok"] is True and out["type"] == "Low Pass" and out["bandtype"] == 5
    assert eq_config(eq_rig)["BANDTYPE3"] == "3"


def test_a_band_change_is_written_so_reaper_records_it_for_undo(eq_rig):
    run(srv.set_eq_band_type(0, 0, 3, "Low Pass"))
    assert eq_rig.g.tracks[1].fx[1].touched == 9


def test_a_band_can_be_switched_off(eq_rig):
    out = run(srv.set_eq_band_type(0, 0, 1, "Notch", enabled=False))
    assert out["enabled"] is False and out["type"] == "Notch"
    assert eq_config(eq_rig)["BANDENABLED1"] == "0"


def test_the_second_of_two_bands_reports_where_set_eq_band_reaches_it(eq_rig):
    out = run(srv.set_eq_band_type(0, 0, 2, "Band"))
    assert (out["bandtype"], out["bandidx"]) == (2, 1)


def test_an_unknown_band_type_names_the_choices_and_changes_nothing(eq_rig):
    before = eq_config(eq_rig)
    out = run(srv.set_eq_band_type(0, 0, 0, "Tilt"))
    assert out["ok"] is False and "High Pass" in out["error"] and "Parallel Band Pass" in out["error"]
    assert eq_config(eq_rig) == before


def test_a_band_past_the_last_is_refused(eq_rig):
    out = run(srv.set_eq_band_type(0, 0, 9, "High Pass"))
    assert out["ok"] is False and out["error"] == "This ReaEQ has 5 bands, so there is no band 9"


def test_a_plugin_that_is_not_reaeq_is_refused(eq_rig):
    eq_rig.g.reaper.TrackFX_AddByName(eq_rig.g.tracks[1], "ReaComp")
    assert run(srv.set_eq_band_type(0, 1, 0, "High Pass"))["error"] == "FX 1 on track 0 is not a ReaEQ"
    assert run(srv.set_eq_band_type(0, 5, 0, "High Pass"))["error"] == "No FX with index 5 on track 0"
    assert run(srv.set_eq_band_type(7, 0, 0, "High Pass"))["error"] == "Track not found"


def test_a_change_reaper_did_not_take_is_reported(eq_rig):
    eq_rig.g.frozen_eq = True
    out = run(srv.set_eq_band_type(0, 0, 4, "High Pass"))
    assert out["ok"] is False and out["error"] == "REAPER did not take the change"
    assert out["now"]["enabled"] is False


def test_eq_bands_say_which_band_each_parameter_is_its_type_and_whether_it_is_on(eq_rig):
    bands = run(srv.get_eq_bands(0, 0))["bands"]
    freqs = [(b["band"], b["type"], b["enabled"]) for b in bands if b.get("paramtype") == 0 and "band" in b]
    assert freqs == [(0, "Low Shelf", True), (1, "Band", True), (2, "Band", True),
                     (3, "High Shelf", True), (4, "High Pass", False)]


# Reverse reverb

@pytest.mark.parametrize("kwargs, error", [
    ({"lead_in_s": 5.0, "length_s": 5.0}, "lead_in_s must be shorter than length_s"),
    ({"handoff": [[2.0, -6.0]], "lead_in_s": 1.0, "length_s": 2.0}, "handoff[1] falls outside the swell"),
    ({"handoff": [["soon", -6.0]]}, "handoff[1] must be [seconds after the word, dB]"),
    ({"rise_db": 0}, "rise_db must be a positive number"),
    ({"phrase_s": 0}, "phrase_s must be a positive number"),
    ({"words": [-1.0]}, "words[1] must be a time in seconds, 0 or later"),
])
def test_reverse_reverb_settings_are_checked_before_anything_changes(rig, kwargs, error):
    rig.tracks("vocal")
    args = {"track_index": 0, "words": [10.0], **kwargs}
    out = run(srv.add_reverse_reverb(**args))
    assert out["ok"] is False and out["error"] == error
    assert len(list(rig.g.tracks.values())) == 1


def test_reverse_reverb_needs_the_vocal_track(rig):
    out = run(srv.add_reverse_reverb(4, [10.0]))
    assert out["ok"] is False and out["error"] == "Track not found at index 4"


# Actions

@pytest.fixture
def offline_rig(rig):
    rig.g.media[1] = rig.g.media_item = lupa_item(rig, "/rec/kick.wav", 0)
    return rig


def lupa_item(rig, file, rate):
    item = rig.g.add_track("media holder")
    rig.g.tracks[len(rig.g.tracks)] = None
    item.file, item.rate = file, rate
    return item


@pytest.mark.parametrize("action", [40362, 41223, 41719, 40044, 55001])
def test_an_action_gets_its_media_online_first(offline_rig, action):
    assert run(srv.run_action(action))["ok"] is True
    assert offline_rig.events() == [(40101, 0), (action, 48000)]


def test_a_named_action_gets_the_same_guard(offline_rig):
    assert run(srv.run_action_by_name("_RS1"))["ok"] is True
    assert offline_rig.events() == [(40101, 0), (55001, 48000)]


@pytest.mark.parametrize("action", [40100, 40101, 40439, 40440, 42356, 42357])
def test_actions_that_set_media_online_or_offline_are_left_alone(offline_rig, action):
    run(srv.run_action(action))
    assert offline_rig.events() == [(action, 0)]


def test_an_extension_action_about_offline_media_is_left_alone(offline_rig):
    offline_rig.g.actions[54510] = "SWS/BR: Toggle media item online/offline"
    run(srv.run_action(54510))
    assert offline_rig.events() == [(54510, 0)]


def test_media_that_is_online_is_not_touched(rig):
    rig.g.media[1] = lupa_item(rig, "/rec/kick.wav", 44100)
    run(srv.run_action(40362))
    assert rig.events() == [(40362, 44100)]


def test_tools_that_only_select_or_zoom_do_not_touch_media(offline_rig):
    run(srv.zoom_to_project())
    assert offline_rig.events() == [(40295, 0)]


def test_a_glue_names_files_reaper_cannot_find(rig):
    rig.g.media[1] = lupa_item(rig, "/rec/gone.wav", 0)
    assert run(srv.run_action(40362))["missing_files"] == ["/rec/gone.wav"]
    assert "missing_files" not in run(srv.run_action(40044))


@pytest.mark.parametrize("action, name, waits", [
    (41719, "", True), (41720, "", True), (41722, "", False), (40362, "", True), (41223, "", True), (40044, "Transport: Play/stop", False),
    (55001, "Custom: Render my stems", True), (55002, "SWS: Render item to new take with tail...", False),
    (55003, "Script: glue and freeze.lua", True), (40015, "File: Render project to disk...", False),
])
def test_only_actions_that_render_get_the_render_timeout(rig, action, name, waits):
    rig.g.actions[action] = name
    run(srv.run_action(action))
    assert rig.waits["RunAction"] == (srv.RENDER_TIMEOUT if waits else None)


def test_a_bridge_failure_stops_before_the_action(monkeypatch):
    sent = []

    async def call(func, *args, timeout=None):
        sent.append(func)
        return {"ok": False, "error": "REAPER is not running"}

    monkeypatch.setattr(srv, "reaper_call", call)
    assert run(srv.run_action(40362)) == {"ok": False, "error": "REAPER is not running"}
    assert sent == ["GetActionInfo"]


# Render note

@pytest.mark.parametrize("silent", [False, True])
def test_a_slow_render_says_which_setting_to_change(reaper, silent):
    reaper.response = {"ok": True, "ret": 0, "silent": silent, "render_speed": "online, real time"}
    note = run(srv.render_project("C:/x/mix.wav", delay_seconds=0))["note"]
    assert "Offline render, full speed" in note and "online, real time" in note
    assert ("silent" in note) is silent


def test_a_full_speed_render_has_no_speed_note(reaper):
    reaper.response = {"ok": True, "ret": 0, "silent": False}
    assert "note" not in run(srv.render_project("C:/x/mix.wav", delay_seconds=0))
