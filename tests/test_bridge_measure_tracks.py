import pytest

from test_bridge_measure import bridge

pytest.importorskip("lupa")

PER_INSTANCE = r"""
instance_peaks = {[0] = 0.5, [1] = 0.25, [2] = 0.125}
instance_audible = {}
reaper.ValidatePtr2 = function(_, p)
    for _, t in ipairs(tracks) do if t == p then return true end end
    return false
end
local original = reaper.GetSetProjectInfo_String
reaper.GetSetProjectInfo_String = function(proj, key, value, set)
    if key == "RENDER_STATS" then
        for _, t in ipairs(tracks) do
            for _, fx in ipairs(t.fx) do
                local inst = fx.analyzer and t.selected and tonumber((fx.added_as or ""):match("\n%- (%d+) "))
                local base = inst and inst * 8192
                if inst and (gmem[base] or 0) == 1 then
                    local p = instance_peaks[inst]
                    gmem[base + 1] = analyzer_protocol
                    gmem[base + 2] = 48000; gmem[base + 3] = p; gmem[base + 4] = p
                    gmem[base + 5] = p * 1.2; gmem[base + 6] = p * 1.2
                    gmem[base + 7] = 100; gmem[base + 8] = 100; gmem[base + 9] = 100
                    gmem[base + 12] = 0; gmem[base + 13] = 10; gmem[base + 14] = 48000; gmem[base + 15] = 4096
                    gmem[base + 16] = 1536; gmem[base + 18] = 100; gmem[base + 19] = instance_audible[inst] or 90
                    gmem[base + 21] = 0.1
                end
            end
        end
        local parts = {}
        for _, t in ipairs(tracks) do
            if t.selected then
                local peak = t.name == "Bass" and 20 * math.log(0.25, 10) or 20 * math.log(0.5, 10)
                if t.name == "Keys" then peak = 20 * math.log(0.125, 10) end
                parts[#parts + 1] = "FILE:" .. t.name .. ";LENGTH:0:10.000;PEAK:" .. string.format("%.6f", peak)
                    .. ";LUFSMMAX:-10;LUFSSMAX:-11;LUFSI:" .. (t.name == "__twelvetake_measure__" and "-99" or t.name == "Bass" and "-20" or "-14") .. ";LRA:3"
            end
        end
        calls[#calls + 1] = {action = value, selected_count = #parts, addtoproj = project_info.RENDER_ADDTOPROJ}
        return true, table.concat(parts, ";")
    end
    return original(proj, key, value, set)
end
"""


@pytest.fixture
def mt(bridge):
    bridge.run(PER_INSTANCE)
    return bridge


def test_every_track_is_measured_from_one_render(mt):
    res = mt("MeasureTracks", {"audible_db": -60})
    assert res["ok"], res
    assert mt.eval("#calls") == 1 and mt.eval("calls[1].action") == "42438"
    assert mt.eval("calls[1].selected_count") == 4
    by_name = {t["name"]: t for t in res["tracks"]}
    assert set(by_name) == {"Drums", "Bass"}
    assert by_name["Drums"]["track_index"] == 0 and by_name["Bass"]["track_index"] == 1
    assert by_name["Drums"]["integrated_lufs"] == -14 and by_name["Bass"]["integrated_lufs"] == -20
    assert by_name["Bass"]["true_peak_dbtp"] == pytest.approx(20 * __import__("math").log10(0.25 * 1.2), abs=0.01)
    assert by_name["Bass"]["audible_seconds"] == 9.0
    assert by_name["Drums"]["true_peak_dbtp"] == pytest.approx(20 * __import__("math").log10(0.5 * 1.2), abs=0.01)
    assert "note" not in by_name["Bass"] or "differs" not in by_name["Bass"]["note"]


MASTER_STUB = """
master_calls = {}
local function master(from, to, extra)
    master_calls[#master_calls + 1] = {from = from, to = to}
    return {ok = true, integrated_lufs = -9, centroid_hz = extra, missing_files = {}}
end
DSL_FUNCTIONS.MeasureLoudness = function(track, item, from, to) return master(from, to) end
DSL_FUNCTIONS.MeasureMix = function(from, to) return master(from, to, 900) end
"""


@pytest.mark.parametrize("spectrum, centroid", [(False, None), (True, 900)])
def test_the_master_can_be_listed_with_tracks_or_alone(mt, spectrum, centroid):
    mt.run(MASTER_STUB)
    res = mt("MeasureTracks", {"tracks": [1, -1], "audible_db": -60, "spectrum": spectrum})
    assert res["ok"], res
    assert [(t["track_index"], t["name"], t["integrated_lufs"]) for t in res["tracks"]] == [
        (-1, "MASTER", -9), (1, "Bass", -20)]
    assert res["tracks"][0].get("centroid_hz") == centroid
    alone = mt("MeasureTracks", {"tracks": [-1], "start_time": 2, "end_time": 5, "audible_db": -60})
    assert [t["name"] for t in alone["tracks"]] == ["MASTER"]
    assert mt.eval("master_calls[2].from") == 2 and mt.eval("master_calls[2].to") == 5


def test_the_master_listed_twice_is_refused(mt):
    assert mt("MeasureTracks", {"tracks": [-1, -1]})["error"] == "Track -1 is listed twice"


def test_a_track_that_never_rises_above_the_audible_level_is_silent(mt):
    mt.run("instance_audible[1] = 0")
    by_name = {t["name"]: t for t in mt("MeasureTracks", {"audible_db": -60})["tracks"]}
    bass = by_name["Bass"]
    assert bass["silent"] is True and "audible_seconds" not in bass
    assert "rises above -60" in bass["note"] and "REAPER_MEASURE_AUDIBLE_DB" in bass["note"]
    assert bass["sample_peak_dbfs"] == pytest.approx(-12.04, abs=0.01)
    assert "silent" not in by_name["Drums"]


def test_helpers_are_removed_and_the_project_put_back(mt):
    before_sel = mt.eval("tracks[1].selected")
    mt("MeasureTracks", {"tracks": [1]})
    assert mt.eval("#tracks") == 2
    assert mt.eval("#tracks[1].sends") == 0 and mt.eval("#tracks[2].sends") == 0
    assert mt.eval("tracks[1].selected") == before_sel
    assert mt.eval("ts[1]") == 5 and mt.eval("ts[2]") == 7 and mt.eval("cursor") == 12.5


def test_the_spectrum_is_added_only_when_asked(mt):
    plain = mt("MeasureTracks", {"tracks": [0]})["tracks"][0]
    assert "bands" not in plain
    full = mt("MeasureTracks", {"tracks": [0], "spectrum": True})["tracks"][0]
    assert "bands" in full and "correlation" in full and "integrated_lufs" in full


def test_without_the_analyzer_loudness_still_comes_back(mt):
    mt.run("analyzer_installed = false")
    res = mt("MeasureTracks", {})
    assert res["ok"] and len(res["tracks"]) == 2
    assert "not installed" in res["note"]
    assert "true_peak_dbtp" not in res["tracks"][0]
    assert mt.eval("#tracks") == 2


@pytest.mark.parametrize("analyzer", ["true", "false"])
def test_only_the_track_with_a_sidechain_feed_takes_its_loudness_from_channels_1_and_2(mt, analyzer):
    mt.run(f"tracks[2].I_NCHAN = 4; master.I_NCHAN = 2; analyzer_installed = {analyzer}")
    res = mt("MeasureTracks", {"audible_db": -60})
    assert res["ok"], res
    by_name = {t["name"]: t for t in res["tracks"]}
    assert by_name["Bass"]["integrated_lufs"] == -99
    assert by_name["Drums"]["integrated_lufs"] == -14
    assert ("true_peak_dbtp" in by_name["Bass"]) is (analyzer == "true")
    assert mt.eval("#calls") == 1 and mt.eval("#tracks") == 2
    assert mt.eval("#tracks[1].sends") == 0 and mt.eval("#tracks[2].sends") == 0


def test_a_surround_project_keeps_every_channel(mt):
    mt.run("tracks[2].I_NCHAN = 6; master.I_NCHAN = 6")
    by_name = {t["name"]: t for t in mt("MeasureTracks", {})["tracks"]}
    assert by_name["Bass"]["integrated_lufs"] == -20


def test_a_range_uses_the_time_selection_render(mt):
    mt("MeasureTracks", {"start_time": 2, "end_time": 4})
    assert mt.eval("calls[1].action") == "42439"
    assert not mt("MeasureTracks", {"start_time": 2})["ok"]


def test_playback_must_be_stopped(mt):
    mt.run("play_state = 1")
    res = mt("MeasureTracks", {})
    assert not res["ok"] and "Stop playback" in res["error"]


def test_measure_tracks_turns_off_skip_silent_for_the_render_and_puts_it_back(mt):
    mt.run("project_info.RENDER_ADDTOPROJ = 2")
    res = mt("MeasureTracks", {"tracks": [0, 1]})
    assert res["ok"], res
    assert mt.eval("calls[#calls].addtoproj") == 0
    assert mt.eval("project_info.RENDER_ADDTOPROJ") == 2
