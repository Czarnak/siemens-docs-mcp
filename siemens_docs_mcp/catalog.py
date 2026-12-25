"""Per-host catalog of publications (maps): listing, canonicalization, URL resolution, TOC cache."""
from __future__ import annotations

import difflib
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import SplitResult, parse_qsl, unquote, urlsplit

from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError
from siemens_docs_mcp.toc import TocPage, iter_pages, parse_toc
from siemens_docs_mcp.versions import version_key

log = logging.getLogger(__name__)

HOST_ALIASES = {"tia": "docs.tia.siemens.cloud", "iox": "docs.industrial-operations-x.siemens.cloud"}
ReferenceFormat = Literal["compact", "url"]

TIA_VERSION_KEY = "tia:SoftwareVersionFilter"
SW_VERSION_KEY = "SoftwareVersion"
_VERSION_KEYS = (TIA_VERSION_KEY, SW_VERSION_KEY)
_CONTENT_ID = re.compile(r"[\w~.-]+")
# Image and download links in page bodies; their URLs are useless to an agent.
_ATTACHMENT_PATH = re.compile(r"/viewer/attachment/|/api/khub/maps/[^/]+/resources/")
# Links between manuals look like /access?ft:baseId=<id>: they name a topic by metadata.
_ACCESS_KEYS = ("ft:baseId", "ft:clusterId")
_ACCESS_BATCH = 100  # ids per lookup request
# How long a failed lookup is remembered. Long enough for an agent to read a page in parts with the same text
# in each part (a link that changes length shifts every later offset), short enough to recover soon.
_ACCESS_RETRY_SECONDS = 600
_COMPACT_REF = re.compile(r"([\w.-]+):([\w~.-]+)(?:/([\w~.-]+))?")


class CatalogError(ValueError):
    """Raised for unknown hosts, unresolvable URLs, and unknown filter values."""


def validate_reference_format(value: str) -> ReferenceFormat:
    if value == "compact" or value == "url":
        return value
    raise ValueError(f"reference_format must be 'compact' or 'url', got {value!r}")


@dataclass(frozen=True)
class MapInfo:
    id: str
    title: str
    locale: str
    product: str
    version: str
    version_key: str
    pretty_url: str
    cluster_id: str
    last_publication: str


@dataclass(frozen=True)
class Resolved:
    host: str
    map_id: str
    content_id: str | None


def _meta(raw: dict) -> dict[str, list[str]]:
    return {m["key"]: m.get("values") or [] for m in raw.get("metadata", [])}


def _first(meta: dict[str, list[str]], key: str) -> str:
    values = meta.get(key) or []
    return values[0] if values else ""


def _map_info(raw: dict) -> MapInfo:
    meta = _meta(raw)
    version_key = next((k for k in _VERSION_KEYS if _first(meta, k)), "")
    return MapInfo(
        id=raw["id"],
        title=raw.get("title", ""),
        locale=_first(meta, "ft:locale"),
        product=_first(meta, "Product"),
        version=_first(meta, version_key) if version_key else "",
        version_key=version_key,
        pretty_url=_first(meta, "ft:prettyUrl").removeprefix("/r/"),
        cluster_id=_first(meta, "ft:clusterId"),
        last_publication=_first(meta, "ft:lastPublication"),
    )


def _squash(label: str) -> str:
    """``label`` without case and whitespace differences."""
    return "".join(label.split()).lower()


def _version_matcher(value: str) -> Callable[[str], bool]:
    """Test for labels that mean version ``value``; a value that is no version matches only its own spelling."""
    key = version_key(value)
    if key is None:
        return lambda label: label.lower() == value.lower()
    return lambda label: version_key(label) == key


def _split_body_url(url: str) -> SplitResult | None:
    """Parse a page-body href; None for malformed ones (e.g. "http://[IP address of the CPU]/")."""
    try:
        parts = urlsplit(url.strip())
        parts.hostname  # noqa: B018 - may raise for bracketed or invalid hosts
    except ValueError:
        return None
    return parts


@dataclass(frozen=True)
class _AccessLink:
    """What an /access link names: a topic or publication by metadata ``key``, in one locale."""
    key: str
    value: str
    locale: str


def _topics_by_id(host: str, data: dict, key: str) -> dict[str, list[Resolved]]:
    """Every topic in a search response, grouped by its values of metadata ``key``."""
    found: dict[str, list[Resolved]] = {}
    for cluster in data.get("results") or []:
        for entry in cluster.get("entries") or []:
            topic = entry.get("topic") or {}
            map_id, content_id = topic.get("mapId"), topic.get("contentId")
            if not map_id or not _CONTENT_ID.fullmatch(content_id or "") or content_id in (".", ".."):
                continue
            for value in _meta(topic).get(key, []):
                found.setdefault(value, []).append(Resolved(host, map_id, content_id))
    return found


class Catalog:
    def __init__(
        self,
        hosts: Sequence[str],
        client_factory: Callable[[str], FluidtopicsClient],
        ttl_seconds: float = 86400,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.hosts: tuple[str, ...] = tuple(h.lower() for h in hosts)
        self._factory = client_factory
        self._ttl = ttl_seconds
        self._clock = clock
        # ponytail: global lock serializes cold catalog loads across hosts; per-host locks if that hurts
        self._lock = threading.RLock()  # re-entrant: maps()/toc() call client() while holding it
        self._clients: dict[str, FluidtopicsClient] = {}
        self._maps: dict[str, tuple[float, dict[str, MapInfo]]] = {}
        # Raw distinct version values per host per key (a map can carry both keys).
        self._versions: dict[str, dict[str, list[str]]] = {}
        # Raw version values per host per map id per key, for filter().
        self._map_versions: dict[str, dict[str, dict[str, str]]] = {}
        self._tocs: dict[tuple[str, str], tuple[float, TocPage]] = {}
        # Lower-cased pretty URLs carried by more than one map per host (ambiguous as reader URLs).
        self._shared: dict[str, set[str]] = {}
        # Topics in every version behind an /access link, per host and link, with their expiry time.
        self._access: dict[tuple[str, _AccessLink], tuple[float, list[Resolved]]] = {}

    def _check_host(self, host: str) -> str:
        host = host.lower()
        if host not in self.hosts:
            raise CatalogError(f"Host {host!r} is not allowed. Allowed hosts: {list(self.hosts)}")
        return host

    def client(self, host: str) -> FluidtopicsClient:
        host = self._check_host(host)
        with self._lock:
            if host not in self._clients:
                self._clients[host] = self._factory(host)
            return self._clients[host]

    def _fresh(self, stamp: float) -> bool:
        return self._clock() - stamp <= self._ttl

    def maps(self, host: str) -> dict[str, MapInfo]:
        host = self._check_host(host)
        with self._lock:
            cached = self._maps.get(host)
            if cached and self._fresh(cached[0]):
                return cached[1]
            raws = self.client(host).list_maps()
            infos = {m.id: m for m in map(_map_info, raws)}
            versions: dict[str, list[str]] = {k: [] for k in _VERSION_KEYS}
            per_map: dict[str, dict[str, str]] = {}
            for raw in raws:
                meta = _meta(raw)
                per_map[raw["id"]] = {}
                for key in _VERSION_KEYS:
                    v = _first(meta, key)
                    if v:
                        per_map[raw["id"]][key] = v
                        if v not in versions[key]:
                            versions[key].append(v)
            self._versions[host] = versions
            self._map_versions[host] = per_map
            counts = Counter(m.pretty_url.lower() for m in infos.values() if m.pretty_url)
            self._shared[host] = {p for p, n in counts.items() if n > 1}
            self._maps[host] = (self._clock(), infos)
            return infos

    @staticmethod
    def _unknown(host: str, label: str, value: str, known: list[str]) -> CatalogError:
        close = difflib.get_close_matches(value, known, n=5, cutoff=0.5)
        hint = f"Close matches: {close}" if close else f"Valid values include: {known[:10]}"
        return CatalogError(f"Unknown {label} {value!r} on {host}. {hint}")

    def canonical_locale(self, host: str, value: str) -> str:
        values = sorted({m.locale for m in self.maps(host).values()} - {""})
        for v in values:
            if v.lower() == value.lower():
                return v
        raise self._unknown(host, "locale", value, values)

    def product_labels(self, host: str, value: str) -> list[str]:
        """Every product label that equals ``value`` ignoring case and spaces ("TIA Portal", "TIAPortal")."""
        known = sorted({m.product for m in self.maps(host).values()} - {""})
        labels = [v for v in known if _squash(v) == _squash(value)]
        if not labels:
            raise self._unknown(host, "product", value, known)
        return labels

    def version_labels(self, host: str, value: str) -> tuple[str, list[str]]:
        """The metadata key to filter on, and all its labels that mean version ``value``.

        A search can filter on one key only, so pick the key that covers most publications shown with this
        version. On a tie, prefer the key that has the caller's exact spelling, then the TIA key.
        """
        infos = self.maps(host).values()
        versions, per_map = self._versions[host.lower()], self._map_versions[host.lower()]
        same = _version_matcher(value)
        labels = {key: [v for v in versions[key] if same(v)] for key in _VERSION_KEYS}
        candidates = [key for key in _VERSION_KEYS if labels[key]]
        if not candidates:
            raise self._unknown(host, "version", value, sorted({v for vs in versions.values() for v in vs}))
        shown = [m.id for m in infos if same(m.version)]

        def rank(key: str) -> tuple[int, bool]:
            covered = sum(per_map[map_id].get(key) in labels[key] for map_id in shown)
            return covered, any(v.lower() == value.lower() for v in labels[key])

        best = max(candidates, key=rank)  # max() keeps the first of equals, and the TIA key comes first
        return best, labels[best]

    def filter(
        self,
        host: str,
        product: str | None = None,
        version: str | None = None,
        locale: str | None = None,
        title_contains: str | None = None,
    ) -> list[MapInfo]:
        result = list(self.maps(host).values())
        if product is not None:
            products = self.product_labels(host, product)
            result = [m for m in result if m.product in products]
        if locale is not None:
            loc = self.canonical_locale(host, locale)
            result = [m for m in result if m.locale == loc]
        if version is not None:
            # Match the version shown in the listing as well, so a publication filed under the other key is found.
            key, labels = self.version_labels(host, version)
            same = _version_matcher(version)
            per_map = self._map_versions[host.lower()]
            result = [m for m in result if same(m.version) or per_map[m.id].get(key) in labels]
        if title_contains:
            needle = title_contains.lower()
            result = [m for m in result if needle in m.title.lower()]
        return sorted(result, key=lambda m: (m.title, m.id))  # the id keeps equal titles in a fixed order for paging

    def toc(self, host: str, map_id: str) -> TocPage:
        key = (self._check_host(host), map_id)
        with self._lock:
            cached = self._tocs.get(key)
            if cached and self._fresh(cached[0]):
                return cached[1]
            root = parse_toc(self.client(host).get_pages(map_id))
            self._tocs[key] = (self._clock(), root)
            return root

    def host_of(self, url: str) -> str:
        """The allowed host a reference names. No network, and no check that the page exists."""
        value = url.strip()
        if "://" not in value and not value.startswith("//"):
            return self._parse_compact_ref(value).host
        return self._check_host(urlsplit(value).hostname or "")

    def resolve(self, url: str) -> Resolved:
        failure = CatalogError(
            f"Could not resolve {url}. Use search_docs or list_publications to find a valid reader URL."
        )
        value = url.strip()
        if "://" not in value and not value.startswith("//"):
            target = self._parse_compact_ref(value)
            if target.map_id not in self.maps(target.host):
                raise failure
            return target
        parts = urlsplit(url.strip())
        host = self._check_host(parts.hostname or "")
        path = unquote(parts.path).rstrip("/")
        if not path.startswith("/r/"):
            raise failure
        rel = path[3:]
        segs = rel.split("/")
        maps = self.maps(host)
        if segs[0] in maps:
            if len(segs) == 1:
                return Resolved(host, segs[0], None)
            if not _CONTENT_ID.fullmatch(segs[1]) or segs[1] in (".", ".."):
                raise failure
            return Resolved(host, segs[0], segs[1])
        low = rel.lower()
        # Several maps can share a pretty URL, and a longer prefix may lack the topic: try every
        # matching map, longest prefix first (stable on ties), until one's TOC holds the topic.
        matches = sorted(
            (
                m for m in maps.values()
                if m.pretty_url
                and (low == m.pretty_url.lower() or (low + "/").startswith(m.pretty_url.lower() + "/"))
            ),
            key=lambda m: len(m.pretty_url),
            reverse=True,
        )
        target = "/r/" + low
        for m in matches:
            if low == m.pretty_url.lower():
                return Resolved(host, m.id, None)
            for page in iter_pages(self.toc(host, m.id)):
                if page.pretty_url.lower() == target:
                    return Resolved(host, m.id, page.content_id)
        raise failure

    def _parse_compact_ref(self, value: str) -> Resolved:
        match = _COMPACT_REF.fullmatch(value)
        if not match or any(segment in (".", "..") for segment in match.groups()[1:]):
            raise CatalogError(
                f"Invalid compact reference {value!r}. Use <prefix>:<mapId>[/<contentId>]; "
                "find references with search_docs or list_publications."
            )
        prefix, map_id, content_id = match.groups()
        host = self._check_host(HOST_ALIASES.get(prefix.lower(), prefix))
        return Resolved(host, map_id, content_id)

    def _loaded_maps(self, host: str) -> dict[str, MapInfo] | None:
        """The host's publication list if it is already loaded and fresh; never fetches."""
        with self._lock:
            cached = self._maps.get(host)
            return cached[1] if cached and self._fresh(cached[0]) else None

    def compact_link(self, url: str, host: str | None = None) -> str | None:
        """Compact reference for a page-body link to ``/r/<mapId>[/<contentId>]``, or None to leave it alone.

        No network: the map id must be in an already-loaded publication list, because a short pretty URL
        (``/r/foo/bar``) looks exactly like an id URL. Links with a query or fragment are left alone so
        in-page anchors are not lost. With ``host``, only links to that host are rewritten.
        """
        parts = _split_body_url(url)
        if parts is None:
            return None
        link_host = (parts.hostname or "").lower()
        if (
            parts.scheme not in ("http", "https") or parts.query or parts.fragment or link_host not in self.hosts
            or (host is not None and link_host != host.lower())
        ):
            return None
        host = link_host
        segs = unquote(parts.path).rstrip("/").split("/")[1:]  # ["r", mapId, contentId?]
        maps = self._loaded_maps(host)
        if maps is None or len(segs) not in (2, 3) or segs[0] != "r":
            return None
        ids = segs[1:]
        if any(not _CONTENT_ID.fullmatch(i) or i in (".", "..") for i in ids) or ids[0] not in maps:
            return None
        return self.compact_ref(Resolved(host, ids[0], ids[1] if len(ids) == 2 else None))

    def access_targets(self, host: str, map_id: str, hrefs: Iterable[str]) -> dict[str, Resolved]:
        """What a page's ``/access?ft:baseId=…`` and ``?ft:clusterId=…`` links point to, by href.

        Such a link rarely names a version, so ``map_id`` (the publication being read) decides: only a target
        of the same version counts. Links without one are left out, as are links whose lookup fails; the
        caller keeps their original href.
        """
        host = self._check_host(host)
        links = {href: link for href in hrefs if (link := self._access_link(host, map_id, href))}
        with self._lock:
            # A cluster id can name a whole publication, which the catalog answers without a request.
            candidates = {link: self._publications(host, link) for link in links.values()}
            topic_links = [link for link, found in candidates.items() if not found]
            self._load_access(host, topic_links)
            for link in topic_links:
                candidates[link] = self._access[(host, link)][1]
            targets = {href: self._same_version(host, map_id, candidates[link]) for href, link in links.items()}
        return {href: target for href, target in targets.items() if target}

    def _access_link(self, host: str, map_id: str, href: str) -> _AccessLink | None:
        """The parsed /access link, or None for any other link and for one that names another version."""
        parts = _split_body_url(href)
        if parts is None or parts.fragment or (parts.hostname or "").lower() != host or parts.path != "/access":
            return None
        params = dict(parse_qsl(parts.query))
        locale = params.pop("ft:locale", self.maps(host)[map_id].locale)
        version = params.pop(SW_VERSION_KEY, None)
        if version is not None and version not in self._map_versions[host][map_id].values():
            return None
        # Any further parameter narrows the target in a way this lookup does not model.
        if len(params) != 1 or not params.keys() <= set(_ACCESS_KEYS):
            return None
        key, value = params.popitem()
        return _AccessLink(key, value, locale)

    def _publications(self, host: str, link: _AccessLink) -> list[Resolved]:
        if link.key != "ft:clusterId":
            return []
        return [
            Resolved(host, m.id, None)
            for m in self.maps(host).values() if m.cluster_id == link.value and m.locale == link.locale
        ]

    def _load_access(self, host: str, links: Iterable[_AccessLink]) -> None:
        """Make sure every link is cached; links that differ only in their id share one request."""
        now = self._clock()
        missing: dict[tuple[str, str], list[str]] = {}
        for link in links:
            cached = self._access.get((host, link))
            if cached is None or cached[0] < now:
                missing.setdefault((link.key, link.locale), []).append(link.value)
        for (key, locale), values in missing.items():
            for start in range(0, len(values), _ACCESS_BATCH):
                batch = values[start:start + _ACCESS_BATCH]
                try:
                    data = self.client(host).search(
                        "", locale, [{"key": key, "values": batch}], per_page=_ACCESS_BATCH
                    )
                    found, ttl = _topics_by_id(host, data, key), self._ttl
                except (FluidtopicsError, ValueError) as exc:  # ValueError: the response is not JSON
                    log.warning("Link lookup failed on %s: %s", host, exc)
                    found, ttl = {}, _ACCESS_RETRY_SECONDS
                for value in batch:
                    self._access[(host, _AccessLink(key, value, locale))] = (now + ttl, found.get(value, []))

    def _same_version(self, host: str, map_id: str, candidates: list[Resolved]) -> Resolved | None:
        """The candidate whose publication shares a version value with ``map_id``; the newest one on a tie."""
        maps, versions = self.maps(host), self._map_versions[host]
        wanted = versions[map_id].items()
        same = [c for c in candidates if c.map_id in maps and wanted & versions[c.map_id].items()]
        return max(same, key=lambda c: (maps[c.map_id].last_publication, c.map_id, c.content_id or ""), default=None)

    def is_attachment_link(self, url: str) -> bool:
        """True for image/attachment URLs on an allowed host."""
        parts = _split_body_url(url)
        return parts is not None and (parts.hostname or "").lower() in self.hosts and bool(
            _ATTACHMENT_PATH.match(parts.path)
        )

    def compact_ref(self, target: Resolved) -> str:
        host = self._check_host(target.host)
        prefix = next((alias for alias, value in HOST_ALIASES.items() if value == host), host)
        suffix = "" if target.content_id is None else f"/{target.content_id}"
        value = f"{prefix}:{target.map_id}{suffix}"
        if self._parse_compact_ref(value) != Resolved(host, target.map_id, target.content_id):
            raise CatalogError(f"Invalid compact target {target!r}")
        return value

    def id_url(self, target: Resolved) -> str:
        host = self._check_host(target.host)
        suffix = "" if target.content_id is None else f"/{target.content_id}"
        return f"https://{host}/r/{target.map_id}{suffix}"

    def fallback_reader_url(self, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        try:
            parts = urlsplit(value)
            if (
                parts.scheme != "https" or parts.hostname not in self.hosts
                or parts.username is not None or parts.password is not None
                or not parts.path.startswith("/r/") or not parts.path[3:].strip("/")
            ):
                return None
        except ValueError:
            return None
        return value

    def _pretty_ok(self, host: str, map_id: str) -> str:
        """The map's pretty URL if it identifies the map unambiguously, else ""."""
        info = self.maps(host).get(map_id)
        if not info or not info.pretty_url or info.pretty_url.lower() in self._shared[host.lower()]:
            return ""
        return info.pretty_url

    def map_url(self, host: str, map_id: str) -> str:
        """Reader URL of a publication: its pretty URL, or the id form when missing or shared."""
        host = self._check_host(host)
        pretty = self._pretty_ok(host, map_id)
        return f"https://{host}/r/{pretty}" if pretty else self.id_url(Resolved(host, map_id, None))

    def reader_url(self, host: str, map_id: str, page: TocPage) -> str:
        host = self._check_host(host)
        if not page.content_id:  # synthetic root of a multi-section TOC = the publication itself
            return self.map_url(host, map_id)
        if page.pretty_url and self._pretty_ok(host, map_id):
            return f"https://{host}{page.pretty_url}"
        return self.id_url(Resolved(host, map_id, page.content_id))
