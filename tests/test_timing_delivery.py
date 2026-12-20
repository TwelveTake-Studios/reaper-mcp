import asyncio
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

import reaper_mcp_server as srv

ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


READS = ["convert_position", "get_render_metadata", "list_fx_chains", "list_track_templates", "measure_tracks",
         "summarize_midi_by_bar"]
WRITES = ["add_tempo_marker", "set_tempo_marker", "delete_tempo_marker", "load_fx_chain", "apply_track_template",
          "add_regions"]
NOT_UNDO_STEPS = ["set_metronome", "set_ripple_editing", "render_stems", "render_regions", "save_fx_chain",
                  "save_track_template", "set_render_metadata"]


@pytest.mark.parametrize("name", READS)
def test_reads_are_read_only(name):
    assert name not in srv.UNDO_STEP_TOOLS
    assert srv.mcp._tool_manager.get_tool(name).annotations.readOnlyHint is True


@pytest.mark.parametrize("name", WRITES)
def test_each_project_edit_is_one_undo_step(name):
    assert name in srv.UNDO_STEP_TOOLS


@pytest.mark.parametrize("name", NOT_UNDO_STEPS)
def test_settings_files_and_renders_are_not_undo_steps(name):
    assert name not in srv.UNDO_STEP_TOOLS


def test_a_tempo_marker_at_a_bar_sends_only_what_was_given(reaper):
    run(srv.add_tempo_marker(bpm=140, bar=33))
    assert reaper.last == ("AddTempoMarker", [{"bpm": 140, "bar": 33, "ramp": False, "keep_audio_in_place": False}])


def test_a_gradual_change_sends_where_it_ends(reaper):
    run(srv.add_tempo_marker(bar=5, ramp_to_bpm=160, ramp_to_bar=9))
    assert reaper.last == ("AddTempoMarker", [{"bar": 5, "ramp": False, "keep_audio_in_place": False,
                                               "ramp_to_bpm": 160, "ramp_to_bar": 9}])


def test_keeping_audio_in_place_reaches_the_bridge(reaper):
    run(srv.set_tempo_marker(2, bpm=100, keep_audio_in_place=True))
    assert reaper.last == ("SetTempoMarker", [2, {"bpm": 100, "keep_audio_in_place": True}])
    run(srv.delete_tempo_marker(1, keep_audio_in_place=True))
    assert reaper.last == ("DeleteTempoMarker", [1, True])


@pytest.mark.parametrize("call, fragment", [
    (lambda: srv.add_tempo_marker(bpm=math.nan, bar=1), "bpm must be a number"),
    (lambda: srv.add_tempo_marker(bar=1, ramp_to_bpm=math.inf, ramp_to_bar=4), "ramp_to_bpm must be a number"),
    (lambda: srv.set_tempo_marker(-1, bpm=120), "marker_index must be >= 0"),
    (lambda: srv.delete_tempo_marker(-2), "marker_index must be >= 0"),
    (lambda: srv.convert_position(seconds=math.inf), "seconds must be a number"),
    (lambda: srv.set_ripple_editing("sideways"), "mode must be one of off, track, all"),
    (lambda: srv.summarize_midi_by_bar(0, drum_names="all"), "drum_names must be one of auto, gm, none"),
    (lambda: srv.set_render_metadata(), "Nothing to change"),
    (lambda: srv.add_regions([]), "at least one region"),
    (lambda: srv.add_regions([{"name": "Verse", "bars": 4}]), "unknown keys: bars"),
    (lambda: srv.render_stems("C:/out", start_time=1, region_index=2), "not both"),
    (lambda: srv.add_marker(), "Give position or bar"),
    (lambda: srv.add_region(start=1.0, end=2.0, start_bar=1, end_bar=2), "not both"),
    (lambda: srv.add_region(start=1.0), "Give start and end"),
])
def test_bad_arguments_are_refused_before_reaching_reaper(reaper, call, fragment):
    res = run(call())
    assert not res["ok"] and fragment in res["error"], res
    assert reaper.calls == []


def test_convert_position_sends_a_beat_only_with_a_bar(reaper):
    run(srv.convert_position(bar=9, beat=2.5))
    assert reaper.last == ("ConvertPosition", [{"bar": 9, "beat": 2.5}])
    run(srv.convert_position(seconds=12.0))
    assert reaper.last == ("ConvertPosition", [{"seconds": 12.0}])


def test_metronome_and_ripple_with_no_argument_only_read(reaper):
    run(srv.set_metronome())
    assert reaper.last == ("SetMetronome", [{}])
    run(srv.set_ripple_editing())
    assert reaper.last == ("SetRippleEditing", [{}])
    run(srv.set_metronome(True))
    assert reaper.last == ("SetMetronome", [{"enabled": True}])


def test_stems_for_a_region_render_its_bounds(reaper):
    reaper.response = {"ok": True, "regions": [{"index": 3, "name": "Chorus", "start": 10.0, "end": 20.0}]}
    run(srv.render_stems("C:/out", region_index=3))
    assert reaper.calls[0] == ("GetProjectRegions", [])
    func, args = reaper.last
    assert func == "RenderStems"
    assert args[0]["start_time"] == 10.0 and args[0]["end_time"] == 20.0


def test_stems_for_a_missing_region_are_refused(reaper):
    reaper.response = {"ok": True, "regions": []}
    res = run(srv.render_stems("C:/out", region_index=3))
    assert not res["ok"] and "No region numbered 3" in res["error"]


def test_stems_through_the_master_wait_for_one_render_per_track(reaper):
    run(srv.render_stems("C:/out", track_indices=[0, 1, 2], through_master=True))
    assert reaper.last[0] == "RenderStems"
    assert reaper.last_timeout == srv.RENDER_TIMEOUT * 3
    run(srv.render_stems("C:/out", track_indices=[0, 1, 2]))
    assert reaper.last_timeout == srv.RENDER_TIMEOUT


def test_regions_wait_for_one_render_per_region(reaper):
    run(srv.render_regions("C:/out", region_indices=[1, 2]))
    assert reaper.last == ("RenderRegions", [{"folder": "C:/out", "regions": [1, 2], "tail": 0, "overwrite": False,
                                              "skip_postprocessing": False}])
    assert reaper.last_timeout == srv.RENDER_TIMEOUT * 2


def test_metadata_values_travel_as_text(reaper):
    run(srv.set_render_metadata(title="Caught", year="1987", track_number="3"))
    assert reaper.last == ("SetRenderMetadata", [{"title": "Caught", "year": "1987", "track_number": "3"}])


def test_fx_chain_arguments_use_sentinels_not_nulls(reaper):
    run(srv.save_fx_chain(2, "Vocal"))
    assert reaper.last == ("SaveFXChain", [2, "Vocal", [], -1, -1, False])
    run(srv.load_fx_chain(2, "Vocal", item_index=1))
    assert reaper.last == ("LoadFXChain", [2, "Vocal", -1, 1, -1])
    run(srv.load_fx_chain(2, "Vocal", position=0))
    assert reaper.last == ("LoadFXChain", [2, "Vocal", 0, -1, -1])
    run(srv.apply_track_template("Guitar"))
    assert reaper.last == ("ApplyTrackTemplate", ["Guitar", -2])
    for _, args in reaper.calls:
        assert None not in args


def test_measure_tracks_sends_the_audible_level(reaper):
    run(srv.measure_tracks([1, 3], spectrum=True))
    assert reaper.last == ("MeasureTracks", [{"tracks": [1, 3], "spectrum": True,
                                              "audible_db": srv.MEASURE_AUDIBLE_DB}])
    assert reaper.last_timeout == srv.RENDER_TIMEOUT


def test_a_marker_at_a_bar_goes_where_the_bar_starts(reaper):
    reaper.response = {"ok": True, "seconds": 8.0, "ret": 4}
    run(srv.add_marker(bar=5, name="Chorus"))
    assert reaper.calls[0] == ("ConvertPosition", [{"bar": 5}])
    assert reaper.last == ("AddProjectMarker2", [0, False, 8.0, 0, "Chorus", -1, 0])


def test_a_region_by_bars_reports_its_number(reaper):
    reaper.response = {"ok": True, "regions": [{"index": 7, "name": "Verse"}]}
    res = run(srv.add_region(name="Verse", start_bar=5, end_bar=12))
    assert reaper.last == ("AddRegions", [[{"name": "Verse", "start_bar": 5, "end_bar": 12, "color": 0}]])
    assert res["ret"] == 7


def test_add_marker_by_position_is_unchanged(reaper):
    run(srv.add_marker(12.5, "Solo", 3))
    assert reaper.last == ("AddProjectMarker2", [0, False, 12.5, 0, "Solo", -1, 3])


def test_midi_summary_sends_only_the_given_filters(reaper):
    run(srv.summarize_midi_by_bar(1, start_bar=9))
    assert reaper.last == ("MidiByBar", [1, {"start_bar": 9, "drum_names": "auto"}])


def test_every_tool_belongs_to_exactly_one_group():
    names = {t.name for t in run(srv.mcp.list_tools())}
    grouped = [n for g in srv.TOOL_GROUPS.values() for n in g]
    assert sorted(grouped) == sorted(names)


def test_groups_left_out_of_the_setting_are_off():
    off_names, off, unknown = srv.tools_outside_groups(["midi", "mixing", "drums"])
    assert unknown == ["drums"]
    assert set(off) == set(srv.TOOL_GROUPS) - {"core", "midi", "mixing"}
    assert "render_stems" in off_names and "get_project_summary" not in off_names
    assert "add_midi_note" not in off_names


def test_no_setting_turns_nothing_off():
    assert srv.tools_outside_groups([]) == ([], [], [])


def test_a_server_started_with_groups_offers_only_them():
    env = dict(os.environ, REAPER_MCP_TOOL_GROUPS="midi")
    code = ("import asyncio, json, reaper_mcp_server as s\n"
            "names = [t.name for t in asyncio.run(s.mcp.list_tools())]\n"
            "print(json.dumps({'names': names, 'instructions': s.mcp._mcp_server.instructions}))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                         timeout=60, check=True)
    data = json.loads(out.stdout.strip().splitlines()[-1])
    expected = set(srv.TOOL_GROUPS["core"]) | set(srv.TOOL_GROUPS["midi"])
    assert set(data["names"]) == expected
    assert "turned off" in data["instructions"] and "delivery" in data["instructions"]


def test_folder_limits_cover_the_new_render_folders():
    assert srv.PATH_ARGUMENTS["render_stems"] == "output_folder"
    assert srv.PATH_ARGUMENTS["render_regions"] == "output_folder"
