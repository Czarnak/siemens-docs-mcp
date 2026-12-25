"""Filters match Siemens labels by meaning, so one spelling does not hide documents filed under another."""
import pytest
from mcp import Client

from siemens_docs_mcp.catalog import SW_VERSION_KEY, TIA_VERSION_KEY, CatalogError
from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server
from siemens_docs_mcp.tools import list_publications, search_docs
from tests.conftest import IOX_HOST, TIA_HOST, make_map


def make_dual(id: str, tia: str, sw: str) -> dict:
    """A publication carrying both version keys, as nearly all on docs.tia.siemens.cloud do."""
    raw = make_map(id, id, version=tia)
    raw["metadata"].append({"key": SW_VERSION_KEY, "values": [sw]})
    return raw


def ids(maps) -> list[str]:
    return [m.id for m in maps]


# --- product -------------------------------------------------------------------------------------


def test_product_labels_ignore_case_and_spaces(catalog, fake_tia):
    fake_tia.maps = [make_map("a", "A", product="TIA Portal"), make_map("b", "B", product="TIAPortal"),
                     make_map("c", "C", product="TIA Portal Openness")]
    for value in ("TIA Portal", "tiaportal"):
        assert catalog.product_labels(TIA_HOST, value) == ["TIA Portal", "TIAPortal"]
        assert ids(catalog.filter(TIA_HOST, product=value)) == ["a", "b"]


def test_step7_finds_step_7(catalog):
    assert catalog.product_labels(TIA_HOST, "step7") == ["STEP 7"]


def test_unknown_product_suggests_close(catalog):
    with pytest.raises(CatalogError, match="Close matches: .*STEP 7"):
        catalog.product_labels(TIA_HOST, "STEP 77")


def test_unknown_product_lists_known_when_no_close(catalog):
    with pytest.raises(CatalogError, match="Valid values include: .*TIA Portal Openness"):
        catalog.product_labels(TIA_HOST, "zzzzzz")


@pytest.mark.parametrize("value", [" ", "\t"])
def test_blank_product_is_unknown_even_when_some_publications_have_none(catalog, fake_tia, value):
    fake_tia.maps.append(make_map("n", "No product", product=""))
    with pytest.raises(CatalogError, match="Unknown product"):
        catalog.product_labels(TIA_HOST, value)


# --- version -------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["V21.1", "21.1", "v21.1", "21.01.00.00"])
def test_version_finds_every_spelling_but_no_other_version(catalog, fake_tia, value):
    fake_tia.maps = [make_map("a", "A", version="V21.1"), make_map("b", "B", version="21.1"),
                     make_map("c", "C", version="V21"), make_map("d", "D", version="V21.1 Update 1")]
    assert catalog.version_labels(TIA_HOST, value) == (TIA_VERSION_KEY, ["V21.1", "21.1"])
    assert ids(catalog.filter(TIA_HOST, version=value)) == ["a", "b"]


def test_label_that_is_no_version_matches_exactly(catalog, fake_iox):
    fake_iox.maps = [make_map("rc1", "RC1", version="2.0.0-RC.1", version_key=SW_VERSION_KEY),
                     make_map("rc2", "RC2", version="2.0.0-rc.2", version_key=SW_VERSION_KEY),
                     make_map("final", "Final", version="2.0.0", version_key=SW_VERSION_KEY)]
    assert catalog.version_labels(IOX_HOST, "2.0.0-rc.1") == (SW_VERSION_KEY, ["2.0.0-RC.1"])
    assert ids(catalog.filter(IOX_HOST, version="2.0.0-rc.1")) == ["rc1"]


def test_version_uses_the_tia_label_when_the_software_label_disagrees(catalog, fake_tia):
    """Live: some V20 manuals and all "V21 Updates" ones carry SoftwareVersion 21.00.00.00."""
    fake_tia.maps = [make_dual("v21", "V21", "21.00.00.00"), make_dual("v20", "V20", "21.00.00.00"),
                     make_dual("upd", "V21 Updates", "21.00.00.00")]
    assert catalog.version_labels(TIA_HOST, "21.0") == (TIA_VERSION_KEY, ["V21"])
    assert ids(catalog.filter(TIA_HOST, version="21.0")) == ["v21"]


def test_version_uses_the_key_that_covers_every_matching_publication(catalog, fake_tia):
    """Live: V2.3 manuals carry both keys, except the Virtual Controller ones, which only have SoftwareVersion."""
    fake_tia.maps = [make_dual("a", "V2.3.0", "02.03.00"),
                     make_map("b", "b", version="2.3", version_key=SW_VERSION_KEY)]
    assert catalog.version_labels(TIA_HOST, "V2.3") == (SW_VERSION_KEY, ["02.03.00", "2.3"])
    assert ids(catalog.filter(TIA_HOST, version="V2.3")) == ["a", "b"]


def test_listing_is_complete_when_no_key_covers_every_publication(catalog, fake_tia):
    """Live: V2.2. Search can filter on one key only; the caller's exact spelling then decides which."""
    fake_tia.maps = [make_dual("a", "V2.2", "20.00.00.00"),
                     make_map("b", "b", version="2.2", version_key=SW_VERSION_KEY)]
    assert catalog.version_labels(TIA_HOST, "V2.2") == (TIA_VERSION_KEY, ["V2.2"])
    assert catalog.version_labels(TIA_HOST, "2.2") == (SW_VERSION_KEY, ["2.2"])
    for value in ("V2.2", "2.2"):
        assert ids(catalog.filter(TIA_HOST, version=value)) == ["a", "b"]


# --- tools ---------------------------------------------------------------------------------------


def test_search_sends_every_matching_label(catalog, fake_tia):
    fake_tia.maps = [make_map("a", "A", product="TIA Portal", version="V21.1"),
                     make_map("b", "B", product="TIAPortal", version="21.1")]
    search_docs(catalog, "q", TIA_HOST, "en-US", product="TIA Portal", version="V21.1")
    assert fake_tia.search_calls[0]["filters"] == [
        {"key": "Product", "values": ["TIA Portal", "TIAPortal"]},
        {"key": TIA_VERSION_KEY, "values": ["V21.1", "21.1"]},
    ]


@pytest.fixture
def many(fake_tia):
    # Equal titles in reverse id order: paging needs an order that does not depend on the upstream one.
    fake_tia.maps = [make_map(f"m{i:03d}", "Same title") for i in reversed(range(120))]


def test_list_publications_pages_reach_every_row_once(catalog, many):
    pages = [list_publications(catalog, TIA_HOST, "en-US", offset=o).splitlines() for o in (0, 50, 100)]
    assert pages[0].pop() == "Showing 1-50 of 120 — call again with offset=50, or narrow your filters."
    assert pages[1].pop() == "Showing 51-100 of 120 — call again with offset=100, or narrow your filters."
    assert pages[2].pop() == "Showing 101-120 of 120."
    assert [line.rsplit(":", 1)[-1] for page in pages for line in page] == [f"m{i:03d}" for i in range(120)]


def test_list_publications_offset_past_the_end_says_so(catalog, many):
    out = list_publications(catalog, TIA_HOST, "en-US", offset=120)
    assert out == "No rows at offset=120: only 120 publications match these filters."


def test_list_publications_rejects_negative_offset_before_fetch(catalog, fake_tia):
    with pytest.raises(ValueError, match="offset must be >= 0"):
        list_publications(catalog, TIA_HOST, "en-US", offset=-1)
    assert fake_tia.list_maps_calls == 0


@pytest.mark.anyio
async def test_server_passes_offset_to_list_publications(catalog, many):
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0))) as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "list_publications")
        result = await client.call_tool("list_publications", {"offset": 100})
    assert "`offset`" in tool.description
    assert "Showing 101-120 of 120." in result.content[0].text
