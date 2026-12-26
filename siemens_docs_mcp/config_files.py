"""Reads and changes one setting in an agent's config file, and leaves the rest of the file as it is."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import tomlkit
from tomlkit.exceptions import TOMLKitError

BACKUP_SUFFIX = ".siemens-docs-backup"


class ConfigError(Exception):
    """The config file cannot be changed safely. The message is shown to the user."""


class Format(NamedTuple):
    servers_key: str
    parse: Callable[[str], Any]
    dump: Callable[[Any], str]


JSON = Format("mcpServers", lambda text: json.loads(text) if text.strip() else {},
              lambda data: json.dumps(data, indent=2, ensure_ascii=False) + "\n")
# tomlkit instead of the built-in tomllib, which can only read: tomlkit also keeps the user's comments and layout.
TOML = Format("mcp_servers", tomlkit.parse, tomlkit.dumps)


def _load(path: Path, fmt: Format) -> tuple[Any, bool]:
    """The parsed file, and whether it uses Windows line endings. A missing file counts as empty."""
    try:
        # utf-8-sig: some Windows editors put an invisible mark at the start, which the JSON parser rejects.
        text = path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    crlf = "\r\n" in text
    try:
        data = fmt.parse(text.replace("\r\n", "\n"))
    except (ValueError, TOMLKitError) as exc:
        raise ConfigError(f"{path} is not valid, so it was left alone: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get(fmt.servers_key, {}), dict):
        raise ConfigError(f"{path} has an unexpected structure, so it was left alone")
    return data, crlf


def _plain(data: Any) -> Any:
    return data.unwrap() if hasattr(data, "unwrap") else data


def read_server(path: Path, fmt: Format, name: str) -> dict[str, Any] | None:
    """The entry called ``name``, or None if there is none."""
    data, _ = _load(path, fmt)
    entry = _plain(data).get(fmt.servers_key, {}).get(name)
    return entry if isinstance(entry, dict) else None


def write_server(
    path: Path, fmt: Format, name: str, entry: dict[str, Any], old_name: str | None = None,
) -> Path | None:
    """Add ``entry`` as ``name`` or merge it into the existing one, whose other settings stay.

    An entry called ``old_name`` is removed, and its settings move to ``name`` if there is no such entry yet.
    Returns the backup copy of the old file, or None if there was no file.
    """
    def change(document: Any) -> None:
        servers = document.setdefault(
            fmt.servers_key,
            tomlkit.table(is_super_table=True) if isinstance(document, tomlkit.TOMLDocument) else {},
        )
        old = servers.pop(old_name, None) if old_name else None
        if isinstance(old, dict):
            servers.setdefault(name, old)
        if isinstance(servers.get(name), dict):
            servers[name].update(entry)
        else:
            servers[name] = entry

    return _change(path, fmt, change)


def read_list(path: Path, key: str) -> list[Any]:
    """The list called ``key`` at the top of a JSON file, empty if there is none."""
    data, _ = _load(path, JSON)
    items = data.get(key, [])
    if not isinstance(items, list):
        raise ConfigError(f"{path} has an unexpected structure, so it was left alone")
    return items


def add_to_list(path: Path, key: str, items: list[Any]) -> Path | None:
    """Add the ``items`` that the list does not have yet. Returns the backup copy, as ``write_server`` does."""
    present = read_list(path, key)
    new = [item for item in items if item not in present]
    if not new:
        return None
    return _change(path, JSON, lambda document: document.setdefault(key, []).extend(new))


def _change(path: Path, fmt: Format, change: Callable[[Any], None]) -> Path | None:
    """Apply ``change`` to the file, unless that would alter anything else in it."""
    path = path.resolve()  # follow a symlink: replacing the link itself would cut it off from its target
    data, crlf = _load(path, fmt)
    # A copy as plain values, with the same change made, to compare the new text with.
    expected = json.loads(json.dumps(_plain(data), default=str))

    for document in (data, expected):
        change(document)

    text = fmt.dump(data)
    # Layout-preserving editing has corner cases. Better to refuse than to damage somebody's settings.
    try:
        written = json.loads(json.dumps(_plain(fmt.parse(text)), default=str))
    except (ValueError, TOMLKitError):
        written = None
    if written != expected:
        raise ConfigError(f"{path} could not be changed safely, so it was left alone")
    return _replace(path, text.replace("\n", "\r\n") if crlf else text)


def _replace(path: Path, text: str) -> Path | None:
    """Swap in the new text in one step, so that a crash leaves either the old or the new file, never half of one."""
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if path.exists():
            backup = path.with_name(path.name + BACKUP_SUFFIX)
            shutil.copy2(path, backup)
        # Same folder as the target: a rename is only a single step within one drive.
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        with os.fdopen(handle, "wb") as file:
            file.write(text.encode("utf-8"))
        if backup:
            shutil.copymode(path, temporary)
        os.replace(temporary, path)
        return backup
    except OSError as exc:
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        raise ConfigError(f"cannot write {path}: {exc}") from exc
