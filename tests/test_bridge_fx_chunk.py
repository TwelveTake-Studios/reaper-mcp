import json
import os
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"

CHUNK = """<TRACK
  NAME "Bass <DI>"
  <FXCHAIN
    SHOW 0
    LASTSEL 0
    DOCKED 0
    BYPASS 0 0 0
    <LV2 "LV2: GxAmplifier-X (Guitarix team)" urn:gx 0 ""
      CFG 0 1000 100 ""
      P gain 0.5
    >
    FLOATPOS 0 0 0 0
    FXID {1}
    WAK 0 0
    BYPASS 0 0 0
    <VST "VST: ReaComp (Cockos)" reacomp.vst.so 0 "" 1919247213<56535472636D7072656163> ""
      bWNlcu5e7f4=
      AAAA
    >
    FLOATPOS 0 0 0 0
    FXID {2}
    <PARMENV 3:3 0 1 0.5
      PT 0 0.5 0
    >
    WAK 0 0
    BYPASS 1 0 0
    <CLAP "CLAP: Surge XT (Surge Synth Team)" org.surge-synth-team.surge-xt ""
      CFG 4 760 3 ""
      <IN_PINS
      >
      <OUT_PINS
      >
      U3VyZ2U=
    >
    <COMMENT
      bm90ZQ==
    >
    WAK 0 0
    BYPASS 0 0 0
    <JS "a <weird> name" ""
      0 - - -
    >
    WAK 0 0
    BYPASS 0 0 0
    <AU "AU: AUDelay (Apple)" "Apple: AUDelay" "" 1635083896<56535441554479417070>
      YmJiYg==
    >
    WAK 0 0
    BYPASS 0 0 0
    <VST "VST3: EZkeys 2 (Toontrack)" EZkeys_2.vst3 0 "" 740364727{ABCDEF019182FAEB546F6F6E455A6B32} ""
      AAAAAA==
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
"""

STUB = """
ext_state = {}
clock = 1000
reaper = {
    GetResourcePath = function() return RESOURCE end,
    RecursiveCreateDirectory = function() return 1 end,
    ShowConsoleMsg = function() end,
    defer = function() end,
    GetExtState = function(section, key) return ext_state[section .. "/" .. key] or "" end,
    SetExtState = function(section, key, value) ext_state[section .. "/" .. key] = value end,
    DeleteExtState = function(section, key) ext_state[section .. "/" .. key] = nil end,
    time_precise = function() clock = clock + 0.01; return clock end,
    atexit = function() end,
    EnumerateFiles = function(dir, i) return list_dir(dir, i) end,
    GetTrack = function(_, i) return chunks[i + 1] and {chunk = chunks[i + 1]} or nil end,
    GetMasterTrack = function() return {chunk = chunks[1]} end,
    GetTrackStateChunk = function(t) return true, t.chunk end,
}
"""


@pytest.fixture
def send(tmp_path):
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    mailbox = tmp_path / "Scripts" / "mcp_bridge_data"
    mailbox.mkdir(parents=True)
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)

    def list_dir(directory, index):
        if index < 0:
            return None
        names = sorted(os.listdir(mailbox))
        return names[index] if index < len(names) else None

    lua.globals().list_dir = list_dir
    lua.globals().RESOURCE = str(tmp_path).replace("\\", "/")
    lua.execute(STUB)
    lua.globals().chunks = lua.table(CHUNK, "<TRACK\nNAME empty\n>\n", CHUNK.replace("\n", "\r\n"))
    lua.execute(BRIDGE.read_text(encoding="utf-8"))

    def call(func, *args):
        (mailbox / "request_1.json").write_text(
            json.dumps({"func": func, "args": list(args), "id": "x"}), encoding="utf-8")
        lua.globals().main()
        answer = mailbox / "response_1.json"
        response = json.loads(answer.read_text(encoding="utf-8"))
        answer.unlink()
        return response

    return call


@pytest.mark.parametrize("fx_index, header, last_line", [
    (0, '<LV2 "LV2: GxAmplifier-X (Guitarix team)"', "P gain 0.5"),
    (1, '<VST "VST: ReaComp (Cockos)"', "AAAA"),
    (2, '<CLAP "CLAP: Surge XT (Surge Synth Team)"', "U3VyZ2U="),
    (3, '<JS "a <weird> name" ""', "0 - - -"),
    (4, '<AU "AU: AUDelay (Apple)"', "YmJiYg=="),
    (5, '<VST "VST3: EZkeys 2 (Toontrack)"', "AAAAAA=="),
])
def test_every_plugin_type_is_found_at_its_index(send, fx_index, header, last_line):
    out = send("GetFXChunk", 0, fx_index)
    assert out["ok"] is True, out
    assert out["chunk"].startswith(header)
    lines =[line.strip() for line in out["chunk"].splitlines()]
    assert lines[0].startswith(header)
    assert lines[-2:] == [last_line, ">"]
    assert out["fx_index"] == fx_index


def test_nested_blocks_stay_inside_the_plugin_and_siblings_stay_out(send):
    clap = send("GetFXChunk", 0, 2)["chunk"]
    assert "<IN_PINS" in clap and "<OUT_PINS" in clap
    assert "COMMENT" not in clap
    assert "PARMENV" not in send("GetFXChunk", 0, 1)["chunk"]


def test_input_and_take_fx_are_not_part_of_the_chain(send):
    out = send("GetFXChunk", 0, 6)
    assert out["ok"] is False and out["error"] == "FX not found at index 6"


def test_crlf_chunks_and_the_master_track(send):
    assert send("GetFXChunk", 2, 2)["chunk"].strip().startswith("<CLAP")
    assert send("GetFXChunk", -1, 0)["chunk"].strip().startswith("<LV2")


def test_track_without_a_chain_and_missing_track(send):
    assert send("GetFXChunk", 1, 0)["error"] == "No FX chain found on track"
    assert send("GetFXChunk", 9, 0)["error"] == "Track not found"
