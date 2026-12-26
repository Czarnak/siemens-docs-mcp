"""The agents that setup knows: how to find each one, and how to add the server to it.

To support another agent that keeps its servers in a JSON or TOML file, add a ``FileAgent`` to ``AGENTS``.
"""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple, Protocol

from siemens_docs_mcp.config_files import (
    JSON,
    TOML,
    ConfigError,
    Format,
    read_server,
    write_server,
)

SERVER_NAME = "siemens-docs"
# For agents where a plugin that brings the server along would replace an entry called SERVER_NAME.
NAME_BESIDE_PLUGIN = "siemens-docs-local"
NO_SETTINGS: Mapping[str, str] = MappingProxyType({})  # read-only, so that it is safe as a default argument


class Computer(NamedTuple):
    """Everything detection looks at. Passed in, so that tests can describe any computer."""

    platform: str  # as in sys.platform
    home: Path
    env: Mapping[str, str]
    which: Callable[[str], str | None] = shutil.which

    def folder(self, variable: str, *default: str) -> Path:
        """The folder named by an environment variable, or the default below the home folder."""
        return Path(self.env[variable]) if self.env.get(variable) else self.home.joinpath(*default)

    @property
    def app_data(self) -> Path:
        """Where desktop programs keep their settings."""
        if self.platform == "win32":
            return self.folder("APPDATA", "AppData", "Roaming")
        if self.platform == "darwin":
            return self.home / "Library" / "Application Support"
        return self.folder("XDG_CONFIG_HOME", ".config")


def run_program(program: str, arguments: list[str]) -> str:
    """Run an agent's own command and return what it printed. Raises ConfigError if it fails."""
    name = Path(program).stem
    try:
        done = subprocess.run(
            [program, *arguments], check=False, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(f"the {name} command failed: {exc}") from exc
    if done.returncode:
        raise ConfigError(f"the {name} command failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


class Agent(Protocol):
    key: str  # for --agent
    name: str
    after: str  # what the user has to do before the agent sees the server

    def is_installed(self, computer: Computer) -> bool: ...

    def target(self, computer: Computer) -> str:
        """What will be changed, for the user to read."""

    def current(self, computer: Computer) -> dict[str, Any] | None:
        """The agent's present entry for the server. Raises ConfigError."""

    def add(self, computer: Computer, command: str, settings: Mapping[str, str] = NO_SETTINGS) -> Path | None:
        """Add or update the entry. ``settings`` are added to the environment variables that it has already.

        Returns the backup copy, if one was made. Raises ConfigError.
        """


@dataclass(frozen=True)
class FileAgent:
    """An agent that is set up by changing its config file."""

    key: str
    name: str
    after: str
    config: Callable[[Computer], Path]
    traces: Callable[[Computer], list[Path]]  # it is installed if one of these exists...
    programs: tuple[str, ...] = ()  # ...or one of these is on PATH
    fmt: Format = JSON
    extra: dict[str, Any] = field(default_factory=dict)  # fields that this agent needs in a new entry
    server_name: str = SERVER_NAME

    def beside_plugin(self) -> FileAgent:
        """The same agent, with an entry name that a plugin does not take. An entry with the usual name moves there."""
        return replace(self, server_name=NAME_BESIDE_PLUGIN)

    def is_installed(self, computer: Computer) -> bool:
        return any(p.exists() for p in self.traces(computer)) or any(computer.which(p) for p in self.programs)

    def target(self, computer: Computer) -> str:
        return str(self.config(computer))

    def current(self, computer: Computer) -> dict[str, Any] | None:
        return read_server(self.config(computer), self.fmt, self.server_name)

    def add(self, computer: Computer, command: str, settings: Mapping[str, str] = NO_SETTINGS) -> Path | None:
        config = self.config(computer)
        old_name = SERVER_NAME if self.server_name != SERVER_NAME else None
        entry: dict[str, Any] = {"command": command, "args": []}  # args too: an entry that used uvx has some
        old = self.current(computer) or (read_server(config, self.fmt, old_name) if old_name else None)
        if old is None:
            entry = {**self.extra, **entry}
        if settings:
            entry["env"] = {**((old or {}).get("env") or {}), **settings}
        return write_server(config, self.fmt, self.server_name, entry, old_name)


class ClaudeCode:
    """Set up through its own command: its config file also holds its running state, which it rewrites itself."""

    key = "claude-code"
    name = "Claude Code"
    after = "Start a new session."

    @staticmethod
    def _config(computer: Computer) -> Path:
        return computer.folder("CLAUDE_CONFIG_DIR") / ".claude.json"

    def is_installed(self, computer: Computer) -> bool:
        return self._config(computer).exists() or bool(computer.which("claude"))

    def target(self, computer: Computer) -> str:
        return f"{self._config(computer)} (through the claude command)"

    def current(self, computer: Computer) -> dict[str, Any] | None:
        return read_server(self._config(computer), JSON, SERVER_NAME)

    @staticmethod
    def _add_arguments(command: str, env: Mapping[str, str]) -> list[str]:
        settings = [part for key, value in env.items() for part in ("-e", f"{key}={value}")]
        return ["mcp", "add", SERVER_NAME, "--scope", "user", *settings, "--", command]

    def add(self, computer: Computer, command: str, settings: Mapping[str, str] = NO_SETTINGS) -> Path | None:
        old = self.current(computer)
        env = {**((old or {}).get("env") or {}), **settings}
        by_hand = subprocess.list2cmdline(["claude", *self._add_arguments(command, env)])
        claude = computer.which("claude")
        if not claude:
            raise ConfigError(f"the claude command was not found. Where it is available, run: {by_hand}")
        if old:  # `claude mcp add` refuses to change an existing entry
            run_program(claude, ["mcp", "remove", SERVER_NAME, "--scope", "user"])
        try:
            run_program(claude, self._add_arguments(command, env))
        except ConfigError as exc:  # the old entry may be gone now, so say how to get it back
            raise ConfigError(f"{exc}. To try it yourself, run: {by_hand}") from exc
        return None


def _claude_desktop_folder(computer: Computer) -> Path:
    documented = computer.app_data / "Claude"
    if computer.platform != "win32":
        return documented
    # The packaged Windows app does not read the documented folder. Users report these two instead, newest first:
    # https://github.com/hi-godot/godot-ai/issues/1379, https://github.com/anthropics/claude-code/issues/26073
    local = computer.folder("LOCALAPPDATA", "AppData", "Local")
    packaged = [
        *sorted(local.glob("Claude-Data/claude_*")),
        *sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude")),
    ]
    return next((folder for folder in packaged if folder.is_dir()), documented)


def _antigravity_config(computer: Computer) -> Path:
    current = computer.home / ".gemini" / "config" / "mcp_config.json"
    before_version_2 = computer.home / ".gemini" / "antigravity" / "mcp_config.json"
    return before_version_2 if before_version_2.exists() and not current.parent.exists() else current


AGENTS: tuple[Agent, ...] = (
    ClaudeCode(),
    FileAgent(
        key="claude-desktop",
        name="Claude Desktop",
        after="Quit it completely and start it again.",
        config=lambda c: _claude_desktop_folder(c) / "claude_desktop_config.json",
        traces=lambda c: [_claude_desktop_folder(c)],
    ),
    FileAgent(
        key="codex",
        name="Codex",
        after="Start a new session.",
        config=lambda c: c.folder("CODEX_HOME", ".codex") / "config.toml",
        traces=lambda c: [c.folder("CODEX_HOME", ".codex")],
        programs=("codex",),
        fmt=TOML,
    ),
    FileAgent(
        key="copilot",
        name="GitHub Copilot (VS Code, Copilot CLI)",
        after="Restart VS Code or start a new Copilot CLI session.",
        config=lambda c: c.folder("COPILOT_HOME", ".copilot") / "mcp-config.json",
        traces=lambda c: [c.folder("COPILOT_HOME", ".copilot"), c.app_data / "Code" / "User"],
        programs=("copilot",),
        extra={"type": "local", "tools": ["*"]},
    ),
    FileAgent(
        key="antigravity",
        name="Antigravity",
        after="Restart it.",
        config=_antigravity_config,
        # Not .gemini itself, which Gemini CLI uses as well.
        traces=lambda c: [c.home / ".gemini" / "config", c.home / ".gemini" / "antigravity"],
        programs=("agy", "antigravity"),
    ),
)
