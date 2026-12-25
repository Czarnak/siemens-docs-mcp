"""Images on a documentation page: number them in the page text and load the ones an agent asks for."""
from __future__ import annotations

import base64
import re
import struct
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from siemens_docs_mcp.client import FluidtopicsClient

ImageFormat = Literal["png", "jpeg", "gif", "webp"]

# Model APIs commonly cap one image at about 5 MB of base64 text, which is 3.75 MB of image data.
MAX_IMAGE_BYTES = 3_750_000
# Toolbar buttons and symbols on the live pages are 16-46 pixels in both directions, diagrams far larger.
_ICON_PIXELS = 48
# Exported ids such as "179801185291-d2e6518" stand where a description should be.
_GENERATED_ALT = re.compile(r"\d+-d\d+e\d+")
_RESOURCE_PATH = re.compile(r"/api/khub/maps/[^/]+/resources/[^/]+/")


class ImageError(ValueError):
    """One image cannot be returned; the message tells the agent why."""


@dataclass(frozen=True)
class PageImage:
    number: int  # 1-based; the same picture used twice on a page keeps one number
    src: str  # as on the page: a data: URI or a URL
    caption: str  # "" when the page gives no useful description
    is_icon: bool


@dataclass(frozen=True)
class ImageData:
    data: bytes
    format: ImageFormat
    size: tuple[int, int] | None  # width and height in pixels, when known


def _image_format(data: bytes) -> ImageFormat | None:
    """The format by file signature; the declared type is not always right, and models check the bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _pixel_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from a PNG or GIF header, the formats these portals use; None for anything else."""
    kind = _image_format(data)
    if kind == "png" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if kind == "gif" and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    return None


def _embedded_data(src: str) -> bytes | None:
    """The bytes of a base64 data: URI, or None when ``src`` is not one."""
    head, _, payload = src.partition(",")
    if not head.startswith("data:") or not head.endswith(";base64"):
        return None
    try:
        return base64.b64decode(payload)
    except ValueError:
        return None


def _is_icon(src: str) -> bool:
    size = _pixel_size(_embedded_data(src) or b"")
    return size is not None and max(size) <= _ICON_PIXELS


def _caption(img: Tag) -> str:
    alt = " ".join((img.get("alt") or "").split())
    if _GENERATED_ALT.fullmatch(alt):
        return ""
    return alt.replace("[", "(").replace("]", ")")  # brackets would end the marker early


def mark_images(soup: BeautifulSoup) -> list[PageImage]:
    """Replace each content image by a marker such as "[image 2: Wiring]", in place; returns the images.

    Marking the tree before conversion gives every reading mode the same numbers. Portal decoration (warning
    signs, copy buttons) has no resource id and is left alone, as are icons in safety tables, whose first
    text must stay the "Warning" label.
    """
    images: dict[str, PageImage] = {}
    for img in soup.select("img[data-ft-resource-id][src]"):
        src = img["src"]
        image = images.get(src)
        if image is None:
            image = PageImage(len(images) + 1, src, _caption(img), _is_icon(src))
        if image.is_icon and img.find_parent("table", class_="safety"):
            continue
        images[src] = image
        marker = soup.new_tag("span")
        marker.string = f"[{image_label(image)}]"
        img.replace_with(marker)
    return list(images.values())


def image_label(image: PageImage) -> str:
    kind = "icon" if image.is_icon else "image"
    return f"{kind} {image.number}: {image.caption}" if image.caption else f"{kind} {image.number}"


def load_image(client: FluidtopicsClient, image: PageImage) -> ImageData:
    """The picture itself: decoded from the page, or downloaded from the page's own host only."""
    if image.src.startswith("data:"):
        data = _embedded_data(image.src)
        if data is None:
            raise ImageError("the embedded data cannot be decoded.")
    else:
        try:
            url = urlsplit(urljoin(f"https://{client.host}/", image.src))
        except ValueError:
            raise ImageError(f"its address is not valid: {image.src}") from None
        # Page content must not make the server send requests to an address of its choice.
        if url.scheme != "https" or url.netloc.lower() != client.host or not _RESOURCE_PATH.match(url.path):
            raise ImageError(f"it is stored outside this documentation host: {image.src}")
        # Some pages embed a scaled-down copy; /content is the original.
        data = client.get_resource(url.path.replace("/resized-content", "/content"))
    kind = _image_format(data)
    if kind is None:
        raise ImageError("its format is not PNG, JPEG, GIF or WebP.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError(f"it is too large ({len(data):,} bytes, limit {MAX_IMAGE_BYTES:,}).")
    return ImageData(data, kind, _pixel_size(data))
