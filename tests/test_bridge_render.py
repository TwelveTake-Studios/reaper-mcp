"""Response-shape tests for the bridge's RenderProject handler.

One render_project call used to rewrite seven of the project's render settings and
restore none of them (#12, reported by @SNChicago), and reported success without
checking that a file was produced — after ``overwrite=true`` had already deleted the
previous output. The handler now snapshots the settings, restores them on
every exit path, refuses when an existing target cannot be deleted, and refuses to
claim success for a file that does not exist (or exists at zero bytes, which is the
husk REAPER leaves when a render starts and dies).

Like ``test_bridge_encoder.py``, these run the *actual* Lua from
``reaper_mcp_bridge.lua`` under lupa against a stub REAPER. The mocked suite cannot
see any of this — it pins the Python-side function name, while both bugs live
entirely in Lua.

Stub fidelity notes (each guards a real regression class):

* String and numeric render keys live in SEPARATE tables and each API refuses the
  other channel, the way the real API does — so a future edit that snapshots a
  numeric key through GetSetProjectInfo_String (or restores a string key through the
  numeric API) fails here instead of clobbering user settings live.
* RENDER_TARGETS is DERIVED from the live settings at read time (REAPER computes it
  from RENDER_FILE/PATTERN/FORMAT), so hoisting the read out of the mutated-settings
  window — the ordering the bridge comment calls load-bearing — turns tests red.
"""
import json
import re
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"


@pytest.fixture(scope="module")
def bridge_src():
    return BRIDGE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def encoder_block(bridge_src):
    """Same slice as test_bridge_encoder.py: as_array + encode_json, REAPER-free."""
    m = re.search(r"local ARRAY_MARKER = \{\}.*?\n(?=-- Better JSON decoding)", bridge_src, re.S)
    assert m, "could not locate the as_array/encode_json block — did the encoder move?"
    return m.group(0)


@pytest.fixture(scope="module")
def decoder_block(bridge_src):
    """Same slice as test_bridge_encoder.py: decode_json, REAPER-free."""
    m = re.search(r"-- Better JSON decoding.*?\n(?=-- Read file contents)", bridge_src, re.S)
    assert m, "could not locate the decode_json block — did the decoder move?"
    return m.group(0)


@pytest.fixture(scope="module")
def render_block(bridge_src):
    m = re.search(r"-- Render speed\n.*?local function first_sound_s\(.*?\nend\n.*?-- Render the master mix.*?\nend\n",
                  bridge_src, re.S)
    assert m, "could not locate RenderProject — did it move or get renamed?"
    media = re.search(r"-- Offline media\n.*?(?=\n-- Audio take source)", bridge_src, re.S)
    assert media, "could not locate the offline media block"
    return media.group(0) + "\n" + m.group(0)


@pytest.fixture
def lua_tmp(tmp_path):
    """tmp_path, but only when Lua's io.open can actually address it.

    lupa hands Lua the chunk as UTF-8 bytes while Lua's io.open is C fopen, which on
    Windows decodes filenames in the ANSI code page; the two agree only on ASCII. A
    non-ASCII username makes every tmp_path non-ASCII, which would fail these tests
    against perfectly correct production code.
    """
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    return tmp_path


def stub_render_reaper(targets_lua=None, action_lua=""):
    """A REAPER stand-in for the render surface.

    The settings hold recognizably non-default user values so a restore-to-defaults
    bug would be caught. ``during_render`` snapshots what the settings were at the
    moment Main_OnCommand fired — the only moment they may legitimately differ from
    the user's own. ``action_lua`` simulates what the render command does: create
    the file, nothing (how REAPER signals failure), or throw. ``targets_lua``
    overrides the derived RENDER_TARGETS for multi-target/edge-case tests.
    """
    targets_expr = targets_lua if targets_lua is not None else "derived_targets()"
    return f"""
string_settings = {{
    RENDER_FILE = "D:/UserRenders", RENDER_PATTERN = "$project", RENDER_FORMAT = "OGGV", RENDER_FORMAT2 = "",
}}
numeric_settings = {{
    RENDER_SETTINGS = 3, RENDER_BOUNDSFLAG = 2, RENDER_STARTPOS = 10.5, RENDER_ENDPOS = 99.25,
    RENDER_DELAY = 2.5, RENDER_NORMALIZE = 1024, RENDER_FADEOUT = 3.5, RENDER_ADDTOPROJ = 7,
}}
function all_settings()
    local merged = {{}}
    for k, v in pairs(string_settings) do merged[k] = v end
    for k, v in pairs(numeric_settings) do merged[k] = v end
    return merged
end
local function derived_targets()
    -- What REAPER does: compute the target from the CURRENT file/pattern/format.
    local ext = string_settings.RENDER_FORMAT == "evaw" and ".wav" or string_settings.RENDER_FORMAT:find("^bDNwb") and ".mp3" or ".ogg"
    if string_settings.RENDER_FORMAT2 ~= "" then ext = ext .. ";" .. string_settings.RENDER_FILE .. "/" .. string_settings.RENDER_PATTERN .. ".mp3" end
    return string_settings.RENDER_FILE .. "/" .. string_settings.RENDER_PATTERN .. ext
end
initial = all_settings()
render_ran = false
during_render = nil
media = {{}}
commands = {{}}
local function render_action() {action_lua} end
reaper = {{
    GetSetProjectInfo_String = function(_, key, val, is_set)
        if key == "RENDER_TARGETS" then return true, {targets_expr} end
        if string_settings[key] == nil then return false, "" end -- wrong channel, like the real API
        if is_set then string_settings[key] = val end
        return true, string_settings[key]
    end,
    GetSetProjectInfo = function(_, key, val, is_set)
        if numeric_settings[key] == nil then return 0 end -- wrong channel, like the real API
        if is_set then numeric_settings[key] = val end
        return numeric_settings[key]
    end,
    GetProjectLength = function(_) return 60 end,
    CountMediaItems = function() return #media end,
    GetMediaItem = function(_, i) return media[i + 1] end,
    CountTakes = function(it) return #it.takes end,
    GetTake = function(it, k) return it.takes[k + 1] end,
    GetActiveTake = function(it) return it.takes[1] end,
    TakeIsMIDI = function(take) return take.midi == true end,
    GetMediaItemTake_Source = function(take) return take.source end,
    GetMediaSourceParent = function(source) return source.parent end,
    GetMediaSourceFileName = function(source) return source.file or "" end,
    GetMediaSourceSampleRate = function(source) return source.rate or 0 end,
    file_exists = function(file) return not file:find("gone", 1, true) end,
    Main_OnCommand = function(cmd, _)
        commands[#commands + 1] = cmd
        if cmd == 40101 then
            for _, it in ipairs(media) do for _, take in ipairs(it.takes) do
                local source = take.source.parent or take.source
                if source.file then source.rate = 48000 end
            end end
            return
        end
        render_ran = true
        rates_at_render = {{}}
        for i, it in ipairs(media) do rates_at_render[i] = (it.takes[1].source.parent or it.takes[1].source).rate or 0 end
        during_render = all_settings()
        during_render.cmd = cmd
        render_action()
    end,
}}
"""


@pytest.fixture
def render_call(encoder_block, render_block):
    """Run RenderProject against a stub REAPER; return response + settings evidence."""
    def _run(setup_lua, call, prelude=""):
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        source = (
            f"{setup_lua}\n{encoder_block}\n{render_block}\n{prelude}\n"
            f"local response = {call}\n"
            "return encode_json({response = response, settings = all_settings(),"
            " initial = initial, during_render = during_render, render_ran = render_ran,"
            " commands = commands, rates_at_render = rates_at_render})"
        )
        return json.loads(lua.execute(source))
    return _run


def make_file_action(path, content="RIFF"):
    """Lua that simulates a render actually producing its output file."""
    return f'local f = io.open("{path}", "wb") f:write("{content}") f:close()'


def test_render_success_shape_unchanged(render_call, lua_tmp):
    """The original success shape must survive: ok, ret, output, targets."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"] == {"ok": True, "ret": True, "output": target, "targets": target,
                               "processing": {"fade_out_s": 3.5}}
    assert out["render_ran"] is True
    assert out["during_render"]["cmd"] == 42230


@pytest.mark.parametrize("setting, reported", [
    ("0", None), ("1", "offline, limited"), ("2", "online, real time"), ("3", None), ("4", "offline, limited"),
    ("", None),
])
def test_render_reports_a_speed_setting_that_slows_it(render_call, lua_tmp, setting, reported):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
        prelude="reaper.get_config_var_string = function(name)\n"
                f"    return name == 'projrenderlimit' and {'false' if setting == '' else 'true'}, '{setting}'\nend",
    )
    assert out["response"]["ok"] is True
    assert out["response"].get("render_speed") == reported


def test_render_to_non_wav_does_not_claim_a_file_it_never_wrote(render_call, lua_tmp):
    """Only .wav sets the render format, so REAPER writes its own name for anything
    else. The targets all exist; the caller's path does not. That is not a success."""
    asked = (lua_tmp / "mix.mp3").as_posix()
    written = (lua_tmp / "mix.ogg").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(written)),
        f'RenderProject("{asked}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "not the requested" in out["response"]["error"]
    assert asked in out["response"]["error"]
    assert out["settings"] == out["initial"]


def test_render_restores_settings_after_success(render_call, lua_tmp):
    """#12: the user's render settings survive a successful render untouched."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["settings"] == out["initial"]
    assert out["during_render"]["RENDER_SETTINGS"] == 0
    assert out["during_render"]["RENDER_FILE"] == lua_tmp.as_posix()
    assert out["during_render"]["RENDER_PATTERN"] == "mix"


DELAY_START = 16 << 16
SOURCE_BITS = 1 | 2 | 4 | 8 | 16 | 32 | 64 | 128 | 4096 | 8192 | 16384 | (8 << 16)


def test_render_keeps_the_users_render_options_and_selects_the_master_mix(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    users = 256 | 512 | 1024 | 2048
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", 2, 5, 0, nil)',
        prelude=f"numeric_settings.RENDER_SETTINGS = {users | SOURCE_BITS}\ninitial = all_settings()",
    )
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_SETTINGS"] == users
    assert out["settings"] == out["initial"]


def test_render_turns_off_the_render_delay_prompt_and_restores_it(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", 2, 5, 0, nil)',
        prelude=f"numeric_settings.RENDER_SETTINGS = {DELAY_START | 2048}\ninitial = all_settings()",
    )
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_SETTINGS"] == 2048
    assert out["settings"]["RENDER_SETTINGS"] == DELAY_START | 2048
    assert out["settings"] == out["initial"]


@pytest.mark.parametrize("users", [0, 1, 2, 3, 7])
def test_render_neither_skips_silence_nor_adds_the_file_to_the_project(render_call, lua_tmp, users):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", 2, 5, 0, nil)',
        prelude=f"numeric_settings.RENDER_ADDTOPROJ = {users}\ninitial = all_settings()",
    )
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_ADDTOPROJ"] == users & ~3
    assert out["settings"]["RENDER_ADDTOPROJ"] == users
    assert out["settings"] == out["initial"]


def test_render_delay_value_survives_a_render_that_clears_it(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(
            action_lua=make_file_action(target) + "\nnumeric_settings.RENDER_DELAY = 0",
        ),
        f'RenderProject("{target}", 2, 5, 0, nil)',
    )
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_DELAY"] == 2.5
    assert out["settings"]["RENDER_DELAY"] == 2.5
    assert out["settings"] == out["initial"]


def lua_value(x):
    if x is None:
        return "nil"
    return "(0/0)" if x != x else repr(x)


def peak_stub(peak_db, throws=False, starts=0.0, floor_db=None, length=10.0, fail_on=None, reported_length="same"):
    reported = length if reported_length == "same" else reported_length
    length_lua = ("reaper.GetMediaSourceLength = nil\n" if reported_length == "missing" else
                  f"reaper.GetMediaSourceLength = function(_) return {lua_value(reported)}, false end\n")
    return (
        "measured = {}\ndestroyed = 0\npasses = 0\nscanned = 0\n"
        "reaper.PCM_Source_CreateFromFile = function(p) measured[#measured + 1] = p return {path = p} end\n"
        "reaper.PCM_Source_Destroy = function(_) destroyed = destroyed + 1 end\n"
        f"{length_lua}"
        "reaper.CalculateNormalization = function(src, mode, target, s, e)\n"
        "    passes = passes + 1\n"
        f"    if {'true' if throws else 'false'} or passes == {lua_value(fail_on)} then error('decoder failed') end\n"
        f"    if s == 0 and e == 0 then e = {length!r} else scanned = scanned + (e - s) end\n"
        f"    local level = e > {starts!r} and {lua_value(peak_db)} or {lua_value(floor_db)}\n"
        "    if level == nil then return 1 end\n"
        "    return 10 ^ ((target - level) / 20)\n"
        "end\n"
    )


@pytest.fixture
def measured_render(encoder_block, render_block, lua_tmp):
    def _run(peak_db, throws=False, target_exists=False, threshold=None, **timeline):
        target = (lua_tmp / "mix.wav").as_posix()
        if target_exists:
            (lua_tmp / "mix.wav").write_bytes(b"OLD")
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        source = (
            f"{stub_render_reaper(action_lua=make_file_action(target))}\n{encoder_block}\n{render_block}\n"
            f"{peak_stub(peak_db, throws, **timeline)}\n"
            f'local response = RenderProject("{target}", -1, -1, 0, nil, false, {lua_value(threshold)})\n'
            "return encode_json({response = response, measured = as_array(measured),"
            " destroyed = destroyed, passes = passes, scanned = scanned})"
        )
        return target, json.loads(lua.execute(source))
    return _run


def test_render_reports_the_rendered_files_peak(measured_render):
    target, out = measured_render(-12.0)
    assert out["response"]["ok"] is True
    assert out["response"]["peak_dbfs"] == -12.0
    assert out["response"]["silent"] is False
    assert out["measured"] == [target]
    assert out["destroyed"] == 1
    assert out["passes"] == 1


def test_render_reports_a_file_with_no_signal_as_silent(measured_render):
    _, out = measured_render(None)
    assert out["response"]["ok"] is True
    assert out["response"]["silent"] is True
    assert "peak_dbfs" not in out["response"]
    assert out["passes"] == 2
    assert out["destroyed"] == 1


@pytest.mark.parametrize("peak_db", [0.0, -0.05, 0.05])
def test_render_at_full_scale_is_not_mistaken_for_silence(measured_render, peak_db):
    _, out = measured_render(peak_db)
    assert out["response"]["silent"] is False
    assert out["response"]["peak_dbfs"] == peak_db
    assert out["passes"] == 2


@pytest.mark.parametrize("peak_db", [-60.0, -138.47])
def test_render_reports_quiet_files_exactly(measured_render, peak_db):
    _, out = measured_render(peak_db)
    assert out["response"]["silent"] is False
    assert out["response"]["peak_dbfs"] == peak_db


def test_render_still_succeeds_when_the_measurement_fails(measured_render):
    _, out = measured_render(-12.0, throws=True)
    assert out["response"]["ok"] is True
    assert "silent" not in out["response"]
    assert "peak_dbfs" not in out["response"]
    assert out["destroyed"] == 1


def test_render_measures_nothing_when_it_refuses(measured_render):
    _, out = measured_render(-12.0, target_exists=True)
    assert out["response"]["ok"] is False
    assert out["measured"] == []


@pytest.mark.parametrize("starts", [0.7, 0.0005, 3.3333, 9.9995])
def test_render_reports_when_the_sound_starts(measured_render, starts):
    _, out = measured_render(-12.0, threshold=-60, starts=starts)
    assert out["response"]["peak_dbfs"] == -12.0
    assert abs(out["response"]["sound_starts_s"] - starts) <= 0.001
    assert out["destroyed"] == 1


def test_sound_from_the_first_sample_takes_one_look(measured_render):
    _, out = measured_render(-12.0, threshold=-60, starts=0.0)
    assert out["response"]["sound_starts_s"] == 0
    assert out["passes"] == 2


@pytest.mark.parametrize("threshold, expected", [(-60, 2.0), (-90, 0)])
def test_a_floor_below_the_threshold_is_not_sound(measured_render, threshold, expected):
    _, out = measured_render(-12.0, threshold=threshold, starts=2.0, floor_db=-80.0)
    assert abs(out["response"]["sound_starts_s"] - expected) <= 0.001


def test_a_file_that_never_rises_above_the_threshold_has_no_start(measured_render):
    _, out = measured_render(-70.0, threshold=-60, starts=0.0)
    assert out["response"]["peak_dbfs"] == -70.0
    assert "sound_starts_s" in out["response"]
    assert out["response"]["sound_starts_s"] is None
    assert out["passes"] == 1


def test_a_silent_file_has_no_start(measured_render):
    _, out = measured_render(None, threshold=-60)
    assert out["response"]["silent"] is True
    assert "sound_starts_s" in out["response"]
    assert out["response"]["sound_starts_s"] is None


def test_without_a_threshold_the_start_is_not_measured(measured_render):
    _, out = measured_render(-12.0, starts=2.0)
    assert "sound_starts_s" not in out["response"]
    assert out["passes"] == 1


@pytest.mark.parametrize("fail_on", [2, 6, 15, 20])
def test_a_failed_scan_keeps_the_peak_and_leaves_out_the_start(measured_render, fail_on):
    _, out = measured_render(-12.0, threshold=-60, starts=2.0, fail_on=fail_on)
    assert out["passes"] == fail_on
    assert out["response"]["ok"] is True
    assert out["response"]["peak_dbfs"] == -12.0
    assert "sound_starts_s" not in out["response"]
    assert out["destroyed"] == 1


@pytest.mark.parametrize("reported_length", ["missing", None, 0.0, float("nan")])
def test_a_file_whose_length_is_unknown_leaves_out_the_start(measured_render, reported_length):
    _, out = measured_render(-12.0, threshold=-60, starts=2.0, reported_length=reported_length)
    assert out["response"]["ok"] is True
    assert out["response"]["peak_dbfs"] == -12.0
    assert "sound_starts_s" not in out["response"]
    assert out["passes"] == 1
    assert out["destroyed"] == 1


def test_a_failed_second_pass_reports_no_level_at_all(measured_render):
    _, out = measured_render(0.0, threshold=-60, fail_on=2)
    assert out["response"]["ok"] is True
    assert "peak_dbfs" not in out["response"]
    assert "silent" not in out["response"]
    assert "sound_starts_s" not in out["response"]
    assert out["destroyed"] == 1


def test_finding_a_late_start_reads_little_more_than_the_gap(measured_render):
    _, out = measured_render(-12.0, threshold=-60, starts=300.0, length=600.0)
    assert abs(out["response"]["sound_starts_s"] - 300.0) <= 0.001
    assert out["scanned"] < 3 * 300.0
    assert out["passes"] <= 42


POST_OFF = 4 << 16
EVERY_PROCESS =1 | 4 | 256 | 64 | 128 | 512 | 1024 | 16384 | 32768 | (1 << 16) | (2 << 16)
PROCESS_VALUES = (
    "numeric_settings.RENDER_NORMALIZE_TARGET = 0.281838\n"
    "numeric_settings.RENDER_BRICKWALL = 0.891251\n"
    "numeric_settings.RENDER_FADEIN = 0.01\n"
    "numeric_settings.RENDER_TRIMSTART = 0.001\n"
    "numeric_settings.RENDER_TRIMEND = 0.000316228\n"
    "numeric_settings.RENDER_PADSTART = 0.25\n"
    "numeric_settings.RENDER_PADEND = 1.5\n"
)


def render_with_processing(render_call, lua_tmp, flags, skip=False):
    target = (lua_tmp / "mix.wav").as_posix()
    return render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", 2, 5, 0, nil, {"true" if skip else "false"})',
        prelude=PROCESS_VALUES + f"numeric_settings.RENDER_NORMALIZE = {flags}\ninitial = all_settings()",
    )


def test_render_reports_every_kind_of_project_processing(render_call, lua_tmp):
    out = render_with_processing(render_call, lua_tmp, EVERY_PROCESS)
    assert out["response"]["ok"] is True, out["response"]
    assert out["response"]["processing"] == {
        "normalize": {"mode": "peak", "target_db": -11.0, "when": "only if too loud"},
        "limit": {"ceiling_db": -1.0, "true_peak": True},
        "fade_in_s": 0.01,
        "fade_out_s": 3.5,
        "trim_start_below_db": -60.0,
        "trim_end_below_db": -70.0,
        "pad_start_s": 0.25,
        "pad_end_s": 1.5,
    }
    assert out["during_render"]["RENDER_NORMALIZE"] == EVERY_PROCESS
    assert out["settings"] == out["initial"]


@pytest.mark.parametrize("flags, mode, when", [
    (1, "LUFS-I", "always"),
    (1 | 2, "RMS", "always"),
    (1 | 6, "true peak", "always"),
    (1 | 8, "LUFS-M max", "only if too quiet"),
    (1 | 10, "LUFS-S max", "always"),
])
def test_render_names_the_normalize_mode_and_condition(render_call, lua_tmp, flags, mode, when):
    if when == "only if too quiet":
        flags |= 2048
    out = render_with_processing(render_call, lua_tmp, flags)
    assert out["response"]["processing"] == {
        "normalize": {"mode": mode, "target_db": -11.0, "when": when},
    }


def test_render_skip_postprocessing_turns_it_off_for_the_render_only(render_call, lua_tmp):
    out = render_with_processing(render_call, lua_tmp, EVERY_PROCESS, skip=True)
    assert out["response"]["ok"] is True, out["response"]
    assert out["response"]["processing"] == {}
    assert out["during_render"]["RENDER_NORMALIZE"] == EVERY_PROCESS | POST_OFF
    assert out["settings"]["RENDER_NORMALIZE"] == EVERY_PROCESS
    assert out["settings"] == out["initial"]


def test_render_reports_nothing_when_the_project_turns_postprocessing_off(render_call, lua_tmp):
    out = render_with_processing(render_call, lua_tmp, EVERY_PROCESS | POST_OFF)
    assert out["response"]["processing"] == {}
    assert out["during_render"]["RENDER_NORMALIZE"] == EVERY_PROCESS | POST_OFF


def test_render_refusal_restores_settings_and_does_not_render(render_call, lua_tmp):
    """#12's worst path before the fix: refuse the render but keep the mutation."""
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"precious")
    out = render_call(
        stub_render_reaper(),
        f'RenderProject("{target.as_posix()}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "already exists" in out["response"]["error"]
    assert out["render_ran"] is False
    assert out["settings"] == out["initial"]
    assert target.read_bytes() == b"precious"


def test_render_overwrite_deletes_then_renders(render_call, lua_tmp):
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"OLD")
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target.as_posix())),
        f'RenderProject("{target.as_posix()}", -1, -1, 0, true)',
    )
    assert out["response"]["ok"] is True
    assert target.read_bytes() == b"RIFF"


def test_render_undeletable_target_is_refused_before_rendering(render_call, lua_tmp):
    """A locked target survives os.remove; rendering over it would pop REAPER's
    modal overwrite prompt and then report the stale file as fresh output."""
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"held open elsewhere")
    out = render_call(
        stub_render_reaper(),
        f'RenderProject("{target.as_posix()}", -1, -1, 0, true)',
        prelude='os.remove = function() return nil, "locked" end',
    )
    assert out["response"]["ok"] is False
    assert "Could not delete" in out["response"]["error"]
    assert out["render_ran"] is False
    assert out["settings"] == out["initial"]
    assert target.read_bytes() == b"held open elsewhere"


def test_render_that_produces_nothing_is_a_failure(render_call, lua_tmp):
    """Main_OnCommand signals failure by doing nothing; the output is the check."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(),  # render action: nothing
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "produced no output" in out["response"]["error"]
    assert out["render_ran"] is True
    assert out["settings"] == out["initial"]


def test_render_zero_byte_output_is_a_failure(render_call, lua_tmp):
    """REAPER creates the target at zero bytes when a render starts; a render that
    starts and dies leaves that husk behind, and it is not output."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=f'local f = io.open("{target}", "wb") f:close()'),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "produced no output" in out["response"]["error"]
    assert out["settings"] == out["initial"]


def test_render_failure_after_overwrite_names_the_deletion(render_call, lua_tmp):
    """The data-destroying combination: overwrite=true deletes the previous file,
    then the render does not run. The error must say the old file is gone."""
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"precious")
    out = render_call(
        stub_render_reaper(),  # render action: nothing
        f'RenderProject("{target.as_posix()}", -1, -1, 0, true)',
    )
    assert out["response"]["ok"] is False
    assert "produced no output" in out["response"]["error"]
    assert "deleted" in out["response"]["error"]
    assert not target.exists()


def test_render_throw_still_restores_settings(render_call, lua_tmp):
    """#12: a render that throws must not leave the settings mutated, and must come
    back as this handler's structured error rather than unwinding into the generic
    "Bridge error" path, which would discard it."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua='error("boom")'),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert out["response"]["error"].startswith("Render failed:")
    assert "boom" in out["response"]["error"]
    assert out["settings"] == out["initial"]


def test_render_custom_bounds_active_only_during_render(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", 2, 5, 1, nil)',
    )
    assert out["during_render"]["RENDER_BOUNDSFLAG"] == 0
    assert out["during_render"]["RENDER_STARTPOS"] == 2
    assert out["during_render"]["RENDER_ENDPOS"] == 6  # end + tail
    assert out["settings"] == out["initial"]


def test_render_tail_only_extends_project_length(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 3, nil)',
    )
    assert out["during_render"]["RENDER_BOUNDSFLAG"] == 0
    assert out["during_render"]["RENDER_STARTPOS"] == 0
    assert out["during_render"]["RENDER_ENDPOS"] == 63  # GetProjectLength(60) + tail


def test_render_default_bounds_is_entire_project(render_call, lua_tmp):
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["during_render"]["RENDER_BOUNDSFLAG"] == 1
    assert out["during_render"]["RENDER_STARTPOS"] == 10.5
    assert out["during_render"]["RENDER_ENDPOS"] == 99.25


def test_render_format_forced_only_for_wav(render_call, lua_tmp):
    wav = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(wav)),
        f'RenderProject("{wav}", -1, -1, 0, nil)',
    )
    assert out["during_render"]["RENDER_FORMAT"] == "evaw"

    ogg = (lua_tmp / "mix.ogg").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(ogg)),
        f'RenderProject("{ogg}", -1, -1, 0, nil)',
    )
    assert out["during_render"]["RENDER_FORMAT"] == "OGGV"  # untouched


OUR_MP3 = "bDNwbOURS"


@pytest.mark.parametrize("first, second, used", [
    ("OGGV", "", OUR_MP3),
    ("evaw", "bDNwbTHEIRS", "bDNwbTHEIRS"),
    ("bDNwbTHEIRS", "evaw", "bDNwbTHEIRS"),
])
def test_an_mp3_path_makes_an_mp3_and_puts_the_projects_formats_back(render_call, lua_tmp, first, second, used):
    mp3 = (lua_tmp / "mix.mp3").as_posix()
    setup = stub_render_reaper(action_lua=make_file_action(mp3))
    setup += f'\nstring_settings.RENDER_FORMAT = "{first}"\nstring_settings.RENDER_FORMAT2 = "{second}"\n'
    out = render_call(setup, f'RenderProject("{mp3}", -1, -1, 0, nil, false, nil, "{OUR_MP3}")')
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_FORMAT"] == used
    assert out["during_render"]["RENDER_FORMAT2"] == ""
    assert (out["settings"]["RENDER_FORMAT"], out["settings"]["RENDER_FORMAT2"]) == (first, second)


def test_a_wav_path_writes_only_the_wav_in_a_project_with_two_formats(render_call, lua_tmp):
    wav = (lua_tmp / "mix.wav").as_posix()
    setup = stub_render_reaper(action_lua=make_file_action(wav)) + '\nstring_settings.RENDER_FORMAT2 = "bDNwbTHEIRS"\n'
    out = render_call(setup, f'RenderProject("{wav}", -1, -1, 0, nil)')
    assert out["response"]["ok"] is True, out["response"]
    assert out["during_render"]["RENDER_FORMAT2"] == ""
    assert out["settings"]["RENDER_FORMAT2"] == "bDNwbTHEIRS"


def test_render_checks_every_target_reaper_computed(render_call, lua_tmp):
    """RENDER_TARGETS can list several files (stems); all must exist for success."""
    a = lua_tmp / "a.wav"
    b = lua_tmp / "b.wav"
    out = render_call(
        stub_render_reaper(
            targets_lua=f'"{a.as_posix()};{b.as_posix()}"',
            action_lua=make_file_action(a.as_posix()),  # only a is produced
        ),
        f'RenderProject("{a.as_posix()}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    missing_list = out["response"]["error"].split("produced no output at: ")[1]
    assert b.as_posix() in missing_list
    assert a.as_posix() not in missing_list


def test_render_semicolon_filename_succeeds(render_call, lua_tmp):
    """";" is REAPER's target separator AND a legal filename character. A fresh
    single output whose name contains ";" must not be mis-split into fragments and
    reported as "produced no output" after a successful render."""
    target = (lua_tmp / "mix;v2.wav").as_posix()
    out = render_call(
        stub_render_reaper(action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is True, out["response"]
    assert out["response"]["output"] == target


def test_render_semicolon_existing_target_is_refused(render_call, lua_tmp):
    """When the ";"-bearing file already exists, the unsplit string names a real
    file and the overwrite refusal must fire on the WHOLE path, not on fragments."""
    target = lua_tmp / "mix;v2.wav"
    target.write_bytes(b"precious")
    out = render_call(
        stub_render_reaper(),
        f'RenderProject("{target.as_posix()}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "already exists" in out["response"]["error"]
    assert target.as_posix() in out["response"]["error"]
    assert out["render_ran"] is False


def test_render_empty_targets_falls_back_to_the_callers_path(render_call, lua_tmp):
    """When REAPER reports no computed targets, the caller's path is the contract."""
    target = (lua_tmp / "mix.wav").as_posix()
    out = render_call(
        stub_render_reaper(targets_lua='""', action_lua=make_file_action(target)),
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is True
    assert out["response"]["output"] == target


def test_render_empty_targets_fallback_still_refuses_existing(render_call, lua_tmp):
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"precious")
    out = render_call(
        stub_render_reaper(targets_lua='""'),
        f'RenderProject("{target.as_posix()}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "already exists" in out["response"]["error"]
    assert out["render_ran"] is False




@pytest.fixture(scope="module")
def dispatch_body(bridge_src):
    m = re.search(
        r'(?m)^ {20}elseif fname == "RenderProject" then\n(.*?)\n^ {20}elseif ',
        bridge_src, re.S,
    )
    assert m, "could not locate the RenderProject dispatcher branch — did it move?"
    return m.group(1)


@pytest.fixture
def dispatch_render(encoder_block, decoder_block, dispatch_body):
    """Feed a raw request JSON through decode_json and the real dispatcher branch,
    with RenderProject stubbed to capture its exact positional arguments."""
    def _run(request_json):
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        source = f"""
{encoder_block}
{decoder_block}
local captured = nil
RenderProject = function(...) captured = table.pack(...) return {{ok = true, ret = true}} end
local request = decode_json('{request_json}')
local fname = request.func
local args = request.args or {{}}
local response = {{ok = false}}
if fname == "RenderProject" then
{dispatch_body}
end
local out = {{ok = response.ok}}
if response.error ~= nil then out.error = response.error end
if response.ret ~= nil then out.ret = response.ret end
if captured then
    out.n = captured.n
    out.a1, out.a2, out.a3, out.a4, out.a5 = captured[1], captured[2], captured[3], captured[4], captured[5]
    out.a6, out.a7, out.a8 = captured[6], captured[7], captured[8]
end
return encode_json(out)
"""
        return json.loads(lua.execute(source))
    return _run


def test_dispatch_positional_order_is_the_wire_contract(dispatch_render):
    """path, start, end, tail, overwrite — in that order, matching what
    test_tools.py pins on the Python side."""
    out = dispatch_render('{"func":"RenderProject","args":["D:/out/mix.wav",2,5,1,true,true,-45.5,"bDNwbQ=="]}')
    assert out["ok"] is True and out["ret"] is True
    assert (out["a1"], out["a2"], out["a3"], out["a4"], out["a5"], out["a6"], out["a7"]) == \
        ("D:/out/mix.wav", 2, 5, 1, True, True, -45.5)
    assert out["a8"] == "bDNwbQ=="
    assert out["n"] == 8


def test_dispatch_json_false_reaches_the_handler_as_false(dispatch_render):
    """The server always sends overwrite explicitly; false must not decay to nil
    anywhere between JSON and the handler."""
    out = dispatch_render('{"func":"RenderProject","args":["D:/out/mix.wav",-1,-1,0,false,false]}')
    assert out["a5"] is False
    assert out["a6"] is False
    assert out["n"] == 8


def test_dispatch_missing_args_get_the_documented_defaults(dispatch_render):
    out = dispatch_render('{"func":"RenderProject","args":["D:/out/mix.wav"]}')
    assert (out["a2"], out["a3"], out["a4"]) == (-1, -1, 0)
    assert "a5" not in out
    assert out["a6"] is False
    assert "a7" not in out and "a8" not in out
    assert out["n"] == 8


def test_dispatch_numeric_strings_are_coerced(dispatch_render):
    out = dispatch_render('{"func":"RenderProject","args":["D:/out/mix.wav","2","5","1",false,false,"-60"]}')
    assert (out["a2"], out["a3"], out["a4"], out["a7"]) == (2, 5, 1, -60)


def test_dispatch_empty_path_is_rejected_without_calling_the_handler(dispatch_render):
    out = dispatch_render('{"func":"RenderProject","args":[""]}')
    assert out["ok"] is False
    assert out["error"] == "RenderProject requires output_path (string)"
    assert "n" not in out  # RenderProject was never called


def test_dispatch_non_string_path_is_rejected(dispatch_render):
    out = dispatch_render('{"func":"RenderProject","args":[42]}')
    assert out["ok"] is False
    assert out["error"] == "RenderProject requires output_path (string)"
    assert "n" not in out


# Offline media

OFFLINE = '{takes = {{source = {file = "/rec/kick.wav", rate = 0}}}}'
ONLINE = '{takes = {{source = {file = "/rec/bass.wav", rate = 44100}}}}'
GONE = '{takes = {{source = {file = "/rec/gone.wav", rate = 0}}}}'
MIDI = '{takes = {{midi = true, source = {}}}}'
GENERATED = '{takes = {{source = {file = "", rate = 0}}}}'
REVERSED_OFFLINE = '{takes = {{source = {file = "", rate = 0, parent = {file = "/rec/kick.wav", rate = 0}}}}}'
OFFLINE_SECOND_TAKE = ('{takes = {{source = {file = "/rec/a.wav", rate = 44100}},'
                       ' {source = {file = "/rec/b.wav", rate = 0}}}}')


def render_with_media(render_call, lua_tmp, *items):
    target = (lua_tmp / "mix.wav").as_posix()
    return render_call(
        stub_render_reaper(action_lua=make_file_action(target)) + "\nmedia = {" + ", ".join(items) + "}",
        f'RenderProject("{target}", -1, -1, 0, nil)',
    )


@pytest.mark.parametrize("item", [OFFLINE, REVERSED_OFFLINE, OFFLINE_SECOND_TAKE])
def test_render_brings_offline_media_online_first(render_call, lua_tmp, item):
    out = render_with_media(render_call, lua_tmp, ONLINE, item)
    assert out["commands"] == [40101, 42230]
    assert all(rate > 0 for rate in out["rates_at_render"])
    assert "missing_files" not in out["response"]


@pytest.mark.parametrize("items", [(), (ONLINE,), (MIDI,), (GENERATED,), (ONLINE, MIDI, GENERATED)])
def test_render_leaves_media_alone_when_nothing_is_offline(render_call, lua_tmp, items):
    assert render_with_media(render_call, lua_tmp, *items)["commands"] == [42230]


def test_render_names_the_files_reaper_could_not_find_once_each(render_call, lua_tmp):
    out = render_with_media(render_call, lua_tmp, ONLINE, GONE, GONE, OFFLINE)
    assert out["response"]["ok"] is True
    assert out["response"]["missing_files"] == ["/rec/gone.wav"]


@pytest.mark.parametrize("name, listed", [
    ("C:/rec/gone.wav", True), ("C:\\\\rec\\\\gone.wav", True), ("\\\\\\\\nas\\\\gone.wav", True),
    ("gone.wav", False), ("rec/gone.wav", False),
])
def test_only_full_paths_are_called_missing(render_call, lua_tmp, name, listed):
    out = render_with_media(render_call, lua_tmp, '{takes = {{source = {file = "' + name + '", rate = 48000}}}}')
    assert ("missing_files" in out["response"]) is listed


def test_a_refused_render_does_not_touch_the_media(render_call, lua_tmp):
    target = lua_tmp / "mix.wav"
    target.write_bytes(b"RIFF")
    out = render_call(
        stub_render_reaper() + "\nmedia = {" + OFFLINE + "}",
        f'RenderProject("{target.as_posix()}", -1, -1, 0, nil)',
    )
    assert out["response"]["ok"] is False
    assert "commands" not in out or not out["commands"]
