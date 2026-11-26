"""The editor's MCP servers, handed to τ's ``mcp`` built-in (D24 section 12).

tau-acp starts no MCP server. It writes the servers of ``session/new`` to a ``.mcp.json``-format
file in a private directory and starts ``tau serve`` with ``TAU_MCP_CONFIG`` naming it and the
``mcp`` extension on. Every ``env`` and ``headers`` value goes to the serve's environment instead
of the file, and the file refers to it as ``${TAU_ACP_MCP_n}``: a secret is never on disk. The
same is done to a command, argument or URL that holds a ``${``, which τ would expand, and for which
its files have no escape. Nothing here prints a value.
"""

import json
import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tau_acp.jsonrpc import INVALID_PARAMS, RpcError, log

CONFIG_VARIABLE = "TAU_MCP_CONFIG"
SERVE_ARGS = ("--set", "load.mcp=true")
VARIABLE_PREFIX = "TAU_ACP_MCP_"
_NAME = re.compile(r"[A-Za-z0-9_-]+")  # τ's rule for a server name, which `__` also breaks


@dataclass(frozen=True)
class McpServers:
    """The editor's servers as τ reads them: ``servers`` is the ``mcpServers`` object of the file,
    ``environ`` what its ``${TAU_ACP_MCP_n}`` references name. Equal when the editor asked the
    same; neither is shown by ``repr``."""

    servers: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    environ: dict[str, str] = field(default_factory=dict, repr=False)

    def __bool__(self) -> bool:
        return bool(self.servers)


def parse_servers(servers: Any) -> McpServers:
    """The ``mcpServers`` of ``session/new`` as τ's ``.mcp.json`` entries; ``-32602`` for anything
    wrong, which does not repeat a value."""
    if not isinstance(servers, list):
        raise RpcError(INVALID_PARAMS, "mcpServers must be an array")
    held = _Held()
    for entry in servers:
        _entry(entry, held)
    return McpServers(held.servers, held.environ)


class _Held:
    def __init__(self) -> None:
        self.servers: dict[str, dict[str, Any]] = {}
        self.environ: dict[str, str] = {}

    def hide(self, value: str) -> str:
        """The text for ``value`` in the file: a reference to the serve's environment."""
        name = f"{VARIABLE_PREFIX}{len(self.environ)}"
        self.environ[name] = value
        return f"${{{name}}}"

    def plain(self, value: str) -> str:
        """``value`` as it is, unless τ would read a ``${`` in it."""
        return self.hide(value) if "${" in value else value


def _entry(entry: Any, held: _Held) -> None:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
        raise RpcError(INVALID_PARAMS, "an mcpServers entry needs a string name")
    name = entry["name"]
    if not _NAME.fullmatch(name) or "__" in name:
        raise RpcError(
            INVALID_PARAMS,
            f"MCP server name {name!r} must be ASCII letters, digits, _ and -, without `__`",
        )
    if name in held.servers:
        raise RpcError(INVALID_PARAMS, f"two MCP servers are named {name!r}")
    kind = entry.get("type", "stdio")
    if kind == "http":
        held.servers[name] = _http(name, entry, held)
    elif kind == "stdio":
        held.servers[name] = _stdio(name, entry, held)
    elif kind == "sse":
        raise RpcError(
            INVALID_PARAMS,
            f"MCP server {name!r}: tau-acp supports stdio and http MCP servers only "
            "(mcpCapabilities sse is false)",
        )
    else:
        raise RpcError(INVALID_PARAMS, f"MCP server {name!r}: unknown type {kind!r}")


def _stdio(name: str, entry: dict[str, Any], held: _Held) -> dict[str, Any]:
    command, args = entry.get("command"), entry.get("args", [])
    if not isinstance(command, str) or not command:
        raise RpcError(INVALID_PARAMS, f"MCP server {name!r}: command must be a string")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise RpcError(INVALID_PARAMS, f"MCP server {name!r}: args must be strings")
    env = _pairs(name, entry, "env", held)
    return {
        "command": held.plain(command),
        "args": [held.plain(a) for a in args],
        **({"env": env} if env else {}),
    }


def _http(name: str, entry: dict[str, Any], held: _Held) -> dict[str, Any]:
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        raise RpcError(INVALID_PARAMS, f"MCP server {name!r}: url must be a string")
    headers = _pairs(name, entry, "headers", held)
    return {"type": "http", "url": held.plain(url), **({"headers": headers} if headers else {})}


def _pairs(name: str, entry: dict[str, Any], key: str, held: _Held) -> dict[str, str]:
    """The ``{name, value}`` list ``key`` of an entry, as an object whose values are hidden."""
    items = entry.get(key, [])
    try:
        pairs = {item["name"]: item["value"] for item in items}
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in pairs.items())
        assert len(pairs) == len(items)
    except (TypeError, KeyError, AssertionError):
        raise RpcError(
            INVALID_PARAMS, f"MCP server {name!r}: {key} must be unique {{name, value}} strings"
        ) from None
    return {k: held.hide(v) for k, v in pairs.items()}


class McpFile:
    """The private directory (mode 700) of a session's ``mcp.json`` (mode 600): it is made with
    ``write`` and removed with ``remove``, when the session is released."""

    def __init__(self, directory: Path, servers: McpServers) -> None:
        self._directory = directory
        self._servers = servers

    @classmethod
    def write(cls, servers: McpServers) -> "McpFile":
        base = os.environ.get("XDG_RUNTIME_DIR")
        if not base or not Path(base).is_dir():
            base = tempfile.gettempdir()
        directory = Path(tempfile.mkdtemp(prefix="tacp", dir=base))  # 700
        made = cls(directory, servers)
        try:
            descriptor = os.open(made.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as file:
                json.dump({"mcpServers": servers.servers}, file)
        except BaseException:
            made.remove()
            raise
        return made

    @property
    def path(self) -> Path:
        return self._directory / "mcp.json"

    @property
    def serve_args(self) -> Sequence[str]:
        """What ``tau serve`` needs to start the servers: the ``mcp`` extension on."""
        return SERVE_ARGS

    @property
    def environ(self) -> dict[str, str]:
        """What it needs in its environment: the file, after any τ was already given, which the
        file wins from, and the values the file refers to."""
        named = [*filter(None, [os.environ.get(CONFIG_VARIABLE)]), str(self.path)]
        return {**self._servers.environ, CONFIG_VARIABLE: os.pathsep.join(named)}

    def remove(self) -> None:
        """Remove the directory; what cannot be removed is logged."""
        shutil.rmtree(
            self._directory,
            onexc=lambda _function, path, error: log(f"cannot remove {path}: {error!r}"),
        )
