"""Which version of a page search_docs shows, and how it points to the others."""
import pytest
from mcp import Client

from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server, load_settings
from siemens_docs_mcp.tools import search_docs
from tests.conftest import IOX_HOST, TIA_HOST, make_hit, make_search_response

TIA_KEY = "tia:SoftwareVersionFilter"


def make_cluster(*versions: str, key: str = TIA_KEY, titles: list[str] | None = None) -> dict:
    """One page in several versions, in upstream order; entry N has the reference ``m<N>/p``."""
    entries = []
    for n, version in enumerate(versions):
        metadata = [{"key": key, "values": [version]}] if version else []
        title = titles[n] if titles else "Manual"
        entries += make_hit(map_title=title, metadata=metadata, map_id=f"m{n}", content_id="p")["entries"]
    return {"entries": entries}


@pytest.fixture
def search(catalog, fake_tia, fake_iox):
    def run(*clusters: dict, host: str = TIA_HOST, **kwargs) -> list[str]:
        fake_tia.search_response = fake_iox.search_response = make_search_response(list(clusters))
        return search_docs(catalog, "q", host, "en-US", **kwargs).splitlines()[1:]

    return run


def test_newest_version_is_shown_with_references_to_the_others(search):
    assert search(make_cluster("V20", "V21.1", "V21")) == [
        "1. **Hit** — Manual (V21.1)",
        "   Chapter 1 > Section",
        "   Some text",
        "   tia:m1/p",
        "   Other versions: V21 tia:m2/p, V20 tia:m0/p",
    ]


def test_labels_are_compared_by_meaning(search):
    assert search(make_cluster("V9", "V21", "21.1"))[0].endswith("(21.1)")


def test_page_with_one_version_has_no_extra_line(search):
    assert len(search(make_cluster("V21"))) == 4


def test_same_version_twice_is_not_another_version(search):
    lines = search(make_cluster("V21", "21.0"))
    assert lines[0].endswith("(V21)")
    assert len(lines) == 4


def test_unreadable_label_ranks_below_readable_ones(search):
    lines = search(make_cluster("3.0.0-rc.1", "2.0.0", key="SoftwareVersion"))
    assert lines[0].endswith("(2.0.0)")
    assert lines[-1] == "   Other versions: 3.0.0-rc.1 tia:m0/p"


def test_unlabelled_entries_keep_upstream_order_and_are_not_listed(search):
    lines = search(make_cluster("", ""))
    assert lines[-1] == "   tia:m0/p"


def test_versions_of_a_different_manual_do_not_replace_the_hit(search):
    """Industrial Operations X groups the same page of unrelated products, whose version numbers do not compare."""
    cluster = make_cluster(
        "v2.1", "v25.02", "v3.0", key="SoftwareVersion",
        titles=["PROFINET IO Connector", "Industrial Edge", "PROFINET IO Connector"],
    )
    lines = search(cluster, host=IOX_HOST)
    assert lines[0] == "1. **Hit** — PROFINET IO Connector (v3.0)"
    assert lines[-1] == "   Other versions: v2.1 iox:m0/p"


def test_tia_versions_compare_across_renamed_manuals(search):
    cluster = make_cluster("V20", "V21.1", titles=["FBD (S7-1200, S7-1500)", "FBD (S7-1200, S7-1200 G2, S7-1500)"])
    assert search(cluster)[0] == "1. **Hit** — FBD (S7-1200, S7-1200 G2, S7-1500) (V21.1)"


# --- preferred version ---------------------------------------------------------------------------


@pytest.mark.parametrize("preferred", ["V21", "v21", "21.0"])
def test_default_version_is_shown_when_the_page_has_it(search, preferred):
    lines = search(make_cluster("V20", "V21.1", "V21"), default_version=preferred)
    assert lines[0].endswith("(V21)")
    assert lines[-1] == "   Other versions: V21.1 tia:m1/p, V20 tia:m0/p"


def test_default_version_falls_back_to_the_newest(search):
    assert search(make_cluster("V20", "V21.1"), default_version="V19")[0].endswith("(V21.1)")


def test_unreadable_default_version_matches_its_exact_label(search):
    cluster = make_cluster("3.0.0", "3.0.0-rc.1", key="SoftwareVersion")
    assert search(cluster, default_version="3.0.0-RC.1")[0].endswith("(3.0.0-rc.1)")


def test_default_version_is_not_sent_as_a_filter(search, fake_tia):
    search(make_cluster("V21"), default_version="V20")
    assert fake_tia.search_calls[0]["filters"] is None


def test_version_argument_overrides_the_default(search):
    lines = search(make_cluster("V21", "V20"), version="V20", default_version="V21")
    assert lines[0].endswith("(V20)")


# --- size ----------------------------------------------------------------------------------------


def test_long_version_history_is_cut(search):
    lines = search(make_cluster(*(f"{n}.0" for n in range(1, 17)), key="SoftwareVersion"))
    assert lines[-1] == "   Other versions: 15.0 tia:m14/p, 14.0 tia:m13/p, 13.0 tia:m12/p (+12 more)"


def test_other_versions_line_stays_small(catalog, fake_tia):
    """Real ids are 22 characters; three TIA versions per page is the common case."""
    cluster = make_cluster("V20", "V21.1", "V21")
    for entry in cluster["entries"]:
        entry["topic"].update(mapId="M" * 22, contentId="C" * 22)
    single = {"entries": cluster["entries"][1:2]}
    sizes = []
    for clusters in ([single] * 10, [cluster] * 10):
        fake_tia.search_response = make_search_response(clusters)
        sizes.append(len(search_docs(catalog, "q", TIA_HOST, "en-US")))
    assert (sizes[1] - sizes[0]) / 10 <= 130


# --- SIEMENS_DOCS_VERSION ------------------------------------------------------------------------


@pytest.mark.parametrize("env,expected", [
    ({}, None), ({"SIEMENS_DOCS_VERSION": "  "}, None), ({"SIEMENS_DOCS_VERSION": " V21 "}, "V21"),
])
def test_load_settings_version(env, expected):
    assert load_settings(env).version == expected


@pytest.mark.anyio
async def test_server_applies_the_configured_version(catalog, fake_tia):
    fake_tia.search_response = make_search_response([make_cluster("V21.1", "V21")])
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0, "V21"))) as client:
        result = await client.call_tool("search_docs", {"query": "q"})
    assert "Manual (V21)" in result.content[0].text


@pytest.mark.parametrize("version,expected", [
    (None, "Each result shows the newest version"),
    ("V20", "Each result shows version V20 if the page has it, otherwise the newest"),
])
@pytest.mark.anyio
async def test_instructions_say_which_version_is_shown(catalog, version, expected):
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0, version))) as client:
        assert expected in client.instructions
