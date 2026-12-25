"""Shared fakes for catalog and tool tests. Extend these rather than defining new clients."""
from __future__ import annotations

import pytest

from siemens_docs_mcp.catalog import Catalog

TIA_HOST = "docs.tia.siemens.cloud"
IOX_HOST = "docs.industrial-operations-x.siemens.cloud"


def make_map(
    id: str,
    title: str,
    locale: str = "en-US",
    product: str = "STEP 7",
    version: str = "V21",
    pretty: str = "en-us/v21/doc",
    version_key: str = "tia:SoftwareVersionFilter",
) -> dict:
    """Raw /api/khub/maps entry. Pass ``version_key=""`` or empty values to omit keys."""
    meta = [
        ("ft:locale", locale),
        ("Product", product),
        (version_key, version),
        ("ft:prettyUrl", pretty),
        ("ft:clusterId", f"cluster-{id}"),
        ("ft:lastPublication", "2026-01-01"),
    ]
    return {
        "id": id,
        "title": title,
        "metadata": [
            {"key": k, "values": [v] if v else []} for k, v in meta if k
        ],
    }


def make_node(toc_id: str, content_id: str, title: str, pretty: str, children: list[dict] | None = None) -> dict:
    return {
        "tocId": toc_id,
        "contentId": content_id,
        "title": title,
        "prettyUrl": pretty,
        "children": children or [],
    }


def make_toc(
    content_id: str = "root",
    title: str = "Doc",
    pretty: str = "/r/en-us/v21/doc",
    children: list[dict] | None = None,
) -> dict:
    """Raw /pages response: the root lists children under ``pageToc``, nodes under ``children``."""
    return {
        "paginatedToc": [
            {
                "tocId": f"toc-{content_id}",
                "contentId": content_id,
                "title": title,
                "prettyUrl": pretty,
                "pageToc": children or [],
            }
        ]
    }


class FakeClient:
    """Stands in for FluidtopicsClient; records calls for assertions."""

    def __init__(self, host: str, maps: list[dict] | None = None) -> None:
        self.host = host
        self.maps: list[dict] = maps or []
        self.pages: dict[str, dict] = {}
        self.contents: dict[tuple[str, str], str] = {}
        self.resources: dict[str, bytes] = {}
        self.get_resource_calls: list[str] = []
        self.search_response: dict = {}
        # Per-page responses (1-based); when set, they replace search_response and an unexpected page raises KeyError.
        self.search_pages: dict[int, dict] = {}
        self.search_calls: list[dict] = []
        self.list_maps_calls = 0
        self.get_pages_calls: list[str] = []
        self.get_content_calls: list[tuple[str, str]] = []

    def list_maps(self) -> list[dict]:
        self.list_maps_calls += 1
        return self.maps

    def get_pages(self, map_id: str) -> dict:
        self.get_pages_calls.append(map_id)
        return self.pages[map_id]

    def get_content(self, map_id: str, content_id: str) -> str:
        self.get_content_calls.append((map_id, content_id))
        return self.contents[(map_id, content_id)]

    def get_resource(self, path: str) -> bytes:
        self.get_resource_calls.append(path)
        return self.resources[path]

    def search(self, query, locale, filters=None, page=1, per_page=10) -> dict:
        self.search_calls.append(
            {"query": query, "locale": locale, "filters": filters, "page": page, "per_page": per_page}
        )
        return self.search_pages[page] if self.search_pages else self.search_response

    def close(self) -> None:
        pass


@pytest.fixture
def fake_tia() -> FakeClient:
    client = FakeClient(
        TIA_HOST,
        [
            make_map("tia1", "Openness API", product="TIA Portal Openness", pretty="en-us/v21/openness"),
            make_map("tia2", "STEP 7 Basic", pretty="en-us/v21/doc"),
            make_map("tia3", "STEP 7 Basic Extra", pretty="en-us/v21/doc-extra"),
            make_map("tia4", "STEP 7 Basic V20", version="V20", pretty="en-us/v20/doc"),
            make_map("tia5", "STEP 7 Deutsch", locale="de-DE", pretty="de-de/v21/doc"),
        ],
    )
    client.pages["tia2"] = make_toc(
        "tia2-root",
        "STEP 7 Basic",
        "/r/en-us/v21/doc",
        [
            make_node(
                "t-ch1",
                "tia2-ch1",
                "Chapter 1",
                "/r/en-us/v21/doc/chapter-1",
                [make_node("t-p1", "tia2-p1", "Page 1", "/r/en-us/v21/doc/chapter-1/page-1")],
            )
        ],
    )
    client.contents[("tia2", "tia2-p1")] = "<h1>Page 1</h1><p>Hello</p>"
    client.contents[("tia2", "tia2-root")] = "<h1>STEP 7 Basic</h1><p>Welcome</p>"
    client.contents[("tia2", "tia2-ch1")] = "<h1>Chapter 1</h1><p>Overview</p>"
    return client


SHARED_PRETTY = "en-us/v21/shared"


@pytest.fixture
def shared_pretty(fake_tia: FakeClient) -> FakeClient:
    """Adds tia6/tia7: two distinct maps sharing one ft:prettyUrl, each with its own TOC (live: TOOpenness)."""
    for map_id, title, topic in (("tia6", "Shared A", "a-topic"), ("tia7", "Shared B", "b-topic")):
        fake_tia.maps.append(make_map(map_id, title, pretty=SHARED_PRETTY))
        fake_tia.pages[map_id] = make_toc(
            f"{map_id}-root", title, f"/r/{SHARED_PRETTY}",
            [make_node(f"t-{map_id}", f"{map_id}-p1", topic.title(), f"/r/{SHARED_PRETTY}/{topic}")],
        )
    return fake_tia


@pytest.fixture
def fake_iox() -> FakeClient:
    client = FakeClient(
        IOX_HOST,
        [
            make_map(
                "iox1", "Edge Guide", product="Industrial Edge", version="6.1",
                version_key="SoftwareVersion", pretty="en-us/edge/guide",
            ),
            make_map(
                "iox2", "Edge Admin", product="Industrial Edge", version="6.0",
                version_key="SoftwareVersion", pretty="en-us/edge/admin",
            ),
        ],
    )
    # No root topic: each top-level section is its own paginatedToc entry.
    client.pages["iox1"] = {
        "paginatedToc": [
            make_node("i-s1", "iox1-p1", "Intro", "/r/en-us/edge/guide/intro",
                      [make_node("i-s1a", "iox1-p1a", "Intro A", "/r/en-us/edge/guide/intro/a")]),
            make_node("i-s2", "iox1-p2", "Setup", "/r/en-us/edge/guide/setup"),
        ]
    }
    client.contents[("iox1", "iox1-p1")] = "<h1>Intro</h1>"
    client.contents[("iox1", "iox1-p1a")] = "<h1>Intro A</h1>"
    client.contents[("iox1", "iox1-p2")] = "<h1>Setup</h1>"
    return client


@pytest.fixture
def catalog(fake_tia: FakeClient, fake_iox: FakeClient) -> Catalog:
    clients = {TIA_HOST: fake_tia, IOX_HOST: fake_iox}
    return Catalog([TIA_HOST, IOX_HOST], lambda host: clients[host])


@pytest.fixture
def catalog_with_clock(fake_tia: FakeClient, fake_iox: FakeClient) -> Catalog:
    clients = {TIA_HOST: fake_tia, IOX_HOST: fake_iox}

    cat = Catalog([TIA_HOST, IOX_HOST], lambda host: clients[host], clock=lambda: cat.clock_value)
    cat.clock_value = 1000.0  # mutable fake clock; tests advance it
    return cat


def make_hit(
    title: str = "Hit",
    map_title: str = "STEP 7 Basic",
    breadcrumb: list[str] | None = None,
    excerpt: str = "<p>Some <b>text</b></p>",
    reader_url: str = "https://docs.tia.siemens.cloud/r/en-us/v21/doc/chapter-1/page-1",
    metadata: list[dict] | None = None,
    *,
    map_id: str | None = "tia2",
    content_id: str | None = "tia2-p1",
) -> dict:
    """One search cluster whose first entry is a TOPIC."""
    return {
        "entries": [
            {
                "type": "TOPIC",
                "topic": {
                    **({"mapId": map_id} if map_id is not None else {}),
                    **({"contentId": content_id} if content_id is not None else {}),
                    "title": title,
                    "mapTitle": map_title,
                    "breadcrumb": breadcrumb if breadcrumb is not None else ["Chapter 1", "Section"],
                    "htmlExcerpt": excerpt,
                    "readerUrl": reader_url,
                    "metadata": metadata if metadata is not None else [],
                },
            }
        ]
    }


def make_search_response(clusters: list[dict], total: int | None = None) -> dict:
    # Real API shape: totals live under "paging" (verified live 2026-10-04).
    total = len(clusters) if total is None else total
    return {"paging": {"currentPage": 1, "totalResultsCount": total}, "results": clusters}


def make_search_page(clusters: list[dict], total: int, page: int, last: bool) -> dict:
    """One page of a paged search response, with the real API's isLastPage flag."""
    return {
        "paging": {"currentPage": page, "isLastPage": last, "totalResultsCount": total},
        "results": clusters,
    }


def make_big_toc(n: int, content_id: str = "big-root") -> dict:
    """/pages response with ``n`` flat children under the root (n + 1 nodes)."""
    kids = [make_node(f"bt{i}", f"big-p{i}", f"Topic {i}", f"/r/big/t{i}") for i in range(n)]
    return make_toc(content_id, "Big", "/r/big", kids)


@pytest.fixture
def reference_cases(fake_tia: FakeClient, fake_iox: FakeClient) -> dict[str, tuple[str, dict]]:
    """Eight small, addressable URL-mode baselines shared by later qualification."""
    for client in (fake_tia, fake_iox):
        for publication in client.maps:
            map_id = publication["id"]
            if map_id not in client.pages:
                pretty = next(m["values"][0] for m in publication["metadata"] if m["key"] == "ft:prettyUrl")
                client.pages[map_id] = make_toc(f"{map_id}-root", publication["title"], f"/r/{pretty}")
                client.contents[(map_id, f"{map_id}-root")] = f"<h1>{publication['title']}</h1><p>Welcome</p>"
    fake_tia.search_response = make_search_response([
        make_hit(title="Page 1", breadcrumb=["STEP 7 Basic", "Chapter 1"],
                 metadata=[{"key": "tia:SoftwareVersionFilter", "values": ["V21"]}]),
    ], total=42)
    fake_iox.search_response = make_search_response([
        make_hit(title="Intro", map_title="Edge Guide", breadcrumb=["Edge Guide"],
                 reader_url=f"https://{IOX_HOST}/r/en-us/edge/guide/intro",
                 metadata=[{"key": "SoftwareVersion", "values": ["6.1"]}],
                 map_id="iox1", content_id="iox1-p1"),
    ], total=3)
    cases = {}
    for prefix, host, publication, topic in (
        ("tia", TIA_HOST, "en-us/v21/doc", "en-us/v21/doc/chapter-1/page-1"),
        ("iox", IOX_HOST, "en-us/edge/guide", "en-us/edge/guide/intro"),
    ):
        cases[f"{prefix}_search"] = ("search_docs", {"query": "reference", "host": host, "locale": "en-US", "limit": 2})
        cases[f"{prefix}_list"] = ("list_publications", {"host": host, "locale": "en-US"})
        cases[f"{prefix}_read"] = ("read_page", {"url": f"https://{host}/r/{topic}"})
        cases[f"{prefix}_toc"] = ("get_toc", {"url": f"https://{host}/r/{publication}", "depth": 2})
    return cases


@pytest.fixture
def long_reference_toc(fake_tia: FakeClient) -> tuple[str, list[str]]:
    """A separate 301-row TOC with long readable paths and stable topic IDs."""
    pretty = "en-us/v21/long-reference-guide"
    fake_tia.maps.append(make_map("long-reference", "Long Reference Guide", pretty=pretty))
    children = [
        make_node(f"long-toc-{i}", f"long-topic-{i}", f"Long Topic {i}",
                  f"/r/{pretty}/" + "engineering-automation-reference/" * 5 + f"topic-{i}")
        for i in range(300)
    ]
    fake_tia.pages["long-reference"] = make_toc("long-root", "Long Reference Guide", f"/r/{pretty}", children)
    return f"https://{TIA_HOST}/r/long-reference", ["long-root"] + [f"long-topic-{i}" for i in range(300)]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
