"""Turn a product datasheet, structured or PDF, into compact text."""
from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Iterator, Sequence

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from siemens_docs_mcp.datasheets import Article, Datasheet, Section

_CELL = re.compile(r"\S+(?: \S+)*")  # words separated by single spaces belong together
_EMPTY_FIELD = re.compile(r"[^:]* :")  # order form fields such as "Item no. :"
_PICTURE_NOTE = re.compile(r"(?:Figure similar)+")
_FOOTER = re.compile(r"Subject to change\b|Page \d+ ?(?:/|of) ?\d+")
_BULLETS = "—●- "


def render_header(sheet: Datasheet) -> str:
    lines = [f"> Product: {sheet.article_number} — {sheet.description}"]
    if sheet.ordering_options:
        lines.append(f"> Note: values are for the base product, without the options {', '.join(sheet.ordering_options)}")
    if sheet.last_modified:
        lines.append(f"> Datasheet updated: {sheet.last_modified}")
    lines.append(f"> Source: {sheet.pdf_url or sheet.product_url}")
    return "\n".join(lines)


def render_section(section: Section) -> str:
    """One heading per section and one line per property; sub-headings are written once and indent what follows."""
    lines = [f"## {section.name}"]
    current: tuple[str, ...] = ()
    for prop in section.properties:
        shared = 0
        while shared < min(len(current), len(prop.path)) and current[shared] == prop.path[shared]:
            shared += 1
        for level in range(shared, len(prop.path)):
            lines.append(f"{'  ' * level}- {prop.path[level].lstrip(_BULLETS)}")
        current = prop.path
        lines.append(f"{'  ' * len(prop.path)}- {prop.name.lstrip(_BULLETS)}: {prop.value}")
    return "\n".join(lines)


def render_certificates(certificates: Sequence[tuple[str, str]]) -> str:
    groups: dict[str, list[str]] = {}
    for category, name in certificates:
        groups.setdefault(category, []).append(name)
    return "\n".join(["## Certificates", *(f"- {category}: {', '.join(names)}" for category, names in groups.items())])


def render_values(sheet: Datasheet, max_chars: int, whole: bool) -> str:
    """The sections that fit into ``max_chars``, always at least one, and the names of those left out.

    ``whole`` says that ``sheet`` holds the whole datasheet, not a selection.
    """
    parts: list[str] = []
    size = 0
    for index, section in enumerate(sheet.sections):
        text = render_section(section)
        if parts and size + len(text) > max_chars:
            names = "; ".join(s.name for s in sheet.sections[index:])
            parts.append(f"[more sections, call again with `section` set to part of a name: {names}]")
            return "\n\n".join(parts)
        parts.append(text)
        size += len(text)
    if whole and sheet.certificates:
        parts.append(render_certificates(sheet.certificates))
    return "\n\n".join(parts)


def render_articles(articles: Sequence[Article], total: int) -> str:
    lines = [f"- {article.number}: {article.description}" for article in articles]
    if total > len(articles):
        lines.append(f"Showing {len(articles)} of {total}. Add a rating or the start of an article number to narrow it.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def pdf_text(data: bytes) -> str:
    """Text of a PDF datasheet: ``name | value`` lines, one column of the page after the other.

    Raises:
        ValueError: If the file is not a readable PDF or holds no text.
    """
    try:
        pages = [page.extract_text(extraction_mode="layout") for page in PdfReader(io.BytesIO(data)).pages]
    except PyPdfError as exc:
        raise ValueError(f"the PDF cannot be read: {exc}") from exc
    text = "\n".join(line for page in pages for line in page_lines(page))
    if not text:
        raise ValueError("the PDF holds no text")
    return text


def page_lines(layout: str) -> Iterator[str]:
    """Compact lines of one page, whose layout text keeps every word at its horizontal position."""
    # Same length as the text removed, so that nothing else moves.
    lines = [_PICTURE_NOTE.sub(lambda m: " " * len(m[0]), line) for line in layout.splitlines()]
    lines = ["" if _FOOTER.search(line) else line for line in lines]
    split = _column_split(lines)
    if split is None:
        yield from _column_lines(lines)
        return
    left, right = [], []
    for line in lines:
        if line[split - 1:split + 1].strip():  # text runs across both columns
            left.append(line)
            right.append("")
        else:
            left.append(line[:split])
            right.append(line[split:])
    yield from _column_lines(left)
    yield from _column_lines(right)


def _column_split(lines: Sequence[str]) -> int | None:
    """Where the right-hand column begins, or None for a page with one column.

    Names in the right-hand column start at the same position on many lines. Values of the left-hand
    column do so too, but further left than the middle of the page.
    """
    width = max(map(len, lines), default=0)
    starts = Counter(
        cell.start() for line in lines for cell in _CELL.finditer(line) if 0.4 * width < cell.start() < 0.65 * width
    )
    if not starts:
        return None
    position, count = starts.most_common(1)[0]
    return position - 3 if count >= 4 else None


def _column_lines(lines: Sequence[str]) -> Iterator[str]:
    rows = [list(_CELL.finditer(line)) for line in lines]
    margin = min((cells[0].start() for cells in rows if cells), default=0)
    values = Counter(cells[1].start() for cells in rows if len(cells) > 1)
    value_start = values.most_common(1)[0][0] if values else None
    out: list[str] = []
    waiting: list[str] = []  # value lines printed above the name they belong to
    after_gap = True
    for index, cells in enumerate(rows):
        if not cells:
            after_gap = True
            continue
        texts = [cell.group() for cell in cells]
        start = cells[0].start()
        indent = start - margin
        if all(_EMPTY_FIELD.fullmatch(text) for text in texts):
            pass
        elif len(texts) == 1 and value_start is not None and start >= value_start - 2:
            # One more line of a value. Names are centered beside tall values, so it can come before its name.
            if waiting or _belongs_to_next_name(rows[index + 1:], value_start, after_gap):
                waiting.append(texts[0])
            elif out:
                out[-1] += f" {texts[0]}"
            else:
                out.append(texts[0])
        elif len(texts) == 1 and value_start is not None and indent >= 12:  # headings are centered over their column
            out.append(f"\n## {texts[0]}")
        else:
            if waiting:
                texts[1:] = [" ".join([*waiting, *texts[1:2]]), *texts[2:]]
                waiting = []
            out.append(" " * min(indent, 8) + " | ".join(texts))
        after_gap = False
    yield from out


def _belongs_to_next_name(rows: Sequence[list[re.Match[str]]], value_start: int, after_gap: bool) -> bool:
    """Whether a value line belongs to the name further down in ``rows`` and not to the one above it.

    It does if only a gap separates it from the name above, or if the value beside the name below starts
    with a bracket: "(AWG 18 ... AWG 14)" converts a value that must come before it.
    """
    for cells in rows:
        if not cells:
            return False
        if cells[0].start() < value_start - 2:
            return len(cells) > 1 and (after_gap or cells[1].group().startswith("("))
    return False
