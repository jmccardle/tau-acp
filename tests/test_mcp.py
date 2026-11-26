import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from tau_acp.mcp import McpFile, parse_servers
from tests.harness import (
    SCRIPTED,
    Raw,
    agent,
    gone,
    mcp_log,
    mcp_pid,
    mcp_server,
    scripted,
    text,
    until,
)

LEFT_OUT = "[image/png image left out:"  # τ says why: the mock provider takes no images


def call(tool: str, **args) -> str:
    return f"call {tool} {json.dumps(args)}"


async def run(conn, env, tool, *servers, **args):
    session = await conn.new_session(cwd=str(env.work), mcp_servers=list(servers))
    await conn.prompt(session_id=session.session_id, prompt=[text(call(tool, **args))])
    return session


@scripted
async def test_mcp_tool_reaches_the_model_and_back(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__echo", mcp_server(env), text="hello mcp")
        (started,) = editor.of("tool_call")
        (done,) = editor.of("tool_call_update")
        assert started.kind == "other"
        assert "mcp__test__echo" in started.title
        assert started.raw_input == {"text": "hello mcp"}
        assert done.status == "completed"
        assert done.content[0].content.text == "hello mcp"
        # the server ran in the session's cwd
        assert mcp_log(env)[0]["cwd"] == str(env.work)


@scripted
async def test_is_error_fails_the_call(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__fail", mcp_server(env))
        (done,) = editor.of("tool_call_update")
        assert done.status == "failed"
        assert done.content[0].content.text == "it failed"


@scripted
async def test_an_image_the_model_cannot_take_is_left_out_with_a_line(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__image", mcp_server(env))
        (done,) = editor.of("tool_call_update")
        assert done.status == "completed"
        assert done.content[0].content.text.startswith(f"before\n{LEFT_OUT}")


@scripted
async def test_structured_content_only_is_its_json(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__structured", mcp_server(env))
        (done,) = editor.of("tool_call_update")
        assert json.loads(done.content[0].content.text) == {"answer": 42}


@scripted
async def test_cancel_during_a_slow_call_cancels_the_mcp_request(env):
    async with agent(env, "-e", SCRIPTED) as (conn, _editor, _process):
        session = await conn.new_session(cwd=str(env.work), mcp_servers=[mcp_server(env)])
        slow = call("mcp__test__slow", seconds=60)
        prompt = asyncio.create_task(
            conn.prompt(session_id=session.session_id, prompt=[text(slow)])
        )
        await until(
            lambda: any(e.get("params", {}).get("name") == "slow" for e in mcp_log(env)),
            "the slow call to reach the MCP server",
        )
        await conn.cancel(session_id=session.session_id)
        assert (await prompt).stop_reason == "cancelled"
        await until(
            lambda: any(e.get("method") == "notifications/cancelled" for e in mcp_log(env)),
            "notifications/cancelled",
        )
        (cancelled,) = (e for e in mcp_log(env) if e.get("method") == "notifications/cancelled")
        call_id = next(e["id"] for e in mcp_log(env) if e.get("method") == "tools/call")
        assert cancelled["params"]["requestId"] == call_id


@scripted
async def test_paginated_tools_list(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__tool_4", mcp_server(env, PAGE_SIZE="3"))
        (done,) = editor.of("tool_call_update")
        assert done.content[0].content.text == "called tool_4"
        lists = [e for e in mcp_log(env) if e.get("method") == "tools/list"]
        assert len(lists) == 6  # 17 tools in pages of 3
        assert lists[1]["params"] == {"cursor": "3"}


@scripted
async def test_env_is_passed_to_the_server(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__env", mcp_server(env, TEST_SECRET="s3cret-value"))
        (done,) = editor.of("tool_call_update")
        assert done.content[0].content.text == "s3cret-value"


@scripted
async def test_mcp_tools_ask_permission_like_any_tool(env):
    ask = 'permissions.ask=["mcp__test__echo"]'
    async with agent(env, "-e", SCRIPTED, "--set", ask) as (conn, editor, _process):
        await run(conn, env, "mcp__test__echo", mcp_server(env), text="allowed")
        (asked, options) = editor.permissions[0]
        assert "mcp__test__echo" in asked.title
        assert {o.kind for o in options} >= {"allow_once", "reject_once"}
        (done,) = editor.of("tool_call_update")
        assert done.status == "completed"
    async with agent(env, "-e", SCRIPTED, "--set", ask, choice="reject_once") as (
        conn,
        editor,
        _process,
    ):
        await run(conn, env, "mcp__test__echo", mcp_server(env), text="refused")
        assert editor.of("tool_call_update")[-1].status == "failed"
        assert [e["params"]["arguments"]["text"] for e in _calls(env)] == ["allowed"]


def _calls(env):
    return [
        e for e in mcp_log(env) if e.get("method") == "tools/call" and e["params"]["name"] == "echo"
    ]


def stdio(**extra):
    return {"name": "s", "command": "run", "args": ["a"], "env": [], **extra}


def test_stdio_and_http_entries_are_written_as_claude_codes_mcp_json():
    held = parse_servers(
        [
            {
                "name": "files",
                "command": "srv",
                "args": ["-x"],
                "env": [{"name": "K", "value": "v"}],
            },
            {
                "type": "http",
                "name": "web",
                "url": "https://mcp.example/x",
                "headers": [{"name": "Authorization", "value": "Bearer t0ken"}],
            },
        ]
    )
    assert held.servers == {
        "files": {"command": "srv", "args": ["-x"], "env": {"K": "${TAU_ACP_MCP_0}"}},
        "web": {
            "type": "http",
            "url": "https://mcp.example/x",
            "headers": {"Authorization": "${TAU_ACP_MCP_1}"},
        },
    }
    assert held.environ == {"TAU_ACP_MCP_0": "v", "TAU_ACP_MCP_1": "Bearer t0ken"}
    assert "t0ken" not in repr(held)


def test_a_dollar_brace_in_a_command_argument_or_url_is_not_left_for_tau_to_expand():
    held = parse_servers(
        [
            stdio(command="${X}", args=["--k=${Y:-z}", "plain"]),
            {"type": "http", **stdio(name="w"), "url": "http://h/${Z}"},
        ]
    )
    assert held.servers["s"]["command"] == "${TAU_ACP_MCP_0}"
    assert held.servers["s"]["args"] == ["${TAU_ACP_MCP_1}", "plain"]
    assert held.servers["w"]["url"] == "${TAU_ACP_MCP_2}"
    assert held.environ == {
        "TAU_ACP_MCP_0": "${X}",
        "TAU_ACP_MCP_1": "--k=${Y:-z}",
        "TAU_ACP_MCP_2": "http://h/${Z}",
    }


@pytest.mark.parametrize(
    ("servers", "why"),
    [
        ("x", "must be an array"),
        ([{"command": "c"}], "string name"),
        ([stdio(name="a__b")], "without `__`"),
        ([stdio(name="a b")], "without `__`"),
        ([stdio(), stdio()], "two MCP servers"),
        ([stdio(type="sse", url="http://h")], "sse is false"),
        ([stdio(type="ws")], "unknown type"),
        ([stdio(command="")], "command must be"),
        ([stdio(args=[1])], "args must be"),
        ([stdio(env=[{"name": "K"}])], "unique {name, value}"),
        ([stdio(env=[{"name": "K", "value": "1"}, {"name": "K", "value": "2"}])], "unique"),
        ([{"type": "http", "name": "w", "url": 3}], "url must be"),
    ],
)
def test_malformed_servers_are_invalid_params(servers, why):
    with pytest.raises(Exception, match=why) as caught:
        parse_servers(servers)
    assert caught.value.code == -32602


def test_the_file_is_private_and_goes_to_tau_with_the_values_beside_it(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("TAU_MCP_CONFIG", raising=False)
    held = parse_servers([stdio(env=[{"name": "TOKEN", "value": "hunter2"}])])
    file = McpFile.write(held)
    assert stat.S_IMODE(file.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(file.path.stat().st_mode) == 0o600
    assert "hunter2" not in file.path.read_text()
    assert json.loads(file.path.read_text())["mcpServers"]["s"]["env"] == {
        "TOKEN": "${TAU_ACP_MCP_0}"
    }
    assert file.environ == {"TAU_ACP_MCP_0": "hunter2", "TAU_MCP_CONFIG": str(file.path)}
    assert file.serve_args == ("--set", "load.mcp=true")
    file.remove()
    assert list(tmp_path.iterdir()) == []


def test_a_file_tau_was_already_given_stays_before_ours(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("TAU_MCP_CONFIG", "/mine.json")
    file = McpFile.write(parse_servers([stdio()]))
    assert file.environ["TAU_MCP_CONFIG"] == f"/mine.json{os.pathsep}{file.path}"
    file.remove()


@scripted
async def test_the_serve_gets_the_file_the_values_and_the_extension_and_the_file_ends_with_it(env):
    async with agent(env, "-e", SCRIPTED) as (conn, _editor, _process):
        server = mcp_server(env, TEST_SECRET="s3cret${HOME}")
        session = await conn.new_session(cwd=str(env.work), mcp_servers=[server])
        (directory,) = env.runtime.iterdir()
        written = (directory / "mcp.json").read_text()
        assert "s3cret" not in written
        assert json.loads(written)["mcpServers"]["test"]["command"] == sys.executable
        pid = env.serve_records()[0]["pid"]
        assert str(directory / "mcp.json").encode() in Path(f"/proc/{pid}/environ").read_bytes()
        await conn.close_session(session_id=session.session_id)
        assert list(env.runtime.iterdir()) == []


@scripted
async def test_a_dollar_brace_in_a_value_reaches_the_server_as_it_was_sent(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        await run(conn, env, "mcp__test__env", mcp_server(env, TEST_SECRET="a${HOME}b"))
        (done,) = editor.of("tool_call_update")
        assert done.content[0].content.text == "a${HOME}b"


@scripted
async def test_no_servers_means_no_file_and_no_mcp_extension(env):
    async with agent(env) as (conn, _editor, _process):
        await conn.new_session(cwd=str(env.work), mcp_servers=[])
        assert list(env.runtime.iterdir()) == []
        pid = env.serve_records()[0]["pid"]
        assert b"TAU_MCP_CONFIG" not in Path(f"/proc/{pid}/environ").read_bytes()
        assert b"load.mcp" not in Path(f"/proc/{pid}/cmdline").read_bytes()


@scripted
async def test_http_is_advertised_and_sse_is_refused(env):
    # raw lines: the SDK's client drops http/sse entries it was not told the agent supports
    raw = await Raw.start(env)
    try:
        _, init = await raw.request("initialize", {"protocolVersion": 1})
        assert init["result"]["agentCapabilities"]["mcpCapabilities"] == {
            "http": True,
            "sse": False,
        }
        server = {"type": "sse", "name": "web", "url": "http://localhost:1/x", "headers": []}
        _, reply = await raw.request("session/new", {"cwd": str(env.work), "mcpServers": [server]})
        assert reply["error"]["code"] == -32602
        assert "web" in reply["error"]["message"]
        assert env.serve_records() == []
        assert list(env.runtime.iterdir()) == []
    finally:
        await raw.stop()


@scripted
async def test_a_server_that_does_not_start_is_an_error_notice_and_the_session_goes_on(env):
    async with agent(env, "-e", SCRIPTED) as (conn, editor, _process):
        broken = mcp_server(env, "broken", TEST_SECRET="hunter2")
        broken.command = str(env.work / "no-such-command")
        session = await conn.new_session(cwd=str(env.work), mcp_servers=[broken])
        await conn.prompt(session_id=session.session_id, prompt=[text("hi")])
        said = editor.text() + json.dumps([u.model_dump() for u in editor.updates], default=str)
        assert "broken" in said
        assert "hunter2" not in said


@scripted
async def test_closing_the_session_stops_the_server(env):
    async with agent(env, "-e", SCRIPTED) as (conn, _editor, _process):
        session = await conn.new_session(cwd=str(env.work), mcp_servers=[mcp_server(env)])
        await until(lambda: mcp_log(env), "the MCP server to start")
        pid = mcp_pid(env)
        await conn.close_session(session_id=session.session_id)
        await until(lambda: gone(pid), "the MCP server to stop")
