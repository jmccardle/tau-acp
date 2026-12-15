"""What τ's protocol 4 (τ 0.19) changes for an editor: a new session's root is an unset ``Config``
(its ``System`` node is node 2), a session may have no model at all, a line's model can be
cleared, and a cursor may carry a reference (``/cursor_model``). Real ``tau serve`` processes; the
editor is raw JSON-RPC, so that what is sent, and what is not, is seen exactly."""

import json
from pathlib import Path

import tau
from tau import Body

from tests.harness import Raw, scripted

UNMODEL = str(Path(__file__).with_name("unmodel.py"))
MODEL_OPTION = {
    "id": "model",
    "name": "Model",
    "category": "model",
    "type": "select",
    "options": [{"value": "m", "name": "m"}, {"value": "m2", "name": "m2"}],
}


def option(current: str) -> dict:
    return {**MODEL_OPTION, "currentValue": current}


def prompt(session: str, line: str) -> dict:
    return {"sessionId": session, "prompt": [{"type": "text", "text": line}]}


def updates(seen, kind):
    found = [m["params"]["update"] for m in seen if m.get("method") == "session/update"]
    return [u for u in found if u["sessionUpdate"] == kind]


def said(seen, kind="agent_message_chunk"):
    return "".join(u["content"]["text"] for u in updates(seen, kind))


async def start(env, *serve_args: str) -> Raw:
    raw = await Raw.start(env, *serve_args)
    _, response = await raw.request("initialize", {"protocolVersion": 1})
    assert "error" not in response, response
    return raw


async def new(raw: Raw, env) -> dict:
    _, response = await raw.request("session/new", {"cwd": str(env.work), "mcpServers": []})
    return response["result"]


async def load(raw: Raw, env, session: str) -> tuple[list, dict]:
    return await raw.request(
        "session/load", {"cwd": str(env.work), "sessionId": session, "mcpServers": []}
    )


def without_default_model(env) -> None:
    """τ's config with the mock models but no ``default_model``: τ 0.19 starts with none."""
    config = json.loads((env.home / "config.json").read_text())
    del config["default_model"]
    (env.home / "config.json").write_text(json.dumps(config))


def stored(env, session: str) -> tuple[list, int | None]:
    """The bodies on cursor 0's line and its reference, read from the session's files (its serve
    has stopped)."""
    opened = tau.Session.load(env.home / "sessions" / session)
    try:
        at = opened.cursor(0).at
        return [n.body for n in opened.tree.walk(at)], opened.reference(0)
    finally:
        opened.close()


@scripted
async def test_a_new_sessions_unset_root_is_not_replayed(env):
    raw = await start(env)
    try:
        session = (await new(raw, env))["sessionId"]
        _, response = await raw.request("session/prompt", prompt(session, "remember me"))
        assert response["result"] == {"stopReason": "end_turn"}
    finally:
        assert await raw.eof() == 0
    bodies, _ = stored(env, session)
    assert isinstance(bodies[0], Body.Config)
    assert bodies[0].config.data is None  # the unset root
    assert isinstance(bodies[1], Body.Config)  # the model it started with
    assert isinstance(bodies[2], Body.System)

    raw = await start(env)
    try:
        before, response = await load(raw, env, session)
        assert response["result"] == {"configOptions": [option("m")]}
        replayed = [u["sessionUpdate"] for m in before for u in [m["params"]["update"]]]
        assert set(replayed) == {"user_message_chunk", "agent_message_chunk"}
        assert said(before, "user_message_chunk") == "remember me"
        assert said(before) == "mock: remember me"
    finally:
        await raw.stop()


@scripted
async def test_a_session_without_a_model_offers_none_until_model_sets_one(env):
    without_default_model(env)
    raw = await start(env)
    try:
        result = await new(raw, env)
        assert "configOptions" not in result  # τ names no model: no select to show
        session = result["sessionId"]
        _, response = await raw.request(
            "session/set_config_option", {"sessionId": session, "configId": "model", "value": "m"}
        )
        assert response["error"]["code"] == -32602
        _, response = await raw.request("session/prompt", prompt(session, "hi"))
        assert response["error"]["code"] == -32603
        assert "no model is configured" in response["error"]["message"]
        assert "/model" in response["error"]["message"]

        before, response = await raw.request("session/prompt", prompt(session, "/model m"))
        assert response["result"] == {"stopReason": "end_turn"}
        assert updates(before, "config_option_update") == [
            {"sessionUpdate": "config_option_update", "configOptions": [option("m")]}
        ]
        before, response = await raw.request("session/prompt", prompt(session, "hi again"))
        assert response["result"] == {"stopReason": "end_turn"}
        assert said(before) == "mock: hi again"
    finally:
        assert await raw.eof() == 0
    bodies, _ = stored(env, session)
    assert isinstance(bodies[1], Body.System)  # started with no model: no Config before it


@scripted
async def test_a_cleared_model_takes_the_option_away(env):
    raw = await start(env, "-e", UNMODEL)
    try:
        result = await new(raw, env)
        assert result["configOptions"] == [option("m")]
        session = result["sessionId"]
        before, response = await raw.request("session/prompt", prompt(session, "/unmodel"))
        assert response["result"] == {"stopReason": "end_turn"}
        # Before τ 0.19's protocol nothing was sent, and the editor went on showing ``m``.
        assert updates(before, "config_option_update") == [
            {"sessionUpdate": "config_option_update", "configOptions": []}
        ]
        _, response = await raw.request(
            "session/set_config_option", {"sessionId": session, "configId": "model", "value": "m"}
        )
        assert response["error"]["code"] == -32602
        _, response = await raw.request("session/prompt", prompt(session, "/model m2"))
        assert response["result"] == {"stopReason": "end_turn"}
        before, response = await raw.request("session/prompt", prompt(session, "hi"))
        assert response["result"] == {"stopReason": "end_turn"}
        assert said(before) == "mock: hi"
    finally:
        await raw.stop()


@scripted
async def test_a_cursor_with_a_reference_is_followed_and_reloaded(env):
    raw = await start(env)
    try:
        session = (await new(raw, env))["sessionId"]
        _, response = await raw.request("session/prompt", prompt(session, "/cursor_model m2"))
        assert response["result"] == {"stopReason": "end_turn"}
        before, response = await raw.request("session/prompt", prompt(session, "hi"))
        assert response["result"] == {"stopReason": "end_turn"}
        assert said(before) == "mock: hi"
        # The cursor's own model is put on its line before the sample: the editor is told.
        assert updates(before, "config_option_update") == [
            {"sessionUpdate": "config_option_update", "configOptions": [option("m2")]}
        ]
    finally:
        assert await raw.eof() == 0
    _, reference = stored(env, session)
    assert reference is not None

    raw = await start(env)
    try:
        before, response = await load(raw, env, session)
        assert response["result"] == {"configOptions": [option("m2")]}
        assert said(before, "user_message_chunk") == "hi"
        assert said(before) == "mock: hi"
        before, response = await raw.request("session/prompt", prompt(session, "and again"))
        assert response["result"] == {"stopReason": "end_turn"}
        assert said(before) == "mock: and again"
    finally:
        await raw.stop()
