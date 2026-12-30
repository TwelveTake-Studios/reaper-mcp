import pytest

from test_bridge_session_organizing import bridge

pytest.importorskip("lupa")

FAKE = """
fx_params = {
    {name = "Threshold", v = 0.5, fmt = function(v) if v == 0 then return "-inf dB" end
        return string.format("%.1f dB", -60 + 60 * v) end},
    {name = "Ratio", v = 0.0, steps = 4, fmt = function(v) return ({"1:1", "2:1", "4:1", "8:1", "20:1"})[math.floor(v * 4 + 0.5) + 1] end},
    {name = "Auto Gain", v = 0, toggle = true, fmt = function(v) return v >= 0.5 and "On" or "Off" end},
    {name = "Frequency", v = 0.5, fmt = function(v) local hz = 20 * 1000 ^ v
        if hz >= 1000 then return string.format("%.2f kHz", hz / 1000) end return string.format("%.0f Hz", hz) end},
    {name = "Input Gain", v = 0.5, fmt = function(v) return string.format("%.1f dB", -12 + 24 * v) end},
    {name = "Output Gain", v = 0.5, fmt = function(v) return string.format("%.1f dB", -12 + 24 * v) end},
    {name = "Preset", v = 0, fmt = function() return "" end},
    {name = "Adjustment (dB)", v = 0.5, lo = -150, hi = 150, raw_step = 0.1,
        fmt = function(v) return string.format("%.1f", -150 + 300 * v) end},
    {name = "Mode", v = 0, fmt = function(v) return v < 0.5 and "normal" or "bypassed" end},
    {name = "Detector Link", v = 0, toggle = true, fmt = function(v) return v >= 0.5 and "1" or "0" end},
}
locked = {}
local function P(i) return fx_params[i + 1] end
reaper.TrackFX_GetCount = function() return 1 end
reaper.TrackFX_GetNumParams = function() return #fx_params end
reaper.TrackFX_GetParamName = function(_, _, p) return true, P(p).name end
reaper.TrackFX_GetParam = function(_, _, p) local q = P(p) return q.v, q.lo or 0, q.hi or 1 end
reaper.TrackFX_GetParamNormalized = function(_, _, p) return P(p).v end
reaper.TrackFX_SetParamNormalized = function(_, _, p, v) if not locked[p] then P(p).v = v end return true end
reaper.TrackFX_FormatParamValueNormalized = function(_, _, p, v)
    local text = P(p).fmt(v)
    return text ~= "", text
end
reaper.TrackFX_GetFormattedParamValue = function(_, _, p) return true, P(p).fmt(P(p).v) end
reaper.TrackFX_GetParameterStepSizes = function(_, _, p)
    if P(p).toggle then return true, 1, 1, 1, true end
    if P(p).steps then return true, 1 / P(p).steps, 0, 0, false end
    if P(p).raw_step then return true, P(p).raw_step, 0, 0, false end
    return false, 0, 0, 0, false
end
reaper.TrackFX_GetFXName = function() return true, "VST3: Fake Comp (Test)" end

sends = {}
receives = {}
hardware = {}
reaper.GetTrackNumSends = function(t, cat)
    if cat == 0 then return #sends elseif cat == -1 then return #receives else return #hardware end
end
reaper.GetTrackSendInfo_Value = function(t, cat, i, key)
    local list = cat == 0 and sends or (cat == -1 and receives or hardware)
    return list[i + 1][key] or 0
end
reaper.SetTrackSendInfo_Value = function(t, cat, i, key, value) sends[i + 1][key] = value return true end
reaper.GetMediaTrackInfo_Value = function(t, key)
    if key == "IP_TRACKNUMBER" then for i, x in ipairs(tracks) do if x == t then return i end end end
    return (t.values or {})[key] or 0
end
reaper.GetSetMediaTrackInfo_String = function(t, key) return true, t.name end
"""


@pytest.fixture
def fx(bridge):
    bridge.lua.execute(FAKE)
    return bridge


def value_of(fx, i):
    return fx.lua.eval(f"fx_params[{i + 1}].v")


def set_param(fx, param, value):
    return fx("SetFXParam", 0, 0, -1, -1, param, value)


def test_a_continuous_control_lands_on_the_value_it_should_show(fx):
    res = set_param(fx, "Threshold", "-6 dB")
    assert res["ok"], res
    assert res["display"] == "-6.0 dB" and res["exact"] is True
    assert res["display_before"] == "-30.0 dB"
    assert abs(value_of(fx, 0) - 0.9) < 1e-4


def test_a_plain_number_is_read_in_the_controls_own_units(fx):
    res = set_param(fx, "Threshold", -24)
    assert res["display"] == "-24.0 dB"


def test_kilohertz_and_hertz_compare_as_the_same_unit(fx):
    res = set_param(fx, "Frequency", "1.2 kHz")
    assert res["display"] == "1.20 kHz", res
    res = set_param(fx, "Frequency", 300)
    assert res["display"] == "300 Hz", res


def test_a_list_control_takes_the_setting_whose_text_matches(fx):
    res = set_param(fx, "Ratio", "4:1")
    assert res["display"] == "4:1" and abs(value_of(fx, 1) - 0.5) < 1e-9


def test_a_list_control_refusal_names_the_settings_it_offers(fx):
    res = set_param(fx, "Ratio", "Brickwall")
    assert not res["ok"]
    assert "1:1, 2:1, 4:1, 8:1, 20:1" in res["error"]


@pytest.mark.parametrize("value, expected", [("On", 1), ("on", 1), ("off", 0), (1, 1), ("true", 1)])
def test_a_switch_takes_on_and_off(fx, value, expected):
    fx.lua.execute("fx_params[3].v = 1 - " + str(expected))
    res = set_param(fx, "Auto Gain", value)
    assert res["ok"], res
    assert value_of(fx, 2) == expected


@pytest.mark.parametrize("value, shown", [("On", "1"), ("off", "0")])
def test_a_switch_that_shows_a_number_is_exact_when_set_by_word(fx, value, shown):
    fx.lua.execute("fx_params[10].v = " + ("0" if value == "On" else "1"))
    res = set_param(fx, "Detector Link", value)
    assert res["ok"] and res["display"] == shown and res["exact"] is True, res


@pytest.mark.parametrize("value", ["-inf dB", "-inf", "-INF dB"])
def test_minus_infinity_that_landed_is_exact(fx, value):
    res = set_param(fx, "Threshold", value)
    assert res["ok"] and res["display"] == "-inf dB" and res["exact"] is True, res


def test_a_name_matching_several_controls_is_refused_with_the_matches(fx):
    res = set_param(fx, "Gain", "0 dB")
    assert not res["ok"]
    assert "Auto Gain" in res["error"] and "Input Gain" in res["error"] and "Output Gain" in res["error"]
    assert value_of(fx, 4) == 0.5 and value_of(fx, 5) == 0.5


def test_an_exact_name_wins_over_partial_matches(fx):
    res = set_param(fx, "input gain", "6 dB")
    assert res["ok"] and res["name"] == "Input Gain" and res["display"] == "6.0 dB"


def test_an_index_addresses_the_control_directly(fx):
    res = set_param(fx, 5, "-3 dB")
    assert res["name"] == "Output Gain" and res["display"] == "-3.0 dB"


def test_a_value_outside_the_range_is_refused_with_the_range(fx):
    res = set_param(fx, "Input Gain", "+20 dB")
    assert not res["ok"]
    assert "-12.0 dB" in res["error"] and "12.0 dB" in res["error"]
    assert value_of(fx, 4) == 0.5


def test_a_control_without_readable_values_points_to_the_raw_setter(fx):
    res = set_param(fx, "Preset", "3")
    assert not res["ok"] and "track_fx_set_param" in res["error"]


def test_a_plugin_that_ignores_the_change_is_reported(fx):
    fx.lua.execute("locked[0] = true")
    res = set_param(fx, "Threshold", "-6 dB")
    assert not res["ok"]
    assert "did not take the change" in res["error"] and "-30.0 dB" in res["error"]


def test_get_fx_params_filters_pages_and_reports_display_text(fx):
    res = fx("GetFXParams", 0, 0, -1, -1, "gain", 1, 1)
    assert res["ok"] and res["total"] == 3 and res["truncated"] is True
    assert [p["name"] for p in res["params"]] == ["Input Gain"]
    assert res["params"][0]["display"] == "0.0 dB"
    res = fx("GetFXParams", 0, 0, -1, -1, "", 0, 100)
    ratio = res["params"][1]
    assert ratio["steps"] == 4 and ratio["toggle"] is False
    assert res["params"][2]["toggle"] is True


def test_sends_read_their_destination_from_the_track_not_by_position(fx):
    fx.lua.execute("""
        hardware = {{I_DSTCHAN = 0, D_VOL = 1}}
        sends = {{P_DESTTRACK = tracks[3], D_VOL = 0.5, D_PAN = -0.5, B_MUTE = 1, I_SENDMODE = 3}}
        receives = {{P_SRCTRACK = tracks[2], D_VOL = 1}}
    """)
    res = fx("GetTrackSends", 0)
    assert res["ok"]
    send = res["sends"][0]
    assert send["dest_track"] == 2 and send["dest_name"] == "C"
    assert send["mode"] == "post-fx" and send["mute"] is True and send["pan"] == -0.5
    assert abs(send["volume_db"] - (-6.02)) < 0.01
    assert res["receives"][0]["src_track"] == 1 and res["receives"][0]["src_name"] == "B"
    assert res["hardware_outputs"][0]["output_channels"] == 0


def test_set_send_changes_only_what_is_given(fx):
    fx.lua.execute("sends = {{P_DESTTRACK = tracks[2], D_VOL = 1, D_PAN = 0, B_MUTE = 0, I_SENDMODE = 0}}")
    res = fx("SetSend", 0, 0, {"pan": 0.25, "mode": "pre-fx"})
    assert res["ok"] and res["pan"] == 0.25 and res["mode"] == "pre-fx" and res["volume_db"] == 0
    res = fx("SetSend", 0, 1, {"pan": 0})
    assert not res["ok"] and "no send with index 1" in res["error"]


def test_a_midi_send_built_by_multichannel_routing_reads_as_pre_receive(fx):
    fx.lua.execute("sends = {{P_DESTTRACK = tracks[2], D_VOL = 1, I_SENDMODE = 8, I_SRCCHAN = -1}}")
    send = fx("GetTrackSends", 0)["sends"][0]
    assert send["mode"] == "pre-receive" and send["src_channels"] == -1


def test_a_send_can_be_set_to_pre_receive(fx):
    fx.lua.execute("sends = {{P_DESTTRACK = tracks[2], D_VOL = 1, I_SENDMODE = 0}}")
    res = fx("SetSend", 0, 0, {"mode": "pre-receive"})
    assert res["ok"] and res["mode"] == "pre-receive"


def test_a_mode_reaper_did_not_keep_is_reported(fx):
    fx.lua.execute("""sends = {{P_DESTTRACK = tracks[2], D_VOL = 1, I_SENDMODE = 0}}
        local set = reaper.SetTrackSendInfo_Value
        reaper.SetTrackSendInfo_Value = function(t, c, i, k, v) if k ~= "I_SENDMODE" then return set(t, c, i, k, v) end end""")
    res = fx("SetSend", 0, 0, {"mode": "pre-receive"})
    assert not res["ok"] and "kept the send at post-fader" in res["error"]


def test_without_sws_the_bridge_cannot_tell_whether_a_message_is_open(fx):
    res = fx("MessageOpen")
    assert res["ok"] and res["known"] is False


def test_closing_a_project_is_flagged_for_the_guard(fx):
    fx.lua.execute("""reaper.kbd_getTextFromCmd = function(c)
        return ({[40860] = "Close current project tab", [40026] = "File: Save project"})[c] or "" end""")
    assert fx("GetActionInfo", 40860)["closes_project"] is True
    assert fx("GetActionInfo", 40026)["closes_project"] is False


def test_a_fine_slider_with_its_step_in_its_own_units_is_continuous(fx):
    res = set_param(fx, "Adjustment", -12)
    assert res["display"] == "-12.0" and res["exact"] is True


def test_a_control_shown_as_words_is_found_by_its_label(fx):
    res = set_param(fx, "Mode", "bypassed")
    assert res["ok"] and res["display"] == "bypassed"
