"""Finding and turning off the copy of the server that a plugin brings along."""
import json

import pytest

from siemens_docs_mcp import bundled
from siemens_docs_mcp.agents import AGENTS, Computer
from siemens_docs_mcp.bundled import find_copy, name_for
from siemens_docs_mcp.config_files import ConfigError

BY_KEY = {agent.key: agent for agent in AGENTS}
CLAUDE, COPILOT = BY_KEY["claude-code"], BY_KEY["copilot"]
UVX = {"command": "uvx", "args": ["siemens-docs-mcp"]}
RULE = {"serverCommand": ["uvx", "siemens-docs-mcp"]}


def claude_plugin(server=UVX, **changes):  # shortened answer of Claude Code 2.1.358
    return [{"id": "totally-integrated-claude@market", "scope": "user", "enabled": True,
             "mcpServers": {"siemens-docs": server}, **changes}]


def copilot_servers(**changes):  # shortened answer of Copilot CLI 1.0.129
    return {"mcpServers": {"siemens-docs": {**UVX, "tools": ["*"], "sourcePlugin": "totally-integrated-claude",
                                            "source": "plugin", "enabled": True, **changes}}}


@pytest.fixture
def computer(tmp_path):
    return Computer("linux", tmp_path, {}, lambda name: f"/bin/{name}")


@pytest.fixture
def answers(monkeypatch):
    """Lets a test say what the agents' own commands print, and records the calls."""
    def give(answer):
        calls = []

        def run(program, arguments):
            calls.append([program, *arguments])
            return answer if isinstance(answer, str) else json.dumps(answer)

        monkeypatch.setattr(bundled, "run_program", run)
        return calls
    return give


def test_claude_code_copy_is_turned_off_with_a_rule(computer, tmp_path, answers):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    old = {"theme": "dark", "deniedMcpServers": [{"serverName": "other"}]}
    settings.write_text(json.dumps(old), encoding="utf-8")
    answers(claude_plugin())

    copy = find_copy(CLAUDE, computer)
    assert (copy.plugin, copy.on, copy.replaces_ours) == ("totally-integrated-claude", True, False)
    copy.turn_off()
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "theme": "dark", "deniedMcpServers": [{"serverName": "other"}, RULE],
    }
    assert not find_copy(CLAUDE, computer).on


def test_claude_code_rule_repeats_the_exact_command(computer, tmp_path, answers):
    answers(claude_plugin({"command": "uvx", "args": ["siemens-docs-mcp@latest"]}))
    find_copy(CLAUDE, computer).turn_off()
    written = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert written == {"deniedMcpServers": [{"serverCommand": ["uvx", "siemens-docs-mcp@latest"]}]}


@pytest.mark.parametrize("answer", [
    [],
    claude_plugin(enabled=False),
    claude_plugin(mcpServers={}),
    claude_plugin({"command": "npx", "args": ["other"]}),
    claude_plugin({"type": "http", "url": "https://example.com"}),
], ids=["no plugins", "disabled", "no servers", "other server", "remote server"])
def test_claude_code_without_a_copy(computer, answers, answer):
    answers(answer)
    assert find_copy(CLAUDE, computer) is None


def test_copilot_copy_is_turned_off_with_its_command(computer, answers):
    calls = answers(copilot_servers())
    copy = find_copy(COPILOT, computer)
    assert (copy.plugin, copy.on, copy.replaces_ours) == ("totally-integrated-claude", True, True)
    copy.turn_off()
    assert calls[-1] == ["/bin/copilot", "mcp", "disable", "siemens-docs"]


def test_copilot_copy_that_is_already_off(computer, answers):
    answers(copilot_servers(enabled=False))
    assert not find_copy(COPILOT, computer).on


@pytest.mark.parametrize("answer", [{"mcpServers": {}}, copilot_servers(source="user")], ids=["none", "own entry"])
def test_copilot_without_a_copy(computer, answers, answer):
    answers(answer)
    assert find_copy(COPILOT, computer) is None


@pytest.mark.parametrize("agent", [CLAUDE, COPILOT], ids=lambda agent: agent.key)
@pytest.mark.parametrize("answer", ["Unknown option --json", "3"], ids=["no json", "other json"])
def test_an_answer_that_makes_no_sense(computer, answers, agent, answer):
    answers(answer)
    with pytest.raises(ConfigError, match="unexpected answer"):
        find_copy(agent, computer)


def test_codex_is_never_checked(computer, answers):
    calls = answers("")
    assert find_copy(BY_KEY["codex"], computer) is None
    assert calls == []


def test_copilot_entry_moves_to_the_other_name_with_its_settings(computer, tmp_path, answers):
    answers(copilot_servers())
    path = tmp_path / ".copilot" / "mcp-config.json"
    path.parent.mkdir()
    entry = {"type": "local", "tools": ["search_docs"], "command": "/old", "args": [], "env": {"A": "b"}}
    path.write_text(json.dumps({"mcpServers": {"siemens-docs": entry, "other": {}}}), encoding="utf-8")

    name_for(COPILOT, computer, find_copy(COPILOT, computer)).add(computer, "/new")
    expected = {"mcpServers": {"siemens-docs-local": {**entry, "command": "/new"}, "other": {}}}
    assert json.loads(path.read_text(encoding="utf-8")) == expected

    # The plugin is gone later: the entry is still ours, so a second one would be a duplicate.
    name_for(COPILOT, computer, None).add(computer, "/newer")
    expected["mcpServers"]["siemens-docs-local"]["command"] = "/newer"
    assert json.loads(path.read_text(encoding="utf-8")) == expected


def test_usual_name_without_a_plugin(computer):
    assert name_for(COPILOT, computer, None) is COPILOT
