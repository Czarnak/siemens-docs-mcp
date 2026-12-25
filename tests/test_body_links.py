"""Links between manuals: ``/access?ft:baseId=…`` hrefs in page bodies become openable references."""
from __future__ import annotations

import re
from urllib.parse import quote

import pytest

from siemens_docs_mcp.catalog import Catalog
from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError
from siemens_docs_mcp.toc import iter_pages
from siemens_docs_mcp.tools import read_page
from tests.conftest import IOX_HOST, TIA_HOST, FakeClient, make_map

PAGE = "tia:tia2/tia2-p1"  # a V21 page
BASE = "111/222_enUS.htm"
CLUSTER = "./111/222.htm"


def access(value: str = BASE, key: str = "ft:baseId", host: str = TIA_HOST) -> str:
    return f"https://{host}/access?{key}={quote(value, safe='')}"


def topic(map_id: str, content_id: str, value: str = BASE, key: str = "ft:baseId") -> dict:
    return {
        "type": "TOPIC",
        "topic": {"mapId": map_id, "contentId": content_id, "metadata": [{"key": key, "values": [value]}]},
    }


def found(*entries: dict) -> dict:
    return {"paging": {"isLastPage": True}, "results": [{"entries": list(entries)}]}


def set_body(client: FakeClient, *hrefs: str) -> None:
    client.contents[("tia2", "tia2-p1")] = "".join(f'<p><a href="{h}">See {i}</a></p>' for i, h in enumerate(hrefs))


@pytest.mark.parametrize("reference_format,expected", [
    ("compact", "tia:tia1/target"),
    ("url", f"https://{TIA_HOST}/r/tia1/target"),
])
def test_link_becomes_reference_to_the_same_version(catalog, fake_tia, reference_format, expected):
    set_body(fake_tia, access())
    fake_tia.search_response = found(topic("tia4", "v20-target"), topic("tia1", "target"))  # V20 listed first
    assert f"[See 0]({expected})" in read_page(catalog, PAGE, reference_format=reference_format)


def test_cluster_id_links_are_resolved_too(catalog, fake_tia):
    set_body(fake_tia, access(CLUSTER, "ft:clusterId"))
    fake_tia.search_response = found(topic("tia1", "target", CLUSTER, "ft:clusterId"))
    assert "[See 0](tia:tia1/target)" in read_page(catalog, PAGE)
    assert fake_tia.search_calls[0]["filters"] == [{"key": "ft:clusterId", "values": [CLUSTER]}]


def test_link_to_a_whole_publication_needs_no_request(catalog, fake_tia):
    old = make_map("old-openness", "Openness API", version="V20")
    german = make_map("de-openness", "Openness API", locale="de-DE")
    for raw in (old, german):
        next(m for m in raw["metadata"] if m["key"] == "ft:clusterId")["values"] = ["cluster-tia1"]
    fake_tia.maps += [old, german]
    set_body(fake_tia, access("cluster-tia1", "ft:clusterId"))
    assert "[See 0](tia:tia1)" in read_page(catalog, PAGE)
    assert fake_tia.search_calls == []


def test_link_locale_overrides_the_page_locale(catalog, fake_tia):
    set_body(fake_tia, access(CLUSTER, "ft:clusterId") + "&ft:locale=de-DE")
    fake_tia.search_response = found(topic("tia5", "ziel", CLUSTER, "ft:clusterId"))
    assert "[See 0](tia:tia5/ziel)" in read_page(catalog, PAGE)
    assert fake_tia.search_calls[0]["locale"] == "de-DE"


def test_link_may_name_the_version_of_the_page(catalog, fake_tia):
    set_body(fake_tia, access() + "&SoftwareVersion=V21")
    fake_tia.search_response = found(topic("tia1", "target"))
    assert "[See 0](tia:tia1/target)" in read_page(catalog, PAGE)


def test_all_links_of_a_page_share_one_request(catalog, fake_tia):
    other = "333/444_enUS.htm"
    set_body(fake_tia, access(), access(other), access())
    fake_tia.search_response = found(topic("tia1", "target"), topic("tia3", "other", other))
    out = read_page(catalog, PAGE)
    assert "[See 0](tia:tia1/target)" in out
    assert "[See 1](tia:tia3/other)" in out
    assert "[See 2](tia:tia1/target)" in out
    assert [(c["query"], c["locale"], c["filters"]) for c in fake_tia.search_calls] == [
        ("", "en-US", [{"key": "ft:baseId", "values": [BASE, other]}])
    ]


def test_page_without_such_links_makes_no_request(catalog, fake_tia):
    set_body(fake_tia, f"https://{TIA_HOST}/r/tia1/topic-a")
    read_page(catalog, PAGE)
    assert fake_tia.search_calls == []


def test_newest_publication_wins_among_same_version_copies(catalog, fake_tia):
    old, new = make_map("old", "Copy"), make_map("new", "Copy")
    for raw, date in ((old, "2025-12-11T19:33:47"), (new, "2026-11-19T20:13:40")):
        next(m for m in raw["metadata"] if m["key"] == "ft:lastPublication")["values"] = [date]
    fake_tia.maps += [old, new]
    set_body(fake_tia, access())
    fake_tia.search_response = found(topic("old", "x"), topic("new", "y"))
    assert "[See 0](tia:new/y)" in read_page(catalog, PAGE)


@pytest.mark.parametrize("entries", [
    [],
    [topic("tia4", "v20-only")],
    [topic("not-in-catalog", "x")],
    [topic("tia1", "bad id/..")],
    [topic("tia1", "unrelated", "999/999_enUS.htm")],  # an ignored filter returns arbitrary topics
], ids=["no-hit", "other-version", "unknown-map", "malformed-id", "filter-ignored"])
def test_link_without_a_safe_target_is_unchanged(catalog, fake_tia, entries):
    set_body(fake_tia, access())
    fake_tia.search_response = found(*entries)
    assert f"[See 0]({access()})" in read_page(catalog, PAGE)


@pytest.mark.parametrize("href", [
    access(host=IOX_HOST),
    access() + "&SoftwareVersion=V20",  # names another version; the page's version must not override it
    access() + "&ft:topicTitle=Setup",  # narrowed in a way the lookup does not model
    f"https://{TIA_HOST}/access?ft:topicTitle=Setup",
    "http://[IP address of the CPU]/access?ft:baseId=1",
])
def test_other_links_are_not_looked_up(catalog, fake_tia, fake_iox, href):
    set_body(fake_tia, href)
    assert f"[See 0]({href})" in read_page(catalog, PAGE)
    assert fake_tia.search_calls == fake_iox.search_calls == []


def fail(*_args, **_kwargs):
    raise FluidtopicsError(503, "search is down")


def test_failed_lookup_keeps_the_page_readable(catalog, fake_tia, monkeypatch):
    set_body(fake_tia, access())
    monkeypatch.setattr(fake_tia, "search", fail)
    assert f"[See 0]({access()})" in read_page(catalog, PAGE)


def test_lookup_is_cached_across_pages(catalog, fake_tia):
    set_body(fake_tia, access())
    fake_tia.contents[("tia2", "tia2-ch1")] = f'<a href="{access()}">Again</a>'
    fake_tia.search_response = found(topic("tia1", "target"))
    read_page(catalog, PAGE)
    assert "[Again](tia:tia1/target)" in read_page(catalog, "tia:tia2/tia2-ch1")
    assert len(fake_tia.search_calls) == 1


def test_failed_lookup_is_remembered_briefly_then_retried(catalog_with_clock, fake_tia, monkeypatch):
    """Parts of one page must agree, or the offset from the first part would point elsewhere in the next."""
    cat = catalog_with_clock
    set_body(fake_tia, access())
    fake_tia.search_response = found(topic("tia1", "target"))
    with monkeypatch.context() as patch:
        patch.setattr(fake_tia, "search", fail)
        first = read_page(cat, PAGE)
    cat.clock_value += 60
    assert read_page(cat, PAGE) == first
    cat.clock_value += 3600
    assert "[See 0](tia:tia1/target)" in read_page(cat, PAGE)


def test_parts_of_a_long_page_join_to_the_whole(catalog, fake_tia):
    set_body(fake_tia, *[access()] * 100)
    fake_tia.search_response = found(topic("tia1", "target"))
    whole = read_page(catalog, PAGE).split("\n\n", 1)[1]
    parts, offset = [], 0
    while offset is not None:
        text = read_page(catalog, PAGE, offset=offset, max_chars=1000).split("\n\n", 1)[1]
        match = re.search(r"\n\n\[[^\n]*offset=(\d+)[^\n]*\]$", text)
        parts.append(text[: match.start()] if match else text)
        offset = int(match[1]) if match else None
    assert len(parts) > 1
    assert "\n\n".join(parts) == whole


@pytest.mark.live
@pytest.mark.parametrize("title,version", [
    ("SCL (S7-300, S7-400)", "V20"), ("SCL (S7-300, S7-400)", "V21"), ("SCL (S7-300, S7-400)", "V21.1"),
    ("Cybersecurity in TIA Portal", "V21.1"),  # uses ft:clusterId links
])
def test_live_links_open_in_the_same_version(title, version):
    with FluidtopicsClient(TIA_HOST) as client:
        cat = Catalog([TIA_HOST], lambda _host: client)
        source = next(m for m in cat.filter(TIA_HOST, version=version, locale="en-US") if m.title == title)
        checked = 0
        for page in [p for p in iter_pages(cat.toc(TIA_HOST, source.id)) if p.content_id][:80]:
            if "/access?ft:" not in client.get_content(source.id, page.content_id):
                continue
            out = read_page(cat, f"tia:{source.id}/{page.content_id}")
            refs = sorted(r for r in set(re.findall(r"\]\((tia:[^)]+)\)", out)) if f":{source.id}" not in r)
            for ref in refs[:4]:
                target = cat.resolve(ref)
                assert "> Source: tia:" in read_page(cat, ref)
                assert cat.maps(TIA_HOST)[target.map_id].version == version
                checked += 1
            if checked:
                break
        assert checked
