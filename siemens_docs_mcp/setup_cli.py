"""siemens-docs-setup: adds the MCP server to the agents on this computer, step by step."""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import questionary

from siemens_docs_mcp.advisories import SETTING as ADVISORIES_SETTING
from siemens_docs_mcp.agents import AGENTS, SERVER_NAME, Agent, Computer
from siemens_docs_mcp.bundled import HELP_URL, PluginCopy, find_copy, name_for
from siemens_docs_mcp.config_files import ConfigError
from siemens_docs_mcp.launch import (
    INSTALL_COMMAND,
    LaunchError,
    find_server,
    install_permanently,
    is_temporary,
)

ADVISORIES_ON = {ADVISORIES_SETTING: "on"}


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="siemens-docs-setup",
        description="Add the Siemens Docs MCP server to the AI agents on this computer. "
                    "Run it without options to be guided through it.",
    )
    parser.add_argument("--print", action="store_true", dest="print_only",
                        help="only print the config, to paste it yourself")
    parser.add_argument("--agent", action="append", choices=[agent.key for agent in AGENTS], metavar="NAME",
                        help="set up this agent instead of asking; can be repeated. One of: %(choices)s")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="do not ask anything; without --agent, set up every agent that was found. "
                             "A copy of the server that a plugin brings along is turned off")
    parser.add_argument("--advisories", action="store_true",
                        help="also turn on the security advisory check, without asking about it")
    return parser.parse_args(argv)


def _can_ask() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _print_config(command: Path, settings: Mapping[str, str]) -> None:
    entry = {"command": str(command), "args": [], **({"env": dict(settings)} if settings else {})}
    print(json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2, ensure_ascii=False))


def _server_path(yes: bool) -> Path | None:
    """The installed program, after installing it if setup was started through uvx. None if the user declines."""
    if not is_temporary(Path(sys.prefix)):
        return find_server()
    print("The server is not installed yet: uvx only runs a temporary copy.")
    if not yes and not questionary.confirm(f"Install it now with '{INSTALL_COMMAND}'?").ask():
        return None
    return install_permanently()


def _find_copies(agents: list[Agent], computer: Computer) -> tuple[dict[str, PluginCopy], list[Agent]]:
    """The copies of the server that plugins bring along, by agent key, and the agents that could not be checked."""
    copies, unchecked = {}, []
    for agent in agents:
        try:
            copy = find_copy(agent, computer)
        except ConfigError:
            unchecked.append(agent)
            continue
        if copy:
            copies[agent.key] = copy
    return copies, unchecked


def _note(agent: Agent, computer: Computer, command: Path, copy: PluginCopy | None) -> tuple[str, bool]:
    """What the list says about an agent, and whether it is ticked at first."""
    try:
        entry = agent.current(computer)
    except ConfigError:
        return "its config file has a problem", False
    if entry is None:
        return "", True
    if entry.get("command") == str(command) and not entry.get("args"):
        if copy and copy.on:
            return "already set up, but a plugin's copy is on too", True
        return "already set up", False
    return "set up in another way, will be updated", True


def _choose(
    found: list[Agent], computer: Computer, command: Path, copies: dict[str, PluginCopy],
) -> list[Agent] | None:
    choices = []
    for agent in found:
        note, ticked = _note(agent, computer, command, copies.get(agent.key))
        title = f"{agent.name}  ({note})" if note else agent.name
        choices.append(questionary.Choice(title, value=agent, checked=ticked))
    return questionary.checkbox(
        "Where should Siemens Docs be added?", choices=choices,
        instruction="(arrows to move, space to tick, Enter to continue)",
    ).ask()


def _ask_to_turn_off(agents: list[Agent], copies: dict[str, PluginCopy]) -> bool | None:
    """Whether to turn the plugins' copies off. None if the user cancels."""
    plugins = sorted({copies[agent.key].plugin for agent in agents})
    print(f"\n  A plugin already brings its own copy of this server ({', '.join(plugins)}) to:")
    print(f"    {', '.join(agent.name for agent in agents)}")
    return questionary.confirm("Turn that copy off there, so that only the installed one runs?").ask()


def _has_advisories(agent: Agent, computer: Computer) -> bool:
    try:
        entry = agent.current(computer) or {}
    except ConfigError:  # adding the server will fail too, and say why
        return False
    return ADVISORIES_SETTING in (entry.get("env") or {})


def _ask_for_advisories(agents: list[Agent], computer: Computer) -> bool | None:
    """Whether to turn the security advisory check on. None if the user cancels."""
    if all(_has_advisories(agent, computer) for agent in agents):  # on or off, the choice was made before
        return False
    return questionary.confirm(
        "Add a check for Siemens security advisories? Its first use downloads about 32 MB.", default=False,
    ).ask()


def _add_all(
    agents: list[Agent], computer: Computer, command: Path, settings: Mapping[str, str], turn_off: dict[str, PluginCopy],
) -> bool:
    """Set up every agent, also after one has failed. Returns whether all of them worked."""
    ok = True
    for agent in agents:
        try:
            backup = agent.add(computer, str(command), settings)
        except ConfigError as exc:
            ok = False
            print(f"  {agent.name}: NOT added, {exc}")
            continue
        print(f"  {agent.name}: added. {agent.after}")
        if backup:
            print(f"    The old file was saved as {backup}")
        # Only now that the installed server is in place: a failure must not leave the agent without any.
        if copy := turn_off.get(agent.key):
            try:
                copy.turn_off()
            except ConfigError as exc:
                ok = False
                print(f"    The plugin's copy is still on: {exc}")
            else:
                print(f"    The plugin's copy was turned off. To turn it on again, {copy.undo}")
    return ok


def _keep_copies(chosen: list[Agent], copies: dict[str, PluginCopy]) -> list[Agent]:
    """Say what follows from leaving the plugins' copies on. Returns the agents that are still worth setting up."""
    kept = []
    for agent in chosen:
        copy = copies.get(agent.key)
        if copy and copy.replaces_ours:
            print(f"  {agent.name}: nothing to add, it keeps using the plugin's copy.")
            continue
        if copy:
            print(f"  {agent.name}: both copies will run, so every tool appears twice.")
        kept.append(agent)
    return kept


def _guide(args: argparse.Namespace, computer: Computer, command: Path, settings: dict[str, str]) -> int:
    """``settings`` also receives what the user turns on here."""
    print("Step 1 of 3: Looking for agents on this computer")
    found = [agent for agent in AGENTS if agent.is_installed(computer)]
    missing = [agent for agent in AGENTS if agent not in found]
    print(f"  Found: {', '.join(agent.name for agent in found) or 'none'}")
    if missing:
        print(f"  Not found: {', '.join(agent.name for agent in missing)}")

    print("\nStep 2 of 3: Choosing agents")
    candidates = [agent for agent in AGENTS if agent.key in args.agent] if args.agent else found
    copies, unchecked = _find_copies(candidates, computer)
    candidates = [name_for(agent, computer, copies.get(agent.key)) for agent in candidates]
    if args.agent or args.yes or not found:
        chosen = candidates
    else:
        chosen = _choose(candidates, computer, command, copies)
    if not chosen:
        print("  No agent chosen, nothing was changed.")
        return 0

    turn_off = {agent.key: copies[agent.key] for agent in chosen if agent.key in copies and copies[agent.key].on}
    if turn_off and not args.yes:
        answer = _ask_to_turn_off([agent for agent in chosen if agent.key in turn_off], copies)
        if answer is None:
            print("  Nothing was changed.")
            return 0
        if not answer:
            chosen = _keep_copies(chosen, turn_off)
            turn_off = {}
        if not chosen:
            return 0

    if not settings and not args.yes:
        answer = _ask_for_advisories(chosen, computer)
        if answer is None:
            print("  Nothing was changed.")
            return 0
        if answer:
            settings.update(ADVISORIES_ON)

    print("\nStep 3 of 3: Adding the server. This will be changed:")
    for agent in chosen:
        print(f"  {agent.name}: {agent.target(computer)}")
        if agent.key in turn_off:
            print(f"    and the plugin's copy will be turned off: {turn_off[agent.key].target}")
    if not args.yes and not questionary.confirm("Continue?").ask():
        print("  Nothing was changed.")
        return 0
    ok = _add_all(chosen, computer, command, settings, turn_off)
    names = [agent.name for agent in chosen if agent.key in {other.key for other in unchecked}]
    if names:
        print(f"\nIf you use the totally-integrated-claude plugin in {', '.join(names)}, "
              f"turn its copy of this server off:\n  {HELP_URL}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    # Output sent to a file on Windows may not support every letter of a user name. "\u0141" is still valid JSON.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    if args.print_only and is_temporary(Path(sys.prefix)):
        print(f"Install the server first, so that its path stays the same: {INSTALL_COMMAND}", file=sys.stderr)
        return 1
    if not args.print_only and not args.yes and not _can_ask():
        print("Setup asks questions, which needs a terminal. Use --yes, --agent NAME --yes, or --print instead.",
              file=sys.stderr)
        return 2

    try:
        command = _server_path(args.yes)
    except LaunchError as exc:
        print(exc, file=sys.stderr)
        return 1
    if command is None:
        print(f"Nothing was changed. To install it later, run: {INSTALL_COMMAND}")
        return 0
    settings = dict(ADVISORIES_ON) if args.advisories else {}
    if args.print_only:
        _print_config(command, settings)
        return 0

    status = _guide(args, Computer(sys.platform, Path.home(), os.environ), command, settings)
    print("\nUsing another agent? Paste this into its MCP config:")
    _print_config(command, settings)
    return status


if __name__ == "__main__":
    sys.exit(main())
