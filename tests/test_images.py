"""Pictures: markers in the page text, and read_page(images=[...])."""
import base64
import struct

import httpx
import pytest
from bs4 import BeautifulSoup
from mcp import Client

from siemens_docs_mcp import tools
from siemens_docs_mcp.client import FluidtopicsClient, FluidtopicsError
from siemens_docs_mcp.images import (
    MAX_IMAGE_BYTES,
    ImageError,
    PageImage,
    load_image,
    mark_images,
)
from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server
from tests.conftest import TIA_HOST

PAGE = "tia:tia2/tia2-p1"
RESOURCE = "/api/khub/maps/tia2/resources/r1-tia2"


def png(width: int, height: int) -> bytes:
    """Just enough of a PNG for its signature and size to be read."""
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)


def embedded(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


def img(src: str, alt: str = "") -> str:
    return f'<a href="https://{TIA_HOST}/viewer/attachment/tia2/r1"><img data-ft-resource-id="r1" alt="{alt}" src="{src}"></a>'


DIAGRAM, ICON = png(439, 269), png(21, 21)


@pytest.fixture
def read(catalog, fake_tia):
    def read(html: str, **kwargs) -> str:
        fake_tia.contents[("tia2", "tia2-p1")] = html
        return tools.read_page(catalog, PAGE, **kwargs)
    return read


def test_diagram_without_alt_text_is_marked(read):
    text = read(f'<p class="Blocktitle">Pulse diagram</p><p>The figure:</p><p>{img(embedded(DIAGRAM))}</p>')
    assert text.endswith("## Pulse diagram\n\nThe figure:\n\n[image 1]\n")


def test_marker_keeps_a_caption_but_not_a_generated_id(read):
    text = read(f"<p>{img('a.png', 'Data [raw]  flow')}</p><p>{img('b.png', '179801185291-d2e6518')}</p>")
    assert "[image 1: Data (raw) flow]\n\n[image 2]\n" in text


def test_icons_are_told_apart_by_size(read):
    text = read(f"<p>Click {img(embedded(ICON))} or {img(embedded(png(107, 24)))}.</p>")
    assert "Click [icon 1] or [image 2]." in text


@pytest.mark.parametrize("html, expected", [
    ("<div class='fig'><span>Figure 1</span>{}</div>", "Figure 1\n\n[image 1]"),
    ("<ul><li>Step {}</li></ul>", "- Step [image 1]"),
    ("<table><tr><th>A</th></tr><tr><td>{}</td></tr></table>", "| [image 1] |"),
    ("<table class='safety'><tr><td>Note</td><td><p>See</p>{}</td></tr></table>", "> [image 1]"),
])
def test_marker_survives_every_container(read, html, expected):
    assert expected in read(html.format(img("d.png")))


def test_portal_decoration_and_safety_icons_are_not_marked(read):
    icon = img(embedded(ICON))
    text = read(
        f"<table class='safety'><tr><td>{icon}</td><td>Warning</td><td>Hot</td></tr></table>"
        "<p>Code<img src='/portal-asset/iconCopy' alt='Copies'></p>"
    )
    assert "> **Warning**" in text and "[i" not in text


def test_repeated_picture_keeps_its_number(read):
    text = read(f"<p>{img('a.png')}</p><p>{img('b.png')}</p><p>again {img('a.png')}</p>")
    assert "[image 1]\n\n[image 2]\n\nagain [image 1]" in text


def test_numbers_do_not_depend_on_the_section(read):
    html = f'<p class="Blocktitle">A</p><p>{img("a.png")}</p><p class="Blocktitle">B</p><p>{img("b.png")}</p>'
    assert "[image 2]" in read(html, section="B")


def test_icon_in_a_heading_does_not_break_section_matching(read):
    html = f'<p class="Blocktitle">{img(embedded(ICON))} Toolbar</p><p>text</p>'
    assert "text" in read(html, section="Toolbar")


def test_read_images_loads_embedded_and_downloaded(catalog, fake_tia, read):
    downloaded = png(1280, 720)
    fake_tia.resources[f"{RESOURCE}/content"] = downloaded
    read(f"<p>{img(embedded(DIAGRAM))}</p><p>{img(f'https://{TIA_HOST}{RESOURCE}/resized-content?v=1', 'Flow')}</p>")
    header, label2, image2, label1, image1 = tools.read_images(catalog, PAGE, [2, 1, 2])
    assert header.startswith("> Publication: STEP 7 Basic (V21)") and PAGE in header
    assert (label2, label1) == ("[image 2: Flow] (1280x720)", "[image 1] (439x269)")
    assert (image2.data, image1.data, image1.format) == (downloaded, DIAGRAM, "png")
    assert fake_tia.get_resource_calls == [f"{RESOURCE}/content"]


def test_one_failing_image_does_not_hide_the_others(catalog, fake_tia, read, monkeypatch):
    def fail(path):
        raise FluidtopicsError(404, "GET x -> HTTP 404")
    monkeypatch.setattr(fake_tia, "get_resource", fail)
    read(f"<p>{img(f'{RESOURCE}/content')}</p><p>{img(embedded(DIAGRAM))}</p>")
    parts = tools.read_images(catalog, PAGE, [1, 2])
    assert parts[1] == "[image 1] is not available: GET x -> HTTP 404"
    assert parts[3].data == DIAGRAM


@pytest.mark.parametrize("html, numbers, message", [
    (img("a.png"), [2], "No image 2 on this page; its images are numbered 1-1"),
    ("<p>x</p>", [1], "it has no images"),
    (img("a.png"), [1, 2, 3, 4, 5, 6], "at most 5"),
])
def test_read_images_rejects_bad_numbers(catalog, read, html, numbers, message):
    read(html)
    with pytest.raises(ValueError, match=message):
        tools.read_images(catalog, PAGE, numbers)


def test_read_images_takes_one_page(catalog, read):
    read(img(embedded(DIAGRAM)))
    assert tools.read_images(catalog, [PAGE], [1])[2].data == DIAGRAM
    with pytest.raises(ValueError, match="one page only"):
        tools.read_images(catalog, [PAGE, "tia:tia2/tia2-ch1"], [1])


def test_pages_of_a_batch_number_their_own_images(catalog, fake_tia, read):
    fake_tia.contents[("tia2", "tia2-ch1")] = img("a.png") + img("b.png")
    fake_tia.contents[("tia2", "tia2-p1")] = img("c.png")
    out = tools.read_page(catalog, ["tia:tia2/tia2-ch1", PAGE])
    assert (out.count("[image 1]"), out.count("[image 2]")) == (2, 1)


@pytest.mark.parametrize("src, message", [
    (f"https://evil.example{RESOURCE}/content", "outside"),
    (f"http://{TIA_HOST}{RESOURCE}/content", "outside"),
    (f"https://{TIA_HOST}@evil.example{RESOURCE}/content", "outside"),
    ("/internal/api/secret", "outside"),
    ("https://[bad", "not valid"),
    ("data:image/svg+xml,<svg/>", "cannot be decoded"),
    (embedded(b"<svg/>"), "format"),
    (embedded(DIAGRAM + b"\0" * MAX_IMAGE_BYTES), "too large"),
])
def test_load_image_refuses(fake_tia, src, message):
    with pytest.raises(ImageError, match=message):
        load_image(fake_tia, PageImage(1, src, "", False))
    assert fake_tia.get_resource_calls == []


def test_mark_images_reads_other_formats():
    gif = "data:image/gif;base64," + base64.b64encode(b"GIF89a" + struct.pack("<HH", 20, 20)).decode()
    images = mark_images(BeautifulSoup(img(gif) + img("https://[bad"), "html.parser"))
    assert [(i.number, i.is_icon) for i in images] == [(1, True), (2, False)]


def test_client_get_resource_returns_bytes():
    def handler(request):
        return httpx.Response(200, content=DIAGRAM if request.url.path.endswith("/content") else b"")
    with FluidtopicsClient(TIA_HOST, 0, transport=httpx.MockTransport(handler)) as client:
        assert client.get_resource(f"{RESOURCE}/content") == DIAGRAM


@pytest.mark.anyio
async def test_server_returns_image_content(catalog, read):
    read(f"<p>{img(embedded(DIAGRAM))}</p>")
    async with Client(build_server(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0))) as client:
        page = await client.call_tool("read_page", {"url": PAGE})
        # A section from an earlier call is harmless: numbers count through the whole page.
        pictures = await client.call_tool("read_page", {"url": PAGE, "images": [1], "section": "x"})
        empty = await client.call_tool("read_page", {"url": PAGE, "images": []})
        wrong = await client.call_tool("read_page", {"url": PAGE, "images": [7]})
    assert [c.type for c in page.content] == ["text"] and page.content == empty.content
    assert [c.type for c in pictures.content] == ["text", "text", "image"]
    assert pictures.content[2].mime_type == "image/png"
    assert base64.b64decode(pictures.content[2].data) == DIAGRAM
    assert pictures.structured_content is None
    assert wrong.is_error and "No image 7" in wrong.content[0].text
