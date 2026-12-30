import os
from pathlib import Path

import pytest

from test_bridge_session_organizing import bridge

pytest.importorskip("lupa")

FAKE = r"""
tempo = {}
project = {values = {RENDER_SETTINGS = 0, RENDER_BOUNDSFLAG = 1, RENDER_ADDTOPROJ = 0, RENDER_NORMALIZE = 0},
           strings = {RENDER_FILE = "", RENDER_PATTERN = "", RENDER_FORMAT = ""}, metadata = {}}
renders = {}
toggles = {[40364] = 0, [40309] = 1, [40310] = 0, [40311] = 0}
chunks = {}
item_chunk = nil
midi_notes = {}
fx_names = {}

local function item(pos, len, midi)
    local take = {name = "t", number = 0, rate = 1, midi = midi}
    return {takes = {take}, active = take, base = pos, pos = pos, len = len, base_len = len}
end
audio_item = item(20, 6, false)
midi_item = item(20, 4, true)
tracks[3].items = {audio_item, midi_item}
tracks[1].items = {}
tracks[2].items = {}

local function shift_items()
    local n = 0
    for _, m in ipairs(tempo) do if m.time > 0 then n = n + 1 end end
    for _, it in ipairs({audio_item, midi_item}) do
        it.pos = it.base - n
        it.len = it.base_len * (1 - 0.1 * n)
        it.active.rate = 1 + 0.1 * n
    end
end

reaper.GetSetMediaTrackInfo_String = function(t, key)
    if key == "P_NAME" then return true, t.name end
    return true, key == "GUID" and ("{" .. t.name .. "}") or ""
end
reaper.ValidatePtr2 = function(_, p) return type(p) == "table" end
reaper.RecursiveCreateDirectory = function(path) make_dirs(path) return 1 end
reaper.get_config_var_string = function(key) if key == "projmeasoffs" then return true, "0" end return false, "" end
reaper.CountTempoTimeSigMarkers = function() return #tempo end
reaper.GetTempoTimeSigMarker = function(_, i)
    local m = tempo[i + 1]
    if not m then return false end
    return true, m.time, math.floor(m.time / 2), 0, m.bpm, m.num, m.den, m.linear
end
reaper.SetTempoTimeSigMarker = function(_, idx, time, measure, beat, bpm, num, den, linear)
    if measure >= 0 then time = measure * 2 + beat * 0.5 end
    local m = {time = time, bpm = bpm ~= 0 and bpm or 120, num = num > 0 and num or -1,
               den = den > 0 and den or -1, linear = linear}
    m.tempoless = bpm == 0
    if idx == -1 then tempo[#tempo + 1] = m else m.tempoless = tempo[idx + 1].tempoless and bpm == tempo[idx + 1].bpm; tempo[idx + 1] = m end
    table.sort(tempo, function(a, b) return a.time < b.time end)
    for i = 1, #tempo - 1 do if tempo[i + 1].tempoless then tempo[i].linear = false end end
    shift_items()
    return true
end
reaper.DeleteTempoTimeSigMarker = function(_, i)
    table.remove(tempo, i + 1)
    shift_items()
    return true
end
reaper.TimeMap2_beatsToTime = function(_, beat, measure) return measure * 2 + beat * 0.5 end
reaper.TimeMap2_timeToBeats = function(_, t) return (t % 2) / 0.5, math.floor(t / 2), 4, t / 0.5, 4 end
reaper.TimeMap_GetTimeSigAtTime = function() return 4, 4, 120 end
reaper.TimeMap_GetMeasureInfo = function(_, m) return true, m * 4, m * 4 + 4, 4, 4, 120 end
reaper.UpdateTimeline = function() end
reaper.CountTakes = function(it) return #it.takes end
reaper.TakeIsMIDI = function(take) return take.midi == true end
reaper.GetMediaItemInfo_Value = function(it, key)
    if key == "D_POSITION" then return it.pos or 0 end
    if key == "D_LENGTH" then return it.len or 0 end
    return 0
end
reaper.SetMediaItemInfo_Value = function(it, key, value)
    if key == "D_POSITION" then it.pos = value elseif key == "D_LENGTH" then it.len = value end
    return true
end
reaper.GetMediaItemTakeInfo_Value = function(take, key)
    if key == "IP_TAKENUMBER" then return take.number end
    if key == "D_PLAYRATE" then return take.rate or 1 end
    return 0
end
reaper.SetMediaItemTakeInfo_Value = function(take, key, value)
    if key == "D_PLAYRATE" then take.rate = value end
    return true
end
reaper.Main_OnCommand = function(id)
    if id == 41745 then toggles[40364] = 1
    elseif id == 41746 then toggles[40364] = 0
    elseif id == 40309 or id == 40310 or id == 40311 then
        toggles[40309], toggles[40310], toggles[40311] = 0, 0, 0
        toggles[id] = 1
    elseif id == 42230 then
        local path = project.strings.RENDER_FILE .. "/" .. project.strings.RENDER_PATTERN .. ".wav"
        renders[#renders + 1] = {path = path, start = project.values.RENDER_STARTPOS, stop = project.values.RENDER_ENDPOS}
        local f = io.open(path, "wb")
        f:write("RIFF")
        f:close()
    end
end
reaper.GetToggleCommandState = function(id) return toggles[id] or -1 end
reaper.GetSetProjectInfo = function(_, key, value, set)
    if set then project.values[key] = value end
    return project.values[key] or 0
end
reaper.GetSetProjectInfo_String = function(_, key, value, set)
    if key == "RENDER_METADATA" then
        if set then
            local k, v = value:match("^([^|]*)|(.*)$")
            if k == "ID3:BAD" then return false end
            project.metadata[k] = v ~= "" and v or nil
            return true, ""
        end
        return true, project.metadata[value] or ""
    end
    if key == "RENDER_TARGETS" then
        local path = project.strings.RENDER_FILE .. "/" .. project.strings.RENDER_PATTERN
        if (project.strings.RENDER_FORMAT2 or "") ~= "" then return true, path .. ".wav;" .. path .. ".mp3" end
        return true, path .. ".wav"
    end
    if set then project.strings[key] = value end
    return true, project.strings[key] or ""
end
reaper.PCM_Source_CreateFromFile = function() return nil end
reaper.CountMediaItems = function() return 0 end
reaper.IsTrackSelected = function(t) return t.selected end
reaper.GetTrackStateChunk = function(t) return true, chunks[t.name] end
reaper.GetItemStateChunk = function() return true, item_chunk end
reaper.TrackFX_GetCount = function(t) return #(fx_names[t.name] or {}) end
reaper.TrackFX_GetFXName = function(t, i) return true, fx_names[t.name][i + 1] end
reaper.TakeFX_GetCount = function() return 1 end
reaper.TakeFX_GetFXName = function() return true, "VST: ReaDelay (Cockos)" end
reaper.EnumerateFiles = function(dir, i) return list_any(dir, i, false) end
reaper.EnumerateSubdirectories = function(dir, i) return list_any(dir, i, true) end
reaper.GetTrackMIDINoteNameEx = function() return nil end
reaper.MIDI_CountEvts = function() return true, #midi_notes end
reaper.MIDI_GetNote = function(_, i)
    local n = midi_notes[i + 1]
    return true, false, n.muted or false, n.ppq, n.ppq + 100, n.chan or 9, n.pitch, n.vel or 100
end
reaper.MIDI_GetProjTimeFromPPQPos = function(_, ppq) return ppq / 960 * 0.5 end
"""

TRACK_CHUNK = """<TRACK
NAME "Vocal"
ISBUS 0 0
<FXCHAIN
WNDRECT 0 0 0 0
SHOW 0
BYPASS 0 0 0
<VST "VST: ReaEQ (Cockos)" reaeq.dll 0 "" 1919247729<56535472656571726561657100000000>
ZXFlcu5e7f4AAAAAAgAAAAEAAAAAAAAAAgAAAAAAAAA=
>
FLOATPOS 0 0 0 0
FXID {11111111-1111-1111-1111-111111111111}
WAK 0 0
BYPASS 1 0 0
<VST "VST: ReaComp (Cockos)" reacomp.dll 0 "" 1919247213<5653547265636D72656163>
bWNlcu5e7f4AAAAAAgAAAAEAAAAAAAAAAgAAAAAAAAA=
>
PRESETNAME "Gentle"
FLOATPOS 0 0 0 0
FXID {22222222-2222-2222-2222-222222222222}
WAK 0 0
>
<ITEM
POSITION 0
>
>"""

ITEM_CHUNK = """<ITEM
POSITION 0
NAME "first"
<SOURCE WAVE
FILE "a.wav"
>
<TAKEFX
SHOW 0
BYPASS 0 0 0
<JS "first_take.jsfx" ""
>
WAK 0 0
>
TAKE
NAME "second"
<SOURCE WAVE
FILE "b.wav"
>
<TAKEFX
SHOW 0
BYPASS 0 0 0
<JS "second_take.jsfx" ""
>
WAK 0 0
>
>"""


@pytest.fixture
def td(bridge, tmp_path):
    def list_any(directory, index, dirs):
        if index < 0 or not os.path.isdir(directory):
            return None
        names = sorted(n for n in os.listdir(directory)
                       if os.path.isdir(os.path.join(directory, n)) == dirs)
        return names[index] if index < len(names) else None

    bridge.lua.globals().list_any = list_any
    bridge.lua.globals().make_dirs = lambda path: os.makedirs(path, exist_ok=True)
    bridge.lua.execute(FAKE)
    bridge.tmp = tmp_path
    return bridge


def ev(td, expr):
    return td.lua.eval(expr)


def test_a_tempo_change_lists_what_moved(td):
    res = td("AddTempoMarker", {"bpm": 140, "bar": 5})
    assert res["ok"], res
    assert res["marker_index"] == 0 and res["tempo_markers"][0]["bar"] == 5
    assert res["tempo_markers"][0]["bpm"] == 140
    moved = {m["midi"]: m for m in res["moved"]}
    assert moved[False]["position_before"] == 20 and moved[False]["position"] == 19
    assert moved[False]["rate"] == pytest.approx(1.1)
    assert moved[True]["position"] == 19
    assert res["kept_in_place"] == 0


def test_keeping_audio_in_place_restores_recordings_but_not_midi(td):
    res = td("AddTempoMarker", {"bpm": 140, "bar": 5, "keep_audio_in_place": True})
    assert res["ok"], res
    assert res["kept_in_place"] == 1
    assert [m["midi"] for m in res["moved"]] == [True]
    assert ev(td, "audio_item.pos") == 20 and ev(td, "audio_item.len") == 6
    assert ev(td, "audio_item.active.rate") == 1
    assert ev(td, "midi_item.pos") == 19


def test_a_change_at_an_existing_marker_edits_it(td):
    td("AddTempoMarker", {"bpm": 140, "bar": 5})
    res = td("AddTempoMarker", {"bpm": 150, "bar": 5})
    assert res["replaced_existing"] is True
    assert ev(td, "#tempo") == 1 and ev(td, "tempo[1].bpm") == 150


def test_a_time_signature_keeps_the_tempo(td):
    res = td("AddTempoMarker", {"bar": 9, "numerator": 7, "denominator": 8})
    assert res["ok"], res
    marker = res["tempo_markers"][0]
    assert marker["numerator"] == 7 and marker["denominator"] == 8


@pytest.mark.parametrize("settings, fragment", [
    ({"bpm": 120}, "Give bar or position"),
    ({"bar": 5}, "Give bpm, a time signature, or both"),
    ({"bpm": 120, "bar": 5, "position": 3}, "not both"),
    ({"bar": 5, "numerator": 7}, "together"),
    ({"bar": 5, "numerator": 7, "denominator": 6}, "denominator must be"),
    ({"bar": 0, "bpm": 100}, "bar must be 1 or later"),
    ({"bar": 2.5, "bpm": 100}, "whole bar number"),
    ({"position": 4, "bpm": 0}, "bpm must be above 0"),
])
def test_bad_tempo_changes_are_refused(td, settings, fragment):
    res = td("AddTempoMarker", settings)
    assert not res["ok"] and fragment in res["error"], res
    assert ev(td, "#tempo") == 0


def test_a_marker_is_edited_in_place_and_moved_by_bar(td):
    td("AddTempoMarker", {"bpm": 140, "bar": 5})
    res = td("SetTempoMarker", 0, {"bpm": 100})
    assert res["ok"] and res["tempo_markers"][0]["bpm"] == 100 and res["tempo_markers"][0]["position"] == 8
    res = td("SetTempoMarker", 0, {"bar": 7})
    assert res["tempo_markers"][0]["position"] == 12 and res["marker_index"] == 0
    assert not td("SetTempoMarker", 3, {"bpm": 90})["ok"]
    assert "Nothing to change" in td("SetTempoMarker", 0, {})["error"]


def test_deleting_a_marker_puts_items_back(td):
    td("AddTempoMarker", {"bpm": 140, "bar": 5})
    res = td("DeleteTempoMarker", 0, False)
    assert res["ok"] and res["tempo_markers"] == []
    assert ev(td, "audio_item.pos") == 20
    assert "no tempo markers" in td("DeleteTempoMarker", 0, False)["error"]


def test_positions_convert_both_ways(td):
    res = td("ConvertPosition", {"seconds": 9})
    assert res["bar"] == 5 and res["beat"] == 3 and res["bpm"] == 120
    res = td("ConvertPosition", {"bar": 3, "beat": 2})
    assert res["seconds"] == 4.5
    assert "beat must be from 1" in td("ConvertPosition", {"bar": 3, "beat": 5})["error"]
    assert "Give seconds or bar" in td("ConvertPosition", {})["error"]


def test_metronome_and_ripple_are_set_not_toggled(td):
    assert td("SetMetronome", {"enabled": True})["enabled"] is True
    assert td("SetMetronome", {"enabled": True})["enabled"] is True
    assert td("SetMetronome", {})["enabled"] is True
    assert td("SetMetronome", {"enabled": False})["enabled"] is False
    assert td("SetRippleEditing", {})["mode"] == "off"
    assert td("SetRippleEditing", {"mode": "all"})["mode"] == "all"
    assert td("SetRippleEditing", {"mode": "all"})["mode"] == "all"
    assert not td("SetRippleEditing", {"mode": "sideways"})["ok"]


def test_metadata_goes_into_every_scheme_and_turns_embedding_on(td):
    res = td("SetRenderMetadata", {"title": "Test Song", "isrc": "USABC2600001"})
    assert res["ok"] and res["embed_turned_on"] is True and res["embed_metadata"] is True
    assert res["metadata"] == {"title": "Test Song", "isrc": "USABC2600001"}
    for key in ("INFO:INAM", "ID3:TIT2", "VORBIS:TITLE", "INFO:ISRC", "ID3:TSRC", "VORBIS:ISRC"):
        assert ev(td, f'project.metadata["{key}"]') is not None, key
    assert td("SetRenderMetadata", {"artist": "Band"})["embed_turned_on"] is False
    res = td("SetRenderMetadata", {"title": ""})
    assert "title" not in res["metadata"]
    assert "Unknown metadata field" in td("SetRenderMetadata", {"composer": "x"})["error"]
    assert ev(td, 'project.metadata["INFO:IART"]') == "Band"


def test_an_fx_chain_file_holds_each_plugin_without_its_id(td):
    td.lua.execute('chunks["A"] = [==[' + TRACK_CHUNK + ']==]; fx_names["A"] = {"VST: ReaEQ (Cockos)", "VST: ReaComp (Cockos)"}')
    res = td("SaveFXChain", 0, "Vocal Chain", [], -1, -1, False)
    assert res["ok"], res
    assert res["fx"] == ["VST: ReaEQ (Cockos)", "VST: ReaComp (Cockos)"]
    text = (td.tmp / "FXChains" / "Vocal Chain.RfxChain").read_text(encoding="utf-8")
    assert text.count("BYPASS") == 2 and "FXID" not in text and "WNDRECT" not in text
    assert 'PRESETNAME "Gentle"' in text and "<ITEM" not in text and "POSITION" not in text
    again = td("SaveFXChain", 0, "Vocal Chain", [], -1, -1, False)
    assert not again["ok"] and "already exists" in again["error"]
    res = td("SaveFXChain", 0, "Vocal Chain", [1], -1, -1, True)
    text = (td.tmp / "FXChains" / "Vocal Chain.RfxChain").read_text(encoding="utf-8")
    assert text.count("BYPASS") == 1 and "ReaComp" in text and "ReaEQ" not in text


def test_a_take_fx_chain_comes_from_that_take(td):
    td.lua.execute('item_chunk = [==[' + ITEM_CHUNK + ']==]; take_b = {name = "b", number = 1}; '
                   'tracks[1].items = {{takes = {{name = "a", number = 0}, take_b}, active = take_b}}')
    res = td("SaveFXChain", 0, "Second", [], 0, -1, False)
    assert res["ok"], res
    text = (td.tmp / "FXChains" / "Second.RfxChain").read_text(encoding="utf-8")
    assert "second_take" in text and "first_take" not in text


@pytest.mark.parametrize("name", ["", "../evil", "C:/x", "a/b", "bad|name"])
def test_chain_names_stay_in_reapers_folder(td, name):
    td.lua.execute('chunks["A"] = [==[' + TRACK_CHUNK + ']==]; fx_names["A"] = {"a", "b"}')
    res = td("SaveFXChain", 0, name, [], -1, -1, False)
    assert not res["ok"], name


def test_chains_in_subfolders_are_listed_but_not_loaded(td):
    folder = td.tmp / "FXChains"
    (folder / "Vocals").mkdir(parents=True)
    (folder / "Master.RfxChain").write_text("BYPASS 0 0 0\n", encoding="utf-8")
    (folder / "Vocals" / "Lead.RfxChain").write_text("BYPASS 0 0 0\n", encoding="utf-8")
    res = td("ListFXChains", "")
    assert res["chains"] == [{"name": "Master", "loadable": True}, {"name": "Vocals/Lead", "loadable": False}]
    res = td("LoadFXChain", 0, "Vocals/Lead", -1, -1, -1)
    assert not res["ok"] and "subfolder" in res["error"]
    res = td("LoadFXChain", 0, "Missing", -1, -1, -1)
    assert not res["ok"] and "No FX chain named Missing" in res["error"]


def test_a_template_brings_a_folders_children_and_closes_it(td):
    for name in "ABCD":
        td.lua.execute(f'chunks["{name}"] = "<TRACK\\nNAME {name}\\nISBUS 9 9\\n<ITEM\\nPOSITION 0\\n>\\n>"')
    td.lua.execute("tracks[2].values.I_FOLDERDEPTH = 1; tracks[3].values.I_FOLDERDEPTH = 0; "
                   "tracks[4].values.I_FOLDERDEPTH = -1")
    res = td("SaveTrackTemplate", [1], "Guitars/Stack", False, False)
    assert res["ok"] and res["tracks"] == ["B", "C", "D"], res
    text = (td.tmp / "TrackTemplates" / "Guitars" / "Stack.RTrackTemplate").read_text(encoding="utf-8")
    assert [line for line in text.splitlines() if line.startswith("ISBUS")] == ["ISBUS 1 1", "ISBUS 0 0", "ISBUS 2 -1"]
    assert "<ITEM" not in text
    res = td("SaveTrackTemplate", [3], "Lone", True, False)
    text = (td.tmp / "TrackTemplates" / "Lone.RTrackTemplate").read_text(encoding="utf-8")
    assert "ISBUS 0 0" in text and "<ITEM" in text
    assert td("ListTrackTemplates", "")["templates"] == ["Guitars/Stack", "Lone"]


def test_a_missing_template_is_named(td):
    res = td("ApplyTrackTemplate", "Nope", -2)
    assert not res["ok"] and "No track template named Nope" in res["error"]


def notes(*spec):
    return "midi_notes = {" + ",".join(f"{{ppq = {p}, pitch = {n}, chan = {c}}}" for p, n, c in spec) + "}"


def test_a_drum_part_by_bar_names_its_drums_and_finds_the_change(td):
    td.lua.execute("tracks[3].items = {{takes = {{midi = true, number = 0}}, active = nil, pos = 0, len = 100}}; "
                   "tracks[3].items[1].active = tracks[3].items[1].takes[1]")
    bar1 = [(i * 960, 36, 9) for i in range(4)] + [(i * 480, 42, 9) for i in range(8)]
    bar2 = [(3840 + i * 960, 36, 9) for i in range(4)] + [(3840 + 960, 38, 9), (3840 + 2880, 38, 9)]
    td.lua.execute(notes(*(bar1 + bar2)))
    res = td("MidiByBar", 2, {"drum_names": "auto"})
    assert res["ok"] and res["notes"] == 18, res
    b1, b2 = res["bars"]
    assert b1["bar"] == 1 and {p["name"]: p["count"] for p in b1["pitches"]} == {"Bass Drum 1": 4, "Closed Hi-Hat": 8}
    assert b2["low_name"] == "C2" and b2["high_name"] == "D2"
    assert res["changes"] == [{"bar": 2, "added": ["Acoustic Snare"], "removed": ["Closed Hi-Hat"]}]
    res = td("MidiByBar", 2, {"drum_names": "none", "start_bar": 2})
    assert [b["bar"] for b in res["bars"]] == [2]
    assert all("name" not in p for p in res["bars"][0]["pitches"])


def test_a_bass_part_on_channel_one_gets_note_names_not_drums(td):
    td.lua.execute("tracks[3].items = {{takes = {{midi = true, number = 0}}, pos = 0, len = 100}}; "
                   "tracks[3].items[1].active = tracks[3].items[1].takes[1]")
    td.lua.execute(notes((0, 40, 0), (960, 47, 0)))
    res = td("MidiByBar", 2, {})
    assert res["bars"][0]["low_name"] == "E2" and res["bars"][0]["high_name"] == "B2"
    assert res["changes"] == [] and "name" not in res["bars"][0]["pitches"][0]


def test_repeated_region_names_get_their_numbers(td):
    td.lua.execute("""markers = {
        {num = 1, isrgn = true, pos = 0, rgnend = 10, name = "Intro"},
        {num = 2, isrgn = true, pos = 10, rgnend = 20, name = "Riff"},
        {num = 3, isrgn = true, pos = 30, rgnend = 40, name = "Riff"},
        {num = 4, isrgn = true, pos = 40, rgnend = 50, name = "Out:ro"}}
        reaper.CountProjectMarkers = function() return 4, 0, 4 end""")
    folder = str(td.tmp / "out").replace("\\", "/")
    os.makedirs(folder, exist_ok=True)
    res = td("RenderRegions", {"folder": folder})
    assert res["ok"], res
    assert [Path(f["file"]).name for f in res["files"]] == ["Intro.wav", "2 Riff.wav", "3 Riff.wav", "Out-ro.wav"]
    assert ev(td, "renders[2].start") == 10 and ev(td, "renders[2].stop") == 20
    assert ev(td, 'project.strings.RENDER_PATTERN') == ""
    again = td("RenderRegions", {"folder": folder, "regions": [1]})
    assert not again["ok"] and "already exist" in again["error"]
    assert ev(td, "#renders") == 4
    res = td("RenderRegions", {"folder": folder, "regions": [1], "overwrite": True, "pattern": "$regionnumber-$region"})
    assert [Path(f["file"]).name for f in res["files"]] == ["1-Intro.wav"]
    assert not td("RenderRegions", {"folder": folder, "regions": [9]})["ok"]


def test_a_second_render_format_is_set_aside_and_put_back(td):
    td.lua.execute("""markers = {{num = 1, isrgn = true, pos = 0, rgnend = 10, name = "Intro"}}
        reaper.CountProjectMarkers = function() return 1, 0, 1 end
        project.strings.RENDER_FORMAT2 = "bDNwbUAB" """)
    folder = str(td.tmp / "out").replace("\\", "/")
    os.makedirs(folder, exist_ok=True)
    res = td("RenderRegions", {"folder": folder})
    assert res["ok"], res
    assert [Path(f["file"]).name for f in res["files"]] == ["Intro.wav"]
    assert ev(td, "project.strings.RENDER_FORMAT2") == "bDNwbUAB"


def test_a_ramp_toward_a_tempo_change_is_set(td):
    td("AddTempoMarker", {"bpm": 140, "bar": 5})
    td("AddTempoMarker", {"bpm": 100, "bar": 9})
    res = td("SetTempoMarker", 0, {"ramp": True})
    assert res["ok"], res
    assert res["tempo_markers"][0]["ramp"] is True


def test_a_ramp_toward_a_time_signature_only_marker_is_refused_with_the_reason(td):
    td("AddTempoMarker", {"bpm": 140, "bar": 5})
    td("AddTempoMarker", {"bar": 9, "numerator": 7, "denominator": 8})
    res = td("SetTempoMarker", 0, {"ramp": True})
    assert not res["ok"], res
    assert "bar 9 changes only the time signature" in res["error"]
    assert "Give that marker a bpm" in res["error"]
    res = td("AddTempoMarker", {"bpm": 150, "bar": 5, "ramp": True})
    assert not res["ok"] and "bar 9" in res["error"], res
    assert ev(td, "tempo[1].bpm") == 150


def test_a_gradual_change_is_made_in_one_step(td):
    res = td("AddTempoMarker", {"bar": 5, "ramp_to_bar": 9, "ramp_to_bpm": 160})
    assert res["ok"], res
    start, end = res["tempo_markers"]
    assert (start["bar"], start["bpm"], start["ramp"]) == (5, 120, True)
    assert (end["bar"], end["bpm"], end["ramp"]) == (9, 160, False)
    assert res["marker_index"] == 0 and res["ramp_end_index"] == 1


def test_a_gradual_change_starts_at_the_tempo_given(td):
    res = td("AddTempoMarker", {"bar": 5, "bpm": 140, "ramp_to_bar": 9, "ramp_to_bpm": 100})
    assert res["ok"], res
    assert [(m["bpm"], m["ramp"]) for m in res["tempo_markers"]] == [(140, True), (100, False)]


def test_a_gradual_change_ending_on_a_meter_change_keeps_the_meter(td):
    td("AddTempoMarker", {"bar": 9, "numerator": 7, "denominator": 8})
    res = td("AddTempoMarker", {"bar": 5, "ramp_to_bar": 9, "ramp_to_bpm": 160})
    assert res["ok"], res
    end = res["tempo_markers"][res["ramp_end_index"]]
    assert (end["bpm"], end["numerator"], end["denominator"]) == (160, 7, 8)
    assert res["tempo_markers"][res["marker_index"]]["ramp"] is True


def test_a_gradual_change_over_another_marker_is_refused_and_changes_nothing(td):
    td("AddTempoMarker", {"bar": 7, "bpm": 130})
    res = td("AddTempoMarker", {"bar": 5, "ramp_to_bar": 9, "ramp_to_bpm": 160})
    assert not res["ok"], res
    assert "bar 7" in res["error"] and "inside the ramp" in res["error"]
    assert ev(td, "#tempo") == 1


@pytest.mark.parametrize("settings, fragment", [
    ({"bar": 5, "ramp_to_bpm": 160}, "together"),
    ({"bar": 5, "ramp_to_bar": 9}, "together"),
    ({"bar": 5, "ramp_to_bar": 5, "ramp_to_bpm": 160}, "must come after"),
    ({"bar": 5, "ramp_to_bar": 3, "ramp_to_bpm": 160}, "must come after"),
    ({"bar": 5, "ramp_to_bar": 9, "ramp_to_bpm": 0}, "ramp_to_bpm must be above 0"),
    ({"bar": 5, "ramp_to_bar": 8.5, "ramp_to_bpm": 160}, "ramp_to_bar"),
])
def test_bad_gradual_changes_are_refused(td, settings, fragment):
    res = td("AddTempoMarker", settings)
    assert not res["ok"] and fragment in res["error"], res
    assert ev(td, "#tempo") == 0
