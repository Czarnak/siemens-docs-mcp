"""Compare version labels by meaning: Siemens writes one version as "V21.1", "21.1" or "21.01.00.00"."""
from __future__ import annotations

import re

# "V21.1", "21.01.00.00", "V8.2 Upd5", "V21 Update 1"
_LABEL = re.compile(r"v?(\d+(?:\.\d+)*)(?:\s+([a-z]+)\s*(\d*))?", re.IGNORECASE)

VersionKey = tuple[tuple[int, ...], str, int]


def version_key(label: str) -> VersionKey | None:
    """A key that is equal for equal versions and sorts older before newer; None if ``label`` is no version.

    Trailing zeros are dropped, so "V21" equals "21.00.00.00". An update suffix is kept, so
    "V21" < "V21 Update 1" < "V21.1".
    """
    match = _LABEL.fullmatch(label.strip())
    if match is None:
        return None
    numbers = [int(part) for part in match[1].split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers), (match[2] or "").lower(), int(match[3] or 0)
