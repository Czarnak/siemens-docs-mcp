"""siemens-docs-setup: adds the MCP server to the agents on this computer, step by step."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import questionary

from siemens_docs_mcp.agents import AGENTS, SERVER_NAME, Agent, Computer
from siemens_docs_mcp.config_files import ConfigError
from siemens_docs_mcp.launch import (
    INSTALL_COMMAND,
    LaunchError,
    find_server,
    install_permanently,
    is_temporary,
)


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
                        help="do not ask anything; without --agent, set up every agent that was found")
    return parser.parse_args(argv)


def _can_ask() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _print_config(command: Path) -> None:
    print(json.dumps({"mcpServers": {SERVER_NAME: {"command": str(command), "args": []}}}, indent=2, ensure_ascii=False))


def _server_path(yes: bool) -> Path | None:
    """The installed program, after installing it if setup was started through uvx. None if the user declines."""
    if not is_temporary(Path(sys.prefix)):
        return find_server()
    print("The server is not installed yet: uvx only runs a temporary copy.")
    if not yes and not questionary.confirm(f"Install it now with '{INSTALL_COMMAND}'?").ask():
        return None
    return install_permanently()


def _note(agent: Agent, computer: Computer, command: Path) -> tuple[str, bool]:
    """What the list says about an agent, and whether it is ticked at first."""
    try:
        entry = agent.current(computer)
    except ConfigError:
        return "its config file has a problem", False
    if entry is None:
        return "", True
    if entry.get("command") == str(command) and not entry.get("args"):
        return "already set up", False
    return "set up in another way, will be updated", True


def _choose(found: list[Agent], computer: Computer, command: Path) -> list[Agent] | None:
    choices = []
    for agent in found:
        note, ticked = _note(agent, computer, command)
        title = f"{agent.name}  ({note})" if note else agent.name
        choices.append(questionary.Choice(title, value=agent, checked=ticked))
    return questionary.checkbox(
        "Where should Siemens Docs be added?", choices=choices,
        instruction="(arrows to move, space to tick, Enter to continue)",
    ).ask()


def _add_all(agents: list[Agent], computer: Computer, command: Path) -> bool:
    """Set up every agent, also after one has failed. Returns whether all of them worked."""
    ok = True
    for agent in agents:
        try:
            backup = agent.add(computer, str(command))
        except ConfigError as exc:
            ok = False
            print(f"  {agent.name}: NOT added, {exc}")
            continue
        print(f"  {agent.name}: added. {agent.after}")
        if backup:
            print(f"    The old file was saved as {backup}")
    return ok


def _guide(args: argparse.Namespace, computer: Computer, command: Path) -> int:
    print("Step 1 of 3: Looking for agents on this computer")
    found = [agent for agent in AGENTS if agent.is_installed(computer)]
    missing = [agent for agent in AGENTS if agent not in found]
    print(f"  Found: {', '.join(agent.name for agent in found) or 'none'}")
    if missing:
        print(f"  Not found: {', '.join(agent.name for agent in missing)}")

    print("\nStep 2 of 3: Choosing agents")
    if args.agent:
        chosen = [agent for agent in AGENTS if agent.key in args.agent]
    elif args.yes or not found:
        chosen = found
    else:
        chosen = _choose(found, computer, command)
    if not chosen:
        print("  No agent chosen, nothing was changed.")
        return 0

    print("\nStep 3 of 3: Adding the server. This will be changed:")
    for agent in chosen:
        print(f"  {agent.name}: {agent.target(computer)}")
    if not args.yes and not questionary.confirm("Continue?").ask():
        print("  Nothing was changed.")
        return 0
    return 0 if _add_all(chosen, computer, command) else 1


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
    if args.print_only:
        _print_config(command)
        return 0

    status = _guide(args, Computer(sys.platform, Path.home(), os.environ), command)
    print("\nUsing another agent? Paste this into its MCP config:")
    _print_config(command)
    return status


if __name__ == "__main__":
    sys.exit(main())
