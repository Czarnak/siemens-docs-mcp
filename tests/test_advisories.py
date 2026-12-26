"""Security advisories: reading Siemens' files, keeping the index, matching devices, and the text an agent gets."""
import json

import httpx
import pytest
from mcp import Client

from siemens_docs_mcp import tools
from siemens_docs_mcp.advisories import (
    Advisory,
    AdvisoryClient,
    AdvisoryError,
    parse_advisory,
)
from siemens_docs_mcp.advisory_index import FILE_NAME, AdvisoryIndex
from siemens_docs_mcp.advisory_match import _Family
from siemens_docs_mcp.datasheets import Article, DatasheetError
from siemens_docs_mcp.firmware import parse_firmware
from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server

CPU = "6ES7515-2AM02-0AB0"
CPU_NAME = f"SIMATIC S7-1500 CPU 1515-2 PN ({CPU})"
FAMILY = "SIMATIC S7-1500 CPU family (incl. related ET200 CPUs and SIPLUS variants)"
DAY = 24 * 60 * 60


def make_document(title, products, vulnerabilities) -> dict:
    """``products``: (name, article or None, versions). ``vulnerabilities``: (cve, score, affected, remedies),
    where products are given by position and remedies are (category, text, products)."""
    return {
        "document": {"title": title},
        "product_tree": {"branches": [{"category": "vendor", "name": "Siemens", "branches": [
            {"category": "product_name", "name": name, "branches": [
                {"category": "product_version_range", "name": versions, "product": {
                    "product_id": str(i), "name": name,
                    **({"product_identification_helper": {"model_numbers": [article]}} if article else {})}}]}
            for i, (name, article, versions) in enumerate(products)]}]},
        "vulnerabilities": [{
            "cve": cve,
            "product_status": {"known_affected": [str(i) for i in affected]},
            "scores": [{"cvss_v3": {"baseScore": score}, "products": [str(i) for i in affected]}],
            "remediations": [{"category": c, "details": text, "product_ids": [str(i) for i in ids]}
                             for c, text, ids in remedies],
        } for cve, score, affected, remedies in vulnerabilities],
    }


def fix(version, *products):
    return "vendor_fix", f"Update to V{version} or later version", products


DOCUMENTS = {
    "SSA-000001": make_document("SSA-000001: Web Server Flaw", [
        (CPU_NAME, CPU, "vers:intdot/<2.9.9"),
        ("SIMATIC S7-1500 CPU 1518-4 PN/DP (6ES7518-4AP00-0AB0)", "6ES7518-4AP00-0AB0", "vers:all/*"),
    ], [("CVE-1", 9.6, [0, 1], [fix("2.9.9", 0), ("mitigation", "Turn the web server off", [0, 1])])]),
    "SSA-000002": make_document("SSA-000002: Unfixed Flaw", [(CPU_NAME, CPU, "vers:all/*")],
                                [("CVE-2", 7.5, [0], [("none_available", "Currently no fix is available", [0])])]),
    # Like SSA-232418: one advisory, but each version range has its own vulnerabilities.
    "SSA-000003": make_document("SSA-000003: Family Flaw", [(FAMILY, None, "< V2.8.1"), (FAMILY, None, ">= V2.8.1")], [
        ("CVE-3", 3.7, [0], [fix("2.8.1", 0)]),
        ("CVE-4", 5.3, [0, 1], [fix("2.8.1", 0), ("no_fix_planned", "Currently no fix is planned", [1])]),
    ]),
    "SSA-000004": make_document("SSA-000004: Panel Flaw", [("SIMATIC HMI Unified Comfort Panels", None, "< V18")],
                                [("CVE-5", 6.1, [0], [fix("18", 0)])]),
    "SSA-000005": make_document("SSA-000005: Old Flaw", [(CPU_NAME, CPU, "<V2.0")],
                                [("CVE-6", 8.0, [0], [fix("2.0", 0)])]),
}


class FakePortal:
    """Answers like cert-portal.siemens.com."""

    def __init__(self):
        self.documents = dict(DOCUMENTS)
        self.updated = dict.fromkeys(DOCUMENTS, "2026-12-01T00:00:00Z")
        self.status = 200
        self.fail_after: int | None = None  # number of files that still work
        self.fetched: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.status != 200:
            return httpx.Response(self.status)
        name = request.url.path.rsplit("/", 1)[1]
        if name == "ssa-feed-tlp-white.json":
            return httpx.Response(200, json={"feed": {"entry": [
                {"id": i, "updated": self.updated[i],
                 "content": {"src": f"https://cert-portal.siemens.com/productcert/csaf/{i.lower()}.json"}}
                for i in self.documents]}})
        advisory_id = name.removesuffix(".json").upper()
        if self.fail_after is not None and len(self.fetched) >= self.fail_after:
            return httpx.Response(503)
        self.fetched.append(advisory_id)
        document = self.documents[advisory_id]
        return httpx.Response(200, json=document) if document is not None else httpx.Response(404)


class FakeCatalog:
    """Stands in for DatasheetClient."""

    def __init__(self):
        self.names, self.down = {}, False

    def search(self, query, limit=10):
        if self.down:
            raise DatasheetError("down")
        return [Article(query, self.names[query])] if query in self.names else [], 0


@pytest.fixture
def portal():
    return FakePortal()


@pytest.fixture
def goods():
    return FakeCatalog()


@pytest.fixture
def session(portal, tmp_path):
    """Starts a new session on the same computer."""
    def start(now=1_800_000_000.0):
        client = AdvisoryClient(transport=httpx.MockTransport(portal), sleep=lambda _: None)
        return AdvisoryIndex(client, tmp_path, clock=lambda: now)
    return start


@pytest.fixture
def ask(session, goods):
    return lambda *devices: tools.check_advisories(session(), goods, devices)


# ---------------------------------------------------------------- reading


def test_saved_form_keeps_everything():
    for advisory_id, document in DOCUMENTS.items():
        advisory = parse_advisory(advisory_id, "2026", document)
        assert Advisory.from_json(advisory_id, json.loads(json.dumps(advisory.to_json()))) == advisory


def test_repeated_remedies_are_merged():
    document = make_document("X", [("A", None, "vers:all/*"), ("B", None, "vers:all/*")],
                             [("CVE-1", 5.0, [0, 1], [fix("2", 0), fix("2", 1)])])
    [remedy] = parse_advisory("X", "2026", document).vulnerabilities[0].remedies
    assert remedy.products == {0, 1}


# ---------------------------------------------------------------- index


def test_second_session_downloads_nothing(session, portal):
    first = session().get()
    portal.status = 500  # not even the list is needed
    assert session().get().advisories == first.advisories
    assert len(portal.fetched) == len(DOCUMENTS)


def test_after_a_day_only_changes_are_downloaded(session, portal):
    now = 1_800_000_000.0
    session(now).get()
    portal.fetched.clear()
    portal.updated["SSA-000002"] = "2026-12-20T00:00:00Z"
    del portal.documents["SSA-000004"]  # withdrawn
    advisories = session(now + DAY + 1).get().advisories
    assert portal.fetched == ["SSA-000002"]
    assert advisories["SSA-000002"].updated == "2026-12-20T00:00:00Z"
    assert "SSA-000004" not in advisories


def test_interrupted_first_download_continues(session, portal, monkeypatch):
    monkeypatch.setattr("siemens_docs_mcp.advisory_index._SAVE_EVERY", 1)
    portal.fail_after = 2
    with pytest.raises(AdvisoryError, match="cannot be used right now"):
        session().get()
    portal.fail_after = None
    assert len(session().get().advisories) == len(DOCUMENTS)
    assert sorted(portal.fetched) == sorted(DOCUMENTS)  # nothing twice


def test_outage_uses_the_saved_index_and_says_so(session, portal, goods):
    now = 1_800_000_000.0
    session(now).get()
    portal.status = 503
    text = tools.check_advisories(session(now + 2 * DAY), goods, [(CPU, "2.9.7")])
    assert "may be outdated" in text
    assert "checked 2027-01-15" in text  # the date of the data, not of today
    assert "SSA-000001" in text


def test_unreadable_advisory_is_reported_and_tried_again(session, portal, goods):
    now = 1_800_000_000.0
    portal.documents["SSA-000002"] = None
    index = session(now)
    assert "not included: SSA-000002" in tools.check_advisories(index, goods, [(CPU, "2.9.7")])
    portal.documents["SSA-000002"] = DOCUMENTS["SSA-000002"]
    assert session(now + 60).get().missing == ("SSA-000002",)
    assert session(now + 2 * 60 * 60).get().missing == ()


@pytest.mark.parametrize("content", ["{", '{"format": 0}', '{"format": 1, "advisories": {"X": {}}}', "[]"])
def test_unusable_file_is_replaced(session, tmp_path, content):
    (tmp_path / FILE_NAME).write_text(content, encoding="utf-8")
    assert len(session().get().advisories) == len(DOCUMENTS)


def test_works_without_a_folder(portal):
    index = AdvisoryIndex(AdvisoryClient(transport=httpx.MockTransport(portal)), None)
    assert index.get() is index.get()


def test_files_on_other_servers_are_not_opened(portal):
    client = AdvisoryClient(transport=httpx.MockTransport(portal))
    entry = client.entries()["SSA-000001"]
    with pytest.raises(AdvisoryError, match="unexpected server"):
        client.fetch("SSA-000001", entry._replace(url="https://example.com/ssa-000001.json"))


# ---------------------------------------------------------------- one device


def test_one_device_gets_all_details(ask):
    text = ask((CPU, "2.9.7"))
    assert "3 advisories apply." in text
    assert "1 more advisory for other versions." in text  # SSA-000005
    assert "Updating to 2.9.9 resolves 1 of 3" in text
    assert text.index("SSA-000001 (9.6) Web Server Flaw") < text.index("SSA-000002 (7.5)") < text.index("SSA-000003 (5.3)")
    assert "Affected: <2.9.9\n" in text
    assert "Fix: Update to V2.9.9 or later version" in text
    assert "Fix: no fix available yet" in text
    assert "Workaround: Turn the web server off" in text
    assert "https://cert-portal.siemens.com/productcert/html/ssa-000001.html" in text


def test_status_is_read_per_vulnerability(ask):
    """Firmware 2.9.7 has CVE-4 without a fix. CVE-3 and the fix are only for versions below 2.8.1."""
    entry = ask((CPU, "2.9.7")).split("SSA-000003")[1]
    assert "found by product family" in entry
    assert "CVE-4" in entry
    assert "CVE-3" not in entry
    assert "Fix: no fix planned" in entry


@pytest.mark.parametrize("number", ["6es7515-2am02-0ab0", "6ES7 515-2AM02-0AB0", "6ES75152AM020AB0"])
def test_spellings_of_an_article_number(ask, number):
    assert "3 advisories apply." in ask((number, "2.9.7"))


def test_short_firmware_leaves_some_open(ask):
    text = ask((CPU, "V2.9"))
    assert "2 advisories apply." in text
    assert "1 advisory may apply, depending on the exact firmware version." in text


def test_without_firmware(ask):
    text = ask((CPU, None))
    assert "1 advisory applies to every firmware version." in text
    assert "3 advisories may apply, depending on the firmware version, which was not given." in text


def test_no_advisory_for_this_firmware_is_not_called_safe(ask, portal):
    portal.documents = {"SSA-000005": DOCUMENTS["SSA-000005"]}
    text = ask((CPU, "2.9.7"))
    assert "1 advisory found for this product, but none for firmware 2.9.7" in text
    assert "another way" in text


@pytest.mark.parametrize("down", [False, True])
def test_unlisted_product_is_not_called_safe(ask, goods, down):
    goods.names["6EP3436-8SB00-0AY0"] = "SITOP PSU8200 24 V/20 A"
    goods.down = down
    text = ask(("6EP3436-8SB00-0AY0", None))
    assert "No match found." in text
    assert "does not mean that it is safe" in text
    assert ("SITOP PSU8200" in text) is not down


def test_catalog_name_leads_to_the_family(ask, goods):
    goods.names["6ES7511-1AL03-0AB0"] = "SIMATIC S7-1500, CPU 1511-1 PN, central processing unit"
    assert "SSA-000003" in ask(("6ES7511-1AL03-0AB0", "2.9.7"))


def test_search_by_name(ask):
    text = ask(("unified comfort panels", "17.0.0"))
    assert "Possible matches by product name" in text
    assert "SSA-000004" in text


def test_vague_name_asks_for_more(ask, portal):
    portal.documents["SSA-000009"] = make_document(
        "Many", [(f"SIMATIC Thing {i}", None, "vers:all/*") for i in range(40)], [("CVE-9", 5.0, [0], [])])
    portal.updated["SSA-000009"] = "2026"
    assert "fits 4" in ask(("SIMATIC", None))


# ---------------------------------------------------------------- families


@pytest.mark.parametrize(("family", "product", "firmware", "expected"), [
    (FAMILY, "SIMATIC S7-1500 CPU 1511-1 PN (X)", None, True),
    (FAMILY, "SIPLUS S7-1500 CPU 1511-1 PN (X)", None, True),
    (FAMILY, "SIMATIC ET 200SP CPU 1512SP-1 PN (X)", None, True),
    (FAMILY, "SIMATIC ET 200SP Open Controller CPU 1515SP PC", None, False),
    (FAMILY, "SIMATIC ET 200SP IM 155-6 PN ST (X)", None, False),
    (FAMILY, "SIMATIC S7-1200 CPU 1214C DC/DC/DC (X)", None, False),
    ("SIMATIC S7-300 CPU family (incl. related ET200 CPUs and SIPLUS variants)",
     "SIMATIC ET 200S IM 151-8 PN/DP CPU (X)", None, True),
    ("SIMATIC S7-1200 CPU V4 family (incl. SIPLUS variants)", "SIMATIC S7-1200 CPU 1214C DC/DC/DC (X)", "4.4.0", True),
    ("SIMATIC S7-1200 CPU V3 family (incl. SIPLUS variants)", "SIMATIC S7-1200 CPU 1214C DC/DC/DC (X)", "4.4.0", False),
    ("SIMATIC S7-1200 CPU V3 family (incl. SIPLUS variants)", "SIMATIC S7-1200 CPU 1214C DC/DC/DC (X)", None, True),
    ("SIMATIC S7-400 PN/DP V7 CPU family (incl. SIPLUS variants)", "SIMATIC S7-400 CPU 414-3 PN/DP V7 (X)", None, True),
    ("SIMATIC S7-400 PN/DP V6 and below CPU family", "SIMATIC S7-400 CPU 414-3 PN/DP V7 (X)", None, False),
])
def test_which_products_belong_to_a_family(family, product, firmware, expected):
    assert _Family.parse(family).includes(product, parse_firmware(firmware) if firmware else None) is expected


# ---------------------------------------------------------------- lists and the tool


def test_list_has_one_row_per_device_worst_first(ask):
    text = ask(("Unified Comfort Panels", "17.0.0"), (CPU, "2.9.7"), (CPU, "2.9.7"), ("6EP3436-8SB00-0AY0", None))
    rows = [line for line in text.splitlines() if line.startswith("| ")][1:]
    assert rows[0] == f"| {CPU} | 2.9.7 | 3 | 0 | 9.6 | 2.9.9 resolves 1 of 3 |"
    assert rows[1].startswith("| Unified Comfort Panels | 17.0.0 | 1 | 0 | 6.1 |")
    assert "No match found" in rows[2]
    assert len(rows) == 3
    assert "does not mean safe" in text


def test_all_mistakes_in_a_list_are_reported_together(ask, portal):
    with pytest.raises(ValueError) as error:
        ask((CPU, "newest"), ("", None), (CPU, "2.9.7"))
    assert "newest" in str(error.value)
    assert "must not be empty" in str(error.value)
    assert portal.fetched == []


@pytest.mark.parametrize("count", [0, tools.MAX_DEVICES + 1])
def test_number_of_devices_is_limited(ask, count):
    with pytest.raises(ValueError, match="1 to 100"):
        ask(*[(CPU, None)] * count)


@pytest.mark.anyio
async def test_mcp_tool(catalog, session, goods, portal):
    server = build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0, advisories=True), goods, session())
    async with Client(server) as client:
        good = await client.call_tool("check_advisories", {"devices": [{"product": CPU, "firmware": "2.9.7"}]})
        bad = await client.call_tool("check_advisories", {"devices": [{"product": CPU, "firmware": "?"}]})
    assert not good.is_error
    assert "SSA-000001" in good.content[0].text
    assert bad.is_error
