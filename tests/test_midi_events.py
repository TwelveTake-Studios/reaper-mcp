import asyncio

import pytest

import reaper_mcp_server as srv


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def calls(monkeypatch):
    seen = []

    async def fake(func, *args, timeout=None):
        seen.append((func, args, srv.undo_label.get()))
        return {"ok": True}

    monkeypatch.setattr(srv, "reaper_call", fake)
    return seen


BAD = [
    (lambda: srv.add_midi_cc(0, 0, 1, 200, 0), "value must be a whole number from 0 to 127 (got 200)"),
    (lambda: srv.add_midi_cc(0, 0, 128, 1, 0), "cc must be"),
    (lambda: srv.add_midi_cc(0, 0, 1, 1, -1), "beat must be 0 or later"),
    (lambda: srv.add_midi_cc(0, 0, 1, 1, float("nan")), "beat must be 0 or later"),
    (lambda: srv.add_midi_cc(0, 0, 1, 1, 0, channel=16), "channel must be"),
    (lambda: srv.add_midi_cc(0, 0, 1, 1, 0, shape="curvy"), "shape must be one of"),
    (lambda: srv.add_midi_cc(-1, 0, 1, 1, 0), "must be >= 0"),
    (lambda: srv.add_midi_cc_ramp(0, 0, 1, 0, 127, 4, 4), "end_beat must be later"),
    (lambda: srv.add_midi_cc_ramp(0, 0, 1, 0, 127, 0, 4, shape="bezier", tension=2), "tension must be"),
    (lambda: srv.add_pitch_bend(0, 0, 3, 0), "semitones must be from -2 to 2 (got 3)"),
    (lambda: srv.add_pitch_bend(0, 0, 0, 0, bend_range=0), "bend_range must be more than 0"),
    (lambda: srv.add_program_change(0, 0, 128), "program must be"),
    (lambda: srv.add_program_change(0, 0, 1, bank_msb=200), "bank_msb must be"),
    (lambda: srv.add_aftertouch(0, 0, 10, 0, pitch=200), "pitch must be"),
    (lambda: srv.get_midi_events(0, 0, type="notes"), "type must be all or one of"),
    (lambda: srv.get_midi_events(0, 0, type="pitch_bend", cc=1), "cc only applies"),
    (lambda: srv.delete_midi_events(0, 0, "everything"), "type must be all or one of"),
    (lambda: srv.set_midi_event(0, 0, 0), "Nothing to change"),
]


@pytest.mark.parametrize("call, words", BAD, ids=[words for _, words in BAD])
def test_a_bad_value_never_reaches_reaper(calls, call, words):
    res = run(call())
    assert res["ok"] is False and words in res["error"]
    assert calls == []


@pytest.mark.parametrize("event, words", [
    ({"type": "cc", "cc": 1, "beat": 0}, "events[1]: cc needs value"),
    ({"type": "cc", "cc": 1, "value": 1, "beat": 0, "vale": 2}, "events[1]: unknown key for cc: vale"),
    ({"type": "note", "beat": 0}, "events[1]: type must be one of"),
    ({"type": "program_change", "program": 1, "beat": 0, "shape": "linear"}, "events[1]: a program change has no shape"),
    ("cc", "events[1]: must be an object"),
])
def test_one_bad_event_stops_the_whole_batch(calls, event, words):
    res = run(srv.add_midi_events_batch(0, 0, [{"type": "cc", "cc": 1, "value": 1, "beat": 0}, event]))
    assert res["ok"] is False and words in res["error"] and res["events_added"] == 0
    assert calls == []


def test_an_empty_batch_does_nothing(calls):
    assert run(srv.add_midi_events_batch(0, 0, []))["events_added"] == 0
    assert calls == []


def test_a_batch_is_one_call_under_one_undo_label(calls):
    run(srv.add_midi_events_batch(0, 0, [{"type": "cc", "cc": 64, "value": v, "beat": b}
                                         for b, v in enumerate([127, 0] * 16)]))
    assert len(calls) == 1
    assert calls[0][2] == "MCP: add midi events batch"
    assert len(calls[0][1][2]) == 32
