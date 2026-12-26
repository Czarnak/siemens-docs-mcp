"""Siemens' security advisories: the public list, and each advisory cut down to what an answer needs.

Siemens publishes them in CSAF, an international JSON format for advisories (https://www.csaf.io).
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple, Self
from urllib.parse import urlsplit

import httpx

from siemens_docs_mcp.client import backoff_seconds, outage_message

log = logging.getLogger(__name__)

SETTING = "SIEMENS_DOCS_ADVISORIES"  # the environment variable that turns the check on

_HOST = "cert-portal.siemens.com"
_FEED = f"https://{_HOST}/productcert/csaf/ssa-feed-tlp-white.json"
_HEADERS = {"User-Agent": "siemens-docs-mcp/0.1"}
_TIMEOUT = 30.0


class AdvisoryError(Exception):
    """The advisories could not be loaded; the message is meant for the agent."""


class AdvisoryUnreadable(AdvisoryError):
    """One advisory is missing or damaged, while the server itself works."""


class FeedEntry(NamedTuple):
    url: str
    updated: str


class Product(NamedTuple):
    name: str
    articles: tuple[str, ...]  # often empty: many advisories name only the product or its family
    versions: str  # the affected versions as Siemens wrote them


class Remedy(NamedTuple):
    category: str  # vendor_fix, mitigation, workaround, none_available or no_fix_planned
    text: str
    products: frozenset[int]  # positions in Advisory.products


class Vulnerability(NamedTuple):
    cve: str
    affected: frozenset[int]  # positions in Advisory.products
    scores: tuple[tuple[float, frozenset[int]], ...]  # CVSS v3 base score, and the products it is for
    remedies: tuple[Remedy, ...]


@dataclass(frozen=True)
class Advisory:
    id: str
    title: str
    updated: str  # as in the list, to notice changes
    products: tuple[Product, ...]
    vulnerabilities: tuple[Vulnerability, ...]

    @property
    def url(self) -> str:
        return f"https://{_HOST}/productcert/html/{self.id.lower()}.html"

    def to_json(self) -> dict[str, Any]:
        """Plain lists instead of names: the file on disk repeats this about 900 times."""
        return {
            "title": self.title,
            "updated": self.updated,
            "products": self.products,
            "vulnerabilities": [
                [v.cve, sorted(v.affected), [[score, sorted(products)] for score, products in v.scores],
                 [[r.category, r.text, sorted(r.products)] for r in v.remedies]]
                for v in self.vulnerabilities
            ],
        }

    @classmethod
    def from_json(cls, advisory_id: str, data: dict[str, Any]) -> Self:
        return cls(
            advisory_id, data["title"], data["updated"],
            tuple(Product(name, tuple(articles), versions) for name, articles, versions in data["products"]),
            tuple(
                Vulnerability(
                    cve, frozenset(affected), tuple((score, frozenset(products)) for score, products in scores),
                    tuple(Remedy(category, text, frozenset(products)) for category, text, products in remedies),
                )
                for cve, affected, scores, remedies in data["vulnerabilities"]
            ),
        )


def _clean(text: str) -> str:
    return " ".join(text.split())


def _leaves(branches: list[dict], parent: str = "") -> Iterator[tuple[str, str, dict]]:
    """Product name, version range and product of every entry. The tree has the levels vendor, product, versions."""
    for branch in branches:
        if "product" in branch:
            yield parent, branch["name"], branch["product"]
        yield from _leaves(branch.get("branches", []), branch["name"])


def parse_advisory(advisory_id: str, updated: str, document: dict) -> Advisory:
    """Raises KeyError, TypeError or ValueError if the document is not in the expected format."""
    products, positions = [], {}
    for name, versions, product in _leaves(document["product_tree"]["branches"]):
        positions[product["product_id"]] = len(products)
        articles = product.get("product_identification_helper", {}).get("model_numbers", [])
        products.append(Product(_clean(name), tuple(articles), _clean(versions)))

    def places(ids: list[str]) -> frozenset[int]:
        return frozenset(positions[i] for i in ids if i in positions)

    vulnerabilities = []
    for item in document["vulnerabilities"]:
        remedies: dict[tuple[str, str], frozenset[int]] = {}
        for remedy in item.get("remediations", []):  # the same text is often repeated for every product
            key = (remedy["category"], _clean(remedy["details"]))
            remedies[key] = remedies.get(key, frozenset()) | places(remedy.get("product_ids", []))
        vulnerabilities.append(Vulnerability(
            item.get("cve", ""),
            places(item["product_status"].get("known_affected", [])),
            tuple((float(score["cvss_v3"]["baseScore"]), places(score["products"]))
                  for score in item.get("scores", []) if "cvss_v3" in score),
            tuple(Remedy(category, text, ids) for (category, text), ids in remedies.items()),
        ))
    if not products or not vulnerabilities:
        raise ValueError("no products or vulnerabilities")
    title = re.sub(r"^SSA-\d+:?\s*", "", _clean(document["document"]["title"]))
    return Advisory(advisory_id, title, updated, tuple(products), tuple(vulnerabilities))


class AdvisoryClient:
    """Safe to use from several threads."""

    def __init__(
        self, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._sleep = sleep
        self._http = httpx.Client(headers=_HEADERS, timeout=_TIMEOUT, transport=transport)

    def _get(self, url: str) -> Any:
        try:
            resp = self._http.get(url)
            if resp.status_code == 429 or resp.status_code >= 500:
                self._sleep(backoff_seconds(resp))
                resp = self._http.get(url)
        except httpx.HTTPError as exc:
            raise AdvisoryError(outage_message(_HOST, f"network error: {exc}")) from exc
        if resp.status_code == 404:
            raise AdvisoryUnreadable(f"{url} does not exist")
        if not resp.is_success:
            raise AdvisoryError(outage_message(_HOST, f"HTTP {resp.status_code}"))
        try:
            return resp.json()
        except ValueError as exc:
            raise AdvisoryUnreadable(f"{url} is not JSON") from exc

    def entries(self) -> dict[str, FeedEntry]:
        """Every published advisory with its address and date, by ID."""
        try:
            entries = {
                item["id"]: FeedEntry(item["content"]["src"], item["updated"])
                for item in self._get(_FEED)["feed"]["entry"]
            }
        except (AdvisoryUnreadable, KeyError, TypeError) as exc:
            raise AdvisoryError(outage_message(_HOST, "unknown format of the advisory list")) from exc
        if not entries:
            raise AdvisoryError(outage_message(_HOST, "the advisory list is empty"))
        return entries

    def fetch(self, advisory_id: str, entry: FeedEntry) -> Advisory:
        address = urlsplit(entry.url)
        if address.scheme != "https" or address.hostname != _HOST:
            raise AdvisoryUnreadable(f"{advisory_id} is on an unexpected server")
        try:
            return parse_advisory(advisory_id, entry.updated, self._get(entry.url))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise AdvisoryUnreadable(f"{advisory_id} has an unknown format: {exc!r}") from exc
