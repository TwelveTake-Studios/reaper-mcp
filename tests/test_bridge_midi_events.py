import asyncio
import json
import os
from pathlib import Path

import pytest

import reaper_mcp_server as srv

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

STUB = """
ext_state = {}
at_exit = {}
clock = 1000
seq = 0
refuse_insert_after = nil
take = {midi = true, cc = {}}
item = {take = take, position = 2, length = 10}
audio_item = {take = {midi = false, cc = {}}, position = 20, length = 1}
track = {media = {item, audio_item}}

local function sort(t)
    table.sort(t.cc, function(a, b)
        if a.ppq ~= b.ppq then return a.ppq < b.ppq end
        local pa, pb = a.status == 0xC0 and 1 or 0, b.status == 0xC0 and 1 or 0
        if pa ~= pb then return pa < pb end
        return a.seq < b.seq
    end)
end

function dump()
    local out = {}
    for _, e in ipairs(take.cc) do
        out[#out + 1] = string.format("%d:%X:%d:%d:%d:%d", e.ppq, e.status, e.chan, e.m2, e.m3, e.shape)
    end
    return table.concat(out, " ")
end

snapshots = {}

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
    GetTrack = function(_, i) if i == 0 then return track end end,
    GetTrackMediaItem = function(t, i) return t.media[i + 1] end,
    GetActiveTake = function(it) return it.take end,
    GetMediaItemTake_Item = function() return item end,
    TakeIsMIDI = function(t) return t.midi end,
    GetMediaItemInfo_Value = function(it, key) return key == "D_POSITION" and it.position or it.length end,
    MIDI_GetPPQPosFromProjQN = function(_, qn) return qn * 960 - 3840 end,
    MIDI_GetPPQPosFromProjTime = function(_, time) return time * 1920 - 3840 end,
    MIDI_GetProjQNFromPPQPos = function(_, ppq) return (ppq + 3840) / 960 end,
    MIDI_GetProjTimeFromPPQPos = function(_, ppq) return (ppq + 3840) / 1920 end,
    MIDI_CountEvts = function(t) return true, 0, #t.cc, 0 end,
    MIDI_DisableSort = function() end,
    MIDI_Sort = function(t) sort(t) end,
    MIDI_InsertCC = function(t, sel, mut, ppq, status, chan, m2, m3)
        if refuse_insert_after then
            if refuse_insert_after == 0 then return false end
            refuse_insert_after = refuse_insert_after - 1
        end
        seq = seq + 1
        t.cc[#t.cc + 1] = {ppq = ppq, status = status, chan = chan, m2 = m2 % 128, m3 = m3 % 128,
                           shape = 0, tension = 0, sel = sel, mut = mut, seq = seq}
        return true
    end,
    MIDI_GetCC = function(t, i)
        local e = t.cc[i + 1]
        if not e then return false end
        return true, e.sel, e.mut, e.ppq, e.status, e.chan, e.m2, e.m3
    end,
    MIDI_SetCC = function(t, i, sel, mut, ppq, status, chan, m2, m3)
        local e = t.cc[i + 1]
        if not e then return false end
        e.ppq, e.status, e.chan, e.m2, e.m3 = ppq, status, chan, m2, m3
        return true
    end,
    MIDI_DeleteCC = function(t, i)
        if not t.cc[i + 1] then return false end
        table.remove(t.cc, i + 1)
        return true
    end,
    MIDI_GetCCShape = function(t, i) local e = t.cc[i + 1]; return true, e.shape, e.tension end,
    MIDI_SetCCShape = function(t, i, shape, tension)
        t.cc[i + 1].shape, t.cc[i + 1].tension = shape, tension
        return true
    end,
    MIDI_GetAllEvts = function(t)
        local copy = {}
        for i, e in ipairs(t.cc) do
            copy[i] = {}
            for k, v in pairs(e) do copy[i][k] = v end
        end
        snapshots[#snapshots + 1] = copy
        return true, tostring(#snapshots)
    end,
    MIDI_SetAllEvts = function(t, key) t.cc = snapshots[tonumber(key)]; return true end,
}
"""


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def lua(tmp_path, monkeypatch):
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    mailbox = tmp_path / "Scripts" / "mcp_bridge_data"
    mailbox.mkdir(parents=True)
    runtime = lupa.LuaRuntime(unpack_returned_tuples=True)

    def list_dir(directory, index):
        if index < 0:
            return None
        names = sorted(os.listdir(mailbox))
        return names[index] if index < len(names) else None

    runtime.globals().list_dir = list_dir
    runtime.globals().RESOURCE = str(tmp_path).replace("\\", "/")
    runtime.execute(STUB)
    runtime.execute(BRIDGE.read_text(encoding="utf-8"))

    async def call(func, *args, timeout=None):
        (mailbox / "request_1.json").write_text(
            json.dumps({"func": func, "args": list(args), "id": "x"}), encoding="utf-8")
        runtime.globals().main()
        answer = mailbox / "response_1.json"
        response = json.loads(answer.read_text(encoding="utf-8"))
        answer.unlink()
        return response

    monkeypatch.setattr(srv, "reaper_call", call)
    return runtime


def stored(lua):
    return lua.globals().dump()


def test_a_cc_lands_at_its_beat_and_reads_back(lua):
    res = run(srv.add_midi_cc(0, 0, 64, 127, 1.5, channel=3))
    assert (res["ok"], res["events_added"], res["replaced"], res["past_item_end"]) == (True, 1, 0, 0)
    assert stored(lua) == "1440:B0:3:64:127:0"
    event = res["events"][0]
    assert event == {"index": 0, "type": "cc", "cc": 64, "value": 127, "beat": 1.5, "time": 2.75,
                     "channel": 3, "shape": "square", "selected": False, "muted": False}
    assert run(srv.get_midi_events(0, 0))["events"] == [event]


def test_the_same_spot_is_replaced_unless_asked_not_to(lua):
    run(srv.add_midi_cc(0, 0, 1, 10, 1))
    run(srv.add_midi_cc(0, 0, 1, 10, 1, channel=1))
    run(srv.add_midi_cc(0, 0, 2, 10, 1))
    assert run(srv.add_midi_cc(0, 0, 1, 20, 1))["replaced"] == 1
    assert sorted(stored(lua).split()) == ["960:B0:0:1:20:0", "960:B0:0:2:10:0", "960:B0:1:1:10:0"]
    assert run(srv.add_midi_cc(0, 0, 1, 30, 1, replace=False))["replaced"] == 0
    assert stored(lua).count("B0:0:1:") == 2


def test_a_ramp_is_two_events_and_clears_what_it_crosses(lua):
    for beat in (0, 1, 2, 3, 4, 5):
        run(srv.add_midi_cc(0, 0, 11, 99, beat))
    run(srv.add_midi_cc(0, 0, 7, 99, 2))
    res = run(srv.add_midi_cc_ramp(0, 0, 11, 0, 127, 1, 4))
    assert (res["events_added"], res["replaced"]) == (2, 4)
    assert stored(lua) == ("0:B0:0:11:99:0 960:B0:0:11:0:1 1920:B0:0:7:99:0 "
                           "3840:B0:0:11:127:0 4800:B0:0:11:99:0")
    assert [(e["value"], e["shape"]) for e in res["events"]] == [(0, "linear"), (127, "square")]


def test_a_bezier_ramp_keeps_its_tension(lua):
    res = run(srv.add_midi_cc_ramp(0, 0, 11, 0, 127, 0, 1, shape="bezier", tension=-0.5))
    assert (res["events"][0]["shape"], res["events"][0]["tension"]) == ("bezier", -0.5)
    assert "tension" not in res["events"][1]


@pytest.mark.parametrize("semitones, bend_range, m2, m3, read", [
    (0, 2, 0, 64, 0.0), (2, 2, 127, 127, 2.0), (-2, 2, 0, 0, -2.0),
    (1, 2, 0, 96, 1.0), (1, 12, 43, 69, 1.0), (-7, 12, 85, 26, -7.0),
])
def test_pitch_bend_maps_semitones_to_the_instruments_range(lua, semitones, bend_range, m2, m3, read):
    res = run(srv.add_pitch_bend(0, 0, semitones, 0, bend_range=bend_range))
    assert stored(lua) == f"0:E0:0:{m2}:{m3}:0"
    assert res["events"][0]["semitones"] == pytest.approx(read, abs=0.002)


def test_a_pitch_bend_ramp_joins_its_ends(lua):
    res = run(srv.add_pitch_bend_ramp(0, 0, -2, 0, 1, 2))
    assert stored(lua) == "960:E0:0:0:0:1 1920:E0:0:0:64:0"
    assert res["events_added"] == 2


def test_a_program_change_puts_its_bank_first(lua):
    res = run(srv.add_program_change(0, 0, 5, bank_msb=1, bank_lsb=2))
    assert stored(lua) == "0:B0:0:0:1:0 0:B0:0:32:2:0 0:C0:0:5:0:0"
    assert [e["type"] for e in res["events"]] == ["cc", "cc", "program_change"]
    assert "shape" not in res["events"][2]


def test_replacing_a_program_change_also_clears_the_old_bank(lua):
    run(srv.add_program_change(0, 0, 5, bank_msb=1, bank_lsb=2))
    assert run(srv.add_program_change(0, 0, 9))["replaced"] == 3
    assert stored(lua) == "0:C0:0:9:0:0"


def test_aftertouch_is_channel_pressure_or_one_note(lua):
    channel = run(srv.add_aftertouch(0, 0, 90, 1))["events"][0]
    note = run(srv.add_aftertouch(0, 0, 80, 1, pitch=60))["events"][0]
    assert sorted(stored(lua).split()) == ["960:A0:0:60:80:0", "960:D0:0:90:0:0"]
    assert (channel["pressure"], "pitch" in channel) == (90, False)
    assert (note["pressure"], note["pitch"]) == (80, 60)
    assert len(run(srv.get_midi_events(0, 0, type="aftertouch"))["events"]) == 2


def test_a_batch_writes_every_type_and_keeps_the_last_at_one_spot(lua):
    res = run(srv.add_midi_events_batch(0, 0, [
        {"type": "cc", "cc": 64, "value": 127, "beat": 0},
        {"type": "cc", "cc": 64, "value": 0, "beat": 1},
        {"type": "cc", "cc": 64, "value": 40, "beat": 1},
        {"type": "pitch_bend", "semitones": -1, "beat": 2, "shape": "linear"},
        {"type": "program_change", "program": 3, "bank_msb": 8, "beat": 0},
        {"type": "aftertouch", "pressure": 12, "beat": 3, "channel": 2},
    ]))
    assert res == {"ok": True, "events_added": 6, "replaced": 0, "past_item_end": 0, "id": "x"}
    assert sorted(stored(lua).split()) == sorted([
        "0:B0:0:64:127:0", "0:B0:0:0:8:0", "0:C0:0:3:0:0", "960:B0:0:64:40:0", "1920:E0:0:0:32:1",
        "2880:D0:2:12:0:0"])


def test_a_refused_write_leaves_the_item_as_it_was(lua):
    run(srv.add_midi_cc(0, 0, 1, 10, 0))
    before = stored(lua)
    lua.execute("refuse_insert_after = 1")
    res = run(srv.add_midi_events_batch(0, 0, [
        {"type": "cc", "cc": 1, "value": 5, "beat": 0}, {"type": "cc", "cc": 1, "value": 6, "beat": 1}]))
    assert res["ok"] is False and "left as it was" in res["error"]
    assert stored(lua) == before


def test_an_event_past_the_item_end_is_kept_and_counted(lua):
    assert run(srv.add_midi_cc(0, 0, 1, 10, 20))["past_item_end"] == 0
    assert run(srv.add_midi_cc(0, 0, 1, 10, 21))["past_item_end"] == 1
    assert stored(lua).count("B0") == 2


@pytest.fixture
def filled(lua):
    run(srv.add_midi_events_batch(0, 0, [
        {"type": "cc", "cc": 1, "value": 10, "beat": 0}, {"type": "cc", "cc": 1, "value": 20, "beat": 1 / 3},
        {"type": "cc", "cc": 64, "value": 127, "beat": 2, "channel": 5},
        {"type": "pitch_bend", "semitones": 1, "beat": 3}, {"type": "program_change", "program": 4, "beat": 4}]))
    return lua


@pytest.mark.parametrize("filters, beats", [
    ({}, [0, 1 / 3, 2, 3, 4]),
    ({"type": "cc"}, [0, 1 / 3, 2]),
    ({"cc": 1}, [0, 1 / 3]),
    ({"type": "cc", "channel": 5}, [2]),
    ({"start_beat": 1 / 3, "end_beat": 3}, [1 / 3, 2, 3]),
    ({"end_beat": 1 / 3}, [0, 1 / 3]),
    ({"type": "aftertouch"}, []),
])
def test_the_filters_pick_events(filled, filters, beats):
    res = run(srv.get_midi_events(0, 0, **filters))
    assert res["ok"] and [e["beat"] for e in res["events"]] == pytest.approx(beats, abs=1e-5)


def test_fields_trim_the_list(filled):
    res = run(srv.get_midi_events(0, 0, type="cc", fields=["beat", "value", "nope"]))
    assert res["events"][0] == {"beat": 0, "value": 10}
    assert res["fields_ignored"] == ["nope"]


def test_delete_takes_only_what_matches(filled):
    assert run(srv.delete_midi_events(0, 0, "cc", cc=1, start_beat=0.1))["events_deleted"] == 1
    assert run(srv.delete_midi_events(0, 0, "pitch_bend"))["events_deleted"] == 1
    assert [e["type"] for e in run(srv.get_midi_events(0, 0))["events"]] == ["cc", "cc", "program_change"]
    assert run(srv.delete_midi_events(0, 0, "all"))["events_deleted"] == 3
    assert stored(filled) == ""


def test_set_changes_only_what_is_passed(filled):
    res = run(srv.set_midi_event(0, 0, 1, value=77))
    assert res["events"][0]["value"] == 77 and res["events"][0]["beat"] == pytest.approx(1 / 3, abs=1e-5)
    res = run(srv.set_midi_event(0, 0, 3, value=-2, shape="fast_end"))
    assert (res["events"][0]["semitones"], res["events"][0]["shape"]) == (-2.0, "fast_end")
    res = run(srv.set_midi_event(0, 0, 4, value=9, channel=2))
    assert (res["events"][0]["program"], res["events"][0]["channel"]) == (9, 2)


def test_moving_an_event_onto_another_replaces_it(filled):
    res = run(srv.set_midi_event(0, 0, 0, beat=1 / 3))
    assert (res["replaced"], res["events"][0]["value"]) == (1, 10)
    assert len(run(srv.get_midi_events(0, 0, cc=1))["events"]) == 1


@pytest.mark.parametrize("index, edits, words", [
    (9, {"value": 1}, "No event at index 9"),
    (0, {"value": 128}, "0 to 127"),
    (0, {"value": 1.5}, "whole number"),
    (3, {"value": 3}, "bend_range"),
    (4, {"shape": "linear"}, "no shape"),
])
def test_a_bad_edit_changes_nothing(filled, index, edits, words):
    before = stored(filled)
    res = run(srv.set_midi_event(0, 0, index, **edits))
    assert res["ok"] is False and words in res["error"]
    assert stored(filled) == before


def test_an_old_reaper_without_curves_is_told_so(lua):
    lua.execute("reaper.MIDI_SetCCShape, reaper.MIDI_GetCCShape = nil, nil")
    res = run(srv.add_midi_cc_ramp(0, 0, 1, 0, 127, 0, 1))
    assert res["ok"] is False and "does not support CC curves" in res["error"]
    assert stored(lua) == ""
    assert run(srv.add_midi_cc(0, 0, 1, 5, 0))["ok"] is True


def test_an_audio_item_is_refused(lua):
    for call in (srv.add_midi_cc(0, 1, 1, 1, 0), srv.get_midi_events(0, 1),
                 srv.set_midi_event(0, 1, 0, value=1), srv.delete_midi_events(0, 1, "all")):
        assert "is not MIDI" in run(call)["error"]
