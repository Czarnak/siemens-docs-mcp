"""Reading several pages in one read_page call: shared budget, order, partial failure, continuation."""
import json
import re

import pytest
from mcp import Client

from siemens_docs_mcp.catalog import CatalogError
from siemens_docs_mcp.client import FluidtopicsError
from siemens_docs_mcp.converter import Block
from siemens_docs_mcp.reading import chunk_views, view_text
from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server
from siemens_docs_mcp.tools import MAX_PAGES, read_page
from tests.conftest import TIA_HOST

PAGE, CHAPTER, IOX = "tia:tia2/tia2-p1", "tia:tia2/tia2-ch1", "iox:iox1/iox1-p1"


def _paragraphs(count: int, size: int = 100) -> str:
    return "".join(f"<p>{f'p{i} '.ljust(size, 'x')}</p>" for i in range(count))


def _pages(out: str) -> list[str]:
    return out.split("\n\n---\n\n")


def _text(page: str) -> str:
    """One page's text: no provenance header, no continuation line."""
    return re.sub(r"\n\n\[truncated — [^\n]*\]$", "", page.split("\n\n", 1)[1])


# --- the shared budget (pure) ------------------------------------------------

def _view(count: int) -> list[Block]:
    return [Block("paragraph", "x" * 98)] * count  # 100 characters each with the separator


def test_short_views_leave_their_share_to_long_ones():
    long, short, medium = chunk_views([_view(100), _view(2), _view(100)], 6000)
    assert short.next_offset is None
    assert len(long.text) > 2500 and len(medium.text) > 2500  # an equal split would stop at 2000
    assert sum(len(c.text) for c in (long, short, medium)) <= 6000


def test_views_that_fit_together_are_whole():
    views = [_view(30), _view(5)]
    chunks = chunk_views(views, 4000)
    assert [c.text for c in chunks] == [view_text(v) for v in views]
    assert all(c.next_offset is None for c in chunks)


# --- read_page with a list ---------------------------------------------------

def test_pages_across_hosts_keep_the_requested_order(catalog):
    out = read_page(catalog, [IOX, PAGE, CHAPTER])
    assert [re.search(r"> Source: (.*)", p).group(1) for p in _pages(out)] == [IOX, PAGE, CHAPTER]
    assert "Hello" in out and "Overview" in out


def test_each_page_reads_as_it_would_alone(catalog):
    alone = [read_page(catalog, url).rstrip("\n") for url in (PAGE, IOX)]
    assert _pages(read_page(catalog, [PAGE, IOX])) == alone


def test_list_of_one_and_repeats_read_like_a_single_page(catalog, fake_tia):
    assert read_page(catalog, [PAGE]) == read_page(catalog, PAGE)
    fake_tia.get_content_calls.clear()
    assert read_page(catalog, [PAGE, f" {PAGE}"]) == read_page(catalog, PAGE)
    assert len(fake_tia.get_content_calls) == 2  # one per call above


def test_failed_page_is_reported_in_place(catalog):
    first, failed, last = _pages(read_page(catalog, [PAGE, "tia:nope/x", CHAPTER]))
    assert "Hello" in first and "Overview" in last
    assert failed.startswith("> Source: tia:nope/x\n\n[not read — Could not resolve tia:nope/x")


def test_unexpected_failure_keeps_the_other_pages(catalog):
    """tia1 has no TOC in the fake, so reading it raises a bare KeyError."""
    good, failed = _pages(read_page(catalog, [PAGE, "tia:tia1/x"]))
    assert "Hello" in good and "KeyError" in failed


def test_missing_section_fails_only_that_page(catalog, fake_tia):
    fake_tia.contents[("tia2", "tia2-p1")] = "<h2>Requirement</h2><p>r</p><h2>Result</h2><p>s</p>"
    good, failed = _pages(read_page(catalog, [PAGE, CHAPTER], section="Result"))
    assert "Result" in good and "Requirement" not in good
    assert failed.startswith(f"> Source: {CHAPTER}\n\n[not read — ")


def test_all_pages_failing_is_an_error(catalog):
    with pytest.raises(ValueError, match="None of the 2 pages") as error:
        read_page(catalog, ["tia:nope/x", "tia:gone/y"])
    assert "tia:nope/x" in str(error.value) and "tia:gone/y" in str(error.value)


def test_unreachable_host_is_tried_once(catalog, fake_tia, monkeypatch):
    calls = []

    def fail(map_id, content_id):
        calls.append(content_id)
        raise FluidtopicsError(None, "network error")

    monkeypatch.setattr(fake_tia, "get_content", fail)
    first, second, other = _pages(read_page(catalog, [PAGE, CHAPTER, IOX]))
    assert calls == ["tia2-p1"]
    assert "network error" in first and "skipped" in second and TIA_HOST in second
    assert "# Intro" in other


def test_http_error_does_not_skip_the_host(catalog, fake_tia, monkeypatch):
    get_content = fake_tia.get_content

    def missing_page(map_id, content_id):
        if content_id == "tia2-p1":
            raise FluidtopicsError(404, "HTTP 404")
        return get_content(map_id, content_id)

    monkeypatch.setattr(fake_tia, "get_content", missing_page)
    failed, good = _pages(read_page(catalog, [PAGE, CHAPTER]))
    assert "HTTP 404" in failed and "Overview" in good


def test_budget_is_shared_and_continuation_names_the_page(catalog, fake_tia):
    fake_tia.contents[("tia2", "tia2-p1")] = _paragraphs(60)
    out = read_page(catalog, [PAGE, CHAPTER], max_chars=3000)
    long, short = _pages(out)
    assert len(_text(long)) + len(_text(short)) <= 3000
    assert "Overview" in short and "truncated" not in short
    url, offset = re.search(r'\[truncated — call again with url="([^"]+)", offset=(\d+)\]$', long).groups()
    assert url == PAGE
    rest = read_page(catalog, url, offset=int(offset))
    shown = re.findall(r"^p(\d+) ", long, re.MULTILINE) + re.findall(r"^p(\d+) ", rest, re.MULTILINE)
    assert shown == [str(i) for i in range(60)]  # nothing lost, nothing repeated


def test_outline_and_code_modes_apply_to_every_page(catalog, fake_tia):
    fake_tia.contents[("tia2", "tia2-p1")] = "<h2>Example</h2><p>prose</p><pre>call()</pre>"
    assert all("Outline (" in p for p in _pages(read_page(catalog, [PAGE, CHAPTER], mode="outline")))
    code, none = _pages(read_page(catalog, [PAGE, CHAPTER], mode="code"))
    assert "call()" in code and "prose" not in code
    assert none.endswith("No code blocks on this page.")


@pytest.mark.parametrize("urls,kwargs,message", [
    ([], {}, "1-10"),
    ([f"tia:tia2/{i}" for i in range(MAX_PAGES + 1)], {}, "1-10"),
    ([PAGE, CHAPTER], {"offset": 5}, "one page"),
    ([PAGE, CHAPTER], {"max_chars": 1999}, "2000"),
])
def test_argument_errors_fetch_nothing(catalog, fake_tia, urls, kwargs, message):
    with pytest.raises(ValueError, match=message):
        read_page(catalog, urls, **kwargs)
    assert fake_tia.list_maps_calls == 0


@pytest.mark.parametrize("url", [PAGE, "TIA:tia2", f"https://{TIA_HOST}/r/tia2/tia2-p1"])
def test_host_of_needs_no_request(catalog, fake_tia, url):
    assert catalog.host_of(url) == TIA_HOST
    assert fake_tia.list_maps_calls == 0
    with pytest.raises(CatalogError):
        catalog.host_of("https://evil.example/r/x")


@pytest.mark.anyio
async def test_tool_accepts_a_list_also_as_json_text(catalog):
    """Some MCP clients send a list argument as a JSON string."""
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0))) as client:
        as_list = await client.call_tool("read_page", {"url": [PAGE, IOX]})
        as_text = await client.call_tool("read_page", {"url": json.dumps([PAGE, IOX])})
        failed = await client.call_tool("read_page", {"url": ["tia:nope/x", "tia:gone/y"]})
    assert not as_list.is_error and len(_pages(as_list.content[0].text)) == 2
    assert as_text.content[0].text == as_list.content[0].text
    assert failed.is_error
