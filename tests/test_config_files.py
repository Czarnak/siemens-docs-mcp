"""Changing one server entry in somebody's config file without touching anything else."""
import json
import os
import tomllib

import pytest

from siemens_docs_mcp import config_files
from siemens_docs_mcp.config_files import (
    JSON,
    TOML,
    ConfigError,
    read_server,
    write_server,
)

ENTRY = {"command": r"C:\Users\Łukasz\.local\bin\siemens-docs-mcp.exe", "args": []}


@pytest.mark.parametrize(("fmt", "parse"), [(JSON, json.loads), (TOML, tomllib.loads)], ids=["json", "toml"])
@pytest.mark.parametrize("start", [None, ""], ids=["missing", "empty"])
def test_creates_the_entry(tmp_path, fmt, parse, start):
    path = tmp_path / "new folder" / "config"
    if start is not None:
        path.parent.mkdir()
        path.write_text(start, encoding="utf-8")
    write_server(path, fmt, "siemens-docs", ENTRY)
    assert parse(path.read_text(encoding="utf-8")) == {fmt.servers_key: {"siemens-docs": ENTRY}}
    assert read_server(path, fmt, "siemens-docs") == ENTRY


def test_json_keeps_everything_else(tmp_path):
    path = tmp_path / "config.json"
    old = {"theme": "dark", "mcpServers": {"other": {"command": "x", "env": {"KEY": "ż"}}}, "n": 1.5}
    path.write_text(json.dumps(old), encoding="utf-8")
    write_server(path, JSON, "siemens-docs", ENTRY)
    old["mcpServers"]["siemens-docs"] = ENTRY
    assert json.loads(path.read_text(encoding="utf-8")) == old


CODEX = """\
# my settings
model = "some-model"  # keep this

[mcp_servers.other]
command = "npx"   # odd   spacing
args = ["-y", "thing"]

[mcp_servers.other.env]
KEY = "value"

[projects."C:\\\\work"]
trust_level = "trusted"
since = 2026-01-02
"""


def test_toml_keeps_comments_and_layout(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CODEX, encoding="utf-8")
    write_server(path, TOML, "siemens-docs", ENTRY)
    text = path.read_text(encoding="utf-8")
    for line in CODEX.splitlines():
        assert line in text
    old = tomllib.loads(CODEX)
    old["mcp_servers"]["siemens-docs"] = ENTRY
    assert tomllib.loads(text) == old


@pytest.mark.parametrize("start", [
    'mcp_servers = { other = { command = "x" } }\n',
    '[mcp_servers]\nother = { command = "x" }\n[tui]\ntheme = "a"\n',
    '[mcp_servers.other]\ncommand = "x"',
    '[mcp_servers.a]\ncommand = "x"\n[tui]\ntheme = "a"\n[mcp_servers.b]\ncommand = "y"\n',
], ids=["inline", "table", "no newline at end", "split"])
def test_toml_layouts(tmp_path, start):
    path = tmp_path / "config.toml"
    path.write_text(start, encoding="utf-8")
    write_server(path, TOML, "siemens-docs", ENTRY)
    expected = tomllib.loads(start)
    expected["mcp_servers"]["siemens-docs"] = ENTRY
    assert tomllib.loads(path.read_text(encoding="utf-8")) == expected


@pytest.mark.parametrize(("fmt", "start"), [
    (JSON, '{"mcpServers": {"siemens-docs": {"command": "uvx", "args": ["siemens-docs-mcp"], "env": {"A": "b"}}}}'),
    (TOML, '[mcp_servers.siemens-docs]\ncommand = "uvx"\nargs = ["siemens-docs-mcp"]\nenv = { A = "b" }\n'),
    (TOML, '[mcp_servers.siemens-docs]\ncommand = "uvx"\n[mcp_servers.siemens-docs.env]\nA = "b"\n'),
], ids=["json", "toml inline", "toml table"])
def test_update_keeps_the_settings_of_the_entry(tmp_path, fmt, start):
    path = tmp_path / "config"
    path.write_text(start, encoding="utf-8")
    write_server(path, fmt, "siemens-docs", ENTRY)
    assert read_server(path, fmt, "siemens-docs") == {**ENTRY, "env": {"A": "b"}}


def test_backup_holds_the_old_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    backup = write_server(path, JSON, "siemens-docs", ENTRY)
    assert backup.read_text(encoding="utf-8") == '{"a": 1}'
    assert {p.name for p in tmp_path.iterdir()} == {path.name, backup.name}  # no temporary file left


def test_no_backup_without_an_old_file(tmp_path):
    assert write_server(tmp_path / "config.json", JSON, "siemens-docs", ENTRY) is None


@pytest.mark.parametrize(("fmt", "start"), [
    (JSON, b'{"a": 1,}'),
    (JSON, b'// comment\n{}'),
    (JSON, b"[]"),
    (JSON, b'{"mcpServers": []}'),
    (JSON, b'{"a": "\xff"}'),
    (TOML, b"a = "),
    (TOML, b"mcp_servers = 1"),
])
def test_unusable_file_is_left_alone(tmp_path, fmt, start):
    path = tmp_path / "config"
    path.write_bytes(start)
    with pytest.raises(ConfigError, match="config"):
        write_server(path, fmt, "siemens-docs", ENTRY)
    assert path.read_bytes() == start
    assert list(tmp_path.iterdir()) == [path]


def test_refuses_when_the_new_text_would_change_something_else(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    broken = JSON._replace(dump=lambda data: json.dumps({"mcpServers": data["mcpServers"]}))
    with pytest.raises(ConfigError, match="safely"):
        write_server(path, broken, "siemens-docs", ENTRY)
    assert path.read_text(encoding="utf-8") == '{"a": 1}'


def test_failed_swap_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text('{"a": 1}', encoding="utf-8")

    def fail(*_):
        raise PermissionError("in use")

    monkeypatch.setattr(config_files.os, "replace", fail)
    with pytest.raises(ConfigError, match="in use"):
        write_server(path, JSON, "siemens-docs", ENTRY)
    assert path.read_text(encoding="utf-8") == '{"a": 1}'
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(("fmt", "start"), [(JSON, b'\xef\xbb\xbf{\r\n  "a": 1\r\n}\r\n'), (TOML, b"a = 1\r\n")])
def test_windows_files(tmp_path, fmt, start):
    path = tmp_path / "config"
    path.write_bytes(start)
    write_server(path, fmt, "siemens-docs", ENTRY)
    new = path.read_bytes()
    assert new.count(b"\n") == new.count(b"\r\n") > 1
    assert read_server(path, fmt, "siemens-docs") == ENTRY


@pytest.mark.skipif(os.name == "nt", reason="symlinks need special rights on Windows")
def test_symlink_and_permissions_survive(tmp_path):
    real = tmp_path / "dotfiles.json"
    real.write_text("{}", encoding="utf-8")
    real.chmod(0o600)
    link = tmp_path / "config.json"
    link.symlink_to(real)
    write_server(link, JSON, "siemens-docs", ENTRY)
    assert link.is_symlink()
    assert read_server(real, JSON, "siemens-docs") == ENTRY
    assert real.stat().st_mode & 0o777 == 0o600
