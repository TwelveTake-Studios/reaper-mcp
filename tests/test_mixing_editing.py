import asyncio
import math

import pytest

import reaper_mcp_server as srv


def run(coro):
    return asyncio.run(coro)


READS = ["get_track_sends", "get_fx_params", "list_installed_fx"]
WRITES = ["set_send", "set_fx_param", "glue_items", "reverse_items", "normalize_items", "set_item_rate",
          "render_item_fx", "remove_silence"]


@pytest.mark.parametrize("name", READS)
def test_reads_are_not_undo_steps(name):
    assert name not in srv.UNDO_STEP_TOOLS
    assert srv.mcp._tool_manager.get_tool(name).annotations.readOnlyHint is True


@pytest.mark.parametrize("name", WRITES)
def test_each_write_is_one_undo_step(name):
    assert name in srv.UNDO_STEP_TOOLS


def test_get_track_sends_accepts_the_master(reaper):
    run(srv.get_track_sends(-1))
    assert reaper.last == ("GetTrackSends", [-1])


def test_set_send_sends_only_the_given_settings(reaper):
    run(srv.set_send(1, 0, pan=-0.5, mute=True))
    assert reaper.last == ("SetSend", [1, 0, {"pan": -0.5, "mute": True}])


@pytest.mark.parametrize("kwargs, fragment", [
    ({}, "Nothing to change"),
    ({"mode": "pre-fader"}, "mode must be one of post-fader, pre-fx, post-fx"),
])
def test_set_send_refuses_before_reaching_reaper(reaper, kwargs, fragment):
    res = run(srv.set_send(0, 0, **kwargs))
    assert not res["ok"] and fragment in res["error"]
    assert reaper.calls == []


def test_track_fx_are_addressed_with_minus_one_for_the_item(reaper):
    run(srv.get_fx_params(2, 1))
    assert reaper.last == ("GetFXParams", [2, 1, -1, -1, "", 0, 100])


def test_an_item_fx_defaults_to_the_active_take(reaper):
    run(srv.set_fx_param(2, 0, "Threshold", "-6 dB", item_index=3))
    assert reaper.last == ("SetFXParam", [2, 0, 3, -1, "Threshold", "-6 dB"])


def test_set_fx_param_refuses_a_number_that_is_not_finite(reaper):
    res = run(srv.set_fx_param(0, 0, "Threshold", math.nan))
    assert not res["ok"] and reaper.calls == []


def test_list_installed_fx_passes_its_filters(reaper):
    run(srv.list_installed_fx("comp", "VST3"))
    assert reaper.last == ("ListInstalledFX", ["comp", "VST3"])


def test_glue_render_normalize_and_remove_silence_wait_as_long_as_a_render(reaper):
    run(srv.glue_items(0, [0, 1]))
    assert reaper.last_timeout == srv.RENDER_TIMEOUT
    run(srv.render_item_fx(0, [0]))
    assert reaper.last == ("RenderItemFX", [0, [0], False]) and reaper.last_timeout == srv.RENDER_TIMEOUT
    run(srv.normalize_items(0, [2]))
    assert reaper.last == ("NormalizeItems", [0, [2], "peak", -1.0, False, False])
    assert reaper.last_timeout == srv.RENDER_TIMEOUT
    run(srv.remove_silence(1))
    assert reaper.last == ("RemoveSilence", [1, -1, -40, 0.5, 0.1, 0.01, "none"])
    assert reaper.last_timeout == srv.RENDER_TIMEOUT


@pytest.mark.parametrize("call, fragment", [
    (lambda: srv.normalize_items(0, [0], target="loud"), "target must be one of"),
    (lambda: srv.normalize_items(0, [0], level_db=math.inf), "level_db must be a number"),
    (lambda: srv.remove_silence(0, ripple="everything"), "ripple must be one of"),
    (lambda: srv.remove_silence(0, padding_s=-0.1), "padding_s must be 0 or more"),
    (lambda: srv.remove_silence(0, min_length_s=0.01), "min_length_s must be at least"),
    (lambda: srv.set_item_rate(0, 0), "Nothing to change"),
])
def test_item_tools_refuse_before_reaching_reaper(reaper, call, fragment):
    res = run(call())
    assert not res["ok"] and fragment in res["error"]
    assert reaper.calls == []


def test_set_item_rate_sends_keep_length_with_the_settings(reaper):
    run(srv.set_item_rate(0, 1, rate=0.5))
    assert reaper.last == ("SetItemRate", [0, 1, {"rate": 0.5, "keep_length": False}])


def test_split_item_at_several_positions(reaper):
    run(srv.split_item(0, 0, positions=[2.0, 1.0]))
    assert reaper.last == ("SplitItemAt", [0, 0, [2.0, 1.0]])


def test_split_item_at_one_position_is_unchanged(reaper):
    run(srv.split_item(0, 0, 1.5))
    assert reaper.last == ("SplitMediaItem", [0, 0, 1.5])


def test_split_item_needs_exactly_one_of_position_and_positions(reaper):
    assert not run(srv.split_item(0, 0))["ok"]
    assert not run(srv.split_item(0, 0, 1.0, [2.0]))["ok"]
    assert reaper.calls == []


def test_a_fade_length_alone_is_one_call_as_before(reaper):
    run(srv.set_item_fade_in(0, 0, 0.5))
    assert reaper.last == ("SetMediaItemInfo_Value", [0, 0, "D_FADEINLEN", 0.5])


def test_a_named_fade_out_shape_mirrors_the_curve(reaper):
    run(srv.set_item_fade_out(0, 0, shape="slight_concave"))
    assert reaper.calls[-2:] == [("SetMediaItemInfo_Value", [0, 0, "C_FADEOUTSHAPE", 2]),
                                 ("SetMediaItemInfo_Value", [0, 0, "D_FADEOUTDIR", -1])]


def test_a_named_fade_in_shape_sets_reapers_curve(reaper):
    run(srv.set_item_fade_in(0, 0, 0.2, shape="sharp_convex"))
    assert reaper.calls[-3:] == [("SetMediaItemInfo_Value", [0, 0, "D_FADEINLEN", 0.2]),
                                 ("SetMediaItemInfo_Value", [0, 0, "C_FADEINSHAPE", 3]),
                                 ("SetMediaItemInfo_Value", [0, 0, "D_FADEINDIR", -1])]


@pytest.mark.parametrize("kwargs, fragment", [
    ({}, "Nothing to change"),
    ({"shape": "bouncy"}, "shape must be one of"),
    ({"curve": 2}, "curve must be between -1 and 1"),
    ({"length": -1}, "length must be 0 or more"),
])
def test_fades_refuse_before_reaching_reaper(reaper, kwargs, fragment):
    res = run(srv.set_item_fade_in(0, 0, **kwargs))
    assert not res["ok"] and fragment in res["error"]
    assert reaper.calls == []


class Bridge:
    def __init__(self, closes):
        self.closes = closes
        self.calls = []

    async def __call__(self, func, *args, timeout=None):
        self.calls.append(func)
        if func == "GetActionInfo":
            return {"ok": True, "name": "Close current project tab", "renders": False,
                    "closes_project": self.closes}
        return {"ok": True}


def guard(monkeypatch, closes, title):
    bridge = Bridge(closes)
    monkeypatch.setattr(srv, "reaper_call", bridge)

    async def message_title():
        return title

    monkeypatch.setattr(srv, "reaper_message_title", message_title)
    return bridge


def test_closing_a_project_while_a_message_is_open_is_refused(monkeypatch):
    bridge = guard(monkeypatch, True, "Auto-Save Error")
    res = run(srv._run_action(40860))
    assert not res["ok"] and "Auto-Save Error" in res["error"]
    assert "RunAction" not in bridge.calls


def test_closing_a_project_with_no_message_runs(monkeypatch):
    bridge = guard(monkeypatch, True, None)
    assert run(srv._run_action(40860))["ok"]
    assert "RunAction" in bridge.calls


def test_other_actions_run_while_a_message_is_open(monkeypatch):
    bridge = guard(monkeypatch, False, "Auto-Save Error")
    assert run(srv._run_action(40026))["ok"]
    assert "RunAction" in bridge.calls


# ReaEQ master gain

def eq_calls(monkeypatch, display="-9.0 dB", states=None):
    calls = []

    async def call(func, *args, timeout=None):
        calls.append((func, list(args)))
        if func == "GetEQBandStates":
            return states or {"ok": True, "bands": [{"bandtype": 1, "bandidx": 0}, {"bandtype": 2, "bandidx": 0}]}
        return {"ok": True, "display": display}

    monkeypatch.setattr(srv, "reaper_call", call)
    return calls


def test_master_gain_is_set_as_reaeq_shows_it(monkeypatch):
    calls = eq_calls(monkeypatch)
    out = run(srv.set_eq_band(0, 1, -1, 0, 1, -9.0))
    assert out == {"ok": True, "ret": True, "gain_db": -9.0, "display": "-9.0 dB"}
    assert calls[-1] == ("SetFXParam", [0, 1, -1, -1, 6, "-9 dB"])


def test_master_gain_ignores_the_parameter_type(monkeypatch):
    calls = eq_calls(monkeypatch, display="+3.0 dB")
    assert run(srv.set_eq_band(0, 1, -1, 0, 0, 3))["gain_db"] == 3.0
    assert calls[-1][1][-1] == "3 dB"


def test_master_gain_on_something_that_is_not_reaeq_is_refused(monkeypatch):
    refusal = {"ok": False, "error": "FX 1 on track 0 is not a ReaEQ"}
    calls = eq_calls(monkeypatch, states=refusal)
    assert run(srv.set_eq_band(0, 1, -1, 0, 1, 0)) == refusal
    assert [c[0] for c in calls] == ["GetEQBandStates"]


@pytest.mark.parametrize("text, db", [("-inf", -150.0), ("0.0", 0.0), ("+3.0 dB", 3.0), ("", None), ("normal", None)])
def test_shown_gain_is_read_as_a_number(text, db):
    assert srv._shown_db(text) == db
