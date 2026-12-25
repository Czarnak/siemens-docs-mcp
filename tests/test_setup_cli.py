"""The guided steps, with the questions answered by the test."""
import json
from pathlib import Path

import pytest

from siemens_docs_mcp import setup_cli
from siemens_docs_mcp.agents import AGENTS, Computer
from siemens_docs_mcp.launch import LaunchError

PROGRAM = Path("/tools/siemens-docs-mcp")


class Answer:
    def __init__(self, value):
        self.value = value

    def ask(self):
        return self.value


class Session:
    """A computer with Codex and Copilot on it, and a user who answers questions."""

    def __init__(self, home, monkeypatch, capsys):
        self.home, self.capsys = home, capsys
        self.tick = lambda choices: [c.value for c in choices if c.checked]  # what Enter alone would give
        self.confirm = True
        self.questions = []
        self.temporary = False
        self.terminal = True
        (home / ".codex").mkdir()
        (home / ".copilot").mkdir()

        def checkbox(message, choices, **_):
            self.questions.append([c.title for c in choices])
            return Answer(self.tick(choices))

        def confirm(message, **_):
            self.questions.append(message)
            return Answer(self.confirm)

        monkeypatch.setattr(setup_cli.questionary, "checkbox", checkbox)
        monkeypatch.setattr(setup_cli.questionary, "confirm", confirm)
        monkeypatch.setattr(setup_cli, "Computer", lambda *_: Computer("linux", home, {}, lambda name: None))
        monkeypatch.setattr(setup_cli, "is_temporary", lambda prefix: self.temporary)
        monkeypatch.setattr(setup_cli, "find_server", lambda: PROGRAM)
        monkeypatch.setattr(setup_cli, "_can_ask", lambda: self.terminal)

    def run(self, *argv):
        status = setup_cli.main(list(argv))
        self.out, self.err = self.capsys.readouterr()
        return status

    def added(self):
        computer = Computer("linux", self.home, {}, lambda name: None)
        return {agent.key for agent in AGENTS if (agent.current(computer) or {}).get("command") == str(PROGRAM)}


@pytest.fixture
def session(tmp_path, monkeypatch, capsys):
    return Session(tmp_path, monkeypatch, capsys)


def printed_config(out):
    return json.loads(out[out.index("{\n"):])


CONFIG = {"mcpServers": {"siemens-docs": {"command": str(PROGRAM), "args": []}}}


def test_guided_run(session):
    assert session.run() == 0
    assert session.questions == [["Codex", "GitHub Copilot (VS Code, Copilot CLI)"], "Continue?"]
    assert session.added() == {"codex", "copilot"}
    assert "Not found: Claude Code, Claude Desktop, Antigravity" in session.out
    assert str(session.home / ".codex" / "config.toml") in session.out
    assert printed_config(session.out) == CONFIG


def test_second_run_ticks_nothing(session):
    session.run()
    session.run()
    assert session.questions[2] == [
        "Codex  (already set up)", "GitHub Copilot (VS Code, Copilot CLI)  (already set up)",
    ]
    assert "nothing was changed" in session.out


def test_uvx_entry_is_offered_for_update(session):
    (session.home / ".codex" / "config.toml").write_text(
        '[mcp_servers.siemens-docs]\ncommand = "uvx"\nargs = ["siemens-docs-mcp"]\n', encoding="utf-8",
    )
    session.run()
    assert session.questions[0][0] == "Codex  (set up in another way, will be updated)"
    assert "codex" in session.added()


@pytest.mark.parametrize("ticked", [[], None], ids=["none", "ctrl-c"])
def test_choosing_nothing_changes_nothing(session, ticked):
    session.tick = lambda choices: ticked
    assert session.run() == 0
    assert session.added() == set()
    assert printed_config(session.out) == CONFIG


def test_declining_changes_nothing(session):
    session.confirm = False
    assert session.run() == 0
    assert session.added() == set()


def test_no_agents_still_prints_the_config(session):
    (session.home / ".codex").rmdir()
    (session.home / ".copilot").rmdir()
    assert session.run() == 0
    assert session.questions == []
    assert printed_config(session.out) == CONFIG


def test_one_failure_does_not_stop_the_others(session):
    (session.home / ".codex" / "config.toml").write_text("broken = ", encoding="utf-8")
    assert session.run("--yes") == 1
    assert "Codex: NOT added" in session.out
    assert (session.home / ".copilot" / "mcp-config.json").exists()


def test_agent_option_skips_the_list(session):
    session.terminal = False
    assert session.run("--agent", "codex", "--yes") == 0
    assert session.questions == []
    assert session.added() == {"codex"}


def test_without_a_terminal_it_explains_the_options(session):
    session.terminal = False
    assert session.run() == 2
    assert "--yes" in session.err
    assert session.added() == set()


def test_print_only(session):
    session.terminal = False
    assert session.run("--print") == 0
    assert json.loads(session.out) == CONFIG
    assert session.added() == set()


def test_uvx_offers_a_permanent_install(session, monkeypatch):
    session.temporary = True
    monkeypatch.setattr(setup_cli, "install_permanently", lambda: PROGRAM)
    assert session.run() == 0
    assert "uv tool install siemens-docs-mcp" in session.questions[0]
    assert session.added() == {"codex", "copilot"}


def test_uvx_declined_changes_nothing(session):
    session.temporary, session.confirm = True, False
    assert session.run() == 0
    assert len(session.questions) == 1
    assert session.added() == set()


def test_uvx_print_asks_to_install_first(session):
    session.temporary = True
    assert session.run("--print") == 1
    assert "uv tool install siemens-docs-mcp" in session.err


def test_failed_install(session, monkeypatch):
    def fail():
        raise LaunchError("no uv here")

    session.temporary = True
    monkeypatch.setattr(setup_cli, "install_permanently", fail)
    assert session.run() == 1
    assert "no uv here" in session.err
