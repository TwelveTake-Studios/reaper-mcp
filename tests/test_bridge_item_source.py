import json
import os
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

STUB = """
ext_state = {}
at_exit = {}
clock = 1000
track = {media = {}}
local wav = {file = "/rec/guitar.wav", length = 60, rate = 48000}
local section = {parent = wav, section = {offset = 2.0, length = 4.0, reversed = false}}
local reversed = {parent = section, section = {offset = 0.0, length = 4.0, reversed = true}}
local function new_item(take, position)
    local it = {take = take, position = position, selected = true}
    track.media[#track.media + 1] = it
    return it
end
new_item({name = "Gtr", source = wav, D_STARTOFFS = 1.5, D_PLAYRATE = 1.0, D_PITCH = 0, markers = 0}, 10)
new_item({name = "Gtr rev", source = reversed, D_STARTOFFS = 0.25, D_PLAYRATE = 0.5, D_PITCH = -2, markers = 3}, 20)
new_item({name = "Keys", midi = true, source = {file = ""}, D_STARTOFFS = 0, D_PLAYRATE = 1, D_PITCH = 0, markers = 0}, 30)
new_item(nil, 40)
local offline_wav = {file = "/rec/guitar.wav", length = 0, rate = 0}
local offline_rev = {parent = offline_wav, section = {offset = 0.0, length = 0.0, reversed = true}}
local offline_fwd = {parent = offline_wav, section = {offset = 3.0, length = 0.0, reversed = false}}
new_item({name = "Off rev", source = offline_rev, D_STARTOFFS = 0, D_PLAYRATE = 1, D_PITCH = 0, markers = 0}, 50)
new_item({name = "Off fwd", source = offline_fwd, D_STARTOFFS = 1, D_PLAYRATE = 1, D_PITCH = 0, markers = 0}, 60)
local function looped(take, position, length)
    local it = new_item(take, position)
    it.loop, it.length = 1, length
end
local function source_take(source, offset, rate)
    return {name = "L", source = source, D_STARTOFFS = offset, D_PLAYRATE = rate or 1, D_PITCH = 0, markers = 0}
end
looped(source_take(wav, 0), 70, 60)
looped(source_take(wav, 73), 80, 5)
looped(source_take(section, 5), 90, 3.5)
looped(source_take(reversed, 1), 100, 2)
looped(source_take(reversed, 1, 2), 110, 2)
looped(source_take(wav, -2), 120, 5)
new_item({name = "Click source", source = {file = "", rate = 48000}, D_STARTOFFS = 0, D_PLAYRATE = 1, D_PITCH = 0, markers = 0}, 130)

local function selected_items()
    local out = {}
    for _, it in ipairs(track.media) do if it.selected then out[#out + 1] = it end end
    return out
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
    atexit = function(fn) at_exit[#at_exit + 1] = fn end,
    EnumerateFiles = function(dir, i) return list_dir(dir, i) end,
    CountTracks = function() return 1 end,
    GetTrack = function(_, i) if i == 0 then return track end end,
    CountTrackMediaItems = function(t) return #t.media end,
    GetTrackMediaItem = function(t, i) return t.media[i + 1] end,
    CountSelectedMediaItems = function() return #selected_items() end,
    GetSelectedMediaItem = function(_, i) return selected_items()[i + 1] end,
    GetMediaItem_Track = function() return track end,
    GetActiveTake = function(it) return it.take end,
    TakeIsMIDI = function(take) return take.midi == true end,
    GetTakeName = function(take) return take.name end,
    GetMediaItemInfo_Value = function(it, key)
        if key == "D_POSITION" then return it.position end
        if key == "D_LENGTH" then return it.length or 0 end
        if key == "B_LOOPSRC" then return it.loop or 0 end
        return 0
    end,
    GetMediaItemTake_Source = function(take) return take.source end,
    GetMediaItemTake_Item = function(take)
        for _, it in ipairs(track.media) do if it.take == take then return it end end
    end,
    GetMediaItemTakeInfo_Value = function(take, key) return take[key] end,
    GetTakeNumStretchMarkers = function(take) return take.markers end,
    GetMediaSourceParent = function(src) return src.parent end,
    PCM_Source_GetSectionInfo = function(src)
        local s = src.section
        if not s then return false, 0, 0, false end
        return true, s.offset, s.length, s.reversed
    end,
    GetMediaSourceFileName = function(src) return src.file or "" end,
    GetMediaSourceLength = function(src)
        return src.length or (src.section and src.section.length) or 0, false
    end,
    GetMediaSourceSampleRate = function(src) return src.rate or 0 end,
}
"""


@pytest.fixture
def send(tmp_path):
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    mailbox = tmp_path / "Scripts" / "mcp_bridge_data"
    mailbox.mkdir(parents=True)
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)

    def list_dir(directory, index):
        if index < 0:
            return None
        names = sorted(os.listdir(mailbox))
        return names[index] if index < len(names) else None

    lua.globals().list_dir = list_dir
    lua.globals().RESOURCE = str(tmp_path).replace("\\", "/")
    lua.execute(STUB)
    lua.execute(BRIDGE.read_text(encoding="utf-8"))

    def call(func, *args):
        (mailbox / "request_1.json").write_text(
            json.dumps({"func": func, "args": list(args), "id": "x"}), encoding="utf-8")
        lua.globals().main()
        answer = mailbox / "response_1.json"
        response = json.loads(answer.read_text(encoding="utf-8"))
        answer.unlink()
        return response

    return call


SOURCE_KEYS = ("source_file", "source_offset", "playrate", "pitch", "reversed", "stretch_markers")


@pytest.mark.parametrize("func, args", [("GetTrackItems", [0]), ("GetSelectedItems", []), ("GetAllItems", [])])
def test_item_readers_report_where_the_audio_is(send, func, args):
    out = send(func, *args)
    assert out["ok"] is True, out
    plain, rev, midi, empty, off_rev, off_fwd = out["items"][:6]
    assert {k: plain[k] for k in SOURCE_KEYS} == {
        "source_file": "/rec/guitar.wav", "source_offset": 1.5, "playrate": 1.0,
        "pitch": 0, "reversed": False, "stretch_markers": 0}
    assert rev["source_file"] == "/rec/guitar.wav"
    assert rev["reversed"] is True
    assert rev["source_offset"] == 5.75
    assert (rev["playrate"], rev["pitch"], rev["stretch_markers"]) == (0.5, -2, 3)
    assert "source_offline" not in plain
    assert off_rev["source_offline"] is True and off_rev["reversed"] is True
    assert "source_offset" not in off_rev
    assert off_fwd["source_offline"] is True and off_fwd["source_offset"] == 4.0
    for item in (midi, empty):
        assert not set(SOURCE_KEYS) & set(item), item


def test_item_info_reports_where_the_audio_is(send):
    out = send("GetItemInfo", 0, 0)
    assert out["ok"] is True, out
    assert out["info"]["source_file"] == "/rec/guitar.wav"
    assert out["info"]["source_offset"] == 1.5
    assert out["info"]["take_name"] == "Gtr"
    midi = send("GetItemInfo", 0, 2)
    assert "source_file" not in midi["info"]


@pytest.mark.parametrize("index, offset, loop", [
    (6, 0, None),
    (7, 13, None),
    (8, 3, (2, 6)),
    (9, 5, None),
    (10, 5, (2, 6)),
    (11, -2, None),
])
def test_a_looped_item_reports_the_file_time_it_plays(send, index, offset, loop):
    item = send("GetTrackItems", 0)["items"][index]
    assert item["source_offset"] == offset
    assert (item.get("loop_start"), item.get("loop_end")) == (loop or (None, None))


def test_a_source_without_a_file_reports_no_source_fields(send):
    item = send("GetTrackItems", 0)["items"][12]
    assert item["name"] == "Click source"
    assert not {*SOURCE_KEYS, "source_offline", "loop_start", "loop_end"} & set(item)
