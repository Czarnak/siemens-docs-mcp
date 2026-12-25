"""Finds a copy of this server that a plugin brings along, and turns it off so that only the installed one runs.

The totally-integrated-claude plugin starts the server through uvx. With the installed server next to it:

- Claude Code runs both, and every tool appears twice.
- Copilot CLI only runs the plugin's one if both have the same name, so ours needs another name.
- Codex only runs ours, so there is nothing to do.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, NamedTuple

from siemens_docs_mcp.agents import (
    NAME_BESIDE_PLUGIN,
    SERVER_NAME,
    Agent,
    Computer,
    FileAgent,
    run_program,
)
from siemens_docs_mcp.config_files import (
    ConfigError,
    add_to_list,
    read_list,
    read_server,
)

PROGRAM = "siemens-docs-mcp"
HELP_URL = "https://github.com/Czarnak/totally-integrated-claude#using-a-standalone-siemens-docs-mcp"


class PluginCopy(NamedTuple):
    plugin: str
    on: bool
    replaces_ours: bool  # while it is on, the agent ignores an entry of the same name
    target: str  # what turning it off changes, for the user to read
    undo: str  # completes "To turn it on again, ..."
    turn_off: Callable[[], object]  # raises ConfigError


def find_copy(agent: Agent, computer: Computer) -> PluginCopy | None:
    """The copy that a plugin brings to this agent, if any. Raises ConfigError if that cannot be found out."""
    if agent.key == "claude-code":
        return _in_claude_code(computer)
    if agent.key == "copilot":
        return _in_copilot(computer)
    return None


def name_for(agent: Agent, computer: Computer, copy: PluginCopy | None) -> Agent:
    """The agent as it is, or with the other entry name if a plugin takes the usual one or an earlier setup used it."""
    if agent.key != "copilot" or not isinstance(agent, FileAgent):
        return agent
    if copy:
        return agent.beside_plugin()
    try:
        used_before = read_server(agent.config(computer), agent.fmt, NAME_BESIDE_PLUGIN)
    except ConfigError:  # reported when the entry is added
        return agent
    return agent.beside_plugin() if used_before else agent


def _ask(program: str, arguments: list[str]) -> Any:
    try:
        return json.loads(run_program(program, arguments))
    except ValueError as exc:
        raise ConfigError(f"unexpected answer from {program}") from exc


def _command_line(server: Any) -> list[str]:
    """The command with its arguments, or an empty list if this is not our server."""
    if not isinstance(server, dict) or not isinstance(server.get("command"), str):
        return []
    line = [server["command"], *(server.get("args") or [])]
    # Also with a version, as in siemens-docs-mcp@latest or siemens-docs-mcp==0.3.0.
    return line if any(str(part).startswith(PROGRAM) for part in line) else []


def _in_claude_code(computer: Computer) -> PluginCopy | None:
    claude = computer.which("claude")
    if not claude:
        return None  # the server cannot be added either, and that is reported
    plugins = _ask(claude, ["plugin", "list", "--json"])
    if not isinstance(plugins, list):
        raise ConfigError("unexpected answer from claude")
    names, rules = [], []
    for plugin in plugins:
        if not isinstance(plugin, dict) or not plugin.get("enabled"):
            continue
        for server in (plugin.get("mcpServers") or {}).values():
            if line := _command_line(server):
                names.append(str(plugin.get("id", "")).partition("@")[0])
                rules.append({"serverCommand": line})
    if not rules:
        return None

    settings = computer.folder("CLAUDE_CONFIG_DIR", ".claude") / "settings.json"
    denied = read_list(settings, "deniedMcpServers")
    return PluginCopy(
        plugin=names[0],
        on=any(rule not in denied for rule in rules),
        replaces_ours=False,
        target=str(settings),
        undo=f'remove the {PROGRAM} rule from "deniedMcpServers" in {settings}',
        turn_off=lambda: add_to_list(settings, "deniedMcpServers", rules),
    )


def _in_copilot(computer: Computer) -> PluginCopy | None:
    copilot = computer.which("copilot")
    if not copilot:
        raise ConfigError("only Copilot CLI can list the servers of plugins")  # VS Code alone has no command for it
    answer = _ask(copilot, ["mcp", "list", "--json"])
    servers = answer.get("mcpServers") if isinstance(answer, dict) else None
    if not isinstance(servers, dict):
        raise ConfigError("unexpected answer from copilot")
    server = servers.get(SERVER_NAME)
    if not _command_line(server) or server.get("source") != "plugin":
        return None
    return PluginCopy(
        plugin=str(server.get("sourcePlugin", "")),
        on=server.get("enabled") is not False,
        replaces_ours=True,
        target=f"copilot mcp disable {SERVER_NAME}",
        undo=f"run: copilot mcp enable {SERVER_NAME}",
        turn_off=lambda: run_program(copilot, ["mcp", "disable", SERVER_NAME]),
    )
