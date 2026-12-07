import asyncio
import json
import os

import pytest
from mcp.server.fastmcp import FastMCP

import reaper_mcp_server as srv


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def approved(tmp_path):
    folder = tmp_path / "Approved"
    folder.mkdir()
    return folder


class FakeReaper:
    def __init__(self, project=""):
        self.project = project
        self.calls = []
        self.labels = []

    async def __call__(self, func, *args, timeout=None):
        self.calls.append(func)
        self.labels.append(srv.undo_label.get())
        if func == "GetProjectFileName":
            return {"ok": True, "ret": self.project}
        return {"ok": True, "ret": 1}

    def edits(self):
        return [c for c in self.calls if c != "GetProjectFileName"]


@pytest.fixture
def limited(monkeypatch, approved):
    def apply(project="", allow_unsaved=True, allow_actions=False):
        fake = FakeReaper(project)
        monkeypatch.setattr(srv, "reaper_call", fake)
        monkeypatch.setattr(srv, "ALLOWED_PATHS", [os.path.realpath(str(approved))])
        monkeypatch.setattr(srv, "ACCESS_PROBLEM", None)
        monkeypatch.setattr(srv, "ALLOW_UNSAVED", allow_unsaved)
        monkeypatch.setattr(srv, "ALLOW_ACTIONS", allow_actions)
        return fake
    return apply


# Settings

def test_unset_means_no_limit():
    assert srv.parse_allowed_paths(None) == ([], None)
    assert srv.parse_allowed_paths("   ") == ([], None)


def test_several_folders_are_read(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    folders, problem = srv.parse_allowed_paths(f"{a}{os.pathsep}{b}{os.pathsep}")
    assert problem is None
    assert folders == [os.path.realpath(str(a)), os.path.realpath(str(b))]


def test_a_relative_folder_is_a_problem():
    folders, problem = srv.parse_allowed_paths("Projects")
    assert folders == [] and "not a full path" in problem


def test_a_list_with_no_folders_is_a_problem():
    folders, problem = srv.parse_allowed_paths(os.pathsep * 2)
    assert folders == [] and "lists no folders" in problem


@pytest.mark.parametrize("raw, expected", [(None, True), ("", True), ("0", False), ("off", False),
                                           ("No", False), ("1", True), ("yes", True)])
def test_switch_settings(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("REAPER_MCP_TEST_SWITCH", raising=False)
    else:
        monkeypatch.setenv("REAPER_MCP_TEST_SWITCH", raw)
    assert srv.setting_on("REAPER_MCP_TEST_SWITCH", True) is expected


def test_tool_list_is_read():
    assert srv.parse_tool_list(" run_action, ,open_project ") == ["run_action", "open_project"]
    assert srv.parse_tool_list(None) == []


# Path matching

def test_paths_inside_and_outside(approved, tmp_path):
    folders = [os.path.realpath(str(approved))]
    assert srv.path_is_approved(str(approved / "Song" / "song.rpp"), folders)
    assert srv.path_is_approved(str(approved), folders)
    assert not srv.path_is_approved(str(tmp_path / "Other" / "song.rpp"), folders)


def test_a_sibling_sharing_the_prefix_is_outside(approved, tmp_path):
    folders = [os.path.realpath(str(approved))]
    assert not srv.path_is_approved(str(tmp_path / "Approved2" / "song.rpp"), folders)


def test_dot_dot_cannot_climb_out(approved):
    folders = [os.path.realpath(str(approved))]
    assert not srv.path_is_approved(str(approved / ".." / "song.rpp"), folders)


@pytest.mark.parametrize("path", ["song.rpp", "", None, 5, "~/song.rpp"])
def test_anything_but_a_full_path_is_refused(approved, path):
    assert not srv.path_is_approved(path, [os.path.realpath(str(approved))])


def test_a_relative_path_is_refused_even_from_inside_the_folder(approved, monkeypatch):
    monkeypatch.chdir(approved)
    assert not srv.path_is_approved("song.rpp", [os.path.realpath(str(approved))])


def test_a_link_out_of_the_folder_is_followed(approved, tmp_path):
    outside = tmp_path / "Outside"
    outside.mkdir()
    link = approved / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create symbolic links")
    assert not srv.path_is_approved(str(link / "song.rpp"), [os.path.realpath(str(approved))])


@pytest.mark.skipif(os.name != "nt", reason="Windows paths ignore case")
def test_case_does_not_matter_on_windows(approved):
    folders = [os.path.realpath(str(approved))]
    assert srv.path_is_approved(str(approved).upper() + "\\song.rpp", folders)


# Tool calls

def test_no_limit_adds_no_bridge_call(monkeypatch):
    fake = FakeReaper()
    monkeypatch.setattr(srv, "reaper_call", fake)
    monkeypatch.setattr(srv, "ALLOWED_PATHS", [])
    assert run(srv.set_track_name(0, "Lead"))["ok"] is True
    assert "GetProjectFileName" not in fake.calls


def test_a_project_inside_is_worked_on(limited, approved):
    fake = limited(project=str(approved / "song.rpp"))
    assert run(srv.set_track_name(0, "Lead"))["ok"] is True
    assert fake.calls[0] == "GetProjectFileName"
    assert fake.edits()


def test_a_project_outside_is_refused(limited, tmp_path):
    fake = limited(project=str(tmp_path / "Private" / "song.rpp"))
    out = run(srv.set_track_name(0, "Lead"))
    assert out["ok"] is False
    assert "not inside a folder listed in REAPER_MCP_ALLOWED_PATHS" in out["error"]
    assert out["project"] == str(tmp_path / "Private" / "song.rpp")
    assert fake.edits() == []


def test_reading_an_outside_project_is_refused_too(limited, tmp_path):
    fake = limited(project=str(tmp_path / "Private" / "song.rpp"))
    assert run(srv.get_project_summary())["ok"] is False
    assert fake.edits() == []


def test_an_unsaved_project_follows_its_setting(limited):
    limited()
    assert run(srv.set_track_name(0, "Lead"))["ok"] is True
    fake = limited(allow_unsaved=False)
    out = run(srv.set_track_name(0, "Lead"))
    assert out["ok"] is False and "REAPER_MCP_ALLOW_UNSAVED" in out["error"]
    assert fake.edits() == []


def test_create_project_is_refused_when_unsaved_projects_are(limited):
    fake = limited(allow_unsaved=False)
    out = run(srv.create_project())
    assert out["ok"] is False and "create_project" in out["error"]
    assert fake.calls == []
    fake = limited(allow_unsaved=True)
    assert run(srv.create_project())["ok"] is True


def test_open_project_needs_an_approved_file_but_not_an_approved_current_project(limited, approved, tmp_path):
    fake = limited(project=str(tmp_path / "Private" / "song.rpp"))
    assert run(srv.open_project(str(approved / "song.rpp")))["ok"] is True
    assert fake.calls == ["Main_openProject"]
    fake = limited(project=str(approved / "song.rpp"))
    out = run(srv.open_project(str(tmp_path / "Private" / "song.rpp")))
    assert out["ok"] is False and "path" in out["error"]
    assert fake.calls == []


def test_insert_audio_file_outside_is_refused(limited, approved, tmp_path):
    fake = limited(project=str(approved / "song.rpp"))
    out = run(srv.insert_audio_file(0, str(tmp_path / "Private" / "take.wav"), 0.0))
    assert out["ok"] is False and "file_path" in out["error"]
    assert fake.calls == []


@pytest.mark.parametrize("tool, args", [("render_project", ()), ("render_region", (0,))])
def test_rendering_outside_is_refused(limited, approved, tmp_path, tool, args):
    fake = limited(project=str(approved / "song.rpp"))
    out = run(getattr(srv, tool)(*args, output_path=str(tmp_path / "Private" / "mix.wav")))
    assert out["ok"] is False and "output_path" in out["error"]
    assert out["output_path"] == str(tmp_path / "Private" / "mix.wav")
    assert fake.calls == []


def test_a_relative_render_path_is_refused(limited, approved):
    fake = limited(project=str(approved / "song.rpp"))
    out = run(srv.render_project("mix.wav"))
    assert out["ok"] is False
    assert fake.calls == []


@pytest.mark.parametrize("tool, arg", [("run_action", 40001), ("run_action_by_name", "Track: Insert new track")])
def test_actions_follow_their_setting(limited, approved, tool, arg):
    fake = limited(project=str(approved / "song.rpp"))
    out = run(getattr(srv, tool)(arg))
    assert out["ok"] is False and "REAPER_MCP_ALLOW_ACTIONS" in out["error"]
    assert fake.calls == []
    fake = limited(project=str(approved / "song.rpp"), allow_actions=True)
    run(getattr(srv, tool)(arg))
    assert fake.edits()


def test_a_settings_problem_refuses_every_tool(monkeypatch):
    fake = FakeReaper()
    monkeypatch.setattr(srv, "reaper_call", fake)
    monkeypatch.setattr(srv, "ACCESS_PROBLEM", "REAPER_MCP_ALLOWED_PATHS is set but lists no folders")
    out = run(srv.get_track_count())
    assert out == {"ok": False, "error": "REAPER_MCP_ALLOWED_PATHS is set but lists no folders"}
    assert fake.calls == []


def test_the_project_check_is_not_an_undo_step(limited, approved):
    fake = limited(project=str(approved / "song.rpp"))
    run(srv.set_track_name(0, "Lead"))
    assert fake.labels[0] is None
    assert fake.labels[1] == "MCP: set track name"


def test_a_tool_called_from_a_tool_is_checked_once(limited, approved):
    fake = limited(project=str(approved / "song.rpp"))
    inner = srv._within_allowed_paths(srv.get_track_count, "get_track_count")

    async def outer_body():
        await inner()
        return await inner()

    outer = srv._within_allowed_paths(outer_body, "outer")
    run(outer())
    assert fake.calls.count("GetProjectFileName") == 1


def test_every_tool_is_checked():
    names = {tool.name for tool in srv.mcp._tool_manager.list_tools()}
    assert names <= set(srv.ACCESS_CHECKED_TOOLS)
    for name in names:
        assert getattr(srv.mcp._tool_manager.get_tool(name).fn, "limits_access", False), name


def test_every_tool_with_a_file_path_is_listed():
    for tool in srv.mcp._tool_manager.list_tools():
        params = tool.parameters.get("properties", {})
        file_params = [p for p in params if "path" in p or p.endswith("file")]
        if file_params:
            assert srv.PATH_ARGUMENTS.get(tool.name) in file_params, tool.name


# Disabled tools

def test_disabled_tools_are_not_offered():
    server = FastMCP("scratch")

    @server.tool()
    async def run_action(action_id: int) -> dict:
        return {}

    @server.tool()
    async def get_track_count() -> dict:
        return {}

    removed, unknown = srv.remove_disabled_tools(["run_action", "no_such_tool"], server)
    assert removed == ["run_action"] and unknown == ["no_such_tool"]
    assert [t.name for t in server._tool_manager.list_tools()] == ["get_track_count"]


def test_summary_reports_what_is_in_force(monkeypatch, approved):
    monkeypatch.setattr(srv, "ACCESS_PROBLEM", None)
    monkeypatch.setattr(srv, "ALLOWED_PATHS", [str(approved)])
    monkeypatch.setattr(srv, "ALLOW_UNSAVED", False)
    monkeypatch.setattr(srv, "ALLOW_ACTIONS", False)
    monkeypatch.setattr(srv, "DISABLED_TOOLS_REMOVED", ["run_action"])
    monkeypatch.setattr(srv, "DISABLED_TOOLS_UNKNOWN", ["typo_tool"])
    assert srv.access_summary() == [
        f"access: limited to {approved}",
        "access: unsaved projects refused",
        "access: run_action and run_action_by_name refused",
        "disabled tools: run_action",
        "REAPER_MCP_DISABLED_TOOLS names no such tool: typo_tool",
    ]
    monkeypatch.setattr(srv, "ALLOWED_PATHS", [])
    monkeypatch.setattr(srv, "DISABLED_TOOLS_REMOVED", [])
    monkeypatch.setattr(srv, "DISABLED_TOOLS_UNKNOWN", [])
    assert srv.access_summary() == ["access: not limited (REAPER_MCP_ALLOWED_PATHS is not set)"]


# Bridge

STUB = """
reaper = {
    GetResourcePath = function() return RESOURCE end,
    RecursiveCreateDirectory = function() return 1 end,
    ShowConsoleMsg = function() end,
    defer = function() end,
    GetExtState = function() return "" end,
    SetExtState = function() end,
    DeleteExtState = function() end,
    time_precise = function() return 1000 end,
    atexit = function() end,
    EnumerateFiles = function(dir, i) return list_dir(dir, i) end,
    EnumProjects = function(i, buf) return {}, PROJECT_FILE end,
}
"""


@pytest.mark.parametrize("project", ["C:/Music/Approved/song.rpp", ""])
def test_bridge_reports_the_open_project_file(tmp_path, project):
    lupa = pytest.importorskip("lupa")
    if not str(tmp_path).isascii():
        pytest.skip("Lua io.open decodes filenames in the ANSI code page; needs an ASCII path")
    mailbox = tmp_path / "Scripts" / "mcp_bridge_data"
    mailbox.mkdir(parents=True)
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)

    def list_dir(directory, index):
        names = sorted(os.listdir(mailbox))
        return names[index] if 0 <= index < len(names) else None

    lua.globals().list_dir = list_dir
    lua.globals().RESOURCE = str(tmp_path).replace("\\", "/")
    lua.globals().PROJECT_FILE = project
    lua.execute(STUB)
    lua.execute(srv.bundled_bridge_script().read_text(encoding="utf-8"))
    (mailbox / "request_1.json").write_text(
        json.dumps({"func": "GetProjectFileName", "args": [], "id": "x"}), encoding="utf-8")
    lua.globals().main()
    response = json.loads((mailbox / "response_1.json").read_text(encoding="utf-8"))
    assert response["ok"] is True
    assert response["ret"] == project


@pytest.mark.parametrize("tool, args", [("get_project_file_fx", ()), ("import_fx_from_project", (0, 0, 0))])
def test_reading_another_project_outside_is_refused(limited, approved, tmp_path, tool, args):
    fake = limited(project=str(approved / "song.rpp"))
    outside = tmp_path / "Private" / "other.rpp"
    outside.parent.mkdir()
    outside.write_text("<REAPER_PROJECT\n>\n", encoding="utf-8")
    out = run(getattr(srv, tool)(str(outside), *args))
    assert out["ok"] is False and out["rpp_path"] == str(outside)
    assert fake.calls == []
