"""Client for product datasheets, read through Siemens' public MCP server (mcp.siemens.com).

Siemens' own datasheet service only answers callers it knows. The public server is open to any program
and offers each of its tools as a plain POST request, so no MCP client is needed here.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Self
from urllib.parse import urlsplit

import httpx

from siemens_docs_mcp.client import backoff_seconds, outage_message

log = logging.getLogger(__name__)

_BASE = "https://mcp.siemens.com/tools/"
_HEADERS = {"User-Agent": "siemens-docs-mcp/0.1"}
_TIMEOUT = 40.0  # the server itself gives up after 27 s
_PDF_TIMEOUT = 60.0  # Siemens generates the PDF on request; about 10 s is normal

# A common input module whose datasheet has values, to tell a fault from a product without data.
_KNOWN_PRODUCT = "6ES7131-6BF01-0BA0"

LANGUAGES = frozenset({"en", "de", "fr", "es", "it", "zh", "ja", "ru"})


class DatasheetError(Exception):
    """A datasheet request failed; the message is meant for the agent."""


class ProductNotFound(DatasheetError):
    """Siemens has neither a datasheet nor a catalog entry for the article number."""


@dataclass(frozen=True)
class Property:
    name: str
    value: str  # as printed, unit included
    path: tuple[str, ...] = ()  # sub-headings between the section and the property


@dataclass(frozen=True)
class Section:
    name: str
    properties: tuple[Property, ...]


@dataclass(frozen=True)
class Datasheet:
    article_number: str
    description: str
    sections: tuple[Section, ...]  # only the requested ones when a section was asked for
    section_names: tuple[str, ...]  # always all of them; empty when Siemens publishes no values
    certificates: tuple[tuple[str, str], ...]  # (category, name)
    last_modified: str  # ISO date when it can be told apart, otherwise as printed; "" when unknown
    pdf_url: str | None
    product_url: str
    ordering_options: tuple[str, ...]  # codes after "-Z"; the datasheet does not take them into account


@dataclass(frozen=True)
class Article:
    number: str
    description: str


def _iso_date(printed: str, language: str) -> str:
    """English datasheets print month/day/year, which many readers would take for day/month/year."""
    if language != "en":
        return printed
    try:
        return datetime.strptime(printed, "%m/%d/%Y").date().isoformat()
    except ValueError:
        return printed


class DatasheetClient:
    def __init__(
        self, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._sleep = sleep
        self._http = httpx.Client(headers=_HEADERS, follow_redirects=True, timeout=_TIMEOUT, transport=transport)

    def _send(self, method: str, url: str, **kw: object) -> httpx.Response:
        """One request, repeated once when Siemens is busy."""
        log.debug("%s %s", method, url)
        try:
            resp = self._http.request(method, url, **kw)
            if resp.status_code == 429 or resp.status_code >= 500:
                self._sleep(backoff_seconds(resp))
                resp = self._http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            host = urlsplit(url).hostname or url
            raise DatasheetError(outage_message(host, f"network error: {exc}")) from exc
        return resp

    def _call(self, tool: str, arguments: dict) -> dict:
        resp = self._send("POST", _BASE + tool, json=arguments)
        if resp.status_code == 422:  # the server understood the request, but has nothing for it
            raise ProductNotFound(f"Siemens has no datasheet or catalog entry for {arguments}.")
        if not resp.is_success:
            raise DatasheetError(outage_message("The Siemens product server", f"HTTP {resp.status_code}"))
        try:
            return resp.json()["data"]
        except (ValueError, KeyError, TypeError) as exc:
            raise DatasheetError(outage_message("The Siemens product server", "unknown answer format")) from exc

    def get(self, article_number: str, language: str = "en", section: str | None = None) -> Datasheet:
        """The datasheet of one article; ``section`` keeps sections whose name contains this text."""
        arguments = {"articleNumber": article_number, "language": language}
        if section:
            arguments["section"] = section
        try:
            data = self._call("siemens_product_datasheet", arguments)
        except ProductNotFound:
            raise ProductNotFound(f'Siemens has no datasheet or catalog entry for "{article_number}".') from None
        return Datasheet(
            article_number=data["articleNumber"],
            description=data.get("shortDescription") or "",
            sections=tuple(
                Section(s["name"], tuple(Property(p["name"], p["value"], tuple(p["path"])) for p in s["properties"]))
                for s in data["sections"]
            ),
            section_names=tuple(data["availableSections"]),
            certificates=tuple((c["category"], c["name"]) for c in data.get("certificates", ())),
            last_modified=_iso_date(data.get("lastModified") or "", language),
            pdf_url=data.get("datasheetPdfUrl"),
            product_url=data["productUrl"],
            ordering_options=tuple(data.get("orderingOptions") or ()),
        )

    def is_serving_data(self) -> bool:
        """Whether a product that certainly has data gets some.

        When Siemens' datasheet service fails, every product looks exactly like one without a datasheet.
        """
        try:
            return bool(self.get(_KNOWN_PRODUCT).section_names)
        except DatasheetError:
            return False

    def search(self, query: str, limit: int = 10) -> tuple[list[Article], int]:
        """Articles matching a description or part of an article number, and how many there are in total."""
        data = self._call("siemens_search", {"query": query, "scope": "articles", "maxResults": limit})
        articles = [Article(a["article_number"], a["description"]) for a in data["articles"]]
        return articles, data["total_results"]["articles"]

    def get_pdf(self, url: str) -> bytes:
        """Download a PDF from the link in a datasheet, unchanged."""
        parts = urlsplit(url)
        if parts.scheme != "https" or not (parts.hostname or "").endswith(".siemens.com"):
            raise DatasheetError(f"not a Siemens link: {url}")
        resp = self._send("GET", url, timeout=_PDF_TIMEOUT)
        if not resp.is_success:
            raise DatasheetError(f"{parts.hostname} answered HTTP {resp.status_code}")
        return resp.content

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self._http.close()
