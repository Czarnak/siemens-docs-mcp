"""Keeps publication lists on disk, so a new session does not have to download them again."""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

log = logging.getLogger(__name__)


class SavedMaps(NamedTuple):
    maps: list[dict]
    saved_at: float  # Unix time
    age: float  # seconds


def default_cache_dir(env: Mapping[str, str], platform: str = sys.platform) -> Path:
    """The per-user cache folder of the operating system. Raises RuntimeError if there is no home folder."""
    if platform == "win32":
        base = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else Path.home() / "AppData" / "Local"
    elif platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(env["XDG_CACHE_HOME"]) if env.get("XDG_CACHE_HOME") else Path.home() / ".cache"
    return base / "siemens-docs-mcp"


def write_json(path: Path, payload: object) -> None:
    """Write next to the target, then rename: another session never sees a half-written file. Raises OSError."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(payload, file, ensure_ascii=False, separators=(",", ":"))
            file.close()  # Windows does not rename a file that is still open
            os.replace(temp, path)
        except OSError:
            file.close()
            temp.unlink(missing_ok=True)
            raise


class MapStore:
    """One JSON file per host.

    The files are only a shortcut: every failure to read or write one is logged and otherwise ignored, and the
    caller downloads the list instead.
    """

    # Wall-clock time, unlike the monotonic clock elsewhere: the age must make sense in another process.
    def __init__(self, folder: Path, clock: Callable[[], float] = time.time) -> None:
        self._folder = folder
        self._clock = clock

    def _path(self, host: str) -> Path:
        return self._folder / f"catalog-{quote(host, safe='')}.json"  # a host may carry a port, "a:8080"

    def load(self, host: str, keys: Sequence[str]) -> SavedMaps | None:
        """The saved list, or None if there is none that was saved with the same metadata ``keys``."""
        try:
            data = json.loads(self._path(host).read_text(encoding="utf-8"))
            maps, saved_at, saved_keys = data["maps"], float(data["saved_at"]), data["keys"]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Ignoring the saved catalog of %s: %s", host, exc)
            return None
        age = self._clock() - saved_at
        # Other keys: another release wrote the file. Negative age: the computer's clock was changed.
        if saved_keys != list(keys) or age < 0 or not isinstance(maps, list):
            return None
        return SavedMaps(maps, saved_at, age)

    def save(self, host: str, keys: Sequence[str], maps: list[dict]) -> None:
        payload = {"saved_at": self._clock(), "keys": list(keys), "maps": maps}
        try:
            write_json(self._path(host), payload)
        except OSError as exc:
            log.warning("Could not save the catalog of %s: %s", host, exc)
