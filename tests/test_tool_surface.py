"""A ceiling on the tools/list payload, and a guard on the schema slimming.

Every client pays for this payload on every turn of every session. v1.6.0 added roughly
28,000 bytes in one release and nothing flagged it, which is the whole reason this file
exists: the slimming work is only durable if something fails when it is undone.

Raising CEILING_BYTES is a deliberate act. If a change genuinely needs more room, raise
it in the same commit and say why in the message. Do not raise it to make CI green.
"""

import json

import pytest

import reaper_mcp_server as srv

CEILING_BYTES = 137_500

DESCRIPTION_CEILING_BYTES = 56_300


def tools_list_payload():
    """The tool list as a client receives it, in the shape tools/list serializes."""
    payload = []
    for t in srv.mcp._tool_manager.list_tools():
        entry = {"name": t.name, "description": t.description or "", "inputSchema": t.parameters}
        if t.annotations is not None:
            entry["annotations"] = t.annotations.model_dump(exclude_none=True)
        payload.append(entry)
    return payload


def test_payload_stays_under_ceiling():
    size = len(json.dumps(tools_list_payload()))
    assert size < CEILING_BYTES, (
        f"tools/list payload is {size:,} bytes, over the {CEILING_BYTES:,} byte ceiling.\n"
        "Trim descriptions, or raise CEILING_BYTES deliberately and explain why in the commit."
    )


def test_schema_titles_stay_stripped():
    """Guards the ~16KB title strip.

    Pydantic emits a title for every parameter ('Track Index' beside track_index) plus a
    root title per tool. They are annotation-only. If a future MCP SDK bump reorders
    registration so slim_tool_schemas() runs too early, this catches it.
    """
    def titles(node):
        if isinstance(node, dict):
            found = [node["title"]] if isinstance(node.get("title"), str) else []
            return found + [t for value in node.values() for t in titles(value)]
        if isinstance(node, list):
            return [t for value in node for t in titles(value)]
        return []

    assert titles([t["inputSchema"] for t in tools_list_payload()]) == []


def test_slimming_is_idempotent():
    """Safe to call more than once: a second pass must find nothing left to remove."""
    assert srv.slim_tool_schemas() == 0


def test_descriptions_carry_no_leading_indentation():
    """Python strips docstring indentation at compile time only from 3.13 onward.

    On 3.10 through 3.12 every tool would otherwise ship its own indentation to the
    model on every turn: 5,364 bytes across this surface, carrying no information.
    It also made the payload size differ by interpreter, which is how it was found.
    """
    offenders = [
        t["name"] for t in tools_list_payload()
        if any(line[:1] in (" ", "\t") for line in t["description"].splitlines()[1:2])
    ]
    assert not offenders, f"descriptions still indented (run on <3.13 to see it): {offenders}"


def test_description_normalization_is_idempotent():
    assert srv.normalize_tool_descriptions() == 0


def test_description_bytes_stay_under_ceiling():
    """The half of the payload this project actually controls.

    Schema bytes come from Pydantic and move when it does. Descriptions come from our
    own docstrings, so this is the number that catches a v1.6.0-style release adding
    28,000 bytes without anyone noticing.
    """
    total = sum(len(t["description"]) for t in tools_list_payload())
    assert total < DESCRIPTION_CEILING_BYTES, (
        f"tool descriptions total {total:,} bytes, over the "
        f"{DESCRIPTION_CEILING_BYTES:,} byte ceiling. Trim docstrings, or raise the "
        "ceiling deliberately and explain why in the commit."
    )


def test_every_tool_has_a_description():
    """A tool with no description is unusable by a model and free to fix."""
    missing = [t["name"] for t in tools_list_payload() if not t["description"].strip()]
    assert not missing, f"tools with no description: {missing}"


@pytest.mark.parametrize(
    ("tool", "required", "optional"),
    [
        ("insert_track", {}, ["index"]),
        ("render_project", {"output_path": "mix.wav"}, ["start_time", "end_time", "delay_seconds"]),
        ("measure_loudness", {}, ["item_index", "start_time", "end_time"]),
        ("measure_spectrum", {}, ["item_index", "start_time", "end_time"]),
        ("render_region", {"region_index": 0, "output_path": "mix.wav"}, ["delay_seconds"]),
    ],
)
def test_optional_numbers_accept_an_explicit_null(tool, required, optional):
    """The schema advertises "default": null for these, so a client may send null back."""
    model = srv.mcp._tool_manager.get_tool(tool).fn_metadata.arg_model
    for name in optional:
        args = model.model_validate({**required, name: None})
        assert getattr(args, name) is None


def test_no_tool_advertises_a_null_default_it_refuses():
    refused = []
    for tool in tools_list_payload():
        for name, prop in tool["inputSchema"].get("properties", {}).items():
            if "default" in prop and prop["default"] is None:
                types = [prop.get("type")] + [p.get("type") for p in prop.get("anyOf", [])]
                if "null" not in types:
                    refused.append(f"{tool['name']}.{name}")
    assert not refused, f"null is the advertised default but is refused: {refused}"


def test_a_track_name_that_looks_like_json_is_accepted():
    meta = srv.mcp._tool_manager.get_tool("insert_track").fn_metadata
    args = meta.arg_model.model_validate(meta.pre_parse_json({"name": "[1]"}))
    assert args.name == "[1]"
