"""Compares a firmware version with the version ranges in Siemens' security advisories."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import IntEnum
from typing import NamedTuple

_NUMBER = r"\d+(?:\.\d+)*"
# Service pack, update and hotfix, always in this order: "V7.5 SP2 Update 18".
_ADDITIONS = r"(?:\s*SP\s?(?P<sp>\d+))?(?:\s*(?:Update|Upd)\s?(?P<update>\d+))?(?:\s*HF\s?(?P<hotfix>\d+))?"
_VERSION = re.compile(rf"V?\s?(?P<number>{_NUMBER}){_ADDITIONS}(?![\w.])", re.IGNORECASE)
_BOUND = re.compile(rf"(?P<sign>[<>]=?)\s*(?P<version>{_VERSION.pattern})", re.IGNORECASE)
_PREFIX = re.compile(r"vers:\w+/|all\s+versions?\b", re.IGNORECASE)
_BETWEEN_BOUNDS = re.compile(r"[\s|,]*(?:and)?[\s|,]*", re.IGNORECASE)


class Affected(IntEnum):
    """Whether a version is in a range. The order matters: the highest value is the worst answer."""

    NO = 0
    CHECK = 1  # the range is written in words, so a person has to read it
    MAYBE = 2  # depends on the exact version
    YES = 3


class Version(NamedTuple):
    """Compares like a version: 2.9 < 2.9.7 < 2.10, and V18 < V18 SP1 < V18 SP1 Update 2."""

    number: tuple[int, ...]  # without zeros at the end, so that 2.0 equals 2.0.0
    sp: int = 0
    update: int = 0
    hotfix: int = 0


class Firmware(NamedTuple):
    """The version of a device. One that is only given as "2.9" can be any version from 2.9 up to 2.10."""

    first: Version
    end: Version | None  # the first version that is too new; None when the version is exact


class Bound(NamedTuple):
    sign: str  # "<", "<=", ">" or ">="
    version: Version
    text: str  # the version as Siemens wrote it


@dataclass(frozen=True)
class VersionRange:
    """All bounds apply together. No bounds: every version."""

    bounds: tuple[Bound, ...] = ()


def _version(match: re.Match[str], number: list[int] | None = None) -> Version:
    number = list(number or map(int, match["number"].split(".")))
    while number and number[-1] == 0:
        number.pop()
    return Version(tuple(number), *(int(match[name] or 0) for name in ("sp", "update", "hotfix")))


def parse_firmware(text: str) -> Firmware:
    """A version as a user or a TIA Portal project gives it, such as "V2.9" or "FW 2.9.7"."""
    match = _VERSION.fullmatch(re.sub(r"^\s*(?:FW|firmware)?\s*", "", text, flags=re.IGNORECASE).strip())
    if not match:
        raise ValueError(f'"{text}" is not a firmware version. Use a form such as 2.9.7, V18 Update 5, or leave it out.')
    first = _version(match)
    parts = [int(part) for part in match["number"].split(".")]
    if len(parts) > 2 or first[1:] != (0, 0, 0):
        return Firmware(first, None)
    return Firmware(first, _version(match, [*parts[:-1], parts[-1] + 1]))


def parse_range(text: str) -> VersionRange | None:
    """A range as written in an advisory, or None if it holds more than versions, such as "All versions with UMC"."""
    rest = _PREFIX.sub("", text.strip(), count=1).strip()
    if rest in ("", "*"):
        return VersionRange()
    bounds, position = [], 0
    for match in _BOUND.finditer(rest):
        if not _BETWEEN_BOUNDS.fullmatch(rest, position, match.start()):
            return None
        bounds.append(Bound(match["sign"], _version(match), match["version"].strip()))
        position = match.end()
    # Two bounds in the same direction are not one range, for example "< V2.0 and < V3.0".
    directions = [bound.sign[0] for bound in bounds]
    if not bounds or rest[position:].strip() or len(set(directions)) != len(directions):
        return None
    return VersionRange(tuple(bounds))


def _holds(bound: Bound, version: Version) -> bool:
    return {
        "<": version < bound.version,
        "<=": version <= bound.version,
        ">": version > bound.version,
        ">=": version >= bound.version,
    }[bound.sign]


def _check_bound(bound: Bound, firmware: Firmware) -> Affected:
    if firmware.end is None:
        return Affected.YES if _holds(bound, firmware.first) else Affected.NO
    first = _holds(bound, firmware.first)
    # The end itself no longer belongs to the possible versions, so "< 2.10" still holds for all of 2.9.
    last = firmware.end <= bound.version if bound.sign[0] == "<" else firmware.end > bound.version
    if first and last:
        return Affected.YES
    return Affected.MAYBE if first or last else Affected.NO


def check(text: str, firmware: Firmware | None) -> Affected:
    """Whether ``firmware`` is in the range ``text``. Without a firmware, a limited range gives MAYBE."""
    if re.fullmatch(r"no versions?", text.strip(), re.IGNORECASE):
        return Affected.NO
    versions = parse_range(text)
    if versions is None:
        return Affected.CHECK
    if not versions.bounds:
        return Affected.YES
    if firmware is None:
        return Affected.MAYBE
    return min(_check_bound(bound, firmware) for bound in versions.bounds)
