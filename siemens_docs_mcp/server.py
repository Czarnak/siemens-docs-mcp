"""MCP server exposing Fluid Topics documentation tools (stdio)."""
from __future__ import annotations

import logging
import math
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from siemens_docs_mcp import tools
from siemens_docs_mcp.advisories import SETTING as ADVISORIES_SETTING
from siemens_docs_mcp.advisories import AdvisoryClient, AdvisoryError
from siemens_docs_mcp.advisory_index import AdvisoryIndex
from siemens_docs_mcp.catalog import (
    HOST_ALIASES,
    Catalog,
    CatalogError,
    ReferenceFormat,
)
from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError
from siemens_docs_mcp.datasheets import DatasheetClient, DatasheetError
from siemens_docs_mcp.store import MapStore, default_cache_dir

log = logging.getLogger(__name__)

DEFAULT_HOSTS = tuple(HOST_ALIASES.values())
DEFAULT_LOCALE = "en-US"
DEFAULT_MIN_INTERVAL = 0.3

# Essentials repeated in the tool descriptions, because some MCP clients ignore server instructions.
_REF_DOC = (
    "`url` takes a compact reference (tia:<mapId>, tia:<mapId>/<contentId>; prefix tia, iox or a full hostname) "
    "or a reader URL."
)
_FILTER_DOC = "`product` (e.g. 'STEP 7') and `version` (e.g. 'V21') match any spelling in the catalog"


@dataclass(frozen=True)
class Settings:
    hosts: tuple[str, ...]
    locale: str
    min_interval: float
    version: str | None = None  # shown first in search results; None means the newest
    advisories: bool = False


class DeviceInput(BaseModel):
    product: str
    firmware: str | None = None


def _is_on(value: str) -> bool:
    if value.strip().lower() in ("on", "true", "yes", "1"):
        return True
    if value.strip().lower() in ("", "off", "false", "no", "0"):
        return False
    raise ValueError(f"{ADVISORIES_SETTING} must be on or off, got {value!r}")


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
    advisories = _is_on(env.get(ADVISORIES_SETTING, ""))
    return Settings(hosts, env.get("SIEMENS_DOCS_LOCALE", DEFAULT_LOCALE), interval, version, advisories)


def _cache_folder(env: Mapping[str, str]) -> Path | None:
    """Where downloaded lists are kept between sessions; None if this account has no home folder."""
    if folder := env.get("SIEMENS_DOCS_CACHE_DIR", "").strip():
        return Path(folder).expanduser()
    try:
        return default_cache_dir(env)
    except RuntimeError as exc:
        log.warning("Downloaded lists will not be saved: %s", exc)
        return None


def _instructions(settings: Settings) -> str:
    """Guidance shared by all tools, sent once per session instead of once per tool.

    Most useful advice first: clients may cut long instructions, and extra hosts make the last part longer.
    """
    shown = (
        f"version {settings.version} if the page has it, otherwise the newest," if settings.version
        else "the newest version"
    )
    advisories = (
        "\n- `check_advisories` finds known security vulnerabilities of devices, and the firmware that fixes them. Give "
        "the firmware if you can. Never call a device safe because nothing was found." if settings.advisories else ""
    )
    return f"""\
Search and read Siemens documentation live.

Searching:
- Use a few keywords, not a full question: any unquoted word can match, so extra words add noise.
- Put exact names, error codes and phrases in double quotes. A quoted term must appear on the page: \
TCON "80C8" finds only pages containing 80C8.
- Each result shows {shown} and lists references to other versions. Set `version` to get only that version. \
Manuals with no version label, or only their product's own version, are then left out, so retry without it if \
nothing fits.
- Once you know the right manual, pass its reference as `scope` to search only there, or only below one \
chapter. Leave out `product` and `version` then.
- Use `list_publications` to find a manual or valid `product` and `version` values.

Reading:
- For long pages, call `read_page` with `mode`='outline' first, then pass a heading or its number as `section`.
- `mode`='code' returns only the code blocks.
- [image 2] or [icon 2] in the text marks a picture. Pass `images`=[2] to see it, for example a timing or \
wiring diagram.
- To read several pages, pass a list of references as `url` in one call. `section` and `mode` apply to every page.

Hardware:
- `read_datasheet` gives the technical data of a product. For wiring and configuration, search its quoted \
article number in the manuals.{advisories}

References: results give compact references, <prefix>:<mapId> for a publication and \
<prefix>:<mapId>/<contentId> for a topic. Every `url` and `scope` accepts them, as well as reader URLs. \
Prefixes are {', '.join(f'{prefix}={host}' for prefix, host in HOST_ALIASES.items())}, or any allowed full hostname. \
Set `reference_format`='url' to get links a person can open.

Default locale: {settings.locale}. Default host: {settings.hosts[0]}. Allowed hosts: {', '.join(settings.hosts)}."""


@contextmanager
def _tool_errors() -> Iterator[None]:
    """Map expected failures to ToolError so the message reaches the agent without a traceback."""
    try:
        yield
    except (CatalogError, FluidtopicsError, DatasheetError, AdvisoryError, ValueError) as exc:
        raise ToolError(str(exc)) from None
    except Exception as exc:  # API shape drift etc.: name the failure instead of a bare "Error executing tool"
        log.exception("Unexpected tool failure")
        raise ToolError(f"Unexpected error ({type(exc).__name__}): {exc}") from None


def build_server(
    catalog: Catalog, settings: Settings, datasheets: DatasheetClient | None = None,
    advisories: AdvisoryIndex | None = None,
) -> MCPServer:
    """``advisories`` is only used when the settings turn them on."""
    datasheets = datasheets or DatasheetClient()
    hosts_doc = f"Allowed hosts: {', '.join(settings.hosts)} (default: {settings.hosts[0]})."
    server = MCPServer("siemens-docs-mcp", instructions=_instructions(settings))

    @server.tool(description=(
        "Full-text search of Siemens documentation. Returns the total hit count and a numbered Markdown list "
        "(1-50 hits via `limit`): title, publication + version, breadcrumb, excerpt and reference for read_page or "
        "get_toc. Use keywords, and double quotes around exact names, error codes or phrases. `scope` takes a "
        "publication or topic reference and searches only inside it; omit product/version then. "
        f"{_FILTER_DOC}; list_publications shows them. {hosts_doc}"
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

    # No output schema: it would repeat the page text as structured content, and clients that prefer structured
    # content would never show the images.
    @server.tool(structured_output=False, description=(
        f"Read a documentation page, or up to {tools.MAX_PAGES} at once with a list in `url`, as Markdown with a "
        "provenance header. Several pages share `max_chars`. "
        "mode='outline' lists numbered headings with sizes. `section` takes an outline number or heading text "
        "('Program code' also matches 'Program code: …') and returns only matching sections. mode='code' returns "
        "only code blocks under their headings and combines with `section`. images=[2] returns the picture "
        f"marked [image 2] or [icon 2] (max {tools.MAX_IMAGES}). Long results end with the exact "
        f"arguments to continue. {_REF_DOC}"
    ))
    def read_page(
        url: str | list[str],
        offset: int = 0,
        max_chars: int = 20000,
        reference_format: ReferenceFormat = "compact",
        section: int | str | None = None,
        mode: Literal["full", "outline", "code"] = "full",
        images: list[int] | None = None,
    ) -> str | list[str | Image]:
        with _tool_errors():
            if images:
                parts = tools.read_images(catalog, url, images, reference_format=reference_format)
                return [p if isinstance(p, str) else Image(data=p.data, format=p.format) for p in parts]
            return tools.read_page(
                catalog, url, offset, max_chars, reference_format=reference_format, section=section, mode=mode,
            )

    @server.tool(description=(
        "Table of contents (1-6 levels via `depth`) of the publication, or of the subtree under the topic, in "
        f"`url`: an indented outline, one line per node with title and reference. {_REF_DOC}"
    ))
    def get_toc(url: str, depth: int = 2, reference_format: ReferenceFormat = "compact") -> str:
        with _tool_errors():
            return tools.get_toc(catalog, url, depth, reference_format=reference_format)

    @server.tool(description=(
        "List documentation publications (50 rows from `offset`): title, product, version, locale and reference for "
        f"read_page, get_toc or a search `scope`. Use it to find valid filter values. {_FILTER_DOC}. {hosts_doc}"
    ))
    def list_publications(
        host: str | None = None,
        product: str | None = None,
        version: str | None = None,
        locale: str | None = None,
        title_contains: str | None = None,
        offset: int = 0,
        reference_format: ReferenceFormat = "compact",
    ) -> str:
        with _tool_errors():
            return tools.list_publications(
                catalog, host or settings.hosts[0], locale or settings.locale, product, version, title_contains, offset,
                reference_format=reference_format,
            )

    @server.tool(structured_output=False, description=(
        "Technical data of a Siemens hardware product (ratings, currents, dimensions, ...). `product` is an article "
        "number such as 6ES7131-6BF01-0BA0, or a description or partial number to get matching article numbers. "
        "`section` returns only sections whose name contains this text, e.g. 'supply voltage'."
    ))
    def read_datasheet(product: str, section: str | None = None) -> str:
        with _tool_errors():
            return tools.read_datasheet(datasheets, product, section, settings.locale)

    if settings.advisories:
        index = advisories or AdvisoryIndex(AdvisoryClient(), None)

        @server.tool(structured_output=False, description=(
            "Siemens security advisories for devices: known vulnerabilities, fixing firmware and workarounds. "
            f"`devices` takes 1-{tools.MAX_DEVICES} entries with `product` (article number, or a short product name) "
            "and `firmware`, such as 2.9.7. One device gives all details, several give a table. The first call "
            "downloads all advisories, which can take a minute."
        ))
        def check_advisories(devices: list[DeviceInput]) -> str:
            with _tool_errors():
                return tools.check_advisories(index, datasheets, [(d.product, d.firmware) for d in devices])

    return server


def main() -> None:
    settings = load_settings(os.environ)
    folder = _cache_folder(os.environ)
    catalog = Catalog(
        settings.hosts, lambda h: FluidtopicsClient(h, settings.min_interval), store=MapStore(folder) if folder else None,
    )
    advisories = AdvisoryIndex(AdvisoryClient(), folder) if settings.advisories else None
    build_server(catalog, settings, advisories=advisories).run()


if __name__ == "__main__":
    main()
