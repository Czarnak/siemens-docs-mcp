"""Finds the advisories for a device by article number, product family or product name."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum

from siemens_docs_mcp.advisories import Advisory
from siemens_docs_mcp.firmware import (
    Affected,
    Firmware,
    Version,
    check,
    parse_firmware,
    parse_range,
)

MAX_NAMES = 25  # a product name that fits more products than this is too vague to be useful

_ARTICLE = re.compile(r"\d[A-Z]{2}\d[0-9A-Z]{3,}")  # 6ES75152AM020AB0, without the dashes
_IN_BRACKETS = re.compile(r"\([^)]*\)")
_FAMILY = re.compile(r"\bfamily\b", re.IGNORECASE)
_GENERATION = re.compile(r"\bV(\d+)(?:\.[\dX]+)?( and below)?\b", re.IGNORECASE)


class Found(Enum):
    ARTICLE = "article number"
    FAMILY = "product family"
    NAME = "product name"


@dataclass(frozen=True)
class Device:
    product: str  # as the user wrote it
    firmware_text: str = ""
    firmware: Firmware | None = None

    @classmethod
    def parse(cls, product: str, firmware: str | None) -> Device:
        product, text = " ".join(product.split()), (firmware or "").strip()
        if not product:
            raise ValueError("product must not be empty.")
        return cls(product, text, parse_firmware(text) if text else None)


@dataclass(frozen=True)
class Match:
    """One advisory that names the device, and what it says about the device's firmware."""

    advisory: Advisory
    found: Found
    affected: Affected
    score: float | None
    cves: tuple[str, ...]  # only those that affect this firmware
    versions: tuple[str, ...]
    remedies: tuple[tuple[str, str], ...]  # category and text


@dataclass(frozen=True)
class Update:
    version: str
    resolves: int


@dataclass(frozen=True)
class Report:
    device: Device
    names: tuple[str, ...] = ()  # what Siemens calls the device
    matches: tuple[Match, ...] = ()  # worst first, without those that do not affect the firmware
    not_affected: int = 0  # advisories that name the device, but not this firmware
    update: Update | None = None
    too_vague: int = 0  # how many products fit the name, when that is too many


def compact_article(text: str) -> str | None:
    """An article number without spaces and dashes, or None if ``text`` is a name.

    As in read_datasheet, every word of an article number has a digit: "6ES7 515-2AM02-0AB0".
    """
    words = text.upper().split()
    joined = re.sub(r"[-\s]", "", text.upper())
    return joined if all(re.search(r"\d", word) for word in words) and _ARTICLE.fullmatch(joined) else None


def _words(name: str) -> frozenset[str]:
    # Siemens writes both "ET 200" and "ET200".
    return frozenset(re.sub(r"\bet (?=200)", "et", name.lower()).replace(",", " ").split())


@dataclass(frozen=True)
class _Family:
    """A name such as "SIMATIC S7-1500 CPU family (incl. related ET200 CPUs and SIPLUS variants)"."""

    name: str
    words: frozenset[str]
    siplus: bool
    et200: bool
    generation: tuple[int, bool] | None  # "V6 and below" is (6, True)

    @classmethod
    def parse(cls, name: str) -> _Family | None:
        if not _FAMILY.search(name):
            return None
        start = _IN_BRACKETS.sub(" ", name)
        found = _GENERATION.search(start)
        words = _words(_GENERATION.sub(" ", _FAMILY.sub(" ", start)))
        return cls(name, words, "SIPLUS" in name, bool(re.search(r"ET ?200 CPUs", name)),
                   (int(found[1]), bool(found[2])) if found else None)

    def includes(self, product: str, firmware: Firmware | None) -> bool:
        own = _IN_BRACKETS.sub(" ", product)
        words = _words(own)
        if self.siplus and "siplus" in words:
            words = words - {"siplus"} | {"simatic"}
        if not (self.words <= words or self.et200 and self._is_related_cpu(words, own)):
            return False
        if not self.generation:
            return True
        generation, and_below = self.generation
        if found := _GENERATION.search(own):
            actual = int(found[1])
        elif firmware and firmware.first.number:
            actual = firmware.first.number[0]
        else:
            return True  # unknown, so better one too many
        return actual <= generation if and_below else actual == generation

    def _is_related_cpu(self, words: frozenset[str], product: str) -> bool:
        """ET 200 CPUs run the firmware of an S7 series: a CPU 15xx that of S7-1500, an IM 15x CPU that of S7-300."""
        if not any(word.startswith("et200") for word in words) or "open" in words:  # Open Controllers are PCs
            return False
        series = r"\bCPU 15\d\d" if "s7-1500" in self.words else r"\bIM ?15\d.*\bCPU\b"
        return bool(re.search(series, product)) and bool(self.words & {"s7-1500", "s7-300"})


@dataclass
class _Known:
    """Everything the advisories call products, prepared once per version of the index."""

    by_article: dict[str, set[str]] = field(default_factory=dict)  # compact article number -> names
    names: dict[str, frozenset[str]] = field(default_factory=dict)  # name -> words
    families: list[_Family] = field(default_factory=list)


class Matcher:
    """``look_up`` finds the catalog name of an article number that no advisory lists, or None."""

    def __init__(self, advisories: Iterable[Advisory], look_up: Callable[[str], str | None] = lambda _: None) -> None:
        self._advisories = tuple(advisories)
        self._look_up = look_up
        self._known = _Known()
        for advisory in self._advisories:
            for product in advisory.products:
                if product.name not in self._known.names:
                    self._known.names[product.name] = _words(product.name.replace("(", " ").replace(")", " "))
                    if family := _Family.parse(product.name):
                        self._known.families.append(family)
                for article in product.articles:
                    self._known.by_article.setdefault(re.sub(r"[-\s]", "", article.upper()), set()).add(product.name)

    def report(self, device: Device) -> Report:
        if article := compact_article(device.product):
            names = self._known.by_article.get(article, set())
            if not names and (found := self._look_up(device.product.upper().replace(" ", ""))):
                names = {found}
            wanted: Mapping[str, Found] = self._families(names, device.firmware, Found.FAMILY)
        else:
            words = _words(device.product)
            fitting = {name for name, its_words in self._known.names.items() if words <= its_words}
            if len(fitting) > MAX_NAMES:
                return Report(device, tuple(sorted(fitting)), too_vague=len(fitting))
            names = fitting
            wanted = self._families(names, device.firmware, Found.NAME) | dict.fromkeys(names, Found.NAME)

        hits = [hit for advisory in self._advisories if (hit := _products(advisory, article, wanted))]
        matches = [_match(*hit, device.firmware) for hit in hits]
        open_ones = sorted(
            (m for m in matches if m.affected), key=lambda m: (m.affected, m.score or 0, m.advisory.updated), reverse=True,
        )
        return Report(
            device, tuple(sorted(names)), tuple(open_ones), len(matches) - len(open_ones),
            # A version only makes sense for one product, and a name can fit several.
            _best_update(hits, device) if article or len(names) == 1 else None,
        )

    def _families(self, names: set[str], firmware: Firmware | None, found: Found) -> dict[str, Found]:
        return {f.name: found for f in self._known.families if any(f.includes(name, firmware) for name in names)}


_Hit = tuple[Advisory, Found, frozenset[int]]


def _products(advisory: Advisory, article: str | None, wanted: Mapping[str, Found]) -> _Hit | None:
    """Which products of the advisory are the device. An entry for the exact article number beats one for its family."""
    if article:
        exact = {i for i, p in enumerate(advisory.products)
                 if any(re.sub(r"[-\s]", "", a.upper()) == article for a in p.articles)}
        if exact:
            return advisory, Found.ARTICLE, frozenset(exact)
    named = {i: wanted[p.name] for i, p in enumerate(advisory.products) if p.name in wanted}
    return (advisory, next(iter(named.values())), frozenset(named)) if named else None


def _affected_products(advisory: Advisory, products: frozenset[int], firmware: Firmware | None) -> dict[int, Affected]:
    return {i: state for i in products if (state := check(advisory.products[i].versions, firmware))}


def _match(advisory: Advisory, found: Found, products: frozenset[int], firmware: Firmware | None) -> Match:
    states = _affected_products(advisory, products, firmware)
    # An advisory can cover several vulnerabilities, and a version range can be affected by only some of them.
    vulnerabilities = [v for v in advisory.vulnerabilities if v.affected & states.keys()]
    hit = {i for v in vulnerabilities for i in v.affected if i in states}
    scores = [score for v in vulnerabilities for score, ids in v.scores if ids & v.affected & hit]
    remedies = dict.fromkeys(
        (r.category, r.text) for v in vulnerabilities for r in v.remedies if r.products & v.affected & hit
    )
    return Match(
        advisory, found, max((states[i] for i in hit), default=Affected.NO), max(scores, default=None),
        tuple(dict.fromkeys(v.cve for v in vulnerabilities if v.cve)),
        tuple(dict.fromkeys(advisory.products[i].versions for i in sorted(hit))), tuple(remedies),
    )


def _is_open(hit: _Hit, firmware: Firmware | None) -> bool:
    advisory, _, products = hit
    states = _affected_products(advisory, products, firmware)
    return any(v.affected & states.keys() for v in advisory.vulnerabilities)


def _best_update(hits: list[_Hit], device: Device) -> Update | None:
    """The lowest version that resolves the most advisories. Only versions that an advisory names as its fix count."""
    now = [hit for hit in hits if _is_open(hit, device.firmware)]
    candidates: dict[Version, str] = {}
    for advisory, _, products in now:
        fixed = {i for v in advisory.vulnerabilities for r in v.remedies if r.category == "vendor_fix" for i in r.products}
        for i in _affected_products(advisory, products & fixed, device.firmware):
            versions = parse_range(advisory.products[i].versions)
            for bound in versions.bounds if versions else ():
                if bound.sign == "<":
                    candidates.setdefault(bound.version, bound.text)
    best = None
    for version, text in sorted(candidates.items()):
        resolves = sum(not _is_open(hit, Firmware(version, None)) for hit in now)
        if resolves > (best.resolves if best else 0):
            best = Update(text.removeprefix("V").removeprefix("v"), resolves)
    return best
