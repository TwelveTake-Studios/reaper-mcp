"""How add_reverse_reverb finds where a line starts, on audio written for each case."""
import math
import random
import struct
import wave
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

BRIDGE = Path(__file__).resolve().parent.parent / "reaper_mcp_bridge.lua"
RATE = 48000
SETTINGS = {"snap_s": 1.0, "quiet_db": 20.0, "min_silence_s": 0.05, "opening_db": -4.0, "phrase_s": 0.25, "search_s": 0.4}


@pytest.fixture(scope="module")
def finder():
    source = BRIDGE.read_text(encoding="utf-8")
    start = source.index("-- Reverse reverb\n")
    block = source[start:source.index("    local function add_item(", start)].replace(";(function()", "", 1)
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lua.execute("function finite(x) return type(x) == 'number' and x == x and math.abs(x) ~= math.huge end\n"
                + block + "\nread, find = wav_levels, find_word")
    return lua


def db(x):
    return 10 ** (x / 20)


def write(path, sounds, seconds=6.0, width=3, noise=-60):
    rng = random.Random(1)
    frames = bytearray()
    for n in range(int(seconds * RATE)):
        t = n / RATE
        level = next((g for a, b, g in sounds if a <= t < b), None)
        v = db(noise) * rng.uniform(-1, 1) if level is None else db(level) * math.sin(2 * math.pi * 330 * t)
        sample = struct.pack("<i", int(v * (2 ** (8 * width - 1) - 1)))[:width]
        frames += sample * 2
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(width)
        w.setframerate(RATE)
        w.writeframes(bytes(frames))


def start_of(lua, path, asked, **changes):
    if not str(path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    levels = lua.globals().read(path.as_posix())
    assert not isinstance(levels, tuple), levels
    return lua.globals().find(levels, 10.0, asked, lua.table_from({**SETTINGS, **changes}))


@pytest.mark.parametrize("width", [2, 3, 4])
def test_levels_are_read_from_every_wav_reaper_writes_as_pcm(finder, tmp_path, width):
    write(tmp_path / "a.wav", [(1.0, 3.0, -12)], seconds=3.0, width=width)
    levels = finder.globals().read((tmp_path / "a.wav").as_posix())
    assert levels.n * levels.hop == pytest.approx(3.0, abs=0.01)
    assert 20 * math.log10(levels.peak[levels.n - 10]) == pytest.approx(-12, abs=0.2)


@pytest.mark.parametrize("asked", [12.2, 13.0, 13.8])
def test_the_line_is_found_from_a_rough_time(finder, tmp_path, asked):
    write(tmp_path / "a.wav", [(3.0, 5.0, -12)])
    assert start_of(finder, tmp_path / "a.wav", asked).word == pytest.approx(13.0, abs=0.005)


def test_a_faint_pickup_is_passed_over_and_a_strong_one_is_not(finder, tmp_path):
    write(tmp_path / "faint.wav", [(2.75, 2.88, -22), (3.0, 5.0, -12)])
    write(tmp_path / "strong.wav", [(2.75, 2.88, -13), (3.0, 5.0, -12)])
    assert start_of(finder, tmp_path / "faint.wav", 12.8).word == pytest.approx(13.0, abs=0.005)
    assert start_of(finder, tmp_path / "strong.wav", 13.0).word == pytest.approx(12.75, abs=0.005)


def test_the_swell_is_made_from_the_strong_part_but_lands_on_the_start(finder, tmp_path):
    write(tmp_path / "a.wav", [(3.0, 3.18, -12), (3.3, 5.0, -10)])
    found = start_of(finder, tmp_path / "a.wav", 13.3)
    assert found.word == pytest.approx(13.0, abs=0.005)
    assert found.body == pytest.approx(3.3, abs=0.01)


def test_the_line_before_is_not_taken_for_the_start(finder, tmp_path):
    write(tmp_path / "a.wav", [(0.0, 2.3, -12), (3.0, 5.0, -12)])
    assert start_of(finder, tmp_path / "a.wav", 12.8).word == pytest.approx(13.0, abs=0.005)


def test_nothing_starting_nearby_is_no_word(finder, tmp_path):
    write(tmp_path / "a.wav", [(0.0, 6.0, -12)])
    assert start_of(finder, tmp_path / "a.wav", 13.0) is None
