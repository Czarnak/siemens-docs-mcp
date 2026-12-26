"""Product datasheets: the client for Siemens' public server, the text an agent gets, and PDF-only products."""
import json

import httpx
import pytest
from mcp import Client

from siemens_docs_mcp import tools
from siemens_docs_mcp.datasheet_text import page_lines, pdf_text
from siemens_docs_mcp.datasheets import DatasheetClient, DatasheetError
from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server

PDF_URL = "https://mall.industry.siemens.com/teddatasheet/?format=PDF&mlfbs=X"


def make_sheet(**changes) -> dict:
    return {
        "articleNumber": "6ES7131-6BF01-0BA0",
        "shortDescription": "DI 8x 24V DC",
        "sections": [
            {"name": "Supply voltage", "properties": [{"name": "Rated value (DC)", "path": [], "value": "24 V"}]},
            {"name": "Digital inputs", "properties": [
                {"name": 'for signal "0"', "path": ["Input voltage"], "value": "-30 to +5 V"},
                {"name": 'for signal "1"', "path": ["Input voltage"], "value": "+11 to +30V"},
                {"name": "— min.", "path": ["Input delay", "for standard inputs"], "value": "0.05 ms"},
            ]},
        ],
        "availableSections": ["Supply voltage", "Digital inputs"],
        "certificates": [{"category": "Hazardous locations", "name": "ATEX"},
                         {"category": "Hazardous locations", "name": "IECEx"}],
        "lastModified": "3/10/2026",
        "datasheetPdfUrl": PDF_URL,
        "productUrl": "https://sieportal.siemens.com/x",
        **changes,
    }


PDF_ONLY = {"sections": [], "availableSections": [], "certificates": [], "lastModified": None}


class FakeSiemens:
    """Answers like mcp.siemens.com; set an attribute to None for "not found"."""

    def __init__(self):
        self.sheet: dict | None = make_sheet()
        self.known_sheet: dict | None = None  # for the known product only, instead of ``sheet``
        self.articles: list[dict] = []
        self.pdf = httpx.Response(200, content=b"not a pdf")
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            return self.pdf
        if request.url.path == "/tools/siemens_search":
            return httpx.Response(200, json={"success": True, "data": {
                "articles": self.articles, "total_results": {"articles": len(self.articles) * 5}}})
        if self.known_sheet and json.loads(request.content)["articleNumber"] == "6ES7131-6BF01-0BA0":
            return httpx.Response(200, json={"success": True, "data": self.known_sheet})
        if self.sheet is None:
            return httpx.Response(422, json={"success": False, "message": "Error"})
        return httpx.Response(200, json={"success": True, "data": self.sheet})

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


@pytest.fixture
def siemens():
    return FakeSiemens()


@pytest.fixture
def client(siemens):
    return DatasheetClient(transport=httpx.MockTransport(siemens), sleep=lambda s: None)


def test_values_are_grouped_under_sections_and_sub_headings(client):
    out = tools.read_datasheet(client, "6ES7131-6BF01-0BA0")
    assert out == f"""\
> Product: 6ES7131-6BF01-0BA0 — DI 8x 24V DC
> Datasheet updated: 2026-03-10
> Source: {PDF_URL}

## Supply voltage
- Rated value (DC): 24 V

## Digital inputs
- Input voltage
  - for signal "0": -30 to +5 V
  - for signal "1": +11 to +30V
- Input delay
  - for standard inputs
    - min.: 0.05 ms

## Certificates
- Hazardous locations: ATEX, IECEx"""


@pytest.mark.parametrize("product,sent", [
    ("6ES7131-6BF01-0BA0", "6ES7131-6BF01-0BA0"),
    (" 6es7 131-6bf01-0ba0 ", "6ES7131-6BF01-0BA0"),  # as printed on the device
    ("7MC8005-3CE10-2HG0-Z C11+G12", "7MC8005-3CE10-2HG0-Z C11+G12"),
    ("3RV2021", "3RV2021"),
])
def test_article_numbers_go_to_the_datasheet(client, siemens, product, sent):
    tools.read_datasheet(client, product)
    assert siemens.requests[0].url == "https://mcp.siemens.com/tools/siemens_product_datasheet"
    assert siemens.body()["articleNumber"] == sent


@pytest.mark.parametrize("product", ["24 V power supply 10 A", "CPU 1511-1 PN", "1FK7 servo motor"])
def test_descriptions_go_to_the_article_search(client, siemens, product):
    siemens.articles = [{"article_number": "6EP1334-2BA20", "description": "SITOP PSU100S"}]
    out = tools.read_datasheet(client, product)
    assert siemens.body() == {"query": product, "scope": "articles", "maxResults": 10}
    assert "- 6EP1334-2BA20: SITOP PSU100S" in out and "Showing 1 of 5" in out


def test_unknown_number_offers_similar_articles(client, siemens):
    siemens.sheet = None
    siemens.articles = [{"article_number": "6ES7131-6BF01-0BA0", "description": "DI 8x"}]
    out = tools.read_datasheet(client, "6ES7131-6BF01")
    assert out.startswith('Siemens has no datasheet or catalog entry for "6ES7131-6BF01".')
    assert "6ES7131-6BF01-0BA0" in out


def test_nothing_found_is_an_error(client, siemens):
    siemens.sheet = None
    with pytest.raises(ValueError, match="6ES7999"):
        tools.read_datasheet(client, "6ES7999-9ZZ99-9ZZ9")
    with pytest.raises(ValueError, match="empty"):
        tools.read_datasheet(client, "  ")


def test_section_and_language_are_passed_on(client, siemens):
    out = tools.read_datasheet(client, "6ES7131-6BF01-0BA0", "supply", "de-DE")
    assert siemens.body() == {"articleNumber": "6ES7131-6BF01-0BA0", "language": "de", "section": "supply"}
    assert "Certificates" not in out  # not asked for
    assert "3/10/2026" in out  # only the English order of day and month is known
    tools.read_datasheet(client, "6ES7131-6BF01-0BA0", locale="pl-PL")
    assert siemens.body(1)["language"] == "en"


def test_unknown_section_lists_the_real_ones(client, siemens):
    siemens.sheet = make_sheet(sections=[])
    out = tools.read_datasheet(client, "6ES7131-6BF01-0BA0", "foo")
    assert 'No section matches "foo". Sections: Supply voltage; Digital inputs' in out


def test_long_datasheet_stops_between_sections(client, siemens, monkeypatch):
    monkeypatch.setattr(tools, "MAX_DATASHEET_CHARS", 60)
    out = tools.read_datasheet(client, "6ES7131-6BF01-0BA0")
    assert "## Supply voltage" in out and "## Digital inputs" not in out
    assert out.endswith("[more sections, call again with `section` set to part of a name: Digital inputs]")


def test_ordering_options_are_not_silently_ignored(client, siemens):
    siemens.sheet = make_sheet(orderingOptions=["C11", "G12"])
    assert "without the options C11, G12" in tools.read_datasheet(client, "6ES7131-6BF01-0BA0-Z C11+G12")


def test_catalog_entry_without_datasheet(client, siemens):
    siemens.sheet, siemens.known_sheet = make_sheet(**PDF_ONLY, datasheetPdfUrl=None), make_sheet()
    out = tools.read_datasheet(client, "7MF0340-1GL01-5AF2")
    assert "https://sieportal.siemens.com/x" in out and "no technical data" in out and "data for other products" in out


def test_outage_is_not_reported_as_missing_data(client, siemens):
    """During a fault, Siemens answers for every product as if it had no datasheet (seen on 2026-12-26)."""
    siemens.sheet = make_sheet(**PDF_ONLY, datasheetPdfUrl=None, articleNumber="7MF0340-1GL01-5AF2")
    with pytest.raises(DatasheetError, match="seems to be down.*unknown whether") as e:
        tools.read_datasheet(client, "7MF0340-1GL01-5AF2")
    assert "7MF0340-1GL01-5AF2" in str(e.value) and "https://sieportal.siemens.com/x" in str(e.value)


def test_products_with_data_need_no_second_request(client, siemens):
    tools.read_datasheet(client, "6ES7131-6BF01-0BA0")
    assert len(siemens.requests) == 1


@pytest.mark.parametrize("pdf", [httpx.Response(404), httpx.Response(200, content=b"not a pdf")])
def test_unreadable_pdf_still_gives_the_link(client, siemens, pdf):
    siemens.sheet, siemens.pdf = make_sheet(**PDF_ONLY), pdf
    out = tools.read_datasheet(client, "1LE1001-0EB02-2AA4")
    assert PDF_URL in out and "could not be read" in out


def test_pdf_text_replaces_missing_values(client, siemens, monkeypatch):
    siemens.sheet = make_sheet(**PDF_ONLY)
    monkeypatch.setattr(tools, "pdf_text", lambda data: data.decode())
    out = tools.read_datasheet(client, "6SL3210-1KE11-8AF2", "weight")
    assert out.endswith("not a pdf") and "`section` does not apply" in out
    assert str(siemens.requests[-1].url) == PDF_URL  # unchanged


@pytest.mark.parametrize("url", ["http://mall.industry.siemens.com/x", "https://siemens.com.example.org/x"])
def test_only_siemens_links_are_downloaded(client, siemens, url):
    with pytest.raises(DatasheetError):
        client.get_pdf(url)
    assert siemens.requests == []


def test_busy_server_is_asked_again():
    answers = [httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json={"data": make_sheet()})]
    sleeps = []
    client = DatasheetClient(transport=httpx.MockTransport(lambda r: answers.pop(0)), sleep=sleeps.append)
    assert client.get("6ES7131-6BF01-0BA0").description == "DI 8x 24V DC"
    assert sleeps == [1.0]


@pytest.mark.parametrize("response", [httpx.Response(503), httpx.Response(200, text="<html>"), httpx.Response(200, json=[])])
def test_server_trouble_is_a_clear_error(response):
    client = DatasheetClient(transport=httpx.MockTransport(lambda r: response), sleep=lambda s: None)
    with pytest.raises(DatasheetError, match="Siemens product server cannot be used right now"):
        client.get("6ES7131-6BF01-0BA0")


@pytest.mark.anyio
async def test_mcp_tool(catalog, client, siemens):
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0), client)) as mcp:
        good = await mcp.call_tool("read_datasheet", {"product": "6ES7131-6BF01-0BA0"})
        siemens.sheet = None
        bad = await mcp.call_tool("read_datasheet", {"product": "6ES7999-9ZZ99-9ZZ9"})
    assert not good.is_error and "Rated value (DC): 24 V" in good.content[0].text
    assert bad.is_error and "6ES7999-9ZZ99-9ZZ9" in bad.content[0].text


# --- PDF layout -----------------------------------------------------------------------------------

def _page(*rows: tuple[str, str, str, str]) -> str:
    """Layout text of a two-column page: name and value on the left, name and value on the right."""
    return "\n".join(f"  {a:<28}{b:<30}{c:<30}{d}".rstrip() for a, b, c, d in rows)


def test_columns_are_read_one_after_the_other():
    page = _page(
        ("Client order no. :", "", "Item no. :", "       Figure similar"),
        ("", "", "", ""),
        ("Voltage", "24 V", "Width", "73 mm"),
        ("Current", "2 A", "Height", "173 mm"),
        ("Power", "48 W", "Depth", "160 mm"),
        ("Subject to change.", "", "Page 1 of 1", ""),
    )
    assert [line.strip() for line in page_lines(page)] == [
        "Voltage | 24 V", "Current | 2 A", "Power | 48 W", "Width | 73 mm", "Height | 173 mm", "Depth | 160 mm",
    ]


def test_value_lines_stay_with_their_name():
    page = "               Connections\nVersion                       Plug-in\n                              terminals\n\n                              1.0 mm²\nMotor side                    (AWG 18)\n\nVersion                       Screw\n                              2.5 mm²\nLine side                     (AWG 14)"
    assert list(page_lines(page)) == [
        "\n## Connections", "Version | Plug-in terminals", "Motor side | 1.0 mm² (AWG 18)", "Version | Screw",
        "Line side | 2.5 mm² (AWG 14)",
    ]


def test_pdf_text_rejects_other_files():
    with pytest.raises(ValueError, match="cannot be read"):
        pdf_text(b"<html>")
