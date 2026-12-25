"""Finding agents on made-up computers, and adding the server to them."""
import json
import subprocess
import tomllib

import pytest

from siemens_docs_mcp import agents
from siemens_docs_mcp.agents import AGENTS, Computer
from siemens_docs_mcp.config_files import ConfigError

BY_KEY = {agent.key: agent for agent in AGENTS}
PROGRAM = "/tools/siemens-docs-mcp"


@pytest.fixture
def computer(tmp_path):
    def make(platform="linux", programs=(), **env):
        return Computer(platform, tmp_path, env, lambda name: f"/bin/{name}" if name in programs else None)
    return make


def found(computer):
    return {agent.key for agent in AGENTS if agent.is_installed(computer)}


def test_nothing_on_an_empty_computer(computer):
    assert found(computer()) == set()


def test_gemini_cli_alone_is_not_antigravity(computer, tmp_path):
    (tmp_path / ".gemini").mkdir()
    assert found(computer()) == set()


@pytest.mark.parametrize(("platform", "trace", "key"), [
    ("linux", ".codex", "codex"),
    ("linux", ".copilot", "copilot"),
    ("win32", "AppData/Roaming/Code/User", "copilot"),
    ("darwin", "Library/Application Support/Code/User", "copilot"),
    ("linux", ".claude.json", "claude-code"),
    ("linux", ".gemini/config", "antigravity"),
    ("linux", ".config/Claude", "claude-desktop"),
    ("darwin", "Library/Application Support/Claude", "claude-desktop"),
    ("win32", "AppData/Roaming/Claude", "claude-desktop"),
    ("win32", "AppData/Local/Packages/Claude_abc/LocalCache/Roaming/Claude", "claude-desktop"),
    ("win32", "AppData/Local/Claude-Data/claude_abc", "claude-desktop"),
])
def test_found_by_its_folder(computer, tmp_path, platform, trace, key):
    (tmp_path / trace).mkdir(parents=True)
    assert found(computer(platform)) == {key}


def test_found_by_its_program(computer):
    assert found(computer(programs=("claude", "codex", "copilot", "agy"))) == {
        "claude-code", "codex", "copilot", "antigravity",
    }


def test_claude_desktop_on_windows_prefers_the_newest_folder(computer, tmp_path):
    expected = []
    for folder in ("Roaming/Claude", "Local/Packages/Claude_abc/LocalCache/Roaming/Claude", "Local/Claude-Data/claude_abc"):
        path = tmp_path / "AppData" / folder
        path.mkdir(parents=True)
        expected.append(str(path / "claude_desktop_config.json"))
        assert BY_KEY["claude-desktop"].target(computer("win32")) == expected[-1]


def test_environment_variables_move_the_config(computer, tmp_path):
    moved = computer(CODEX_HOME=str(tmp_path / "x"), COPILOT_HOME=str(tmp_path / "y"))
    assert BY_KEY["codex"].target(moved) == str(tmp_path / "x" / "config.toml")
    assert BY_KEY["copilot"].target(moved) == str(tmp_path / "y" / "mcp-config.json")


def test_older_antigravity_keeps_its_file(computer, tmp_path):
    old = tmp_path / ".gemini" / "antigravity" / "mcp_config.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}", encoding="utf-8")
    assert BY_KEY["antigravity"].target(computer()) == str(old)
    (tmp_path / ".gemini" / "config").mkdir()
    assert BY_KEY["antigravity"].target(computer()) == str(tmp_path / ".gemini" / "config" / "mcp_config.json")


def test_codex_entry(computer, tmp_path):
    BY_KEY["codex"].add(computer(), PROGRAM)
    written = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert written == {"mcp_servers": {"siemens-docs": {"command": PROGRAM, "args": []}}}


def test_copilot_entry_has_the_fields_copilot_writes_itself(computer, tmp_path):
    path = tmp_path / ".copilot" / "mcp-config.json"
    BY_KEY["copilot"].add(computer(), PROGRAM)
    entry = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["siemens-docs"]
    assert entry == {"type": "local", "tools": ["*"], "command": PROGRAM, "args": []}

    entry["tools"] = ["search_docs"]  # the user's own choice survives an update
    path.write_text(json.dumps({"mcpServers": {"siemens-docs": entry}}), encoding="utf-8")
    BY_KEY["copilot"].add(computer(), "/new")
    assert BY_KEY["copilot"].current(computer()) == {**entry, "command": "/new"}


@pytest.fixture
def claude_calls(monkeypatch):
    calls, fail = [], []

    def run(command, **_):
        calls.append(command)
        failed = command[2] in fail
        return subprocess.CompletedProcess(command, int(failed), stdout="", stderr="broken" if failed else "")

    monkeypatch.setattr(agents.subprocess, "run", run)
    return calls, fail


ADD = ["/bin/claude", "mcp", "add", "siemens-docs", "--scope", "user"]


def test_claude_code_uses_its_own_command(computer, claude_calls):
    BY_KEY["claude-code"].add(computer(programs=("claude",)), PROGRAM)
    assert claude_calls[0] == [[*ADD, "--", PROGRAM]]


def test_claude_code_update_keeps_the_settings(computer, tmp_path, claude_calls):
    entry = {"command": "uvx", "args": ["siemens-docs-mcp"], "env": {"SIEMENS_DOCS_VERSION": "V20"}}
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": {"siemens-docs": entry}}), encoding="utf-8")
    BY_KEY["claude-code"].add(computer(programs=("claude",)), PROGRAM)
    assert claude_calls[0] == [
        ["/bin/claude", "mcp", "remove", "siemens-docs", "--scope", "user"],
        [*ADD, "-e", "SIEMENS_DOCS_VERSION=V20", "--", PROGRAM],
    ]


def test_claude_code_failure_says_how_to_do_it_by_hand(computer, claude_calls):
    by_hand = f"claude mcp add siemens-docs --scope user -- {PROGRAM}"
    with pytest.raises(ConfigError, match=f"not found.*{by_hand}"):
        BY_KEY["claude-code"].add(computer(), PROGRAM)
    claude_calls[1].append("add")
    with pytest.raises(ConfigError, match=f"broken.*{by_hand}"):
        BY_KEY["claude-code"].add(computer(programs=("claude",)), PROGRAM)
