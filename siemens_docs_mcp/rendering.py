"""Pure Markdown rendering of prepared documentation results."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from siemens_docs_mcp.catalog import MapInfo
from siemens_docs_mcp.reading import OutlineRow, ReadMode


@dataclass(frozen=True)
class SearchHit:
    title: str
    map_title: str
    version: str
    breadcrumb: tuple[str, ...]
    excerpt: str
    reference: str
    other_versions: tuple[tuple[str, str], ...] = ()  # (version label, reference), newest first
    more_versions: int = 0  # further versions that are not listed


def render_search(query: str, host: str, total: int, hits: Sequence[SearchHit]) -> str:
    if not hits:
        return f'No results for "{query}" on {host}.'
    lines = [f'Found {total} results for "{query}" on {host}. Showing {len(hits)}:']
    for index, hit in enumerate(hits, 1):
        suffix = f" ({hit.version})" if hit.version else ""
        lines.append(
            f"{index}. **{hit.title}** — {hit.map_title}{suffix}\n"
            f"   {' > '.join(hit.breadcrumb)}\n"
            f"   {hit.excerpt}\n"
            f"   {hit.reference}"
        )
        if hit.other_versions:
            listed = ", ".join(f"{version} {reference}" for version, reference in hit.other_versions)
            more = f" (+{hit.more_versions} more)" if hit.more_versions else ""
            lines.append(f"   Other versions: {listed}{more}")
    return "\n".join(lines)


def render_scoped_search(
    query: str,
    publication: MapInfo,
    topic_title: str | None,
    total: int,
    hits: Sequence[SearchHit],
    scan: tuple[int, int | None] | None = None,
) -> str:
    """Hits within one publication or topic subtree.

    ``scan`` is ``(checked, publication_total)`` when a subtree scan stopped before checking every
    publication hit (the total is None when unknown); ``total`` is then only a lower bound and is not shown.
    """
    scope = f"{publication.title} ({publication.version})" if publication.version else publication.title
    if topic_title is not None:
        scope = f'"{topic_title}" — {scope}'
    checked = "" if scan is None else f"{scan[0]}" + ("" if scan[1] is None else f" of {scan[1]}")
    if not hits:
        if scan is None:
            return f'No results for "{query}" in {scope}.'
        return (
            f'No results for "{query}" in {scope} among the first {checked} publication results. '
            "Try a narrower query or search the whole publication."
        )
    if scan is None:
        header = f'Found {total} results for "{query}" in {scope}. Showing {len(hits)}:'
    else:
        header = (
            f'Showing {len(hits)} results for "{query}" in {scope}; '
            f"checked {checked} publication results, more may exist:"
        )
    # The header names the publication, so hits skip the per-hit "— publication (version)" suffix.
    lines = [header]
    for index, hit in enumerate(hits, 1):
        lines.append(
            f"{index}. **{hit.title}**\n"
            f"   {' > '.join(hit.breadcrumb)}\n"
            f"   {hit.excerpt}\n"
            f"   {hit.reference}"
        )
    return "\n".join(lines)


def render_publications(host: str, rows: Sequence[tuple[MapInfo, str]], total: int, offset: int = 0) -> str:
    """One line per publication; ``rows`` start at ``offset`` of the ``total`` matches."""
    if not rows and total:
        return f"No rows at offset={offset}: only {total} publications match these filters."
    if not rows:
        return f"No publications match these filters on {host}."
    lines = [
        f"- **{info.title}** — {info.product} {info.version} [{info.locale}] {reference}"
        for info, reference in rows
    ]
    if total > len(rows):
        end = offset + len(rows)
        more = f" — call again with offset={end}, or narrow your filters" if end < total else ""
        lines.append(f"Showing {offset + 1}-{end} of {total}{more}.")
    return "\n".join(lines)


def render_page(publication: MapInfo, path: Sequence[str], source: str, chunk: str) -> str:
    header = (
        f"> Publication: {publication.title} ({publication.version}) [{publication.locale}]\n"
        f"> Path: {' > '.join(path)}\n"
        f"> Source: {source}"
    )
    return f"{header}\n\n{chunk}"


def render_unread_page(reference: str, reason: str) -> str:
    """Stands in for a page of a batch that could not be read; the reference is the one the caller passed."""
    return f"> Source: {reference}\n\n[not read — {reason}]"


def render_batch(pages: Sequence[str]) -> str:
    return "\n\n---\n\n".join(page.rstrip("\n") for page in pages)


def render_toc(rows: Sequence[tuple[int, str, str]], truncated: bool, limit: int) -> str:
    lines = [f"{'  ' * level}- {title} — {reference}" for level, title, reference in rows]
    if truncated:
        lines.append(f"… truncated at {limit} lines — use a deeper reference or a smaller depth.")
    return "\n".join(lines)


def render_outline(total_chars: int, rows: Sequence[OutlineRow]) -> str:
    if not rows:
        return "This page has no content."
    lines = [f"Outline ({len(rows)} sections, {total_chars:,} chars):"]
    for row in rows:
        code = "" if not row.code_blocks else f", {row.code_blocks} code block{'s' if row.code_blocks > 1 else ''}"
        lines.append(f"{row.number}. {row.label} — {row.chars:,} chars{code}")
    return "\n".join(lines)


def render_continuation(
    next_offset: int, section: int | str | None, mode: ReadMode, reference_format: str = "compact",
    url: str | None = None,
) -> str:
    """The exact arguments that return the next chunk of the same view (offsets depend on all of them).

    ``url`` names the page when the call read several.
    """
    args = [] if url is None else [f"url={json.dumps(url, ensure_ascii=False)}"]
    if section is not None:
        args.append(f"section={json.dumps(section, ensure_ascii=False)}")
    if mode != "full":
        args.append(f'mode="{mode}"')
    if reference_format != "compact":
        args.append(f'reference_format="{reference_format}"')
    args.append(f"offset={next_offset}")
    return f"[truncated — call again with {', '.join(args)}]"
