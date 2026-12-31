import asyncio
import json
import os

import pytest

import reaper_mcp_server as srv


def run(coro):
    return asyncio.run(coro)


def song(index, name, folder="/album", **extra):
    path = f"{folder}/{name}.rpp" if name else ""
    return {"index": index, "id": f"p{index}", "name": name, "path": path, "front": index == 0,
            "unsaved_changes": False, "length": 60, "tempo": 120, "track_count": 4, "changes": 1, **extra}


def mix(short_term, integrated, peak, **extra):
    return {"ok": True, "target": "master", "short_term_max_lufs": short_term, "integrated_lufs": integrated,
            "true_peak_dbtp": peak, "centroid_hz": 900, "bands": [1], **extra}


class Tabs:
    def __init__(self, projects, mixes=None):
        self.projects = projects
        self.mixes = mixes or {}
        self.calls = []
        self.faders = {p["id"]: 1.0 for p in projects}

    def front(self):
        return next(p for p in self.projects if p["front"])

    async def __call__(self, func, *args, timeout=None):
        self.calls.append((func, list(args), srv._project_for_call.get(), timeout))
        if func == "ListProjects":
            return {"ok": True, "projects": [dict(p) for p in self.projects]}
        if func == "SwitchProject":
            for p in self.projects:
                p["front"] = p["id"] == args[0]
            return {"ok": True, "project": dict(self.front())}
        if func == "MeasureMix":
            return dict(self.mixes[self.front()["name"]])
        if func == "GetMediaTrackInfo_Value":
            return {"ok": True, "ret": self.faders[self.front()["id"]]}
        if func == "SetMediaTrackInfo_Value":
            self.faders[self.front()["id"]] = args[2]
            self.front()["changes"] += 1
            return {"ok": True}
        if func == "OpenProjectTab":
            if "gone" in args[0]:
                return {"ok": False, "error": "No project file"}
            return {"ok": True, "already_open": "Storm" in args[0]}
        return {"ok": True}

    def of(self, func):
        return [c for c in self.calls if c[0] == func]


ALBUM = ["1. Intro", "2. Storm", "3. Storm (reprise)"]
MIXES = {"1. Intro": mix(-16.0, -20.0, -6.0), "2. Storm": mix(-8.0, -10.0, -0.5), "3. Storm (reprise)": mix(-10.0, -12.0, -3.0)}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setitem(srv._held_project, "id", None)
    monkeypatch.setattr(srv, "_mix_cache", {})


@pytest.fixture
def album(monkeypatch):
    tabs = Tabs([song(i, n) for i, n in enumerate(ALBUM)], MIXES)
    monkeypatch.setattr(srv, "reaper_call", tabs)
    return tabs


# Listing and switching

def test_the_list_shows_every_project_without_internal_fields(album):
    res = run(srv.list_open_projects())
    assert [p["name"] for p in res["projects"]] == ALBUM and res["working_in"] is None
    assert not {"id", "changes"} & set(res["projects"][0])


@pytest.mark.parametrize("wanted, index", [(1, 1), ("2. storm", 1), ("intro", 0), ("reprise", 2), ("/album/1. Intro.rpp", 0)])
def test_a_project_is_found_by_index_name_part_of_a_name_or_path(album, wanted, index):
    res = run(srv.switch_project(wanted))
    assert res["ok"] and res["project"]["index"] == index and res["held"] is True
    assert srv._held_project["id"] == f"p{index}"
    assert run(srv.list_open_projects())["working_in"] == ALBUM[index]


@pytest.mark.parametrize("wanted, message", [
    ("storm", "matches 2 open projects"), ("nothing", "No open project matches"), (7, "index 7"), ("  ", "index or name"),
])
def test_an_unclear_project_is_refused_and_nothing_moves(album, wanted, message):
    res = run(srv.switch_project(wanted))
    assert not res["ok"] and message in res["error"]
    assert album.of("SwitchProject") == [] and srv._held_project["id"] is None


def test_switching_without_hold_lets_go(album):
    run(srv.switch_project(1))
    assert run(srv.switch_project(2, hold=False))["held"] is False
    assert srv._held_project["id"] is None


# Safeguard

def sent_requests(monkeypatch, tmp_path, coro, answer=None):
    seen = []

    async def wait(func, args, timeout, calls):
        request = {"func": func}
        seen.append(request)
        return dict(answer or {"ok": True})
    monkeypatch.setattr(srv, "_send_and_wait", wait)
    monkeypatch.setitem(srv._bridge_check, "done", True)
    return seen, run(coro)


def written_request(monkeypatch, tmp_path, func, label=None):
    monkeypatch.setattr(srv, "BRIDGE_DIR", tmp_path)
    monkeypatch.setattr(srv, "BRIDGE_DIR_PROBLEM", None)
    monkeypatch.setitem(srv._bridge_check, "done", True)
    monkeypatch.setitem(srv._bridge_check, "claims_ok", True)
    kept = {}

    async def bridge():
        for _ in range(500):
            for path in tmp_path.glob("request_*.json"):
                text = path.read_text(encoding="utf-8")
                if text:
                    kept.update(json.loads(text))
                    path.unlink()
                    (tmp_path / path.name.replace("request", "response")).write_text(
                        json.dumps({"ok": True, "id": kept["id"]}), encoding="utf-8")
                    return
            await asyncio.sleep(0.005)

    async def both():
        token = srv.undo_label.set(label)
        try:
            await asyncio.gather(srv.reaper_call(func), bridge())
        finally:
            srv.undo_label.reset(token)
    run(both())
    return kept


def test_a_held_project_goes_with_every_edit(monkeypatch, tmp_path):
    assert "project" not in written_request(monkeypatch, tmp_path, "DeleteTrack")
    monkeypatch.setitem(srv._held_project, "id", "p1")
    assert written_request(monkeypatch, tmp_path, "DeleteTrack")["project"] == "p1"


@pytest.mark.parametrize("func", ["ListProjects", "SwitchProject", "OpenProjectTab"])
def test_choosing_a_project_is_never_held_and_never_an_undo_step(monkeypatch, tmp_path, func):
    monkeypatch.setitem(srv._held_project, "id", "p1")
    request = written_request(monkeypatch, tmp_path, func, label="MCP: match projects")
    assert "project" not in request and "undo" not in request


@pytest.mark.parametrize("answer, parts", [
    ({"still_open": True, "wanted_project": "1. Intro", "front_project": "2. Storm"},
     ["working in 1. Intro", "2. Storm is in front", "Nothing was changed", "switch_project"]),
    ({"still_open": False, "front_project": ""}, ["no longer open", "an unsaved project is in front", "switch_project"]),
])
def test_a_refused_edit_says_which_song_was_in_front(monkeypatch, tmp_path, answer, parts):
    _, res = sent_requests(monkeypatch, tmp_path, srv.reaper_call("DeleteTrack", 0),
                           {"ok": False, "wrong_project": True, **answer})
    assert not res["ok"] and all(part in res["error"] for part in parts)


@pytest.mark.parametrize("tool, args", [(srv.open_project, ("/album/x.rpp",)), (srv.create_project, ())])
def test_opening_a_project_moves_the_hold_to_it(album, tool, args):
    srv._held_project["id"] = "p2"
    run(tool(*args))
    assert srv._held_project["id"] == "p0"


# Measuring

def test_every_song_is_measured_in_its_own_tab_and_the_front_one_comes_back(album):
    res = run(srv.measure_projects())
    assert res["ok"] and [p["name"] for p in res["projects"]] == ALBUM
    assert [c[2] for c in album.of("MeasureMix")] == ["p0", "p1", "p2"]
    assert album.front()["index"] == 0
    assert res["spread_lu"] == {"loudest_passage": 8.0, "whole_song": 10.0}
    assert "bands" not in res["projects"][0] and res["projects"][0]["centroid_hz"] == 900
    assert "bands" in run(srv.measure_projects(bands=True))["projects"][0]


def test_only_songs_that_changed_are_measured_again(album):
    run(srv.measure_projects())
    run(srv.measure_projects())
    assert len(album.of("MeasureMix")) == 3
    album.projects[1]["changes"] += 1
    run(srv.measure_projects())
    assert [c[2] for c in album.of("MeasureMix")][3:] == ["p1"]


def test_listed_songs_only(album):
    res = run(srv.measure_projects(["reprise", 0, "3. Storm (reprise)"]))
    assert [p["index"] for p in res["projects"]] == [2, 0]
    assert not run(srv.measure_projects([]))["ok"]


def test_a_tab_brought_to_the_front_while_measuring_stops_it(album):
    album.mixes = {**MIXES, "2. Storm": {"ok": False, "wrong_project": True, "error": "moved"}}
    res = run(srv.measure_projects())
    assert not res["ok"] and res["error"] == "moved" and len(res["projects"]) == 1
    assert album.front()["index"] == 0


# Matching

def test_the_default_target_is_the_highest_level_every_song_can_reach(album):
    res = run(srv.match_projects())
    assert res["target_lufs"] == -11.0 and res["limited_by"] == "1. Intro"
    assert [p["gain_db"] for p in res["projects"]] == [5.0, -3.0, -1.0]
    assert all(p["new_true_peak_dbtp"] <= -1.0 for p in res["projects"])
    assert album.of("SetMediaTrackInfo_Value") == []


def test_a_target_a_song_cannot_reach_stops_at_the_true_peak_limit(album):
    res = run(srv.match_projects(target_lufs=-8.0))
    intro = res["projects"][0]
    assert intro["gain_db"] == 5.0 and intro["short_of_target_db"] == 3.0
    assert res["projects"][1]["gain_db"] == -0.5 and res["limited_by"] is None


def test_whole_song_matches_the_integrated_level(album):
    res = run(srv.match_projects(target_lufs=-20, basis="whole_song"))
    assert [p["gain_db"] for p in res["projects"]] == [0.0, -10.0, -8.0]


def test_apply_moves_each_songs_master_fader_in_its_own_tab(album):
    album.faders["p2"] = 0.5
    res = run(srv.match_projects(apply=True))
    assert res["ok"] and all(p["applied"] for p in res["projects"])
    assert album.faders["p0"] == pytest.approx(10 ** (5 / 20))
    assert album.faders["p1"] == pytest.approx(10 ** (-3 / 20))
    assert album.faders["p2"] == pytest.approx(0.5 * 10 ** (-1 / 20))
    assert [(c[1][:2], c[2]) for c in album.of("SetMediaTrackInfo_Value")] == [([-1, "D_VOL"], f"p{i}") for i in range(3)]
    assert album.front()["index"] == 0


def test_silent_songs_are_left_out_of_the_match(album):
    album.mixes = {**MIXES, "1. Intro": {"ok": True, "silent": True}}
    res = run(srv.match_projects())
    assert res["skipped"] == ["1. Intro"] and len(res["projects"]) == 2


def test_a_song_that_cannot_be_measured_stops_the_match(album):
    album.mixes = {**MIXES, "2. Storm": {"ok": False, "error": "Stop playback first"}}
    res = run(srv.match_projects(apply=True))
    assert not res["ok"] and "2. Storm: Stop playback first" in res["error"]
    assert album.of("SetMediaTrackInfo_Value") == []


@pytest.mark.parametrize("kwargs, message", [({"basis": "loud"}, "basis must be"), ({"target_lufs": float("nan")}, "target_lufs")])
def test_bad_match_settings_never_reach_reaper(album, kwargs, message):
    res = run(srv.match_projects(**kwargs))
    assert not res["ok"] and message in res["error"] and album.calls == []


# Splitting

def test_split_sends_only_what_was_given(reaper):
    run(srv.split_instrument_outputs(2, outputs=[{"channel": 3, "name": "Kick"}], bus_name="Drum Bus"))
    func, args = reaper.last
    assert func == "SplitInstrument" and reaper.last_timeout == srv.RENDER_TIMEOUT
    assert args == [{"track_index": 2, "outputs": [{"channel": 3, "name": "Kick"}], "bus_name": "Drum Bus",
                     "measure": True, "drop_silent": True, "audible_db": srv.MEASURE_AUDIBLE_DB}]
    assert "split_instrument_outputs" in srv.UNDO_STEP_TOOLS


@pytest.mark.parametrize("kwargs, message", [
    ({"outputs": [{"channel": 3}]}, "Output 1 must be"), ({"outputs": [{"channel": 3, "name": " "}]}, "Output 1 must be"),
    ({"start_time": 1}, "together"), ({"fx_index": -2}, "fx_index"),
])
def test_split_refuses_before_reaching_reaper(reaper, kwargs, message):
    res = run(srv.split_instrument_outputs(0, **kwargs))
    assert not res["ok"] and message in res["error"] and reaper.calls == []


# Sets

def test_a_set_lists_the_saved_projects_and_opens_again(monkeypatch, tmp_path):
    tabs = Tabs([song(0, "Intro", str(tmp_path)), song(1, "Storm", str(tmp_path)), song(2, "")])
    monkeypatch.setattr(srv, "reaper_call", tabs)
    res = run(srv.save_project_set(str(tmp_path / "Album")))
    assert res["ok"] and res["path"].endswith("Album.RPL") and len(res["projects"]) == 2 and "never been saved" in res["note"]
    again = run(srv.save_project_set(str(tmp_path / "Album")))
    assert not again["ok"] and "overwrite" in again["error"]
    lower = run(srv.save_project_set(str(tmp_path / "Lower.rpl")))
    assert lower["ok"] and os.path.basename(lower["path"]) == "Lower.rpl"
    opened = run(srv.open_project_set(res["path"]))
    assert opened["ok"] and [os.path.basename(p) for p in opened["opened"]] == ["Intro.rpp"]
    assert [os.path.basename(p) for p in opened["already_open"]] == ["Storm.rpp"]


def test_a_set_reports_the_projects_it_could_not_open(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "reaper_call", Tabs([song(0, "Intro")]))
    listing = tmp_path / "a.RPL"
    listing.write_text("sub/Intro.rpp\n\ngone.rpp\n", encoding="utf-8")
    res = run(srv.open_project_set(str(listing)))
    assert not res["ok"] and "1 of 2" in res["error"]
    assert res["opened"] == [str(tmp_path / "sub/Intro.rpp")] and res["failed"][0]["path"].endswith("gone.rpp")


def test_set_paths_that_cannot_work_are_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "reaper_call", Tabs([song(0, "")]))
    assert "full path" in run(srv.save_project_set("Album.RPL"))["error"]
    assert "saved yet" in run(srv.save_project_set(str(tmp_path / "Album")))["error"]
    assert "Could not read" in run(srv.open_project_set(str(tmp_path / "none.RPL")))["error"]


# Folder limits

@pytest.fixture
def limited(monkeypatch, tmp_path):
    inside = tmp_path / "Approved"
    inside.mkdir()
    tabs = Tabs([song(0, "Outside", str(tmp_path)), song(1, "Inside", str(inside))], {"Inside": mix(-10, -12, -2)})
    monkeypatch.setattr(srv, "reaper_call", tabs)
    monkeypatch.setattr(srv, "ALLOWED_PATHS", [os.path.realpath(str(inside))])
    monkeypatch.setattr(srv, "ACCESS_PROBLEM", None)
    monkeypatch.setattr(srv, "ALLOW_UNSAVED", True)
    return tabs, inside


def test_projects_outside_the_folders_are_hidden_and_cannot_be_reached(limited):
    tabs, _ = limited
    res = run(srv.list_open_projects())
    assert [p["name"] for p in res["projects"]] == ["Inside"] and "1 open project" in res["note"]
    assert "Outside" not in json.dumps(res)
    assert not run(srv.switch_project("Outside"))["ok"] and not run(srv.switch_project(0))["ok"]
    assert tabs.of("SwitchProject") == []
    assert [p["name"] for p in run(srv.measure_projects())["projects"]] == ["Inside"]


def test_a_set_cannot_open_a_project_outside_the_folders(limited):
    tabs, inside = limited
    listing = inside / "a.RPL"
    listing.write_text("../Outside.rpp\nInside.rpp\n", encoding="utf-8")
    res = run(srv.open_project_set(str(listing)))
    assert "Outside the folders" in res["failed"][0]["error"]
    assert [os.path.basename(c[1][0]) for c in tabs.of("OpenProjectTab")] == ["Inside.rpp"]
    refused = run(srv.open_project_set(str(inside.parent / "b.RPL")))
    assert not refused["ok"] and "REAPER_MCP_ALLOWED_PATHS" in refused["error"]


# Plugins offline

class Chain:
    def __init__(self, stuck=False):
        self.offline, self.stuck, self.calls = False, stuck, []

    async def __call__(self, func, *args, timeout=None):
        self.calls.append((func, list(args), timeout))
        if func == "TrackFX_SetOffline":
            self.offline = self.offline if self.stuck else args[2]
            return {"ok": True}
        return {"ok": True, "fx": [{"index": 0, "name": "VST3i: Drums", "offline": self.offline}]}


def test_a_plugin_goes_offline_and_comes_back(monkeypatch):
    chain = Chain()
    monkeypatch.setattr(srv, "reaper_call", chain)
    assert run(srv.track_fx_set_offline(2, 0)) == {"ok": True, "fx_name": "VST3i: Drums", "offline": True}
    assert chain.calls[0] == ("TrackFX_SetOffline", [2, 0, True], max(srv.FILE_TIMEOUT, srv.FX_LOAD_TIMEOUT))
    assert run(srv.track_fx_set_offline(2, 0, False))["offline"] is False and chain.offline is False
    assert "track_fx_set_offline" in srv.UNDO_STEP_TOOLS


def test_a_plugin_reaper_did_not_unload_is_reported(monkeypatch):
    monkeypatch.setattr(srv, "reaper_call", Chain(stuck=True))
    assert "kept VST3i: Drums online" in run(srv.track_fx_set_offline(0, 0))["error"]
    assert "No plugin 4" in run(srv.track_fx_set_offline(0, 4))["error"]
    assert not run(srv.track_fx_set_offline(-2, 0))["ok"]
