"""MCP server exposing Fluid Topics documentation tools (stdio)."""
from __future__ import annotations

import logging
import math
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from siemens_docs_mcp import tools
from siemens_docs_mcp.catalog import (
    HOST_ALIASES,
    Catalog,
    CatalogError,
    ReferenceFormat,
)
from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError

log = logging.getLogger(__name__)

DEFAULT_HOSTS = tuple(HOST_ALIASES.values())
DEFAULT_LOCALE = "en-US"
DEFAULT_MIN_INTERVAL = 0.3

_URL_DOC = (
    "Pass reader URLs or compact references in the unchanged `url` parameter. "
    "Compact forms: <prefix>:<mapId> or <prefix>:<mapId>/<contentId>; "
    "stable prefixes tia=docs.tia.siemens.cloud and iox=docs.industrial-operations-x.siemens.cloud. "
    "Any allowed host may also use its full hostname as prefix."
)
_REFERENCE_DOC = (
    "Tool-generated addresses default to compact references; set reference_format='url' for reader URLs."
)
_FILTER_DOC = (
    "`product` (e.g. 'STEP 7', 'WinCC Unified', 'SIMATIC AX') and `version` (e.g. 'V21', '6.1') "
    "are matched against the catalog; call list_publications to see valid values."
)


@dataclass(frozen=True)
class Settings:
    hosts: tuple[str, ...]
    locale: str
    min_interval: float
    version: str | None = None  # shown first in search results; None means the newest


def load_settings(env: Mapping[str, str]) -> Settings:
    extra = (h.strip().lower() for h in env.get("SIEMENS_DOCS_HOSTS", "").split(","))
    hosts = tuple(dict.fromkeys([*DEFAULT_HOSTS, *(h for h in extra if h)]))
    raw = env.get("SIEMENS_DOCS_MIN_INTERVAL", str(DEFAULT_MIN_INTERVAL))
    try:
        interval = float(raw)
    except ValueError:
        raise ValueError(f"SIEMENS_DOCS_MIN_INTERVAL must be a number, got {raw!r}") from None
    if not (math.isfinite(interval) and interval >= 0):
        raise ValueError(f"SIEMENS_DOCS_MIN_INTERVAL must be >= 0, got {raw!r}")
    version = env.get("SIEMENS_DOCS_VERSION", "").strip() or None
    return Settings(hosts, env.get("SIEMENS_DOCS_LOCALE", DEFAULT_LOCALE), interval, version)


@contextmanager
def _tool_errors() -> Iterator[None]:
    """Map expected failures to ToolError so the message reaches the agent without a traceback."""
    try:
        yield
    except (CatalogError, FluidtopicsError, ValueError) as exc:
        raise ToolError(str(exc)) from None
    except Exception as exc:  # API shape drift etc.: name the failure instead of a bare "Error executing tool"
        log.exception("Unexpected tool failure")
        raise ToolError(f"Unexpected error ({type(exc).__name__}): {exc}") from None


def build_server(catalog: Catalog, settings: Settings) -> MCPServer:
    hosts_doc = f"Allowed hosts: {', '.join(settings.hosts)} (default: {settings.hosts[0]})."
    server = MCPServer("siemens-docs-mcp")

    @server.tool(description=(
        f"""Full-text search of Siemens documentation. Returns a numbered Markdown list (1-50 hits via `limit`):
        title, publication + version, breadcrumb, excerpt and reference, with the total hit count.
        Pass a result's reference to read_page or get_toc. Set `scope` to a publication or topic reference (same
        forms as `url`) to search only that publication or topic subtree; host and locale then come from the scope
        and product/version must be omitted; the header names the scope once and says when a subtree count is
        partial. {_REFERENCE_DOC} {_URL_DOC} {_FILTER_DOC} {hosts_doc}"""
    ))
    def search_docs(
        query: str,
        host: str | None = None,
        product: str | None = None,
        version: str | None = None,
        locale: str | None = None,
        limit: int = 10,
        reference_format: ReferenceFormat = "compact",
        scope: str | None = None,
    ) -> str:
        with _tool_errors():
            if scope:  # host and locale come from the scope unless given explicitly
                return tools.search_docs(
                    catalog, query, host or None, locale or None, product, version, limit,
                    reference_format=reference_format, scope=scope,
                )
            return tools.search_docs(
                catalog, query, host or settings.hosts[0], locale or settings.locale, product, version, limit,
                reference_format=reference_format, default_version=settings.version,
            )

    @server.tool(description=(
        f"""Read one documentation page as Markdown with a header (publication, version, breadcrumb, source
        reference). mode='outline' lists numbered headings with sizes. `section` takes an outline number or heading
        text (e.g. 'Program code', which also matches 'Program code: …') and returns only matching sections.
        mode='code' returns only code blocks under their headings and combines with `section`. Long results end
        with the exact arguments to continue (`offset`, plus `section`/`mode`/`reference_format` when set).
        Links to other topics on the same host in a page body follow reference_format; images keep only their alt text.
        {_URL_DOC} {_REFERENCE_DOC} {hosts_doc}"""
    ))
    def read_page(
        url: str,
        offset: int = 0,
        max_chars: int = 20000,
        reference_format: ReferenceFormat = "compact",
        section: int | str | None = None,
        mode: Literal["full", "outline", "code"] = "full",
    ) -> str:
        with _tool_errors():
            return tools.read_page(
                catalog, url, offset, max_chars, reference_format=reference_format, section=section, mode=mode,
            )

    @server.tool(description=(
        f"""Show the table of contents (1-6 levels via `depth`) of the publication, or of the subtree under the
        topic, in `url`: an indented outline, one line per node with title and reference.
        {_URL_DOC} {_REFERENCE_DOC} {hosts_doc}"""
    ))
    def get_toc(url: str, depth: int = 2, reference_format: ReferenceFormat = "compact") -> str:
        with _tool_errors():
            return tools.get_toc(catalog, url, depth, reference_format=reference_format)

    @server.tool(description=(
        f"""List documentation publications (up to 50 rows): title, product, version, locale and reference.
        Use it to discover valid `product` and `version` values; references are valid input to read_page and
        get_toc. {_REFERENCE_DOC} {_URL_DOC} {_FILTER_DOC} {hosts_doc}"""
    ))
    def list_publications(
        host: str | None = None,
        product: str | None = None,
        version: str | None = None,
        locale: str | None = None,
        title_contains: str | None = None,
        reference_format: ReferenceFormat = "compact",
    ) -> str:
        with _tool_errors():
            return tools.list_publications(
                catalog, host or settings.hosts[0], locale or settings.locale, product, version, title_contains,
                reference_format=reference_format,
            )

    return server


def main() -> None:
    settings = load_settings(os.environ)
    catalog = Catalog(settings.hosts, lambda h: FluidtopicsClient(h, settings.min_interval))
    build_server(catalog, settings).run()


if __name__ == "__main__":
    main()
