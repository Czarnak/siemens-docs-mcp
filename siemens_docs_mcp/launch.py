"""Finds the installed server program, whose full path goes into an agent's config."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from collections.abc import Mapping
from pathlib import Path

PACKAGE = "siemens-docs-mcp"
SERVER = "siemens-docs-mcp"  # the program; it has the same name as the package
INSTALL_COMMAND = f"uv tool install {PACKAGE}"


class LaunchError(Exception):
    """The server program could not be found or installed. The message is shown to the user."""


def is_temporary(prefix: Path) -> bool:
    """Whether this environment belongs to uvx. uv keeps those in its cache and may delete them at any time."""
    # `uv tool install` writes a receipt, uvx does not. The folder names are how uv lays out its cache.
    if (prefix / "uv-receipt.toml").is_file():
        return False
    return any(part.startswith(("archive-v", "environments-v")) for part in prefix.parts)


def _from_receipt(prefix: Path) -> Path | None:
    """The program path that uv noted when it installed this environment as a tool."""
    try:
        receipt = tomllib.loads((prefix / "uv-receipt.toml").read_text(encoding="utf-8"))
        paths = [Path(entry["install-path"]) for entry in receipt["tool"]["entrypoints"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return next((path for path in paths if path.stem == SERVER and path.is_file()), None)


def find_server(prefix: Path | None = None, scripts: Path | None = None, started_as: str | None = None) -> Path:
    """Full path of the installed server program. The arguments default to the running environment."""
    prefix = prefix or Path(sys.prefix)
    if found := _from_receipt(prefix):
        return found
    # No receipt: installed with pip. The programs are in the environment's script folder, or for
    # `pip install --user` in another one, next to the setup program that is running now.
    folders = [scripts or Path(sysconfig.get_path("scripts")), Path(started_as or sys.argv[0]).absolute().parent]
    for folder in folders:
        for name in (f"{SERVER}.exe", SERVER):
            if (folder / name).is_file():
                return folder / name
    raise LaunchError(f"Could not find the installed {SERVER} program. Install it with: {INSTALL_COMMAND}")


def install_permanently(env: Mapping[str, str] = os.environ) -> Path:
    """Run ``uv tool install`` and return the path of the installed server program."""
    uv = env.get("UV") or shutil.which("uv")  # uvx tells the programs it starts where uv is
    if not uv:
        raise LaunchError(f"Could not find uv. Install the server yourself with: {INSTALL_COMMAND}")
    try:
        subprocess.run([uv, "tool", "install", PACKAGE], check=True)
        folder = subprocess.run(
            [uv, "tool", "dir", "--bin"], check=True, stdout=subprocess.PIPE, encoding="utf-8",
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise LaunchError(f"The installation failed. Try it yourself with: {INSTALL_COMMAND}") from exc
    for name in (f"{SERVER}.exe", SERVER):
        if (Path(folder) / name).is_file():
            return Path(folder) / name
    raise LaunchError(f"uv installed the package, but {SERVER} is not in {folder}")
