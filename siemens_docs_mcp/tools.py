"""MCP tool retrieval, normalization, and pagination returning Markdown strings."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from bs4 import BeautifulSoup

from siemens_docs_mcp.advisory_index import AdvisoryIndex
from siemens_docs_mcp.advisory_match import Device, Matcher
from siemens_docs_mcp.advisory_text import render_device, render_list
from siemens_docs_mcp.catalog import (
    SW_VERSION_KEY,
    TIA_VERSION_KEY,
    Catalog,
    CatalogError,
    MapInfo,
    ReferenceFormat,
    Resolved,
    validate_reference_format,
)
from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError
from siemens_docs_mcp.content import fetch_soup
from siemens_docs_mcp.converter import Block, LinkRewrite, html_to_blocks
from siemens_docs_mcp.datasheet_text import (
    pdf_text,
    render_articles,
    render_header,
    render_values,
)
from siemens_docs_mcp.datasheets import (
    LANGUAGES,
    Datasheet,
    DatasheetClient,
    DatasheetError,
    ProductNotFound,
)
from siemens_docs_mcp.images import (
    ImageData,
    ImageError,
    image_label,
    load_image,
    mark_images,
)
from siemens_docs_mcp.reading import (
    READ_MODES,
    ReadMode,
    chunk_view,
    chunk_views,
    code_view,
    outline_rows,
    select_sections,
    view_text,
)
from siemens_docs_mcp.rendering import (
    SearchHit,
    render_batch,
    render_continuation,
    render_outline,
    render_page,
    render_publications,
    render_scoped_search,
    render_search,
    render_toc,
    render_unread_page,
)
from siemens_docs_mcp.toc import TocPage, find_path, iter_pages
from siemens_docs_mcp.versions import VersionKey, version_key

log = logging.getLogger(__name__)

MAX_LIMIT = 50
MAX_PUBLICATIONS = 50
MIN_CHARS, MAX_CHARS = 1000, 100_000
MAX_PAGES = 10  # read_page: at the default max_chars, every page still gets 2000 characters
MAX_DEPTH = 6
MAX_IMAGES = 5  # per call: each picture costs an agent far more context than its label
MAX_TOC_LINES = 500
# Scoped search: the upstream metadata key holding a hit's map id (verified live on both hosts, 2026-11-05).
PUBLICATION_FILTER_KEY = "ft:publicationId"
# Subtree scope filters publication hits locally: read at most this many pages of this size.
SCOPE_PAGE_SIZE = 100
MAX_SCOPE_PAGES = 3
# Some Industrial Operations X pages exist in 16 versions; the rest are reachable with a version filter.
MAX_OTHER_VERSIONS = 3
MAX_DEVICES = 100
MAX_DATASHEET_CHARS = 20_000  # as read_page by default; a CPU datasheet is about this long
# Start of a Siemens article number without spaces, such as 6ES7131-6BF01-0BA0 or 3RV2021.
_ARTICLE_NUMBER = re.compile(r"\d[A-Z]{2}\d[-0-9A-Z]*")


def _search_reference(catalog: Catalog, host: str, topic: dict, reference_format: ReferenceFormat) -> str:
    map_id, content_id = topic.get("mapId"), topic.get("contentId")
    if isinstance(map_id, str) and isinstance(content_id, str):
        target = Resolved(host, map_id, content_id)
        try:
            compact = catalog.compact_ref(target)
        except CatalogError:
            pass  # Malformed upstream IDs may still carry a usable reader URL.
        else:
            if reference_format == "compact":
                return compact
            return catalog.fallback_reader_url(topic.get("readerUrl")) or catalog.id_url(target)
    return catalog.fallback_reader_url(topic.get("readerUrl")) or "(reference unavailable)"


def _body_link(
    catalog: Catalog, reference_format: ReferenceFormat, host: str, access: Mapping[str, Resolved],
) -> LinkRewrite:
    """Page-body link policy: drop attachment URLs; topic links on the page's own host follow reference_format.

    ``access`` holds the looked-up targets of links between manuals, whose own URLs read_page cannot open.

    Links to other hosts stay unchanged: whether their publication list is loaded depends on earlier calls,
    and the same page must always render the same text, or offsets from a previous call would drift.
    """
    def rewrite(href: str) -> str | None:
        if catalog.is_attachment_link(href):
            return None
        if target := access.get(href):
            return catalog.compact_ref(target) if reference_format == "compact" else catalog.id_url(target)
        if reference_format == "compact":
            return catalog.compact_link(href, host=host) or href
        return href

    return rewrite


def _version_label(topic: dict) -> tuple[str, str]:
    """The metadata key and label of a hit's version, ("", "") when it has none."""
    meta = {m.get("key"): m.get("values") or [] for m in topic.get("metadata", [])}
    for key in (TIA_VERSION_KEY, SW_VERSION_KEY):
        if meta.get(key):
            return key, meta[key][0]
    return "", ""


def _version_id(label: str) -> VersionKey | str:
    """Equal for labels of the same version; a label version_key cannot read only equals itself."""
    return version_key(label) or label.strip().lower()


def _same_manual(a: dict, b: dict) -> bool:
    """Whether two hits of one cluster are versions of the same manual, so their version numbers compare.

    A cluster holds the same page, but Industrial Operations X reuses pages across products that number their
    versions independently, so there the titles must match. TIA versions are shared by all TIA manuals, whose
    titles do change between versions ("FBD (S7-1200, S7-1500)" gained "S7-1200 G2").
    """
    return a.get("mapTitle") == b.get("mapTitle") or _version_label(a)[0] == _version_label(b)[0] == TIA_VERSION_KEY


def _pick_version(topics: list[dict], preferred: str | None) -> tuple[dict, list[dict]]:
    """The topic to show for one cluster, and one topic for each other version, newest first.

    Shown is the ``preferred`` version if the page has it, else the newest. The first topic is the search
    engine's choice of manual; topics from other manuals in the cluster are left out.
    """
    def label(topic: dict) -> str:
        return _version_label(topic)[1]

    def rank(topic: dict) -> tuple:
        key = version_key(label(topic))
        return (0,) if key is None else (1, key)

    # Unreadable labels rank below every readable one. The sort is stable, so ties keep the upstream order.
    ranked = sorted((t for t in topics if _same_manual(topics[0], t)), key=rank, reverse=True)
    shown = ranked[0]
    if preferred:
        shown = next((t for t in ranked if _version_id(label(t)) == _version_id(preferred)), shown)
    others: dict[VersionKey | str, dict] = {}
    for topic in ranked:
        if label(topic) and _version_id(label(topic)) != _version_id(label(shown)):
            others.setdefault(_version_id(label(topic)), topic)
    return shown, list(others.values())


def _normalize_hit(topic: dict, reference: str) -> SearchHit:
    # Highlight spans carry their own spacing; a get_text separator would split "on-delay" into "on - delay".
    excerpt = " ".join(BeautifulSoup(topic.get("htmlExcerpt") or "", "html.parser").get_text().split())
    return SearchHit(
        title=topic.get("title", ""),
        map_title=topic.get("mapTitle", ""),
        version=_version_label(topic)[1],
        breadcrumb=tuple(topic.get("breadcrumb") or []),
        excerpt=excerpt,
        reference=reference,
    )


def _topic_path(catalog: Catalog, res: Resolved) -> list[TocPage]:
    """Root-to-topic TOC path for a topic reference (contentId or tocId)."""
    path = find_path(catalog.toc(res.host, res.map_id), res.content_id or "")
    if path is None:
        raise CatalogError(
            f"Topic {res.content_id} is not in this publication's TOC. Use search_docs to find a valid reference."
        )
    return path


def _scoped_total(paging: dict) -> int | None:
    """Hit count of a publication-scoped search, or None when the API reports none.

    Each cluster yields one scoped hit, so the cluster count is preferred over the result count.
    """
    for key in ("totalClustersCount", "totalResultsCount"):
        value = paging.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _scoped_topics(data: dict, target: Resolved) -> list[dict]:
    """One topic per cluster, taken from the scoped publication.

    The API silently ignores filters it does not understand, so a cluster whose topics name only
    other publications means the scope was not applied: fail rather than return out-of-scope hits.
    Topics without a map id cannot be placed in the scope and are skipped.
    """
    topics = []
    for cluster in data.get("results") or []:
        candidates = [e["topic"] for e in cluster.get("entries", []) if e.get("type") == "TOPIC" and e.get("topic")]
        topic = next((t for t in candidates if t.get("mapId") == target.map_id), None)
        if topic is not None:
            topics.append(topic)
            continue
        foreign = next((t["mapId"] for t in candidates if t.get("mapId") is not None), None)
        if foreign is not None:
            raise FluidtopicsError(
                None,
                f"{target.host} did not apply the publication filter (returned a hit from publication "
                f"{foreign!r}); refusing to return results outside the scope.",
            )
    return topics


def _scan_subtree(
    client: FluidtopicsClient, query: str, locale: str, target: Resolved, node: TocPage, limit: int,
) -> tuple[list[dict], int, tuple[int, int | None] | None]:
    """Publication-scoped pages filtered to ``node``'s subtree: (topics, matches, scan).

    ``scan`` is None when every publication hit was checked, so ``matches`` is exact; otherwise it is
    ``(checked, publication_total)``, with the total None when the API did not report one.
    """
    inside = {page.content_id for page in iter_pages(node)}
    filters = [{"key": PUBLICATION_FILTER_KEY, "values": [target.map_id]}]
    kept: list[dict] = []
    checked = 0
    publication_total: int | None = None
    for page in range(1, MAX_SCOPE_PAGES + 1):
        data = client.search(query, locale, filters, page=page, per_page=SCOPE_PAGE_SIZE)
        results = data.get("results") or []
        paging = data.get("paging") or {}
        checked += len(results)
        publication_total = _scoped_total(paging)
        kept += [t for t in _scoped_topics(data, target) if t.get("contentId") in inside]
        # Exact only on evidence: the last-page flag, a reached total, or an empty page with no total.
        if (
            paging.get("isLastPage")
            or (publication_total is not None and checked >= publication_total)
            or (not results and publication_total is None)
        ):
            return kept[:limit], len(kept), None
        if not results or len(kept) >= limit:
            break
    return kept[:limit], len(kept), (checked, publication_total)


def _scoped_search(
    catalog: Catalog,
    query: str,
    scope: str,
    host: str | None,
    locale: str | None,
    product: str | None,
    version: str | None,
    limit: int,
    reference_format: ReferenceFormat,
) -> str:
    if product or version:
        raise ValueError("scope already selects one publication; omit product and version.")
    target = catalog.resolve(scope)
    if host and host.lower() != target.host:
        raise ValueError(
            f"host {host!r} does not match scope {scope!r}, which is on {target.host}; omit host or make them match."
        )
    info = catalog.maps(target.host)[target.map_id]
    if locale and info.locale and locale.lower() != info.locale.lower():
        raise ValueError(
            f"locale {locale!r} does not match the scoped publication's locale {info.locale!r}; omit locale."
        )
    if not info.locale and not locale:
        raise ValueError("The scoped publication has no locale metadata; pass locale.")
    locale = info.locale or catalog.canonical_locale(target.host, locale or "")
    node = None
    if target.content_id is not None:
        path = _topic_path(catalog, target)
        if len(path) > 1:  # the root topic stands for the whole publication
            node = path[-1]
    client = catalog.client(target.host)
    scan = None
    if node is None:
        filters = [{"key": PUBLICATION_FILTER_KEY, "values": [target.map_id]}]
        data = client.search(query, locale, filters, page=1, per_page=limit)
        topics = _scoped_topics(data, target)
        total = _scoped_total(data.get("paging") or {})
        total = len(topics) if total is None else total
    else:
        topics, total, scan = _scan_subtree(client, query, locale, target, node, limit)
    hits = [_normalize_hit(t, _search_reference(catalog, target.host, t, reference_format)) for t in topics]
    return render_scoped_search(query, info, node.title if node else None, total, hits, scan)


def search_docs(
    catalog: Catalog,
    query: str,
    host: str | None,
    locale: str | None,
    product: str | None = None,
    version: str | None = None,
    limit: int = 10,
    *,
    reference_format: ReferenceFormat = "compact",
    scope: str | None = None,
    default_version: str | None = None,
) -> str:
    """Full-text search on one host, or within a publication/topic ``scope``; returns a Markdown list of hits.

    ``version`` filters. ``default_version`` only chooses which version of a page to show, so pages without
    that version stay in the results.
    """
    validate_reference_format(reference_format)
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be 1-{MAX_LIMIT}, got {limit}")
    if scope:
        return _scoped_search(catalog, query, scope, host, locale, product, version, limit, reference_format)
    if not host or not locale:
        raise ValueError("host and locale are required when no scope is given.")
    client = catalog.client(host)
    locale = catalog.canonical_locale(host, locale)
    filters: list[dict] = []
    if product:
        filters.append({"key": "Product", "values": catalog.product_labels(host, product)})
    if version:
        key, labels = catalog.version_labels(host, version)
        filters.append({"key": key, "values": labels})
    data = client.search(query, locale, filters or None, page=1, per_page=limit)
    hits = []
    for cluster in data.get("results", []):
        topics = [e["topic"] for e in cluster.get("entries", []) if e.get("type") == "TOPIC" and e.get("topic")]
        if not topics:
            continue
        shown, others = _pick_version(topics, version or default_version)
        hits.append(replace(
            _normalize_hit(shown, _search_reference(catalog, host, shown, reference_format)),
            other_versions=tuple(
                (_version_label(t)[1], _search_reference(catalog, host, t, reference_format))
                for t in others[:MAX_OTHER_VERSIONS]
            ),
            more_versions=max(0, len(others) - MAX_OTHER_VERSIONS),
        ))
    if not hits:
        return render_search(query, host, 0, [])
    total = data.get("paging", {}).get("totalResultsCount", len(hits))
    return render_search(query, host, total, hits)


def list_publications(
    catalog: Catalog,
    host: str,
    locale: str,
    product: str | None = None,
    version: str | None = None,
    title_contains: str | None = None,
    offset: int = 0,
    *,
    reference_format: ReferenceFormat = "compact",
) -> str:
    """List publications on one host matching the filters: at most 50 rows, starting at row ``offset``."""
    validate_reference_format(reference_format)
    if offset < 0:
        raise ValueError(f"offset must be >= 0, got {offset}")
    locale = catalog.canonical_locale(host, locale)
    # LLM clients send "" for unset optional params; treat it as "no filter" like search_docs does.
    maps = catalog.filter(
        host, product=product or None, version=version or None, locale=locale, title_contains=title_contains or None
    )
    rows = [
        (m, catalog.compact_ref(Resolved(host, m.id, None)) if reference_format == "compact" else catalog.map_url(host, m.id))
        for m in maps[offset:offset + MAX_PUBLICATIONS]
    ]
    return render_publications(host, rows, len(maps), offset)


def _reading_args(
    offset: int, max_chars: int, section: int | str | None, mode: str | None
) -> tuple[int | str | None, ReadMode]:
    """Validate read_page arguments before any request; returns (section, mode) normalized."""
    if offset < 0:
        raise ValueError(f"offset must be >= 0, got {offset}")
    if not MIN_CHARS <= max_chars <= MAX_CHARS:
        raise ValueError(f"max_chars must be {MIN_CHARS}-{MAX_CHARS}, got {max_chars}")
    mode = mode or "full"  # LLM clients send "" for unset optional params
    if mode not in READ_MODES:
        raise ValueError(f"mode must be one of: {', '.join(READ_MODES)}; got {mode!r}")
    if isinstance(section, str):
        section = section.strip()
        section = int(section) if section.isdigit() else (section or None)
    if isinstance(section, bool) or (isinstance(section, int) and section < 0):
        raise ValueError(f"section must be an outline number (0 or more) or heading text, got {section!r}")
    if mode == "outline" and (section is not None or offset > 0):
        raise ValueError("mode='outline' takes neither section nor offset; it lists the whole page.")
    return section, mode


@dataclass(frozen=True)
class _Page:
    """Where a topic is: what fetching it and writing its provenance header need."""

    target: Resolved  # content_id is always set
    info: MapInfo
    title: str
    titles: list[str]  # root-to-topic path
    source: str  # the reference shown in the header


def _locate_page(catalog: Catalog, url: str, reference_format: ReferenceFormat) -> _Page:
    res = catalog.resolve(url)
    try:
        info = catalog.maps(res.host)[res.map_id]
    except KeyError:
        raise CatalogError(f"Publication {res.map_id} not found on {res.host}.") from None
    root = catalog.toc(res.host, res.map_id)
    content_id = res.content_id or root.content_id or root.children[0].content_id
    path = find_path(root, content_id)
    # The link may have named the tocId; the TOC node has the content id.
    target = Resolved(res.host, res.map_id, path[-1].content_id if path else content_id)
    if reference_format == "compact":
        source = catalog.compact_ref(target)
    else:
        source = catalog.reader_url(res.host, res.map_id, path[-1]) if path else catalog.id_url(target)
    if not path:
        return _Page(target, info, "(untitled topic)", [info.title], source)
    return _Page(target, info, path[-1].title, [p.title or info.title for p in path], source)


@dataclass(frozen=True)
class _PageView:
    """One page, loaded and reduced to what was asked for, but not yet cut to a size."""

    info: MapInfo
    path: list[str]
    source: str
    blocks: list[Block]
    note: str = ""  # a complete short answer that replaces the blocks: an outline, or "No code blocks"


def _load_view(
    catalog: Catalog, url: str, section: int | str | None, mode: ReadMode, reference_format: ReferenceFormat,
) -> _PageView:
    page = _locate_page(catalog, url, reference_format)
    res = page.target
    soup = fetch_soup(catalog.client(res.host), res.map_id, res.content_id)
    body = []
    if soup:
        mark_images(soup)
        access = catalog.access_targets(res.host, res.map_id, [a["href"] for a in soup.find_all("a", href=True)])
        body = html_to_blocks(soup, link=_body_link(catalog, reference_format, res.host, access), images=False)
    full = [Block("heading", f"# {page.title}", 1), *(body or [Block("paragraph", "*No content available.*")])]
    if mode == "outline":
        return _PageView(page.info, page.titles, page.source, [], render_outline(len(view_text(full)), outline_rows(body)))
    view = full if section is None else select_sections(body, section)
    if mode == "code":
        view = code_view(body if section is None else view)
        if not view:
            note = "No code blocks on this page." if section is None else "No code blocks in the selected sections."
            return _PageView(page.info, page.titles, page.source, [], note)
    return _PageView(page.info, page.titles, page.source, view)


def _load_batch(
    catalog: Catalog, urls: list[str], section: int | str | None, mode: ReadMode, reference_format: ReferenceFormat,
) -> list[_PageView | str]:
    """Each page's view, or the reason it could not be read, in the order of ``urls``."""
    results: list[_PageView | str] = []
    unreachable: set[str] = set()
    for url in urls:
        try:
            host = catalog.host_of(url)
            if host in unreachable:  # every further page would wait for the same timeout
                results.append(f"skipped because {host} cannot be used right now; try again later")
                continue
            try:
                results.append(_load_view(catalog, url, section, mode, reference_format))
            except FluidtopicsError as exc:
                if exc.status is None:
                    unreachable.add(host)
                raise
        except (CatalogError, FluidtopicsError, ValueError) as exc:
            results.append(str(exc))
        except Exception as exc:  # one page with unexpected data must not discard the others
            log.exception("Unexpected failure reading %s", url)
            results.append(f"Unexpected error ({type(exc).__name__}): {exc}")
    return results


def _read_pages(
    catalog: Catalog, urls: list[str], max_chars: int,
    section: int | str | None, mode: ReadMode, reference_format: ReferenceFormat,
) -> str:
    results = _load_batch(catalog, urls, section, mode, reference_format)
    if all(isinstance(result, str) for result in results):
        reasons = "\n".join(f"- {url}: {reason}" for url, reason in zip(urls, results, strict=True))
        raise ValueError(f"None of the {len(urls)} pages could be read:\n{reasons}")
    # Notes are short complete answers, so only blocks share the budget.
    chunks = iter(chunk_views([r.blocks for r in results if isinstance(r, _PageView) and r.blocks], max_chars))
    pages = []
    for url, result in zip(urls, results, strict=True):
        if isinstance(result, str):
            pages.append(render_unread_page(url, result))
            continue
        text = result.note
        if result.blocks:
            chunk = next(chunks)
            text = chunk.text
            if chunk.next_offset is not None:
                text += "\n\n" + render_continuation(
                    chunk.next_offset, section, mode, reference_format, url=result.source,
                )
        pages.append(render_page(result.info, result.path, result.source, text))
    return render_batch(pages)


def _page_urls(url: str | list[str], offset: int, max_chars: int) -> list[str]:
    """The pages to read, without repeats; checks the rules that only apply to several pages."""
    if isinstance(url, str):
        return [url]
    urls = list(dict.fromkeys(u.strip() for u in url))
    if not 1 <= len(urls) <= MAX_PAGES:
        raise ValueError(f"url takes 1-{MAX_PAGES} references, got {len(urls)}")
    if len(urls) > 1 and offset > 0:
        raise ValueError("offset works for one page only; continue each page with its own call.")
    if max_chars < MIN_CHARS * len(urls):
        raise ValueError(f"max_chars must be at least {MIN_CHARS} per page, so {MIN_CHARS * len(urls)} here.")
    return urls


def read_page(
    catalog: Catalog, url: str | list[str], offset: int = 0, max_chars: int = 20000,
    *, reference_format: ReferenceFormat = "compact", section: int | str | None = None, mode: ReadMode = "full",
) -> str:
    """Read topics as Markdown with a provenance header: the whole page, an outline, sections or code only.

    Long views are returned in chunks cut between blocks; the continuation line gives the exact arguments
    for the next chunk. Several pages share ``max_chars``, and one that fails is reported in its place.
    """
    validate_reference_format(reference_format)
    section, mode = _reading_args(offset, max_chars, section, mode)
    urls = _page_urls(url, offset, max_chars)
    if len(urls) > 1:
        return _read_pages(catalog, urls, max_chars, section, mode, reference_format)
    page = _load_view(catalog, urls[0], section, mode, reference_format)
    if page.note:
        return render_page(page.info, page.path, page.source, page.note)
    chunk = chunk_view(page.blocks, offset, max_chars)
    text = chunk.text
    if chunk.next_offset is not None:
        text += "\n\n" + render_continuation(chunk.next_offset, section, mode, reference_format)
    return render_page(page.info, page.path, page.source, text)


def read_images(
    catalog: Catalog, url: str | list[str], numbers: Sequence[int], *, reference_format: ReferenceFormat = "compact",
) -> list[str | ImageData]:
    """The images of one topic by the numbers in its text: a header, then a label before each picture.

    An image that cannot be returned is explained in its label, so the others still arrive.
    """
    validate_reference_format(reference_format)
    numbers = list(dict.fromkeys(numbers))
    if len(numbers) > MAX_IMAGES:
        raise ValueError(f"images takes at most {MAX_IMAGES} numbers per call, got {len(numbers)}")
    urls = [url] if isinstance(url, str) else url
    if len(urls) != 1:
        raise ValueError("images works for one page only: every page numbers its own pictures.")
    page = _locate_page(catalog, urls[0], reference_format)
    client = catalog.client(page.target.host)
    soup = fetch_soup(client, page.target.map_id, page.target.content_id)
    found = {image.number: image for image in mark_images(soup)} if soup else {}
    missing = [n for n in numbers if n not in found]
    if missing:
        have = f"its images are numbered 1-{len(found)}" if found else "it has no images"
        raise ValueError(f"No image {', '.join(map(str, missing))} on this page; {have}.")
    parts: list[str | ImageData] = [render_page(page.info, page.titles, page.source, "").rstrip()]
    for number in numbers:
        label = image_label(found[number])
        try:
            image = load_image(client, found[number])
        except (ImageError, FluidtopicsError) as exc:
            parts.append(f"[{label}] is not available: {exc}")
            continue
        size = f" ({image.size[0]}x{image.size[1]})" if image.size else ""
        parts += [f"[{label}]{size}", image]
    return parts


def get_toc(catalog: Catalog, url: str, depth: int = 2, *, reference_format: ReferenceFormat = "compact") -> str:
    """Indented TOC outline of a publication or of the subtree under a topic reference."""
    validate_reference_format(reference_format)
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"depth must be 1-{MAX_DEPTH}, got {depth}")
    res = catalog.resolve(url)
    root = catalog.toc(res.host, res.map_id)
    pub_title = catalog.maps(res.host)[res.map_id].title
    start = root if res.content_id is None else _topic_path(catalog, res)[-1]
    rows: list[tuple[int, str, str]] = []

    def walk(node: TocPage, level: int) -> None:
        reference = (
            catalog.compact_ref(Resolved(res.host, res.map_id, node.content_id or None))
            if reference_format == "compact" else catalog.reader_url(res.host, res.map_id, node)
        )
        rows.append((level, node.title or pub_title, reference))
        if level < depth:
            for child in node.children:
                walk(child, level + 1)

    walk(start, 0)
    return render_toc(rows[:MAX_TOC_LINES], len(rows) > MAX_TOC_LINES, MAX_TOC_LINES)


def _article_number(product: str) -> str | None:
    """``product`` as an article number, or None when it is a description.

    Article numbers are often printed with a space (6ES7 131-6BF01-0BA0), and options may follow "-Z".
    """
    number, z, options = product.upper().partition("-Z")
    words = number.split()
    if all(any(c.isdigit() for c in word) for word in words) and _ARTICLE_NUMBER.fullmatch("".join(words)):
        return "".join(words) + z + options
    return None


def _pdf_datasheet(client: DatasheetClient, sheet: Datasheet, section: str | None) -> str:
    if sheet.pdf_url is None:
        if not client.is_serving_data():
            raise DatasheetError(
                f"Siemens' datasheet service seems to be down: it returned nothing for {sheet.article_number}, and "
                "nothing for a product that is known to have data. So it is unknown whether this product has a "
                f"datasheet. Try again later, and do not guess values. Product page: {sheet.product_url}"
            )
        return ("Siemens has no technical data for this product, only the catalog entry above. Its datasheet service "
                "returns data for other products, so this does not look like an outage. Do not guess values.")
    try:
        text = pdf_text(client.get_pdf(sheet.pdf_url))
    except (DatasheetError, ValueError) as exc:
        return (f"Siemens publishes this datasheet only as a PDF, and it could not be read: {str(exc).rstrip('.')}. "
                "Do not guess values.")
    whole = "`section` does not apply to PDFs, so this is all of it; " if section else ""
    return f"[text of the PDF datasheet; {whole}check important values against the PDF]\n\n{text}"


def read_datasheet(client: DatasheetClient, product: str, section: str | None = None, locale: str = "en-US") -> str:
    """The datasheet of an article number, or the articles that match a description."""
    product = product.strip()
    if not product:
        raise ValueError("product must not be empty.")
    language = locale.split("-")[0].lower()
    intro = ""
    if number := _article_number(product):
        try:
            sheet = client.get(number, language if language in LANGUAGES else "en", section)
        except ProductNotFound as exc:
            intro = f"{exc} "
        else:
            header = render_header(sheet)
            if not sheet.section_names:
                return f"{header}\n\n{_pdf_datasheet(client, sheet, section)}"
            if not sheet.sections:
                return f'{header}\n\nNo section matches "{section}". Sections: {"; ".join(sheet.section_names)}'
            return f"{header}\n\n{render_values(sheet, MAX_DATASHEET_CHARS, whole=not section)}"
    articles, total = client.search(product)
    if not articles:
        raise ValueError(f'{intro}No Siemens article matches "{product}". Use a product family, a rating or the start '
                         "of an article number.")
    return f"{intro}Articles matching \"{product}\"; pass one number as `product`:\n{render_articles(articles, total)}"


def _catalog_name(client: DatasheetClient, article_number: str) -> str | None:
    """What Siemens' product catalog calls an article. Only a help for the search, so a failure does not matter."""
    try:
        articles, _ = client.search(article_number, limit=3)
    except DatasheetError as exc:
        log.warning("No catalog name for %s: %s", article_number, exc)
        return None
    return next((article.description for article in articles if article.number == article_number), None)


def check_advisories(
    index: AdvisoryIndex, datasheets: DatasheetClient, devices: Sequence[tuple[str, str | None]],
) -> str:
    """Security advisories for (product, firmware) pairs: everything about a single one, a table for several."""
    if not 1 <= len(devices) <= MAX_DEVICES:
        raise ValueError(f"devices takes 1 to {MAX_DEVICES} entries, got {len(devices)}.")
    parsed, problems = [], []
    for product, firmware in devices:
        try:
            parsed.append(Device.parse(product, firmware))
        except ValueError as exc:
            problems.append(f"{product or 'empty product'}: {exc}")
    if problems:  # all at once, so that a long list does not need one attempt per mistake
        raise ValueError("\n".join(problems))

    snapshot = index.get()
    matcher = Matcher(snapshot.advisories.values(), lambda number: _catalog_name(datasheets, number))
    with ThreadPoolExecutor(4) as pool:  # products that no advisory lists are looked up online
        reports = list(pool.map(matcher.report, dict.fromkeys(parsed)))
    return render_device(reports[0], snapshot) if len(reports) == 1 else render_list(reports, snapshot)
