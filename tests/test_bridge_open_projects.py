import json

import pytest

from test_bridge_measure import bridge

pytest.importorskip("lupa")

TABS = r"""
project_tabs = {
    {name = "Intro", path = "/album/1. Intro.rpp", dirty = 0, length = 64, bpm = 90, tracks = 3, changes = 5},
    {name = "Storm", path = "/album/2. Storm.RPP", dirty = 1, length = 200.5, bpm = 140, tracks = 8, changes = 9},
    {name = "", path = "", dirty = 0, length = 0, bpm = 120, tracks = 0, changes = 1},
}
front_tab = 1
refuse_switch = false
opened = {}
local function tab_of(p) return (p == 0 or p == nil) and project_tabs[front_tab] or p end
reaper.EnumProjects = function(i)
    local tab = i == -1 and project_tabs[front_tab] or project_tabs[i + 1]
    if not tab then return nil, "" end
    return tab, tab.path
end
reaper.SelectProjectInstance = function(p)
    if refuse_switch then return end
    for i, t in ipairs(project_tabs) do if t == p then front_tab = i end end
end
reaper.IsProjectDirty = function(p) return tab_of(p).dirty end
reaper.GetProjectLength = function(p) return p == 0 and 25 or tab_of(p).length end
reaper.GetProjectTimeSignature2 = function(p) return tab_of(p).bpm, 4 end
local count_tracks = reaper.CountTracks
reaper.CountTracks = function(p) if type(p) == "table" then return p.tracks end return count_tracks(p) end
reaper.GetProjectStateChangeCount = function(p) return tab_of(p).changes end
reaper.file_exists = function(path) return path:find("missing", 1, true) == nil end
local command = reaper.Main_OnCommand
reaper.Main_OnCommand = function(cmd, flag)
    if cmd == 41929 then
        project_tabs[rawlen(project_tabs) + 1] = {path = "", dirty = 0, length = 0, bpm = 120, tracks = 0, changes = 0}
        front_tab = rawlen(project_tabs)
        return
    end
    return command(cmd, flag)
end
reaper.Main_openProject = function(path)
    opened[rawlen(opened) + 1] = path
    if path:find("broken", 1, true) then return end
    project_tabs[front_tab].path = path:gsub("^noprompt:", "")
end
"""

SPLIT = r"""
instrument_at = 0
io_outs = 8
heard = {}
measured = nil
max_channels = 64
local set_value, get_value = reaper.SetMediaTrackInfo_Value, reaper.GetMediaTrackInfo_Value
reaper.SetMediaTrackInfo_Value = function(t, key, v)
    if key == "I_NCHAN" and v > max_channels then return end
    return set_value(t, key, v)
end
reaper.GetMediaTrackInfo_Value = function(t, key)
    if key == "IP_TRACKNUMBER" then for i, x in ipairs(tracks) do if x == t then return i end end end
    if key == "I_NCHAN" then return t.I_NCHAN or 2 end
    if key == "B_MAINSEND" then return t.B_MAINSEND or 1 end
    return get_value(t, key)
end
reaper.TrackFX_GetInstrument = function() return instrument_at end
reaper.TrackFX_GetIOSize = function(_, fx) if fx > 0 then return -1, 0, 0 end return 2, 0, io_outs end
reaper.TrackList_AdjustWindows = function() end
DSL_FUNCTIONS.MeasureTracks = function(s)
    measured = s
    if measure_error then return {ok = false, error = measure_error} end
    local list = {}
    for k, i in ipairs(s.tracks) do
        local peak = heard[k]
        list[k] = {track_index = i, sample_peak_dbfs = peak or -150, silent = not peak or nil, integrated_lufs = peak and peak - 10, centroid_hz = peak and 100 * k}
    end
    return {ok = true, tracks = list}
end
function layout()
    local parts = {}
    for i, t in ipairs(tracks) do parts[i] = t.name .. ":" .. tostring(math.floor(t.I_FOLDERDEPTH or 0)) end
    return table.concat(parts, ",")
end
"""


@pytest.fixture
def tabs(bridge):
    bridge.run(TABS)
    return bridge


@pytest.fixture
def split(tabs):
    tabs.run(SPLIT)
    return tabs


def ask(bridge, request):
    from pathlib import Path
    folder = Path(bridge.eval("RESOURCE")) / "Scripts" / "mcp_bridge_data"
    (folder / "request_1.json").write_text(json.dumps({"id": "x", **request}), encoding="utf-8")
    bridge.run("main()")
    answer = folder / "response_1.json"
    response = json.loads(answer.read_text(encoding="utf-8"))
    answer.unlink()
    return response


def tab_id(bridge, number):
    return bridge("ListProjects")["projects"][number]["id"]


# Tabs

def test_every_tab_is_listed_with_its_own_facts(tabs):
    projects = tabs("ListProjects")["projects"]
    assert [p["name"] for p in projects] == ["1. Intro", "2. Storm", ""]
    assert [p["front"] for p in projects] == [True, False, False]
    assert [p["unsaved_changes"] for p in projects] == [False, True, False]
    assert [p["length"] for p in projects] == [64, 200.5, 0]
    assert [p["tempo"] for p in projects] == [90, 140, 120]
    assert [p["track_count"] for p in projects] == [3, 8, 0]
    assert len({p["id"] for p in projects}) == 3


def test_switching_brings_that_tab_to_the_front(tabs):
    res = tabs("SwitchProject", tab_id(tabs, 1))
    assert res["ok"] and res["project"]["name"] == "2. Storm" and res["project"]["front"] is True
    assert tabs.eval("front_tab") == 2


def test_switching_reports_a_closed_tab_and_a_tab_reaper_did_not_select(tabs):
    wanted = tab_id(tabs, 1)
    tabs.run("refuse_switch = true")
    assert "did not bring" in tabs("SwitchProject", wanted)["error"]
    tabs.run("refuse_switch = false table.remove(project_tabs, 2)")
    assert "no longer open" in tabs("SwitchProject", wanted)["error"]


# The safeguard

def test_an_edit_for_the_front_project_runs(tabs):
    res = ask(tabs, {"func": "SetMediaTrackInfo_Value", "args": [0, "D_VOL", 0.5], "project": tab_id(tabs, 0), "undo": "MCP: x"})
    assert res["ok"] and tabs.eval("tracks[1].vol") == 0.5
    assert tabs.eval("last_undo_desc") == "MCP: x"


def test_an_edit_for_another_tab_changes_nothing(tabs):
    wanted = tab_id(tabs, 0)
    tabs.run("front_tab = 2")
    res = ask(tabs, {"func": "SetMediaTrackInfo_Value", "args": [0, "D_VOL", 0.5], "project": wanted, "undo": "MCP: x"})
    assert not res["ok"] and res["wrong_project"] is True and res["id"] == "x"
    assert res["front_project"] == "2. Storm" and res["wanted_project"] == "1. Intro" and res["still_open"] is True
    assert tabs.eval("tracks[1].vol") == 1
    assert tabs.eval("undo_depth or 0") == 0 and tabs.eval("last_undo_desc") is None


def test_a_batch_for_another_tab_runs_none_of_its_calls(tabs):
    wanted = tab_id(tabs, 0)
    tabs.run("front_tab = 2")
    res = ask(tabs, {"calls": [{"func": "SetMediaTrackInfo_Value", "args": [0, "D_VOL", 0.5]}], "project": wanted})
    assert res["wrong_project"] is True and tabs.eval("tracks[1].vol") == 1


def test_an_edit_for_a_closed_tab_changes_nothing(tabs):
    wanted = tab_id(tabs, 0)
    tabs.run("table.remove(project_tabs, 1)")
    res = ask(tabs, {"func": "SetMediaTrackInfo_Value", "args": [0, "D_VOL", 0.5], "project": wanted})
    assert res["wrong_project"] is True and res["still_open"] is False and tabs.eval("tracks[1].vol") == 1


def test_a_request_that_names_no_project_runs_as_before(tabs):
    tabs.run("front_tab = 2")
    assert ask(tabs, {"func": "SetMediaTrackInfo_Value", "args": [0, "D_VOL", 0.5]})["ok"]
    assert tabs.eval("tracks[1].vol") == 0.5


# Opening

def test_a_project_opens_in_its_own_new_tab(tabs):
    res = tabs("OpenProjectTab", "/album/3. End.rpp")
    assert res["ok"] and res["already_open"] is False and res["project"]["name"] == "3. End"
    assert tabs.eval("rawlen(project_tabs)") == 4 and tabs.eval("project_tabs[1].path") == "/album/1. Intro.rpp"
    assert tabs.eval("opened[1]") == "noprompt:/album/3. End.rpp"


def test_a_project_already_open_is_left_alone(tabs):
    res = tabs("OpenProjectTab", "\\ALBUM\\2. storm.rpp")
    assert res["ok"] and res["already_open"] is True
    assert tabs.eval("rawlen(opened)") == 0 and tabs.eval("front_tab") == 1


def test_a_missing_or_unopenable_project_is_an_error(tabs):
    assert "No project file" in tabs("OpenProjectTab", "/album/missing.rpp")["error"]
    assert tabs.eval("rawlen(project_tabs)") == 3
    assert "did not open" in tabs("OpenProjectTab", "/album/broken.rpp")["error"]


# Measuring

def test_loudness_and_tone_come_from_one_render(tabs):
    res = tabs("MeasureMix", -1, -1, -60)
    assert res["ok"], res
    assert tabs.eval("rawlen(calls)") == 1 and tabs.eval("calls[1].action") == "42440"
    assert res["integrated_lufs"] == -14.13 and res["short_term_max_lufs"] == -11.25
    assert res["centroid_hz"] > 0 and res["bands"]
    assert tabs.eval("rawlen(master.fx)") == 0


# Splitting an instrument

def test_every_output_gets_a_track_in_a_bus_folder(split):
    split.run("heard = {-6, -8, -10, -12}")
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": True})
    assert res["ok"], res
    assert split.eval("layout()") == "Drums:0,Drums Bus:1,Drums 1/2:0,Drums 3/4:0,Drums 5/6:0,Drums 7/8:-1,Bass:0"
    assert res["instrument_track_index"] == 0 and res["bus_track_index"] == 1
    assert [o["channels"] for o in res["outputs"]] == ["1/2", "3/4", "5/6", "7/8"]
    assert [o["track_index"] for o in res["outputs"]] == [2, 3, 4, 5]
    assert [o["sample_peak_dbfs"] for o in res["outputs"]] == [-6, -8, -10, -12]
    assert split.eval("tracks[1].I_NCHAN") == 8 and split.eval("tracks[1].B_MAINSEND") == 0
    for k in range(4):
        send = f"tracks[1].sends[{k + 1}]"
        assert split.eval(f"{send}.I_SRCCHAN") == 2 * k and split.eval(f"{send}.I_DSTCHAN") == 0
        assert split.eval(f"{send}.I_SENDMODE") == 0 and split.eval(f"{send}.D_VOL") == 1
        assert split.eval(f"{send}.I_MIDIFLAGS") == 31


def test_silent_outputs_are_left_out_and_the_folder_still_closes(split):
    split.run("heard = {-6, -8}")
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": True})
    assert split.eval("layout()") == "Drums:0,Drums Bus:1,Drums 1/2:0,Drums 3/4:-1,Bass:0"
    assert res["silent_outputs_removed"] == ["5/6", "7/8"] and len(res["outputs"]) == 2


def test_named_outputs_are_kept_even_when_silent(split):
    split.run("heard = {-6}")
    res = split("SplitInstrument", {"track_index": 0, "bus_name": "Drum Bus", "measure": True, "drop_silent": True,
                                    "outputs": [{"channel": 3, "name": "Kick"}, {"channel": 5, "name": "Toms"}]})
    assert split.eval("layout()") == "Drums:0,Drum Bus:1,Kick:0,Toms:-1,Bass:0"
    assert res["outputs"][1]["silent"] is True and "silent" not in res["outputs"][0]
    assert split.eval("tracks[1].I_NCHAN") == 6


def test_nothing_is_removed_when_every_output_is_silent(split):
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": True})
    assert len(res["outputs"]) == 4 and "every track was kept" in res["note"]


def test_a_plugin_that_plays_only_through_its_first_output_is_explained(split):
    split.run("heard = {-6}")
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": False})
    assert "plugin's mixer" in res["note"] and len(res["outputs"]) == 4


def test_a_measurement_that_fails_keeps_the_tracks(split):
    split.run('measure_error = "Stop playback first"')
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": True})
    assert res["ok"] and len(res["outputs"]) == 4 and "Stop playback first" in res["note"]


def test_an_instrument_that_ends_a_folder_keeps_that_folder_closed(split):
    split.run('tracks[1].I_FOLDERDEPTH = 1 tracks[2].I_FOLDERDEPTH = -1')
    split("SplitInstrument", {"track_index": 1, "measure": False, "outputs": [{"channel": 1, "name": "A"}, {"channel": 3, "name": "B"}]})
    assert split.eval("layout()") == "Drums:1,Bass:0,Bass Bus:1,A:0,B:-2"


@pytest.mark.parametrize("setup, settings, message", [
    ("instrument_at = -1", {}, "no instrument"),
    ("io_outs = 2", {}, "only one stereo output"),
    ("tracks[1].I_FOLDERDEPTH = 1", {}, "is a folder"),
    ("max_channels = 4", {}, "did not give the track 8 channels"),
    ("", {"track_index": 9}, "Track not found"),
    ("", {"fx_index": 3}, "No plugin 3"),
    ("", {"outputs": [{"channel": 2, "name": "x"}]}, "first of its pair"),
    ("", {"outputs": [{"channel": 9, "name": "x"}]}, "no output 9"),
    ("", {"outputs": [{"channel": 3, "name": "x"}, {"channel": 3, "name": "y"}]}, "listed twice"),
])
def test_a_split_that_cannot_work_changes_nothing(split, setup, settings, message):
    split.run(setup)
    before = split.eval("layout()")
    res = split("SplitInstrument", {"track_index": 0, "measure": True, "drop_silent": True, **settings})
    assert not res["ok"] and message in res["error"]
    assert split.eval("layout()") == before and split.eval("tracks[1].I_NCHAN or 2") == 2
    assert split.eval("tracks[1].B_MAINSEND or 1") == 1
