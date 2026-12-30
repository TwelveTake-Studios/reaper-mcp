"""InsertFXFromChunk, run as real Lua under lupa against a small model of REAPER.

The model keeps each track's FX as a list of names and builds/parses only as much of a
track chunk as the function touches: SetTrackStateChunk counts the BYPASS entries in the
FXCHAIN it is given, and TrackFX_CopyToTrack moves an entry between those lists.
"""

import json
import os
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

STUB = """
ext_state = {}
clock = 1000
log = {ui_refresh = 0, deleted = 0, chunks = {}}
local function new_track(name, fx) return {name = name, fx = fx or {}} end
tracks = {new_track("A", {"ReaEQ"}), new_track("B")}
master = new_track("MASTER")
reject_chunks = false

local function index_of(t)
    for i, x in ipairs(tracks) do if x == t then return i end end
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
    Undo_EndBlock = function() end,
    PreventUIRefresh = function(n) log.ui_refresh = log.ui_refresh + n end,
    CountTracks = function() return #tracks end,
    GetTrack = function(_, i) return tracks[i + 1] end,
    GetMasterTrack = function() return master end,
    InsertTrackAtIndex = function(i) table.insert(tracks, i + 1, new_track("")) end,
    DeleteTrack = function(t) table.remove(tracks, index_of(t)); log.deleted = log.deleted + 1 end,
    TrackFX_GetCount = function(t) return #t.fx end,
    TrackFX_GetFXName = function(t, i) return true, t.fx[i + 1] or "" end,
    GetTrackStateChunk = function(t)
        return true, "<TRACK\\nNAME \\"" .. t.name .. "\\"\\n>\\n"
    end,
    SetTrackStateChunk = function(t, chunk)
        log.chunks[#log.chunks + 1] = chunk
        if reject_chunks then return false end
        t.fx = {}
        for name in chunk:gmatch("\\n<VST \\"([^\\"]*)\\"") do t.fx[rawlen(t.fx) + 1] = name end
        return true
    end,
    TrackFX_CopyToTrack = function(src, i, dest, pos, move)
        local name = src.fx[i + 1]
        if move then table.remove(src.fx, i + 1) end
        table.insert(dest.fx, pos + 1, name)
    end,
}
"""

BLOCK = "BYPASS 0 0 0\n<VST \"VST: Loki Bass (Solemn Tones)\" loki.dll 0 \"\"\nAAAA\n>\nWAK 0 0\n"


@pytest.fixture
def lua_send(tmp_path):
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

    def fx(track):
        t = lua.globals().master if track == -1 else lua.globals().tracks[track + 1]
        return list(t.fx.values())

    call.fx = fx
    call.lua = lua
    return call


def test_inserts_the_fx_and_removes_the_temporary_track(lua_send):
    out = lua_send("InsertFXFromChunk", 1, -1, BLOCK)
    assert out["ok"] is True, out
    assert out["dest_fx_index"] == 0 and out["name"] == "VST: Loki Bass (Solemn Tones)"
    assert lua_send.fx(1) == ["VST: Loki Bass (Solemn Tones)"]
    g = lua_send.lua.globals()
    assert len(g.tracks) == 2 and g.log.deleted == 1
    assert g.log.ui_refresh == 0
    assert "<FXCHAIN\n" in g.log.chunks[1] and "\nWAK 0 0\n>\n>" in g.log.chunks[1]


def test_position_inside_the_chain_and_past_the_end(lua_send):
    assert lua_send("InsertFXFromChunk", 0, 0, BLOCK)["dest_fx_index"] == 0
    assert lua_send.fx(0) == ["VST: Loki Bass (Solemn Tones)", "ReaEQ"]
    assert lua_send("InsertFXFromChunk", 0, 99, BLOCK)["dest_fx_index"] == 2


def test_master_track(lua_send):
    assert lua_send("InsertFXFromChunk", -1, -1, BLOCK)["ok"] is True
    assert lua_send.fx(-1) == ["VST: Loki Bass (Solemn Tones)"]


OVERSAMPLING_STUB = """
levels, takes_oversampling = {}, true
reaper.TrackFX_GetNamedConfigParm = function(t, i) return levels[i] ~= nil, levels[i] or "" end
reaper.TrackFX_SetNamedConfigParm = function(t, i, key, value)
    if takes_oversampling then levels[i] = value end
    return takes_oversampling
end
"""


def test_a_plugin_arrives_with_its_oversampling(lua_send):
    lua_send.lua.execute(OVERSAMPLING_STUB)
    out = lua_send("InsertFXFromChunk", -1, -1, BLOCK, 2)
    assert out["ok"] is True and out["oversampling"] == 2 and "note" not in out
    assert "oversampling" not in lua_send("InsertFXFromChunk", -1, -1, BLOCK, 0)


def test_oversampling_reaper_did_not_take_is_said(lua_send):
    lua_send.lua.execute(OVERSAMPLING_STUB + "takes_oversampling = false")
    out = lua_send("InsertFXFromChunk", 1, -1, BLOCK, 2)
    assert out["ok"] is True and out["oversampling"] == 0 and "level 2" in out["note"]


def test_missing_track_and_bad_block_change_nothing(lua_send):
    assert lua_send("InsertFXFromChunk", 7, -1, BLOCK) == {"ok": False, "error": "Track not found",
                                                           "id": "x"}
    out = lua_send("InsertFXFromChunk", 1, -1, "<VST nothing>")
    assert out["ok"] is False and "BYPASS" in out["error"]
    assert len(lua_send.lua.globals().tracks) == 2


def test_a_chunk_reaper_rejects_still_deletes_the_temporary_track(lua_send):
    lua_send.lua.globals().reject_chunks = True
    out = lua_send("InsertFXFromChunk", 1, -1, BLOCK)
    assert out["ok"] is False and "could not load" in out["error"]
    g = lua_send.lua.globals()
    assert len(g.tracks) == 2 and g.log.ui_refresh == 0
