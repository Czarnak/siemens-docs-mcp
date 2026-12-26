"""The guided steps, with the questions answered by the test."""
import json
from pathlib import Path

import pytest

from siemens_docs_mcp import setup_cli
from siemens_docs_mcp.agents import AGENTS, Computer
from siemens_docs_mcp.bundled import PluginCopy
from siemens_docs_mcp.config_files import ConfigError
from siemens_docs_mcp.launch import LaunchError

PROGRAM = Path("/tools/siemens-docs-mcp")
ADVISORIES = "Add a check for Siemens security advisories? Its first use downloads about 32 MB."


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
        self.advisories = False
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
            return Answer(self.advisories if message == ADVISORIES else self.confirm)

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
    assert session.questions == [["Codex", "GitHub Copilot (VS Code, Copilot CLI)"], ADVISORIES, "Continue?"]
    assert session.added() == {"codex", "copilot"}
    assert "Not found: Claude Code, Claude Desktop, Antigravity" in session.out
    assert str(session.home / ".codex" / "config.toml") in session.out
    assert printed_config(session.out) == CONFIG


def test_second_run_ticks_nothing(session):
    session.run()
    session.run()
    assert session.questions[3] == [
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


def settings_of(session):
    computer = Computer("linux", session.home, {}, lambda name: None)
    return {agent.key: (agent.current(computer) or {}).get("env") for agent in AGENTS if agent.current(computer)}


ON = {"SIEMENS_DOCS_ADVISORIES": "on"}


def test_advisories_are_off_unless_wanted(session):
    session.run()
    assert settings_of(session) == {"codex": None, "copilot": None}


def test_advisories_can_be_turned_on(session):
    session.advisories = True
    session.run()
    assert settings_of(session) == {"codex": ON, "copilot": ON}
    assert printed_config(session.out)["mcpServers"]["siemens-docs"]["env"] == ON


@pytest.mark.parametrize("value", ["on", "off"])
def test_advisories_are_not_asked_about_twice(session, value):
    (session.home / ".codex" / "config.toml").write_text(
        f'[mcp_servers.siemens-docs]\ncommand = "uvx"\n[mcp_servers.siemens-docs.env]\n'
        f'SIEMENS_DOCS_ADVISORIES = "{value}"\n', encoding="utf-8",
    )
    session.run("--agent", "codex")
    assert session.questions == ["Continue?"]
    assert settings_of(session) == {"codex": {"SIEMENS_DOCS_ADVISORIES": value}}


def test_advisories_option_keeps_other_settings(session):
    (session.home / ".codex" / "config.toml").write_text(
        '[mcp_servers.siemens-docs]\ncommand = "uvx"\nargs = ["siemens-docs-mcp"]\n'
        '[mcp_servers.siemens-docs.env]\nSIEMENS_DOCS_VERSION = "V20"\n', encoding="utf-8",
    )
    assert session.run("--yes", "--advisories") == 0
    assert session.questions == []
    assert settings_of(session) == {"codex": {"SIEMENS_DOCS_VERSION": "V20", **ON}, "copilot": ON}


def test_cancelling_the_advisories_question_changes_nothing(session):
    session.advisories = None
    assert session.run() == 0
    assert session.added() == set()


TURN_OFF = "Turn that copy off there, so that only the installed one runs?"


@pytest.fixture
def plugin(session, monkeypatch):
    """A plugin that brings its own copy to Copilot. Records whether it was turned off."""
    class Plugin:
        on, fails, unreadable = True, False, False

        def turn_off(self):
            if self.fails:
                raise ConfigError("no permission")
            self.on = False

    state = Plugin()

    def find_copy(agent, _):
        if agent.key != "copilot":
            return None
        if state.unreadable:
            raise ConfigError("unexpected answer")
        return PluginCopy("some-plugin", state.on, True, "the target", "do this", state.turn_off)

    monkeypatch.setattr(setup_cli, "find_copy", find_copy)
    return state


def copilot_entries(session):
    path = session.home / ".copilot" / "mcp-config.json"
    return set(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) if path.exists() else set()


@pytest.mark.parametrize("options", [[], ["--yes"], ["--agent", "copilot", "--yes"]], ids=" ".join)
def test_plugin_copy_is_turned_off(session, plugin, options):
    assert session.run(*options) == 0
    assert session.questions[1:] == ([] if options else [TURN_OFF, ADVISORIES, "Continue?"])
    assert not plugin.on
    assert copilot_entries(session) == {"siemens-docs-local"}
    assert "To turn it on again, do this" in session.out


def test_plugin_copy_second_run(session, plugin):
    session.run()
    session.questions.clear()
    session.run()
    assert session.questions == [["Codex  (already set up)", "GitHub Copilot (VS Code, Copilot CLI)  (already set up)"]]
    assert "nothing was changed" in session.out


def test_plugin_copy_that_came_later_is_offered_again(session, plugin):
    session.run()
    plugin.on = True
    session.run()
    assert not plugin.on


@pytest.mark.parametrize(("answer", "added"), [(False, {"codex"}), (None, set())], ids=["no", "ctrl-c"])
def test_plugin_copy_is_kept(session, plugin, monkeypatch, answer, added):
    monkeypatch.setattr(setup_cli.questionary, "confirm",
                        lambda message, **_: Answer(answer if message == TURN_OFF else True))
    assert session.run() == 0
    assert plugin.on
    assert session.added() == added
    assert copilot_entries(session) == set()


def test_plugin_copy_stays_on_if_the_server_was_not_added(session, plugin):
    (session.home / ".copilot" / "mcp-config.json").write_text("broken", encoding="utf-8")
    assert session.run("--yes") == 1
    assert plugin.on


def test_plugin_copy_that_cannot_be_turned_off(session, plugin):
    plugin.fails = True
    assert session.run() == 1
    assert "still on: no permission" in session.out


def test_plugin_that_cannot_be_checked_gives_a_hint(session, plugin):
    plugin.unreadable = True
    assert session.run() == 0
    assert "If you use the totally-integrated-claude plugin in GitHub Copilot" in session.out
    assert copilot_entries(session) == {"siemens-docs"}
