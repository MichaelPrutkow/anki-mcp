"""Images for cards: image files, PDF figures and Graphviz drawings. They are saved in a folder the user can
open, and Anki gets a copy when a card that uses one is committed."""

import asyncio
import base64
import io
import ipaddress
import json
import os
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, cast

import httpx
from mcp.server.mcpserver import Image as McpImage
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image, ImageChops, ImageCms, ImageOps, PngImagePlugin, UnidentifiedImageError
from pydantic import Field

from anki_mcp import pdf
from anki_mcp.server import DRAFT, DRAFT_WEB, READ_ONLY, App, Ctx, app, tool
from anki_mcp.text import IMAGE_SRC, count, image_name, label_text

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".tif", ".tiff", ".bmp"}
# What a picture may be, whatever its file is called. Pillow knows more, but it hands PostScript to Ghostscript, which
# runs it as a program.
IMAGE_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "AVIF", "TIFF", "BMP", "ICO")
MAX_DOWNLOAD_BYTES = 10_000_000
MAX_DOWNLOAD_SECONDS = 120
MAX_PX = 1200
THUMBNAIL_PX = 512
PREVIEW_DAYS = 14  # pictures of the masks are only for looking at while a card is drafted
PngImagePlugin.MAX_TEXT_CHUNK = 20_000_000  # drawing programs put their whole file into a PNG, Pillow stops at 1 MB


@dataclass
class StagedImage:
    name: str
    path: Path
    width: int
    height: int
    labels: list[dict[str, Any]] = field(default_factory=list)  # words or graph nodes, for occlusion by label

    def tag(self, width: int | None = None) -> str:
        size = f' width="{width}"' if width else ""
        return f'<img src="{self.name}"{size}>'


class ImageStore:
    """Image files in a folder the user can open. Text positions for image occlusion live in a hidden subfolder,
    pictures of the masks in "previews"."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.previews = folder / "previews"
        self._labels = folder / ".labels"

    def save(
        self,
        image: Image.Image,
        name: str,
        labels: list[dict[str, Any]] | None = None,
        photo: bool = False,
        animation: tuple[bytes, str] | None = None,
    ) -> StagedImage:
        """Save under the given name. If a different image already has that name, a number is appended.

        Drawings become PNG. A photo stays JPEG: as PNG it would be many times the size in every sync. An animation is
        kept as the file it came in (its bytes and suffix), the image is its first frame.
        """
        self._labels.mkdir(parents=True, exist_ok=True)
        data, suffix = animation or ((jpeg_bytes(image), "jpg") if photo else (png_bytes(image), "png"))
        stem, n = _file_stem(name), 1
        # New names are in lower case. "Heart.png" from an earlier version keeps its name: on a Mac "heart.png" would
        # open it too, on a phone there would be no such picture.
        there = {file.name.lower(): file.name for file in self.folder.iterdir()}
        while True:
            filename = f"{stem}.{suffix}" if n == 1 else f"{stem}-{n}.{suffix}"
            filename = there.get(filename, filename)
            path = self.folder / filename
            if not path.exists() or path.read_bytes() == data:
                break
            n += 1
        path.write_bytes(data)
        label_file = self._labels / f"{filename}.json"
        if labels:
            label_file.write_text(json.dumps(labels), encoding="utf-8")
        else:
            label_file.unlink(missing_ok=True)
        return StagedImage(filename, path, image.width, image.height, labels or [])

    def save_preview(self, image: Image.Image, name: str) -> Path:
        """A picture only for the user to look at. Replaces an older one with the same name."""
        self.previews.mkdir(parents=True, exist_ok=True)
        path = self.previews / name
        path.write_bytes(png_bytes(image))
        return path

    def tidy(self) -> None:
        """Remove what nothing uses any more: old pictures of masks and of cards, and text positions of images that
        are gone."""
        too_old = time.time() - PREVIEW_DAYS * 86400
        for folder, unused in (
            (self.previews, lambda file: file.suffix in (".png", ".html") and file.stat().st_mtime < too_old),
            (self._labels, lambda file: file.suffix == ".json" and not (self.folder / file.stem).is_file()),
        ):
            try:
                for file in list(folder.iterdir()):
                    if file.is_file() and unused(file):
                        file.unlink(missing_ok=True)
            except OSError:
                pass  # no such folder yet, or not ours to change

    def get(self, name: str) -> StagedImage:
        if not self.has(name):
            raise ToolError(f"There is no image '{name}' in {self.folder}. Create it with stage_image or render_graph.")
        path = self.folder / name
        with open_image(path, name) as img:
            width, height = img.size
        label_file = self._labels / f"{name}.json"
        labels = json.loads(label_file.read_text(encoding="utf-8")) if label_file.exists() else []
        return StagedImage(name, path, width, height, labels)

    def has(self, name: str) -> bool:
        return Path(name).name == name and (self.folder / name).is_file()


def _file_stem(name: str) -> str:
    stem = Path(name).stem if Path(name).suffix.lower() in IMAGE_SUFFIXES else name
    ascii_only = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    # One case only: "Heart.png" and "heart.png" are one file on macOS and Windows, but two on a phone.
    return re.sub(r"[^a-z0-9_-]+", "-", ascii_only.lower()).strip("-")[:60] or "image"


def pictures_folder() -> Path:
    """Where the images go: "Anki MCP" in the user's pictures folder."""
    pictures = Path.home() / "Pictures"
    folder = pictures / "Anki MCP"
    old = pictures / "Anki for Claude"  # the folder's name before version 3 (October 2026); drop this in 2027
    if old.is_dir() and not folder.exists():
        old.rename(folder)
    if folder.exists() or pictures.is_dir() or sys.platform != "linux":
        return folder
    try:  # Linux names the pictures folder in the user's language (~/Bilder)
        named = subprocess.run(["xdg-user-dir", "PICTURES"], capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return folder
    localized = Path(named.stdout.strip() or pictures)
    return localized / "Anki MCP" if localized.is_dir() and localized != Path.home() else folder


def local_images(value: str) -> list[str]:
    """File names of the images in a field, without web and data URLs."""
    names = (image_name(m, 2) for m in IMAGE_SRC.finditer(value))
    return [name for name in names if name and not name.startswith(("http://", "https://", "data:"))]


def replace_images(value: str, names: dict[str, str]) -> str:
    """Give the images the names Anki stored them under."""

    def renamed(m: re.Match[str]) -> str:
        name = image_name(m, 2)
        return f'{m[1]}src="{names[name]}"' if name in names else m[0]

    return IMAGE_SRC.sub(renamed, value)


async def upload_images(a: App, names: list[str]) -> dict[str, str]:
    """Copy images from the folder into Anki's media. Returns file name -> name in Anki; failed ones are missing."""
    calls, sent = [], []
    for name in names:
        try:
            data = base64.b64encode((a.images.folder / name).read_bytes()).decode()
        except OSError:  # deleted or moved since the card was drafted
            continue
        calls.append(("storeMediaFile", {"filename": name, "data": data, "deleteExisting": False}))
        sent.append(name)
    if not calls:
        return {}
    results = await a.anki.multi(calls)
    return {name: result for name, result in zip(sent, results, strict=True) if isinstance(result, str)}


async def in_media(a: App, names: set[str]) -> set[str]:
    """Which of these image files Anki's media folder has."""
    return names & set(await a.anki.invoke("getMediaFilesNames", pattern="*")) if names else set()


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def jpeg_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88, optimize=True)
    return buffer.getvalue()


@contextmanager
def open_image(file: Path | io.BytesIO, source: str) -> Generator[Image.Image, None, None]:
    """Open a picture that comes from the user or the web. A damaged one gives an error that names its source."""
    try:
        with Image.open(file, formats=IMAGE_FORMATS) as img:
            yield img
    except UnidentifiedImageError:
        raise ToolError(f"'{source}' is not an image that can be opened ({', '.join(IMAGE_FORMATS)}).") from None
    except (OSError, ValueError, SyntaxError, IndexError, struct.error, Image.DecompressionBombError) as exc:
        raise ToolError(f"'{source}' could not be read as an image: {exc}") from None


def flatten(image: Image.Image) -> Image.Image:
    """The image as RGB, upright, and white where it was transparent (plain conversion would make that black)."""
    image = ImageOps.exif_transpose(image)  # phone photos store their rotation next to the pixels
    if image.mode.startswith("I"):  # 16 bits of grey (X-rays, microscopes), which convert() would cut off at 255
        image = image.convert("I").point(lambda grey: grey * (1 / 257)).convert("L")
    if image.mode == "F":  # measured values instead of shades: black is the lowest, white the highest
        low, high = cast(tuple[float, float], image.getextrema())
        scale = 255 / ((high - low) or 1)
        image = image.point(lambda value: value * scale - low * scale).convert("L")
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        layer = _to_srgb(image.convert("RGBA"))
        return Image.alpha_composite(Image.new("RGBA", layer.size, "white"), layer).convert("RGB")
    return _to_srgb(image).convert("RGB")


def _to_srgb(image: Image.Image) -> Image.Image:
    """The image in the colour space every viewer assumes. Phones and Macs save in a wider one (Display P3), and read
    as sRGB that looks pale."""
    icc = image.info.pop("icc_profile", None)
    if not icc:
        return image
    try:
        profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        if "sRGB" in ImageCms.getProfileDescription(profile):
            return image
        image = image.convert("RGB") if image.mode == "P" else image
        mode = "RGBA" if image.mode == "RGBA" else "RGB"
        convert = ImageCms.buildTransform(profile, ImageCms.createProfile("sRGB"), image.mode, mode)
    except (ImageCms.PyCMSError, OSError):  # a broken profile, or one for another kind of image
        return image
    converted = convert.apply(image)
    del converted.info["icc_profile"]  # of no use in the file, it is what every viewer assumes
    return converted


def downscale(image: Image.Image, max_px: int) -> Image.Image:
    if max(image.size) <= max_px:
        return image
    copy = image.copy()
    copy.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    return copy


def thumbnail(image: Image.Image) -> McpImage:
    return McpImage(data=png_bytes(downscale(image, THUMBNAIL_PX)), format="png")


def trim(image: Image.Image, margin: int = 8) -> tuple[Image.Image, pdf.Box]:
    """Cut away a uniform border (the colour of the top-left pixel). Returns what is left, and which part that is."""
    background = Image.new(image.mode, image.size, image.getpixel((0, 0)))
    w, h = image.size
    left, top, right, bottom = ImageChops.difference(image, background).getbbox() or (0, 0, w, h)
    box = max(left - margin, 0), max(top - margin, 0), min(right + margin, w), min(bottom + margin, h)
    return image.crop(box), (box[0] / w, box[1] / h, box[2] / w, box[3] / h)


def resolve_path(source: str, suffixes: set[str]) -> Path:
    """A file on the user's computer, by absolute path."""
    path = Path(source).expanduser()
    if path.suffix.lower() not in suffixes:
        raise ToolError(f"'{source}': only {', '.join(sorted(suffixes))} files can be opened.")
    if not path.is_absolute():
        raise ToolError(f"'{source}' is not an absolute path. Pass the full path of the file on the user's computer.")
    if path.is_file():
        return path
    raise ToolError(
        f"'{source}' is not on the user's computer. Pass an absolute path. Files attached to the chat are not on "
        "the user's computer: save the file there first, or ask the user where it is."
    )


async def _is_local(url: httpx.URL) -> bool:
    """Whether a link leads to this computer or into the local network."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(url.raw_host, None)
    except OSError:  # an unknown name leads nowhere
        return False
    addresses = {str(address[0]).partition("%")[0] for *_, address in found}
    return any(not ipaddress.ip_address(address).is_global for address in addresses)


async def _download(url: str) -> bytes:
    link = httpx.URL(url)

    async def stay_outside(request: httpx.Request) -> None:
        # A website must not make this computer read what only it can reach, such as Anki or the router.
        if request.url.host != link.host and await _is_local(request.url) and not await _is_local(link):
            raise ToolError(
                f"The link leads on to '{request.url.host}' in the local network, so it was not opened. "
                "Ask the user for the image file."
            )

    data = bytearray()
    hooks = {"request": [stay_outside]}  # called for every redirect
    async with (
        asyncio.timeout(MAX_DOWNLOAD_SECONDS),
        httpx.AsyncClient(timeout=20, follow_redirects=True, event_hooks=hooks) as http,
        http.stream("GET", url) as response,
    ):
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > MAX_DOWNLOAD_BYTES:  # checked while reading: the server may send without end
                raise ToolError("The image is larger than 10 MB.")
    return bytes(data)


@dataclass
class Picture:
    """A picture cut to size, how to save it, and what Claude has to know about it."""

    image: Image.Image
    labels: list[dict[str, Any]] = field(default_factory=list)
    photo: bool = False
    animation: tuple[bytes, str] | None = None
    notes: list[str] = field(default_factory=list)


async def _read(source: str) -> bytes:
    if not source.startswith(("http://", "https://")):
        path = resolve_path(source, IMAGE_SUFFIXES)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise ToolError(f"'{source}' could not be read: {exc}") from None
    try:
        return await _download(source)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
        raise ToolError(f"Could not download '{source}': {str(exc) or type(exc).__name__}") from None


def _from_image(data: bytes, source: str, box: pdf.Box | None) -> Picture:
    """A picture file, or a part of it. Without a part, only its empty border is cut off."""
    start = data[:1000].lower()
    if b"<svg" in start:
        raise ToolError(f"'{source}' is an SVG file, and only pictures made of pixels can be opened. Get it as a PNG.")
    if b"<!doctype html" in start or b"<html" in start:
        raise ToolError(f"'{source}' is a web page. Pass the link of the picture itself, which usually ends in .png.")
    with open_image(io.BytesIO(data), source) as img:
        kind = img.format or ""
        # Phones put several pictures into one JPEG (MPO). WebP is "VP8 " if it was saved like a JPEG, else "VP8L".
        photo = kind in ("JPEG", "MPO", "AVIF") or (kind == "WEBP" and re.findall(rb"VP8[ L]", data)[:1] == [b"VP8 "])
        moves = kind in ("GIF", "PNG", "WEBP") and getattr(img, "is_animated", False)
        pages = getattr(img, "n_frames", 1) if kind in ("AVIF", "TIFF") else 1
        image = flatten(img)
    notes = [f"Only the first of the {pages} pictures in this file was saved."] if pages > 1 else []
    if moves:
        if not box and len(data) <= MAX_DOWNLOAD_BYTES and max(image.size) <= MAX_PX:
            return Picture(image, animation=(data, kind.lower()), notes=["It is an animation and plays on the card."])
        notes.append(
            f"Only the first frame of this animation was saved. It is kept whole up to {MAX_PX} px and 10 MB, "
            "if no region is given."
        )
    w, h = image.size
    if box:
        left, top = min(round(box[0] * w), w - 1), min(round(box[1] * h), h - 1)
        image = image.crop((left, top, max(round(box[2] * w), left + 1), max(round(box[3] * h), top + 1)))
    else:
        image, part = trim(image)
        region = ", ".join(f"{v:.3g}" for v in part)
        if region != "0, 0, 1, 1":
            notes.append(
                f"An empty border was cut off, this is region [{region}] of the file. "
                "Pass region [0, 0, 1, 1] to keep all of it."
            )
    return Picture(downscale(image, MAX_PX), photo=photo, notes=notes)


def _from_pdf(path: Path, figure: str | None, page: int | None, box: pdf.Box | None) -> Picture:
    """A page of a PDF or a figure on it, or a part of either."""
    if figure:
        page = pdf.page_of(figure)
        left, top, right, bottom = pdf.figure_box(path, figure)
    elif page:
        left, top, right, bottom = 0, 0, 1, 1
    else:
        raise ToolError("For a PDF, pass 'figure' (an id from pdf_figures) or 'page'.")
    if box:
        w, h = right - left, bottom - top
        left, top, right, bottom = left + box[0] * w, top + box[1] * h, left + box[2] * w, top + box[3] * h
    image, labels = pdf.crop(path, page, (left, top, right, bottom))
    return Picture(downscale(image, MAX_PX), labels)


def _box(region: list[float] | None) -> pdf.Box | None:
    if region is None:
        return None
    left, top, right, bottom = region
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ToolError("region is [left, top, right, bottom] with 0 <= left < right <= 1 and 0 <= top < bottom <= 1.")
    return left, top, right, bottom


def _saved(a: App, image: StagedImage, tag: str) -> str:
    text = (
        f"Saved {image.name} ({image.width}x{image.height} px) in {a.images.folder}. Write ![]({image.name}) into "
        f"the text of a card, or {tag} into a field that is HTML."
    )
    if image.labels:
        text += f" It has {len(image.labels)} text labels, so draft_add_occlusion can place masks by label."
    return text


PHONE = (340, 320)  # px: the room a picture gets on a phone, where a card is about 340 px wide
SMALL_TEXT = 12  # px: below this, text on a phone is hard to read


def small_text(size: float, image: Image.Image, advice: str) -> list[str]:
    """What to tell Claude if text of this size, in pixels of the picture, gets too small on a phone."""
    shown = size * min(PHONE[0] / image.width, PHONE[1] / image.height, 1)
    if not size or shown >= SMALL_TEXT:
        return []
    return [f"On a phone its text is only about {shown:.0f} px tall, which is hard to read: {advice}"]


# --- Graphviz ------------------------------------------------------------------------

GRAPH_PAD = 0.06  # inches; without it, node outlines at the edge get cut off
GRAPH_DPI = 200
GRAPH_WIDTH = 1000  # px: a narrower drawing is padded to it, so that text is as large on one card as on the next
# The look that all drawings of a deck share: dark lines of one width, 15 pt text, a white ground. On a phone the
# 1000 px become about 340, and 15 pt at 200 dpi about 14 px.
GRAPH_STYLE = (
    f'graph [dpi={GRAPH_DPI}, bgcolor="white", fontname="Helvetica", fontsize=15, fontcolor="#1c1c1e"];'
    ' node [fontname="Helvetica", fontsize=15, penwidth=2.2, color="#1c1c1e", fontcolor="#1c1c1e"];'
    ' edge [fontname="Helvetica", fontsize=13, penwidth=2.2, arrowsize=0.9, color="#1c1c1e", fontcolor="#1c1c1e"];'
)
# What decides where the nodes are in the picture. Unlike the style, the source cannot change it: options of the
# command overrule what a graph says about itself.
GRAPH_FRAME = (f"-Gpad={GRAPH_PAD}", "-Gmargin=", "-Grotate=0", "-Gviewport=")
# Everything up to the brace that opens the graph. One in a comment or in the graph's name does not.
_GRAPH_START = re.compile(r'(?:(?>/\*.*?\*/|//[^\n]*|^#[^\n]*|"(?:\\.|[^"\\])*"|[^{"]))*?\{', re.DOTALL | re.MULTILINE)
# With this in its environment Graphviz takes itself for a web server and opens no file that the DOT source names.
# Looking for such attributes in the source is no way out: "im"+"age"=... means image=...
NO_FILES = {"SERVER_NAME": "anki-mcp"}
# All that Graphviz needs from the environment: where it finds its plugins and fonts.
DOT_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "XDG_CACHE_HOME", "FONTCONFIG_FILE", "FONTCONFIG_PATH", "GVBINDIR")


def dot_command() -> str | None:
    # Apps started from the macOS Dock do not have Homebrew's folders in PATH.
    return shutil.which("dot") or shutil.which("dot", path=os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin"]))


def render_dot(source: str) -> tuple[Image.Image, list[dict[str, Any]], float]:
    """Render DOT in the plugin's style. Returns the image, the node boxes as fractions of the image, and the
    height of its smallest text in pixels."""
    start = _GRAPH_START.match(source)
    if not start:
        raise ToolError("Not a DOT graph: '{' is missing.")
    dot = dot_command()
    if not dot:
        raise ToolError("Graphviz is not installed. Ask the user to install it (macOS: brew install graphviz).")

    with tempfile.TemporaryDirectory() as tmp:
        png, layout = Path(tmp, "g.png"), Path(tmp, "g.json")
        try:
            run = subprocess.run(
                [dot, *GRAPH_FRAME, "-Tpng", "-o", str(png), "-Tjson0", "-o", str(layout)],
                input=(start[0] + GRAPH_STYLE + source[start.end() :]).encode(),
                capture_output=True,
                timeout=10,
                check=False,
                env={name: os.environ[name] for name in DOT_ENV if name in os.environ} | NO_FILES,
            )
        except subprocess.TimeoutExpired:
            raise ToolError("Graphviz took longer than 10 seconds. Make the graph smaller.") from None
        errors = run.stderr.decode(errors="replace").strip()
        if "file loading is disabled" in errors:
            raise ToolError("DOT that reads files (image, shapefile, <IMG> in a label, ...) is not allowed.")
        if run.returncode != 0:
            raise ToolError("Graphviz error: " + errors)
        with Image.open(png) as img:
            image = flatten(img)  # the source may ask for a transparent background
        graph = json.loads(layout.read_text(encoding="utf-8", errors="replace"))
    boxes = _node_boxes(graph)
    written = [part for part in graph.get("objects", []) + graph.get("edges", []) if part.get("label")]
    smallest = min((float(part.get("fontsize") or 14) for part in written), default=0) * GRAPH_DPI / 72
    if image.width >= GRAPH_WIDTH:
        return image, boxes, smallest
    wide = Image.new("RGB", (GRAPH_WIDTH, image.height), "white")
    left = (GRAPH_WIDTH - image.width) // 2
    wide.paste(image, (left, 0))
    for box in boxes:
        box["left"] = (box["left"] * image.width + left) / GRAPH_WIDTH
        box["width"] *= image.width / GRAPH_WIDTH
    return wide, boxes, smallest


def _node_boxes(graph: dict[str, Any]) -> list[dict[str, Any]]:
    """The nodes of a graph (as -Tjson0 describes it) with their text and place, as fractions of the image."""
    # Positions are points from the bottom left, sizes are inches, and the padding around the drawing is not in them.
    x0, y0, x1, y1 = (float(v) / 72 for v in graph["bb"].split(","))
    width, height = x1 - x0 + 2 * GRAPH_PAD, y1 - y0 + 2 * GRAPH_PAD
    boxes = []
    for node in graph.get("objects", []):
        if "pos" not in node:  # a subgraph
            continue
        x, y = (float(v) / 72 for v in node["pos"].rstrip("!").split(",")[:2])
        w, h = float(node["width"]), float(node["height"])
        boxes.append(
            {
                "name": node["name"],
                "text": label_text(node["label"], node["name"]),
                "left": (x - x0 + GRAPH_PAD - w / 2) / width,
                "top": 1 - (y - y0 + GRAPH_PAD + h / 2) / height,
                "width": w / width,
                "height": h / height,
            }
        )
    return boxes


# --- tools ---------------------------------------------------------------------------


@tool("Save an image for a card", DRAFT_WEB)
async def stage_image(
    ctx: Ctx,
    source: Annotated[
        str, Field(description="Image or PDF on the user's computer (absolute path), or the URL of an image file")
    ],
    name: Annotated[str, Field(description="Short file name, e.g. 'mitral-valve'")],
    figure: Annotated[str | None, Field(description="PDF: figure id from pdf_figures, e.g. 'p3f1'")] = None,
    page: Annotated[int | None, Field(ge=1, description="PDF: page number, when no figure is given")] = None,
    region: Annotated[
        list[float] | None,
        Field(
            min_length=4,
            max_length=4,
            description="Part to cut out: [left, top, right, bottom] as fractions (0-1) of the page or image, or of "
            "the figure if one is given",
        ),
    ] = None,
) -> list[Any]:
    """Save an image file, a PDF figure or part of a PDF page for a card and return what to write into the card.

    The image goes into the user's images folder; Anki gets a copy with draft_commit. Look at the returned thumbnail.
    """
    a = app(ctx)
    box = _box(region)
    # In a thread: a large picture or page takes seconds, and no other call should wait for that.
    if source.lower().endswith(".pdf"):
        path = resolve_path(source, {".pdf"})
        picture = await asyncio.to_thread(_from_pdf, path, figure, page, box)
    else:
        picture = await asyncio.to_thread(_from_image, await _read(source), source, box)
    staged = a.images.save(picture.image, name, picture.labels, picture.photo, picture.animation)
    heights = [label["height"] * picture.image.height for label in picture.labels]
    advice = "cut out a smaller part, or draw it new with only what the card needs."
    small = small_text(statistics.median(heights) if heights else 0, picture.image, advice)
    return [" ".join([_saved(a, staged, staged.tag()), *picture.notes, *small]), thumbnail(picture.image)]


def _named(pages: list[int]) -> str:
    """The pages in words, such as page 3 or pages 2-5,8."""
    runs: list[list[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    spans = ",".join(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]) for run in runs)
    return f"page{'s' if len(pages) > 1 else ''} {spans}"


@tool("Find figures in a PDF", READ_ONLY)
async def pdf_figures(
    ctx: Ctx,
    path: Annotated[str, Field(description="PDF on the user's computer (absolute path)")],
    pages: Annotated[str, Field(description="Pages to search, e.g. '3' or '2-5,8' (at most 20)")] = "1",
    show_page: Annotated[
        bool, Field(description="Also return the first page as a picture, with the figures boxed and a 10% grid")
    ] = False,
) -> list[Any]:
    """List the figures (diagrams, photos, plots) on PDF pages with their ids, regions and captions."""
    pdf_path = resolve_path(path, {".pdf"})
    found = await asyncio.to_thread(pdf.find_figures, pdf_path, pages)
    where = _named(found.pages)
    if found.figures:
        lines = [f"{count(len(found.figures), 'figure')} on {where}. Pass the id to stage_image as 'figure':"]
        for f in found.figures:
            region = ", ".join(f"{v:.2f}" for v in f.box)
            lines.append(f"{f.id}: region [{region}]" + (f', caption "{f.caption}"' if f.caption else ""))
    else:
        hint = "Cut" if show_page else "Call again with show_page=true and cut"
        lines = [f"No figures found on {where}. {hint} out a region with stage_image."]
    if found.left_out:
        lines.append(
            f"Only the first {pdf.MAX_PAGES} of the {len(found.pages) + found.left_out} pages asked for were searched. "
            f"Call again for the pages after {found.pages[-1]}."
        )
    if max(int(number) for number in re.findall(r"\d+", pages)) > found.page_count:
        lines.append(f"The PDF has only {count(found.page_count, 'page')}.")
    out: list[Any] = ["\n".join(lines)]
    if show_page:
        image = await asyncio.to_thread(pdf.overview, pdf_path, found.pages[0], found.figures)
        out.append(McpImage(data=png_bytes(downscale(image, 1000)), format="png"))
    return out


@tool("Draw a graph", DRAFT)
async def render_graph(
    ctx: Ctx,
    dot: Annotated[str, Field(description="Graphviz DOT source, e.g. 'digraph { A -> B }'")],
    name: Annotated[str, Field(description="Short file name, e.g. 'dfs-tree'")],
) -> list[Any]:
    """Draw a graph, tree or automaton with Graphviz, in the one look that all drawings of a deck share: dark
    lines, text that can be read on a phone, a white ground, 1000 px wide. Returns what to write into a card.

    The image goes into the user's images folder. Colours and shapes set in the DOT source stay. Node labels can be
    hidden later with draft_add_occlusion.
    """
    a = app(ctx)
    image, labels, smallest = await asyncio.to_thread(render_dot, dot)
    staged = a.images.save(image, name, labels)
    advice = "put fewer nodes side by side (rankdir), shorten the labels, or split the drawing."
    # Rendered at 200 dpi: shown at half its pixel width it stays sharp and card-sized.
    said = [_saved(a, staged, staged.tag(staged.width // 2)), *small_text(smallest, image, advice)]
    return [" ".join(said), thumbnail(image)]
