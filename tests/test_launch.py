"""Working out which program path to write, for each way of installing the package."""
import subprocess

import pytest

from siemens_docs_mcp import launch
from siemens_docs_mcp.launch import (
    LaunchError,
    find_server,
    install_permanently,
    is_temporary,
)


def make_program(folder, name="siemens-docs-mcp"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("", encoding="utf-8")
    return folder / name


@pytest.mark.parametrize("name", ["siemens-docs-mcp", "siemens-docs-mcp.exe"])
def test_uv_tool_install_uses_the_path_in_the_receipt(tmp_path, name):
    program = make_program(tmp_path / "bin", name)
    prefix = tmp_path / "tools" / "siemens-docs-mcp"
    make_program(prefix / "bin")  # the copy inside the environment is not the one to use
    (prefix / "uv-receipt.toml").write_text(
        "[tool]\nentrypoints = [\n"
        f"  {{ name = 'siemens-docs-export', install-path = '{(tmp_path / 'bin' / 'siemens-docs-export').as_posix()}' }},\n"
        f"  {{ name = '{name}', install-path = '{program.as_posix()}' }},\n]\n", encoding="utf-8",
    )
    assert find_server(prefix, prefix / "bin", "x") == program
    assert not is_temporary(prefix)


def test_pip_uses_the_script_folder(tmp_path):
    program = make_program(tmp_path / "Scripts", "siemens-docs-mcp.exe")
    assert find_server(tmp_path, tmp_path / "Scripts", "x") == program


def test_pip_user_install_is_found_next_to_setup(tmp_path):
    program = make_program(tmp_path / "user")
    assert find_server(tmp_path, tmp_path / "Scripts", str(tmp_path / "user" / "siemens-docs-setup")) == program


def test_missing_program(tmp_path):
    with pytest.raises(LaunchError, match="uv tool install siemens-docs-mcp"):
        find_server(tmp_path, tmp_path, str(tmp_path / "x"))


def test_uvx_is_temporary(tmp_path):
    assert is_temporary(tmp_path / "cache" / "archive-v0" / "abc")
    assert not is_temporary(tmp_path / "project" / ".venv")


def test_install_permanently(tmp_path, monkeypatch):
    calls = []

    def run(command, **_):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{tmp_path}\n")

    monkeypatch.setattr(launch.subprocess, "run", run)
    with pytest.raises(LaunchError, match="is not in"):
        install_permanently({"UV": "/x/uv"})
    program = make_program(tmp_path)
    assert install_permanently({"UV": "/x/uv"}) == program
    assert calls[-2:] == [["/x/uv", "tool", "install", "siemens-docs-mcp"], ["/x/uv", "tool", "dir", "--bin"]]


def test_install_failures(monkeypatch):
    monkeypatch.setattr(launch.shutil, "which", lambda name: None)
    with pytest.raises(LaunchError, match="Could not find uv"):
        install_permanently({})

    def fail(command, **_):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(launch.subprocess, "run", fail)
    with pytest.raises(LaunchError, match="failed"):
        install_permanently({"UV": "/x/uv"})
