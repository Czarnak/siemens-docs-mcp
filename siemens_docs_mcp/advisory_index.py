"""Keeps the security advisories on disk and up to date.

Siemens offers no search by product, and the titles in its list leave out many affected products. So every
advisory has to be read once. After that, only new and changed ones are downloaded.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from siemens_docs_mcp.advisories import (
    Advisory,
    AdvisoryClient,
    AdvisoryError,
    AdvisoryUnreadable,
    FeedEntry,
)
from siemens_docs_mcp.store import write_json

log = logging.getLogger(__name__)

FILE_NAME = "advisories.json"
_FORMAT = 1  # raise it when Advisory.to_json changes: files with another number are downloaded again
_DAY = 24 * 60 * 60.0
_RETRY_MISSING = 60 * 60.0
_DOWNLOADS = 4  # at the same time
_SAVE_EVERY = 100


@dataclass(frozen=True)
class Snapshot:
    advisories: dict[str, Advisory]
    checked_at: float | None  # Unix time of the last complete update; None while the first one is unfinished
    missing: tuple[str, ...] = ()  # published, but could not be read
    outdated: str = ""  # why the latest update failed


class AdvisoryIndex:
    def __init__(
        self, client: AdvisoryClient, folder: Path | None, clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._path = folder / FILE_NAME if folder else None
        self._clock = clock
        self._lock = threading.Lock()  # two questions at once must not start two downloads
        self._current: Snapshot | None = None

    def get(self) -> Snapshot:
        """All advisories, updated if the last check is more than a day old. Raises AdvisoryError."""
        with self._lock:
            snapshot = self._current or self._load() or Snapshot({}, None)
            if not self._is_fresh(snapshot):
                snapshot = self._update(snapshot)
            self._current = snapshot
            return snapshot

    def _is_fresh(self, snapshot: Snapshot) -> bool:
        if snapshot.checked_at is None:
            return False
        # A negative age means that the computer's clock was changed.
        return 0 <= self._clock() - snapshot.checked_at < (_RETRY_MISSING if snapshot.missing else _DAY)

    def _update(self, old: Snapshot) -> Snapshot:
        advisories = dict(old.advisories)
        missing: list[str] = []
        try:
            entries = self._client.entries()
            changed = [(i, e) for i, e in entries.items() if i not in advisories or advisories[i].updated != e.updated]
            log.info("Downloading %d of %d security advisories", len(changed), len(entries))
            with ThreadPoolExecutor(_DOWNLOADS) as pool:
                for start in range(0, len(changed), _SAVE_EVERY):
                    batch = changed[start:start + _SAVE_EVERY]
                    for (advisory_id, _), advisory in zip(batch, pool.map(self._fetch, batch), strict=True):
                        if advisory:
                            advisories[advisory_id] = advisory
                        else:
                            missing.append(advisory_id)
                    # Still with the old date, so that an interrupted download is continued next time.
                    self._current = replace(old, advisories=dict(advisories))
                    self._save(self._current)
        except AdvisoryError as exc:
            if old.checked_at is None:
                raise
            log.warning("Using the saved security advisories: %s", exc)
            return replace(old, advisories=advisories, outdated=str(exc))
        if not advisories:
            raise AdvisoryError("None of Siemens' security advisories could be read. Their format may have changed, "
                                "which needs a new version of siemens-docs-mcp.")
        kept = {i: advisory for i, advisory in advisories.items() if i in entries}  # Siemens can withdraw one
        snapshot = Snapshot(kept, self._clock(), tuple(missing))
        self._save(snapshot)
        return snapshot

    def _fetch(self, item: tuple[str, FeedEntry]) -> Advisory | None:
        try:
            return self._client.fetch(*item)
        except AdvisoryUnreadable as exc:
            log.warning("Skipping a security advisory: %s", exc)
            return None

    def _load(self) -> Snapshot | None:
        if not self._path:
            return None
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data["format"] != _FORMAT:
                return None
            advisories = {i: Advisory.from_json(i, item) for i, item in data["advisories"].items()}
            return Snapshot(advisories, data["checked_at"], tuple(data["missing"]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("Ignoring the saved security advisories: %s", exc)
            return None

    def _save(self, snapshot: Snapshot) -> None:
        if not self._path:
            return
        payload = {
            "format": _FORMAT, "checked_at": snapshot.checked_at, "missing": snapshot.missing,
            "advisories": {i: advisory.to_json() for i, advisory in snapshot.advisories.items()},
        }
        try:
            write_json(self._path, payload)
        except OSError as exc:
            log.warning("Could not save the security advisories: %s", exc)
