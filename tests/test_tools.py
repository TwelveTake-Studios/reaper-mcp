"""Representative tool tests across domains, with REAPER mocked.

These verify the two things every glue tool must get right: the REAPER function name +
argument marshaling it sends, and that it returns the bridge response unchanged.
"""

import asyncio

import pytest

import reaper_mcp_server as srv


def run(coro):
    return asyncio.run(coro)



def test_db_to_linear():
    assert srv.db_to_linear(0) == pytest.approx(1.0)
    assert srv.db_to_linear(-6.0) == pytest.approx(0.50119, rel=1e-3)
    assert srv.db_to_linear(-200) == 0  # floored below -150 dB


# --- pass-through tools ---

def test_get_track_count(reaper):
    run(srv.get_track_count())
    assert reaper.last == ("CountTracks", [0])


def test_transport(reaper):
    run(srv.play())
    assert reaper.last == ("OnPlayButton", [])
    run(srv.stop())
    assert reaper.last == ("OnStopButton", [])


def test_get_tempo_reads_the_tempo_map(reaper):
    run(srv.get_tempo())
    assert reaper.calls == [("GetTempoMap", [])]


def test_set_tempo(reaper):
    run(srv.set_tempo(120.0))
    assert reaper.last == ("SetCurrentBPM", [0, 120.0, True])


# --- argument marshaling ---

def test_set_track_pan(reaper):
    run(srv.set_track_pan(1, 0.5))
    assert reaper.last == ("SetMediaTrackInfo_Value", [1, "D_PAN", 0.5])


def test_set_track_mute_bool_to_int(reaper):
    run(srv.set_track_mute(2, True))
    assert reaper.last == ("SetMediaTrackInfo_Value", [2, "B_MUTE", 1])
    run(srv.set_track_mute(2, False))
    assert reaper.last == ("SetMediaTrackInfo_Value", [2, "B_MUTE", 0])


def test_set_track_volume_db_conversion(reaper):
    run(srv.set_track_volume(0, -6.0))
    func, args = reaper.last
    assert func == "SetMediaTrackInfo_Value"
    assert args[0] == 0
    assert args[1] == "D_VOL"
    assert args[2] == pytest.approx(0.50119, rel=1e-3)  # dB -> linear


def test_add_marker(reaper):
    run(srv.add_marker(5.0, "Chorus"))
    assert reaper.last == ("AddProjectMarker2", [0, False, 5.0, 0, "Chorus", -1, 0])


# --- response propagation ---

def test_response_is_returned_unchanged(reaper):
    reaper.response = {"ok": True, "ret": 9}
    assert run(srv.get_track_count()) == {"ok": True, "ret": 9}



def test_take_fx_get_count_marshaling(reaper):
    run(srv.take_fx_get_count(0, 1, 2))
    assert reaper.last == ("TakeFX_GetCount", [0, 1, 2])


def test_take_fx_add_by_name_marshaling(reaper):
    run(srv.take_fx_add_by_name(0, 1, 2, "ReaEQ"))
    assert reaper.last == ("TakeFX_AddByName", [0, 1, 2, "ReaEQ", True])


def test_take_fx_get_param_marshaling(reaper):
    run(srv.take_fx_get_param(0, 1, 2, 3, 4))
    assert reaper.last == ("TakeFX_GetParam", [0, 1, 2, 3, 4])


def test_take_fx_set_param_marshaling(reaper):
    run(srv.take_fx_set_param(0, 1, 2, 3, 4, 0.5))
    assert reaper.last == ("TakeFX_SetParam", [0, 1, 2, 3, 4, 0.5])


def test_take_fx_set_enabled_passes_bool(reaper):
    run(srv.take_fx_set_enabled(0, 1, 2, 3, True))
    assert reaper.last == ("TakeFX_SetEnabled", [0, 1, 2, 3, True])


def test_take_fx_delete_marshaling(reaper):
    run(srv.take_fx_delete(0, 1, 2, 3))
    assert reaper.last == ("TakeFX_Delete", [0, 1, 2, 3])


def test_take_fx_negative_index_is_rejected_without_calling_reaper(reaper):
    result = run(srv.take_fx_get_count(0, -1, 2))
    assert result["ok"] is False
    assert "item_index" in result["error"]
    assert reaper.calls == []


def test_take_fx_negative_fx_index_is_rejected(reaper):
    result = run(srv.take_fx_get_param(0, 1, 2, -3, 4))
    assert result["ok"] is False
    assert "fx_index" in result["error"]
    assert reaper.calls == []



def test_get_takes_marshaling(reaper):
    run(srv.get_takes(0, 1))
    assert reaper.last == ("GetTakes", [0, 1])


def test_get_active_take_marshaling(reaper):
    run(srv.get_active_take(0, 1))
    assert reaper.last == ("GetActiveTakeIndex", [0, 1])


def test_set_active_take_marshaling(reaper):
    run(srv.set_active_take(0, 1, 2))
    assert reaper.last == ("SetActiveTakeByIndex", [0, 1, 2])


def test_explode_takes_marshaling(reaper):
    run(srv.explode_takes(0, 1))
    assert reaper.last == ("ExplodeTakes", [0, 1])


def test_crop_to_active_take_marshaling(reaper):
    run(srv.crop_to_active_take(0, 1))
    assert reaper.last == ("CropToActiveTake", [0, 1])


def test_delete_take_marshaling(reaper):
    run(srv.delete_take(0, 1, 2))
    assert reaper.last == ("DeleteTakeByIndex", [0, 1, 2])


def test_select_comp_lane_marshaling(reaper):
    run(srv.select_comp_lane(3, 1))
    assert reaper.last == ("SelectCompLane", [3, 1])


def test_takes_negative_index_rejected_before_bridge(reaper):
    result = run(srv.delete_take(0, 1, -2))
    assert result["ok"] is False
    assert "take_index" in result["error"]
    assert reaper.calls == []

    result = run(srv.select_comp_lane(0, -1))
    assert result["ok"] is False
    assert "lane_index" in result["error"]
    assert reaper.calls == []



def test_create_midi_item_uses_dsl_handler(reaper):
    run(srv.create_midi_item(0, 1.0, 4.0))
    assert reaper.last == ("CreateMIDIItem", [0, 1.0, 5.0])


def test_add_midi_note_sends_beats_for_the_bridge_to_convert(reaper):
    run(srv.add_midi_note(0, 1, 60, 100, start_beat=2.0, length_beats=1.0))
    assert reaper.calls == [("InsertMIDINoteBeats", [0, 1, 60, 2.0, 1.0, 100, 0])]


def test_add_midi_notes_batch_sends_beats_for_the_bridge_to_convert(reaper):
    notes = [{"pitch": 36, "velocity": 110, "start_beat": 1.0, "length_beats": 0.5},
             {"pitch": 38, "start_beat": 1.5}]
    result = run(srv.add_midi_notes_batch(0, 0, notes))
    assert result["notes_added"] == 2
    assert reaper.calls == [
        ("InsertMIDINoteBeats", [0, 0, 36, 1.0, 0.5, 110, 0]),
        ("InsertMIDINoteBeats", [0, 0, 38, 1.5, 1.0, 100, 0]),
    ]


def test_get_midi_notes_handler(reaper):
    run(srv.get_midi_notes(0, 1))
    assert reaper.last == ("GetMIDINotes", [0, 1])


def test_set_item_tools_use_item_info_handler(reaper):
    run(srv.set_item_position(0, 1, 2.5))
    assert reaper.last == ("SetMediaItemInfo_Value", [0, 1, "D_POSITION", 2.5])
    run(srv.set_item_mute(0, 1, True))
    assert reaper.last == ("SetMediaItemInfo_Value", [0, 1, "B_MUTE", 1])


def test_get_track_peak_handler(reaper):
    run(srv.get_track_peak(0, 1))
    assert reaper.last == ("Track_GetPeakInfo", [0, 1])



def test_track_fx_add_by_name_position(reaper):
    run(srv.track_fx_add_by_name(0, "ReaEQ"))
    assert reaper.last == ("TrackFX_AddByName", [0, "ReaEQ", False, -1, True])
    run(srv.track_fx_add_by_name(0, "ReaEQ", position=0))
    assert reaper.last == ("TrackFX_AddByName", [0, "ReaEQ", False, -1000, True])
    run(srv.track_fx_add_by_name(0, "ReaEQ", position=2))
    assert reaper.last == ("TrackFX_AddByName", [0, "ReaEQ", False, -1002, True])


def test_track_fx_move(reaper):
    run(srv.track_fx_move(0, 2, 0))
    assert reaper.last == ("TrackFX_CopyToTrack", [0, 2, 0, 0, True])


def _fx_counts(monkeypatch, counts):
    calls = []

    async def fake(func, *args, timeout=None):
        calls.append((func, list(args)))
        if func == "TrackFX_GetCount":
            if args[0] not in counts:
                return {"ok": False, "error": "Track not found"}
            return {"ok": True, "ret": counts[args[0]]}
        return {"ok": True, "ret": 0}

    monkeypatch.setattr(srv, "reaper_call", fake)
    return calls


def test_track_fx_copy_to_track_appends_by_default(monkeypatch):
    calls = _fx_counts(monkeypatch, {0: 3, 4: 2})
    result = run(srv.track_fx_copy_to_track(0, 1, 4))
    assert calls[-1] == ("TrackFX_CopyToTrack", [0, 1, 4, 2, False])
    assert result["ok"] and result["dest_fx_index"] == 2


def test_track_fx_copy_to_track_position_and_move(monkeypatch):
    calls = _fx_counts(monkeypatch, {0: 3, 4: 2})
    result = run(srv.track_fx_copy_to_track(0, 2, 4, position=0, move=True))
    assert calls[-1] == ("TrackFX_CopyToTrack", [0, 2, 4, 0, True])
    assert result["dest_fx_index"] == 0


def test_track_fx_copy_to_track_position_past_end_appends(monkeypatch):
    calls = _fx_counts(monkeypatch, {0: 1, -1: 2})
    result = run(srv.track_fx_copy_to_track(0, 0, -1, position=9))
    assert calls[-1] == ("TrackFX_CopyToTrack", [0, 0, -1, 2, False])
    assert result["dest_fx_index"] == 2


def test_track_fx_copy_to_track_rejects_missing_fx(monkeypatch):
    calls = _fx_counts(monkeypatch, {0: 1, 4: 0})
    result = run(srv.track_fx_copy_to_track(0, 1, 4))
    assert not result["ok"] and "out of range" in result["error"]
    assert all(func != "TrackFX_CopyToTrack" for func, _ in calls)


def test_track_fx_copy_to_track_reports_missing_track(monkeypatch):
    calls = _fx_counts(monkeypatch, {0: 1})
    result = run(srv.track_fx_copy_to_track(0, 0, 7))
    assert result == {"ok": False, "error": "Track not found"}
    assert all(func != "TrackFX_CopyToTrack" for func, _ in calls)


@pytest.mark.parametrize("kwargs", [
    {"src_track_index": -2, "fx_index": 0, "dest_track_index": 1},
    {"src_track_index": 0, "fx_index": -1, "dest_track_index": 1},
    {"src_track_index": 0, "fx_index": 0, "dest_track_index": 0, "move": True},
])
def test_track_fx_copy_to_track_rejects_bad_args(monkeypatch, kwargs):
    calls = _fx_counts(monkeypatch, {0: 1, 1: 0})
    assert not run(srv.track_fx_copy_to_track(**kwargs))["ok"]
    assert calls == []


MP3 = srv.mp3_render_format(srv.MP3_KBPS)

RPP = """<REAPER_PROJECT 0.1 "7.0/linux-x86_64" 1700000000
  <MASTERFXLIST
    SHOW 0
    BYPASS 0 0 0
    <JS "utility/volume" ""
      0 - - -
    >
    FLOATPOS 0 0 0 0
    FXID {11111111-0000-0000-0000-000000000000}
    WAK 0 0
  >
  <TRACK {AAAAAAAA-0000-0000-0000-000000000000}
    NAME "Bass"
    <FXCHAIN
      SHOW 0
      BYPASS 0 0 0
      <VST "VST: Loki Bass (Solemn Tones)" loki.dll 0 "" 1<56> ""
        bG9raQ==
        AAAA
      >
      PRESETNAME "My tone"
      FLOATPOS 0 0 0 0
      FXID {22222222-0000-0000-0000-000000000000}
      <PARMENV 3:3 0 1 0.5
        PT 0 0.5 0
      >
      WAK 0 0
      NEXT_FX_OVERSAMPLE 2
      BYPASS 1 0 0
      <LV2 "LV2: GxAmplifier-X (Guitarix team)" urn:gx 0 ""
        P gain 0.5
      >
      WAK 0 0
    >
    <FXCHAIN_REC
      BYPASS 0 0 0
      <JS "input only" ""
      >
      WAK 0 0
    >
    <ITEM
      <TAKEFX
        BYPASS 0 0 0
        <JS "take only" ""
        >
        WAK 0 0
      >
    >
  >
  <TRACK
    NAME 'Gtr "clean"'
  >
>
"""


def test_parse_rpp_fx_reads_track_and_master_chains():
    tracks = srv.parse_rpp_fx(RPP)
    assert [(t["index"], t["name"], [f["name"] for f in t["fx"]]) for t in tracks] == [
        (-1, "MASTER", ["utility/volume"]),
        (0, "Bass", ["VST: Loki Bass (Solemn Tones)", "LV2: GxAmplifier-X (Guitarix team)"]),
        (1, 'Gtr "clean"', []),
    ]


def test_parse_rpp_fx_block_keeps_state_and_drops_fxid_and_envelopes():
    block = srv.parse_rpp_fx(RPP)[1]["fx"][0]["block"]
    assert block.startswith("BYPASS 0 0 0\n<VST ") and block.endswith("WAK 0 0\n")
    assert "bG9raQ==\nAAAA\n>\n" in block and 'PRESETNAME "My tone"' in block
    assert "FXID" not in block and "PARMENV" not in block and "PT 0" not in block
    assert srv.parse_rpp_fx(RPP)[1]["fx"][1]["block"].startswith("BYPASS 1 0 0\n")


def test_get_project_file_fx_lists_tracks_with_fx(tmp_path):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")
    out = run(srv.get_project_file_fx(str(f)))
    assert out["ok"] and [t["index"] for t in out["tracks"]] == [-1, 0]
    assert not run(srv.get_project_file_fx(str(tmp_path / "missing.RPP")))["ok"]


def test_import_fx_from_project_sends_the_block(reaper, tmp_path):
    f = tmp_path / "song.rpp"
    f.write_text(RPP, encoding="utf-8")
    out = run(srv.import_fx_from_project(str(f), 0, 1, 3, position=0))
    func, args = reaper.last
    assert func == "InsertFXFromChunk" and args[:2] == [3, 0]
    assert args[2] == srv.parse_rpp_fx(RPP)[1]["fx"][1]["block"]
    assert out["ok"] and out["fx_name"] == "LV2: GxAmplifier-X (Guitarix team)"
    assert reaper.last_timeout == srv.FX_LOAD_TIMEOUT


@pytest.mark.parametrize("src, fx, dest", [(0, 2, 1), (5, 0, 1), (1, 0, 1), (0, 0, -2), (0, -2, 1)])
def test_import_fx_from_project_rejects_bad_indexes(reaper, tmp_path, src, fx, dest):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")
    assert not run(srv.import_fx_from_project(str(f), src, fx, dest))["ok"]
    assert reaper.calls == []


def test_import_fx_from_project_whole_chain_is_one_batch(reaper, batch_through, monkeypatch, tmp_path):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")
    monkeypatch.setattr(srv, "reaper_batch", batch_through(reaper))
    out = run(srv.import_fx_from_project(str(f), 0, -1, 3))
    blocks = [fx["block"] for fx in srv.parse_rpp_fx(RPP)[1]["fx"]]
    assert reaper.calls == [("InsertFXFromChunk", [3, -1, blocks[0], 0]),
                            ("InsertFXFromChunk", [3, -1, blocks[1], 2])]
    assert out["ok"] and [i["fx_name"] for i in out["imported"]] == [
        "VST: Loki Bass (Solemn Tones)", "LV2: GxAmplifier-X (Guitarix team)"]


def test_import_fx_from_project_whole_chain_at_a_position(reaper, batch_through, monkeypatch, tmp_path):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")
    monkeypatch.setattr(srv, "reaper_batch", batch_through(reaper))
    run(srv.import_fx_from_project(str(f), 0, -1, 3, position=1))
    assert [c[1][1] for c in reaper.calls] == [1, 2]


def test_import_fx_from_project_whole_chain_reports_where_it_stopped(monkeypatch, tmp_path):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")

    async def batch(*calls, timeout=None):
        return {"ok": False, "failed_at": 1, "error": "REAPER could not load the FX from its chunk",
                "results": [{"ok": True, "dest_fx_index": 0}, {"ok": False}]}

    monkeypatch.setattr(srv, "reaper_batch", batch)
    out = run(srv.import_fx_from_project(str(f), 0, -1, 1, position=0))
    assert not out["ok"] and out["imported"] == [
        {"fx_name": "VST: Loki Bass (Solemn Tones)", "dest_fx_index": 0}]
    assert "GxAmplifier" in out["error"]


def test_import_fx_from_project_whole_chain_of_an_empty_track(reaper, tmp_path):
    f = tmp_path / "song.RPP"
    f.write_text(RPP, encoding="utf-8")
    assert not run(srv.import_fx_from_project(str(f), 1, -1, 0))["ok"]
    assert reaper.calls == []


def test_import_fx_from_project_waits_for_each_fx_to_load(reaper, monkeypatch, tmp_path):
    f = tmp_path / "song.rpp"
    f.write_text(RPP, encoding="utf-8")
    monkeypatch.setattr(srv, "FX_LOAD_TIMEOUT", 45.0)
    run(srv.import_fx_from_project(str(f), 0, 1, 3))
    assert reaper.last_timeout == 45.0
    seen = []

    async def batch(*calls, timeout=None):
        seen.append(timeout)
        return {"ok": True, "results": [{"ok": True}] * len(calls)}

    monkeypatch.setattr(srv, "reaper_batch", batch)
    run(srv.import_fx_from_project(str(f), 0, -1, 3))
    assert seen == [90.0]


def test_peak_hold_and_clear(reaper):
    run(srv.get_track_peak_hold(3, 1))
    assert reaper.last == ("Track_GetPeakHoldDB", [3, 1])
    run(srv.clear_all_peak_indicators())
    assert reaper.last == ("ClearAllPeakIndicators", [])


def test_master_send(reaper):
    run(srv.get_track_master_send(2))
    assert reaper.last == ("GetMediaTrackInfo_Value", [2, "B_MAINSEND"])
    run(srv.set_track_master_send(2, False))
    assert reaper.last == ("SetMediaTrackInfo_Value", [2, "B_MAINSEND", 0])



def test_midi_item_tools_marshaling(reaper):
    run(srv.delete_midi_note(0, 1, 2))
    assert reaper.last == ("MIDI_DeleteNote", [0, 1, 2])
    run(srv.clear_midi_item(0, 1))
    assert reaper.last == ("ClearMIDIItem", [0, 1])
    run(srv.get_midi_item(0, 1))
    assert reaper.last == ("GetMIDIItemInfo", [0, 1])


def test_item_edit_tools_marshaling(reaper):
    run(srv.split_item(0, 1, 2.5))
    assert reaper.last == ("SplitMediaItem", [0, 1, 2.5])
    run(srv.duplicate_item(0, 1))
    assert reaper.last == ("DuplicateItem", [0, 1])


def test_envelope_tools_marshaling(reaper):
    run(srv.add_envelope_point(0, "Volume", 1.5, 0.7))
    assert reaper.last == ("InsertEnvelopePoint", [0, "Volume", 1.5, 0.7, 0, 0, False, False, None])
    run(srv.add_envelope_point(0, "Volume", 1.5, value_db=-6.0, shape=2))
    assert reaper.last == ("InsertEnvelopePoint", [0, "Volume", 1.5, None, 2, 0, False, False, -6.0])
    run(srv.get_envelope_point_count(0, "Volume"))
    assert reaper.last == ("CountEnvelopePoints", [0, "Volume"])
    run(srv.get_envelope_points(0, "Volume"))
    assert reaper.last == ("GetEnvelopePoints", [0, "Volume"])
    run(srv.delete_envelope_point(0, "Volume", 3))
    assert reaper.last == ("DeleteEnvelopePoint", [0, "Volume", 3])
    run(srv.clear_envelope(0, "Pan"))
    assert reaper.last == ("ClearEnvelope", [0, "Pan"])
    run(srv.arm_track_envelope(0, "Volume", True))
    assert reaper.last == ("SetEnvelopeArm", [0, "Volume", True])


def test_create_click_track_marshaling(reaper):
    run(srv.create_click_track())
    assert reaper.last == ("CreateClickTrack", [0.0, -1, "Click"])
    run(srv.create_click_track(4.0, 60.0, "Metronome"))
    assert reaper.last == ("CreateClickTrack", [4.0, 60.0, "Metronome"])


@pytest.mark.parametrize("kwargs", [{}, {"value": 0.5, "value_db": -6.0}])
def test_add_envelope_point_takes_exactly_one_of_value_or_value_db(reaper, kwargs):
    out = run(srv.add_envelope_point(0, "Volume", 1.0, **kwargs))
    assert out["ok"] is False
    assert "value_db" in out["error"]
    assert reaper.calls == []


def test_undo_state_and_time_signature(reaper):
    run(srv.get_undo_state())
    assert reaper.last == ("GetUndoState", [])
    run(srv.set_time_signature(6, 8))
    assert reaper.last == ("SetTimeSignature", [6, 8])


def test_render_project_none_becomes_sentinels(reaper):
    reaper.response = {"ok": True, "silent": False}
    run(srv.render_project("C:/tmp/out.wav"))
    assert reaper.last == ("RenderProject", ["C:/tmp/out.wav", -1, -1, 0, False, False, -60, MP3])
    run(srv.render_project("C:/tmp/out.wav", 1.0, 3.0, 0.5, overwrite=True))
    assert reaper.last == ("RenderProject", ["C:/tmp/out.wav", 1.0, 3.0, 0.5, True, False, -60, MP3])
    run(srv.render_project("C:/tmp/out.wav", skip_postprocessing=True))
    assert reaper.last == ("RenderProject", ["C:/tmp/out.wav", -1, -1, 0, False, True, -60, MP3])


def test_render_project_with_only_an_end_starts_at_zero(reaper):
    reaper.response = {"ok": True, "silent": False}
    run(srv.render_project("C:/tmp/out.wav", end_time=8.0, tail_seconds=1.5, delay_seconds=0))
    assert reaper.calls == [("RenderProject", ["C:/tmp/out.wav", 0.0, 8.0, 1.5, False, False, -60, MP3])]


def test_render_project_with_only_a_start_ends_at_the_project_length(reaper):
    reaper.response = {"ok": True, "ret": 42.0, "silent": False}
    run(srv.render_project("C:/tmp/out.wav", start_time=3.0, tail_seconds=1.5, delay_seconds=0))
    assert reaper.calls == [
        ("GetProjectLength", [0]),
        ("RenderProject", ["C:/tmp/out.wav", 3.0, 42.0, 1.5, False, False, -60, MP3]),
    ]


class RenderBridge:
    def __init__(self, settings=0, delay=0.0, render=None, bridge=None, regions=None):
        self.events = []
        self.regions = regions if regions is not None else {"ok": True, "regions": [
            {"index": 1, "start": 2.0, "end": 6.0, "name": "Intro"},
            {"index": 2, "start": 12.0, "end": 14.5, "name": "Chorus"},
        ]}
        self.project = {"RENDER_SETTINGS": settings, "RENDER_DELAY": delay}
        self.render = render or {"ok": True, "ret": True, "silent": False, "peak_dbfs": -12.0}
        self.bridge = bridge or {"ok": True, "version": "1.9.5",
                                 "path": r"C:\Users\u\AppData\Roaming\REAPER/Scripts/reaper_mcp_bridge.lua"}

    async def call(self, func, *args, timeout=None):
        self.events.append((func, list(args)))
        if func == "GetSetProjectInfo":
            return {"ok": True, "ret": self.project[args[1]]}
        if func == "GetBridgeVersion":
            return dict(self.bridge)
        if func == "GetProjectRegions":
            return dict(self.regions)
        return dict(self.render)

    async def sleep(self, seconds):
        self.events.append(("sleep", seconds))


@pytest.fixture
def render_bridge(monkeypatch):
    def _make(**kwargs):
        bridge = RenderBridge(**kwargs)
        monkeypatch.setattr(srv, "reaper_call", bridge.call)
        monkeypatch.setattr(srv.asyncio, "sleep", bridge.sleep)
        return bridge
    return _make


def rendered(bridge):
    return [e for e in bridge.events if e[0] != "GetSetProjectInfo"]


def test_render_waits_for_the_projects_render_delay_before_rendering(render_bridge):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START | 2048, delay=2.5)
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert rendered(bridge) == [("sleep", 2.5),
                                ("RenderProject", ["C:/tmp/out.wav", -1, -1, 0, False, False, -60, MP3])]
    assert out["delay_seconds"] == 2.5


def test_render_ignores_a_delay_value_the_project_has_switched_off(render_bridge):
    bridge = render_bridge(settings=2048, delay=7.0)
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert rendered(bridge) == [("RenderProject", ["C:/tmp/out.wav", -1, -1, 0, False, False, -60, MP3])]
    assert out["delay_seconds"] == 0


@pytest.mark.parametrize("project_delay", [0.0, -30.0])
def test_render_with_the_delay_switched_on_at_zero_or_less_does_not_wait(render_bridge, project_delay):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START, delay=project_delay)
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert [e[0] for e in rendered(bridge)] == ["RenderProject"]
    assert out["delay_seconds"] == 0


def test_render_reads_the_delay_only_when_the_project_switches_it_on(render_bridge):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START, delay=1.0)
    run(srv.render_project("C:/tmp/out.wav"))
    reads = [e for e in bridge.events if e[0] == "GetSetProjectInfo"]
    assert reads == [("GetSetProjectInfo", [0, "RENDER_SETTINGS", 0, False]),
                     ("GetSetProjectInfo", [0, "RENDER_DELAY", 0, False])]

    bridge = render_bridge(settings=2048, delay=1.0)
    run(srv.render_project("C:/tmp/out.wav"))
    reads = [e for e in bridge.events if e[0] == "GetSetProjectInfo"]
    assert reads == [("GetSetProjectInfo", [0, "RENDER_SETTINGS", 0, False])]


@pytest.mark.parametrize("asked, project_delay", [(3.0, 0.0), (0, 9.0), (0.5, 9.0)])
def test_an_explicit_delay_replaces_the_projects_and_skips_reading_it(render_bridge, asked, project_delay):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START, delay=project_delay)
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=asked))
    waits = [e[1] for e in bridge.events if e[0] == "sleep"]
    assert waits == ([asked] if asked else [])
    assert not [e for e in bridge.events if e[0] == "GetSetProjectInfo"]
    assert out["delay_seconds"] == asked


@pytest.mark.parametrize("bad", [-1, -0.001, float("nan"), float("inf")])
def test_render_refuses_a_delay_that_is_not_a_wait(render_bridge, bad):
    bridge = render_bridge()
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=bad))
    assert out["ok"] is False
    assert "delay_seconds" in out["error"]
    assert bridge.events == []


@pytest.mark.parametrize("failing", ["RENDER_SETTINGS", "RENDER_DELAY"])
def test_render_does_not_render_when_the_delay_setting_cannot_be_read(render_bridge, monkeypatch, failing):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START, delay=2.0)
    failure = {"ok": False, "error": "GetSetProjectInfo timed out after 5s", "hint": "the bridge's own hint"}
    answer = bridge.call

    async def call(func, *args, timeout=None):
        if func == "GetSetProjectInfo" and args[1] == failing:
            bridge.events.append((func, list(args)))
            return dict(failure)
        return await answer(func, *args, timeout=timeout)

    monkeypatch.setattr(srv, "reaper_call", call)
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert out == failure
    assert rendered(bridge) == []


def test_a_silent_render_says_to_try_delay_seconds(render_bridge):
    render_bridge(render={"ok": True, "ret": True, "silent": True})
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert out["silent"] is True
    assert "delay_seconds" in out["note"]
    assert "even after" not in out["note"]


def test_a_render_still_silent_after_a_wait_says_how_long_it_waited(render_bridge):
    render_bridge(render={"ok": True, "ret": True, "silent": True})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=4))
    assert "even after waiting 4 s" in out["note"]
    assert "longer delay_seconds" in out["note"]


def test_a_render_with_sound_carries_no_note(render_bridge):
    render_bridge()
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert out["peak_dbfs"] == -12.0
    assert "note" not in out


def test_a_render_with_sound_from_the_first_sample_carries_no_note(render_bridge):
    render_bridge(render={"ok": True, "silent": False, "peak_dbfs": -12.0, "sound_starts_s": 0})
    out = run(srv.render_project("C:/tmp/out.wav"))
    assert out["sound_starts_s"] == 0
    assert "note" not in out


@pytest.mark.parametrize("silent", [True, False])
def test_render_says_which_files_reaper_could_not_find(render_bridge, silent):
    render_bridge(render={"ok": True, "ret": True, "silent": silent, "missing_files": ["/a.wav", "/b.wav"]})
    out = run(srv.render_project("/tmp/x.wav"))
    assert out["missing_files"] == ["/a.wav", "/b.wav"]
    assert "could not find 2" in out["note"]


def test_the_sound_threshold_is_passed_to_the_bridge(render_bridge):
    bridge = render_bridge()
    run(srv.render_project("C:/tmp/out.wav", delay_seconds=0, sound_threshold_db=-45.5))
    assert rendered(bridge) == [("RenderProject", ["C:/tmp/out.wav", -1, -1, 0, False, False, -45.5, MP3])]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_render_refuses_a_threshold_that_is_not_a_level(render_bridge, bad):
    bridge = render_bridge()
    out = run(srv.render_project("C:/tmp/out.wav", sound_threshold_db=bad))
    assert out["ok"] is False
    assert "sound_threshold_db" in out["error"]
    assert bridge.events == []


@pytest.mark.parametrize("delay", [0, 3])
def test_a_render_that_starts_later_reports_when_but_carries_no_note(render_bridge, delay):
    render_bridge(render={"ok": True, "silent": False, "peak_dbfs": -12.0, "sound_starts_s": 2.5})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=delay))
    assert out["sound_starts_s"] == 2.5
    assert "note" not in out


def test_a_render_that_never_rises_above_the_threshold_says_so(render_bridge):
    render_bridge(render={"ok": True, "silent": False, "peak_dbfs": -80.0, "sound_starts_s": None})
    out = run(srv.render_project("C:/tmp/out.wav", sound_threshold_db=-50))
    assert out["sound_starts_s"] is None
    assert out["note"].startswith("Nothing in the rendered file rises above -50 dBFS. ")
    assert "render again with delay_seconds" in out["note"]


def test_a_quiet_render_after_a_wait_says_how_long_it_waited(render_bridge):
    render_bridge(render={"ok": True, "silent": False, "peak_dbfs": -80.0, "sound_starts_s": None})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=3))
    assert out["note"].startswith("Nothing in the rendered file rises above -60 dBFS even after waiting 3 s. ")
    assert "longer delay_seconds" in out["note"]


UNMEASURED = {"ok": True, "ret": True, "output": "C:/tmp/out.wav", "targets": "C:/tmp/out.wav", "processing": {}}


def test_a_render_by_an_older_bridge_says_how_to_get_it_measured(render_bridge):
    bridge = render_bridge(render=UNMEASURED, bridge={
        "ok": True, "version": "1.9.4",
        "path": r"C:\Users\u\AppData\Roaming\REAPER/Scripts/reaper_mcp_bridge.lua"})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=0))
    assert out["ok"] is True
    assert out["note"] == (
        "REAPER is running bridge script 1.9.4, which renders but does not measure the file. "
        "Bridge 1.9.5 reports the file's peak level and when its sound starts. "
        f"Run `uvx twelvetake-reaper-mcp@{srv.__version__} --install-bridge`, or "
        "`twelvetake-reaper-mcp --install-bridge` for a pip install, then render again.")
    assert [e[0] for e in bridge.events] == ["RenderProject", "GetBridgeVersion"]


def test_an_older_bridge_from_reapack_is_told_to_synchronize(render_bridge):
    render_bridge(render=UNMEASURED, bridge={
        "ok": True, "version": "1.8.0",
        "path": "/home/u/.config/REAPER/Scripts/TwelveTake REAPER MCP/TwelveTake/reaper_mcp_bridge.lua"})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=0))
    assert out["note"] == (
        "REAPER is running bridge script 1.8.0 from ReaPack, which renders but does not measure the "
        "file. Bridge 1.9.5 reports the file's peak level and when its sound starts. In REAPER, "
        "synchronize your packages (Extensions > ReaPack > Synchronize packages), then render again.")


@pytest.mark.parametrize("bridge", [
    {"ok": True, "version": "1.9.5", "path": "C:/REAPER/Scripts/reaper_mcp_bridge.lua"},
    {"ok": True, "version": "1.10.0", "path": "C:/REAPER/Scripts/reaper_mcp_bridge.lua"},
    {"ok": False, "error": "GetBridgeVersion timed out after 5s"},
    {"ok": True},
])
def test_an_unmeasured_render_from_a_current_or_unknown_bridge_carries_no_note(render_bridge, bridge):
    render_bridge(render=UNMEASURED, bridge=bridge)
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=0))
    assert out["ok"] is True
    assert "note" not in out


def test_a_measured_render_does_not_ask_the_bridge_its_version(render_bridge):
    bridge = render_bridge(render={"ok": True, "silent": True}, bridge={"ok": True, "version": "1.9.4"})
    out = run(srv.render_project("C:/tmp/out.wav", delay_seconds=0))
    assert "GetBridgeVersion" not in [e[0] for e in bridge.events]
    assert out["note"].startswith("The rendered file is silent.")


def test_a_failed_render_is_returned_as_the_bridge_sent_it(render_bridge):
    failure = {"ok": False, "error": "Render target already exists: C:/tmp/out.wav"}
    render_bridge(render=failure)
    assert run(srv.render_project("C:/tmp/out.wav")) == failure


def test_render_project_reports_a_failed_length_lookup_and_does_not_render(reaper):
    reaper.response = {"ok": False, "error": "GetProjectLength timed out after 5s"}
    result = run(srv.render_project("C:/tmp/out.wav", start_time=3.0))
    assert result == {"ok": False, "error": "GetProjectLength timed out after 5s"}
    assert [func for func, _ in reaper.calls] == ["GetProjectLength"]


@pytest.mark.parametrize("start, end", [(4.0, 2.0), (4.0, 4.0), (None, 0.0), (None, -1.0)])
def test_render_project_refuses_an_end_at_or_before_the_start_without_calling_reaper(reaper, start, end):
    result = run(srv.render_project("C:/tmp/out.wav", start_time=start, end_time=end))
    assert result["ok"] is False
    assert "end_time" in result["error"]
    assert reaper.calls == []


@pytest.mark.parametrize("name", ["save_fx_preset"])
def test_a_tool_that_always_fails_says_so_in_its_description(name):
    tool = {t.name: t for t in srv.mcp._tool_manager.list_tools()}[name]
    assert "always returns an error" in " ".join(tool.description.split())


def test_render_region_renders_the_regions_start_to_its_end(render_bridge):
    bridge = render_bridge()
    out = run(srv.render_region(2, "C:/tmp/r.wav"))
    assert [e for e in bridge.events if e[0] in ("GetProjectRegions", "RenderProject")] == [
        ("GetProjectRegions", []),
        ("RenderProject", ["C:/tmp/r.wav", 12.0, 14.5, 0, False, False, -60, MP3]),
    ]
    assert out["ok"] is True
    assert out["region"] == {"index": 2, "name": "Chorus", "start": 12.0, "end": 14.5}


def test_render_region_passes_render_projects_options(render_bridge):
    bridge = render_bridge(settings=srv.RENDER_DELAY_START, delay=3.0)
    run(srv.render_region(1, "C:/tmp/r.wav", tail_seconds=1.5, overwrite=True,
                          skip_postprocessing=True, delay_seconds=0, sound_threshold_db=-50))
    assert rendered(bridge)[-1] == ("RenderProject", ["C:/tmp/r.wav", 2.0, 6.0, 1.5, True, True, -50, MP3])
    assert ("sleep", 3.0) not in bridge.events


def test_render_region_keeps_render_projects_notes(render_bridge):
    render_bridge(render={"ok": True, "ret": True, "silent": True})
    out = run(srv.render_region(1, "C:/tmp/r.wav", delay_seconds=0))
    assert out["region"]["name"] == "Intro"
    assert out["note"].startswith("The rendered file is silent.")


def test_render_region_names_a_missing_region_and_renders_nothing(render_bridge):
    bridge = render_bridge()
    out = run(srv.render_region(9, "C:/tmp/r.wav"))
    assert out == {"ok": False, "error": "No region numbered 9"}
    assert [e[0] for e in bridge.events] == ["GetProjectRegions"]


def test_render_region_passes_on_a_failed_region_read(render_bridge):
    bridge = render_bridge(regions={"ok": False, "error": "Bridge error: boom"})
    assert run(srv.render_region(1, "C:/tmp/r.wav")) == {"ok": False, "error": "Bridge error: boom"}
    assert [e[0] for e in bridge.events] == ["GetProjectRegions"]


def test_render_region_refuses_a_bad_option_before_rendering(render_bridge):
    bridge = render_bridge()
    out = run(srv.render_region(1, "C:/tmp/r.wav", delay_seconds=-1))
    assert out["ok"] is False and "delay_seconds" in out["error"]
    assert "RenderProject" not in [e[0] for e in bridge.events]


def test_insert_audio_file_sends_track_and_position(reaper):
    """It used to call InsertMedia(file, mode), which takes TWO arguments.

    track_index and position fell off the end and were never sent, so the file landed
    on whatever track was selected, at the edit cursor, and the tool returned ok.
    """
    run(srv.insert_audio_file(2, "C:/audio/kick.wav", 1.5))
    assert reaper.last == ("InsertAudioFile", [2, "C:/audio/kick.wav", 1.5])


def test_insert_audio_file_rejects_a_negative_track(reaper):
    result = run(srv.insert_audio_file(-1, "C:/audio/kick.wav", 0.0))
    assert result["ok"] is False
    assert "track_index" in result["error"]


def test_track_fx_get_list_calls_the_dedicated_handler(reaper):
    """It used to call GetTrackInfo, whose payload has fx_names and no index/enabled.

    From @SNChicago's PR #9. This pins the Python side only; the response shape itself
    is pinned in tests/test_bridge_encoder.py, which runs the real Lua.
    """
    run(srv.track_fx_get_list(0))
    assert reaper.last == ("GetTrackFXList", [0])


def test_track_fx_get_list_passes_master_through_unmodified(reaper):
    """-1 must survive the Python layer; master resolution itself happens in Lua.

    Cheap guard against someone later adding _validate_indices here, which rejects
    negatives and would break the master case for every FX read.
    """
    run(srv.track_fx_get_list(-1))
    assert reaper.last == ("GetTrackFXList", [-1])


def test_create_project_takes_no_name(reaper):
    import inspect
    assert "name" not in inspect.signature(srv.create_project).parameters


def test_create_project_makes_exactly_one_call_and_never_saves(reaper):
    """The old body fired a stray Main_SaveProject, which is a plain Ctrl+S.

    Asserting the FULL call list is what makes this test able to fail: asserting only
    that Main_OnCommand was sent passes identically before and after the fix, because
    the old body sent that first too.
    """
    run(srv.create_project())
    assert reaper.calls == [("Main_OnCommand", [40023, 0])]


def test_create_bus_names_the_bus_with_correct_arity(reaper):
    """The bridge reads args[1] as the track, so a leading 0 shifted every argument.

    setnewvalue then received the NAME, which coerces to false, making the call a read:
    the bus was never named and the tool reported success anyway. `ret` is deliberately
    non-zero here so a correct call is distinguishable from the buggy one.
    """
    reaper.response = {"ok": True, "ret": 3}
    run(srv.create_bus("Drum Bus", [0, 1]))
    renames = [c for c in reaper.calls if c[0] == "GetSetMediaTrackInfo_String"]
    assert renames, "create_bus never attempted to name the bus"
    assert renames[0] == ("GetSetMediaTrackInfo_String", [3, "P_NAME", "Drum Bus", True])


def test_add_parallel_compression_names_the_bus_with_correct_arity(reaper):
    reaper.response = {"ok": True, "ret": 3}
    run(srv.add_parallel_compression(0))
    renames = [c for c in reaper.calls if c[0] == "GetSetMediaTrackInfo_String"]
    assert renames, "add_parallel_compression never attempted to name the bus"
    assert renames[0] == ("GetSetMediaTrackInfo_String", [3, "P_NAME", "Parallel Comp Bus", True])


def test_the_mastering_chain_starts_every_plugin_at_factory_settings(reaper):
    reaper.response = {"ok": True, "ret": 0}
    out = run(srv.add_mastering_chain())
    assert out["ok"] is True
    assert [c for c in reaper.calls if c[0] == "TrackFX_AddByName"] == [
        ("TrackFX_AddByName", [-1, name, False, -1, True]) for name in ("ReaEQ", "ReaComp", "ReaEQ", "ReaLimit")]


def test_the_mastering_chain_reports_a_bridge_failure(reaper):
    reaper.response = {"ok": False, "error": "REAPER is not running"}
    assert run(srv.add_mastering_chain()) == {"ok": False, "error": "REAPER is not running"}


def test_parallel_compression_starts_the_compressor_at_factory_settings(reaper):
    reaper.response = {"ok": True, "ret": 3}
    run(srv.add_parallel_compression(0))
    assert ("TrackFX_AddByName", [3, "ReaComp", False, -1, True]) in reaper.calls


@pytest.mark.parametrize("tool, name", [(srv.add_eq, "ReaEQ"), (srv.add_compressor, "ReaComp"),
                                        (srv.add_limiter, "ReaLimit")])
def test_the_single_plugin_tools_start_at_factory_settings(reaper, tool, name):
    run(tool(0))
    assert reaper.last == ("TrackFX_AddByName", [0, name, False, -1, True])


@pytest.mark.parametrize("tool, args", [(srv.add_eq, (0,)), (srv.add_compressor, (0,)), (srv.add_limiter, (0,)),
                                        (srv.track_fx_add_by_name, (0, "ReaEQ")),
                                        (srv.take_fx_add_by_name, (0, 0, 0, "ReaEQ"))])
def test_the_add_tools_answer_with_the_plugins_fx_index(reaper, tool, args):
    reaper.response = {"ok": True, "ret": 4}
    out = run(tool(*args))
    assert out["ok"] is True and out["fx_index"] == 4


@pytest.mark.parametrize("tool, args", [(srv.add_eq, (0,)), (srv.track_fx_add_by_name, (0, "No Such Amp")),
                                        (srv.take_fx_add_by_name, (0, 0, 0, "No Such Amp"))])
def test_a_plugin_reaper_could_not_find_is_a_failure(reaper, tool, args):
    reaper.response = {"ok": True, "ret": -1}
    out = run(tool(*args))
    assert out["ok"] is False and "fx_index" not in out
    assert "list_installed_fx" in out["error"]


def test_the_mastering_chain_lists_each_plugins_fx_index(monkeypatch):
    indices = iter([0, 1, 2, 3])

    async def fake(func, *args, timeout=None):
        return {"ok": True, "ret": next(indices)}

    monkeypatch.setattr(srv, "reaper_call", fake)
    out = run(srv.add_mastering_chain())
    assert out["fx_indices"] == [0, 1, 2, 3]
    assert "-1 dB" in out["note"] and "-0.3" not in out["note"]


def test_the_mastering_chain_stops_at_a_plugin_reaper_could_not_find(reaper):
    reaper.response = {"ok": True, "ret": -1}
    out = run(srv.add_mastering_chain())
    assert out["ok"] is False and "ReaEQ" in out["error"]


def test_create_bus_reports_a_failed_rename_instead_of_claiming_success(monkeypatch, batch_through):
    async def fake(func, *args):
        if func == "GetSetMediaTrackInfo_String":
            return {"ok": False, "error": "Track not found"}
        return {"ok": True, "ret": 3}

    monkeypatch.setattr(srv, "reaper_call", fake)
    monkeypatch.setattr(srv, "reaper_batch", batch_through(fake))
    result = run(srv.create_bus("Drum Bus", [0]))
    assert result["ok"] is False
    assert "naming it failed" in result["error"]
    assert result["bus_track_index"] == 3


def test_add_parallel_compression_reports_a_failed_rename(monkeypatch, batch_through):
    async def fake(func, *args):
        if func == "GetSetMediaTrackInfo_String":
            return {"ok": False, "error": "Track not found"}
        return {"ok": True, "ret": 3}

    monkeypatch.setattr(srv, "reaper_call", fake)
    monkeypatch.setattr(srv, "reaper_batch", batch_through(fake))
    result = run(srv.add_parallel_compression(0))
    assert result["ok"] is False
    assert "naming it failed" in result["error"]
    assert result["bus_track_index"] == 3


def test_fx_preset_tools_marshaling(reaper):
    run(srv.get_fx_presets(0, 1))
    assert reaper.last == ("TrackFX_GetPresetList", [0, 1])
    run(srv.save_fx_preset(0, 1, "My Preset"))
    assert reaper.last == ("TrackFX_SavePreset", [0, 1, "My Preset"])


@pytest.mark.parametrize("tool, args", [
    (srv.track_fx_add_by_name, (0, "Helix")),
    (srv.take_fx_add_by_name, (0, 0, 0, "Helix")),
])
def test_adding_a_plugin_waits_for_it_to_load(reaper, tool, args):
    run(tool(*args))
    assert reaper.last_timeout == max(srv.FILE_TIMEOUT, srv.FX_LOAD_TIMEOUT)


def test_copying_a_plugin_waits_for_it_to_load(reaper):
    reaper.response = {"ok": True, "ret": 2}
    run(srv.track_fx_copy_to_track(0, 0, 1))
    assert reaper.last[0] == "TrackFX_CopyToTrack"
    assert reaper.last_timeout == max(srv.FILE_TIMEOUT, srv.FX_LOAD_TIMEOUT)


def _slow_loader(monkeypatch, count_after):
    counts = iter([{"ok": True, "ret": 2}, {"ok": True, "ret": count_after}])
    calls, timeouts = [], []

    async def fake(func, *args, timeout=None):
        calls.append(func)
        timeouts.append(timeout)
        if func.endswith("_GetCount"):
            return next(counts)
        return {"ok": False, "error": f"{func} timed out after 60s"}

    monkeypatch.setattr(srv, "reaper_call", fake)
    _slow_loader.timeouts = timeouts
    return calls


def test_a_plugin_that_loads_after_the_wait_is_reported_as_added(monkeypatch):
    calls = _slow_loader(monkeypatch, count_after=3)
    res = run(srv.track_fx_add_by_name(4, "Helix"))
    assert _slow_loader.timeouts[-1] == srv.RENDER_TIMEOUT
    assert res["ok"] is True and res["ret"] == 2
    assert "REAPER_FX_LOAD_TIMEOUT" in res["note"]
    assert calls == ["TrackFX_GetCount", "TrackFX_AddByName", "TrackFX_GetCount"]


def test_a_plugin_inserted_at_a_position_reports_that_position(monkeypatch):
    _slow_loader(monkeypatch, count_after=3)
    res = run(srv.track_fx_add_by_name(4, "Helix", position=0))
    assert res["ok"] is True and res["ret"] == 0


def test_a_plugin_that_never_arrived_still_reports_the_timeout(monkeypatch):
    _slow_loader(monkeypatch, count_after=2)
    res = run(srv.take_fx_add_by_name(0, 0, 0, "Helix"))
    assert res["ok"] is False and "timed out" in res["error"]


def _channel_track(monkeypatch, keeps=None):
    state = {"I_NCHAN": 2}
    calls = []

    async def fake(func, *args, timeout=None):
        calls.append((func, args))
        if func == "SetMediaTrackInfo_Value":
            state["I_NCHAN"] = keeps if keeps is not None else args[2]
            return {"ok": True}
        return {"ok": True, "ret": float(state["I_NCHAN"])}

    monkeypatch.setattr(srv, "reaper_call", fake)
    return calls


def test_a_track_is_given_the_channels_asked_for(monkeypatch):
    calls = _channel_track(monkeypatch)
    assert run(srv.set_track_channels(3, 32)) == {"ok": True, "channels": 32}
    assert calls[0] == ("SetMediaTrackInfo_Value", (3, "I_NCHAN", 32))


@pytest.mark.parametrize("channels", [0, 1, 3, 31, -2])
def test_an_odd_or_too_small_channel_count_is_refused_before_reaper(monkeypatch, channels):
    calls = _channel_track(monkeypatch)
    out = run(srv.set_track_channels(0, channels))
    assert out["ok"] is False and "even number" in out["error"]
    assert calls == []


def test_a_channel_count_reaper_did_not_keep_is_reported(monkeypatch):
    _channel_track(monkeypatch, keeps=128)
    out = run(srv.set_track_channels(0, 256))
    assert out == {"ok": False, "error": "REAPER kept the track at 128 channels instead of 256", "channels": 128}


def test_reverse_reverb_leaves_what_follows_the_song_to_the_bridge(reaper):
    run(srv.add_reverse_reverb(2, [19.0, 72.2]))
    func, args = reaper.last
    s = args[0]
    assert func == "AddReverseReverb"
    assert s["track_index"] == 2 and s["words"] == [19.0, 72.2]
    assert not {"lead_in_s", "length_s", "room_size", "threshold_db", "fade_in_s", "handoff", "folder"} & set(s)
    assert (s["phrase_s"], s["level_db"], s["opening_db"]) == (0.25, -2.5, -4.0)
    assert s["handoff_shape"] == srv.REVERSE_REVERB_HANDOFF
    assert s["audible_db"] == srv.MEASURE_AUDIBLE_DB
    assert reaper.last_timeout == srv.RENDER_TIMEOUT


def test_reverse_reverb_passes_settings_and_folder(reaper):
    run(srv.add_reverse_reverb(0, [10.0], lead_in_s=2.0, handoff=[[0, -3], [1, None]], output_folder="D:/rr"))
    s = reaper.last[1][0]
    assert s["lead_in_s"] == 2.0 and s["handoff"] == [[0, -3], [1, None]] and s["folder"] == "D:/rr"
    assert "handoff_shape" not in s


def test_oversampling_is_read_for_the_plugin_it_belongs_to():
    assert [fx["oversampling"] for fx in srv.parse_rpp_fx(RPP)[1]["fx"]] == [0, 2]
    assert "OVERSAMPLE" not in srv.parse_rpp_fx(RPP)[1]["fx"][1]["block"]


def test_the_mp3_format_is_reapers_own_constant_bit_rate_setting():
    assert srv.mp3_render_format(320) == "bDNwbUABAAABAAAACgAAAP////8EAAAAQAEAAAAAAAA="


@pytest.mark.parametrize("args, fragment", [((0, []), "at least one time"), ((-1, [3.0]), "track_index")])
def test_reverse_reverb_refuses_before_reaching_reaper(reaper, args, fragment):
    out = run(srv.add_reverse_reverb(*args))
    assert out["ok"] is False and fragment in out["error"]
    assert reaper.calls == []
