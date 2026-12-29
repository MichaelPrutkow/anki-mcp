"""PDFs, pictures, graphs and YouTube links, as the tools that read them meet them."""

import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
import pypdfium2.raw as pdfium
import pytest
from fake_anki import FakeAnki
from helpers import HEART, call, fails, make_pdf, write
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image, ImageChops, ImageCms, ImageStat
from PIL.PngImagePlugin import PngInfo
from youtube_transcript_api import IpBlocked, VideoUnavailable, YouTubeDataUnparsable, YouTubeTranscriptApi

from anki_mcp import images, occlusion, pdf, youtube
from anki_mcp.youtube import video_id

pytestmark = pytest.mark.anyio
needs_graphviz = pytest.mark.skipif(not images.dot_command(), reason="needs Graphviz")

IMAGES = Path("Pictures/Anki MCP")
RED, BLACK = (255, 0, 0), (0, 0, 0)


async def text_of(client: Client, tool: str, **args: Any) -> tuple[bool, str]:
    result = await client.call_tool(tool, args)
    return result.is_error, "\n".join(c.text for c in result.content if c.type == "text")


def place_of(image: Image.Image, colour: tuple[int, int, int]) -> tuple[float, float, float, float]:
    """The box around everything in this colour, as fractions of the image."""
    distance = ImageChops.difference(image, Image.new("RGB", image.size, colour)).convert("L")
    box = distance.point([255] * 40 + [0] * 216).getbbox()
    assert box
    return box[0] / image.width, box[1] / image.height, box[2] / image.width, box[3] / image.height


# --- PDFs ----------------------------------------------------------------------------


@pytest.mark.parametrize("mediabox", ["0 0 400 500", "100 100 500 600"])
def test_figures_are_found_and_cut_out_wherever_the_page_has_its_corner(tmp_path: Path, mediabox: str) -> None:
    # Pages cut out of a larger sheet keep their place on it: their corner is not (0, 0).
    path = make_pdf(tmp_path / "slides.pdf", mediabox)
    found = pdf.find_figures(path, "1")
    [figure] = found.figures
    assert found.pages == [1] and found.left_out == 0
    assert all(0 <= value <= 1 for value in figure.box)
    image, labels = pdf.crop(path, 1, figure.box)
    assert [label["text"] for label in labels] == ["Herz", "Aorta"]
    assert all(0 <= label["left"] <= 1 and 0 <= label["top"] <= 1 for label in labels)
    assert image.width > image.height  # the box is wider than tall
    pdf.overview(path, 1, [figure])


async def test_pdf_figures_says_which_pages_it_left_out(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "long.pdf", pages=23)
    failed, text = await text_of(client, "pdf_figures", path=str(path), pages="1-40")
    assert not failed and "20 figures on pages 1-20." in text
    assert "Only the first 20 of the 23 pages asked for were searched. Call again for the pages after 20." in text
    failed, text = await text_of(client, "pdf_figures", path=str(path), pages="21-23")
    assert not failed and "3 figures on pages 21-23." in text and "Only the first" not in text


async def test_a_file_that_is_no_pdf_gets_a_clear_error(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    (tmp_path / "broken.pdf").write_bytes(b"this is not a PDF")
    failed, text = await text_of(client, "pdf_figures", path=str(tmp_path / "broken.pdf"))
    assert failed and "broken.pdf could not be read as a PDF" in text
    # damage in a single page shows only when that page is read
    path = make_pdf(tmp_path / "damaged.pdf", mediabox="0 0 null 500")
    failed, text = await text_of(client, "pdf_figures", path=str(path))
    assert failed and "damaged.pdf could not be read as a PDF" in text


@pytest.mark.parametrize("entries", ["/CropBox [100 150 300 400]", "/CropBox [100 150 300 400] /Rotate 90"])
def test_regions_count_from_the_part_of_a_page_that_is_shown(tmp_path: Path, entries: str) -> None:
    content = b"1 0 0 rg 150 200 100 80 re f 0 0 0 rg " + write("Herz", 160, 230, 14)
    path = make_pdf(tmp_path / "slides.pdf", content=content, entries=entries)
    [figure] = pdf.find_figures(path, "1").figures
    assert place_of(pdf.overview(path, 1, []), RED) == pytest.approx(figure.box, abs=0.01)
    image, [word] = pdf.crop(path, 1, figure.box)
    assert place_of(image, RED) == pytest.approx((0, 0, 1, 1), abs=0.01)
    left, top, right, bottom = place_of(image, BLACK)
    assert word["text"] == "Herz"
    assert word["left"] <= (left + right) / 2 <= word["left"] + word["width"]
    assert word["top"] <= (top + bottom) / 2 <= word["top"] + word["height"]


def test_a_region_up_to_the_edge_is_never_outside_the_page(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "slides.pdf", "41.3 50.3 636.7 594.7")
    image, _ = pdf.crop(path, 1, (0.5, 0.5, 1, 1))
    assert image.width == pytest.approx(827, abs=1)


def test_drawings_past_the_edge_of_the_page_are_cut_off_there(tmp_path: Path) -> None:
    content = HEART + b"450 300 100 100 re f 350 50 200 100 re f 420 20 90 90 re f"
    path = make_pdf(tmp_path / "slides.pdf", content=content)
    boxes = [figure.box for figure in pdf.find_figures(path, "1").figures]
    assert boxes == [pytest.approx((0.375, 0.44, 0.625, 0.6)), pytest.approx((0.875, 0.7, 1, 0.9))]
    pdf.overview(path, 1, pdf.find_figures(path, "1").figures)


def test_a_page_with_thousands_of_shapes_loses_none(tmp_path: Path) -> None:
    cells = b"".join(b"%d %d 3 3 re f " % (100 + 3 * i, 250 + 3 * j) for i in range(60) for j in range(60))
    curve = b"100 100 m " + b"".join(b"%d %d l " % (100 + i, 100 + i % 40) for i in range(181)) + b"S"
    path = make_pdf(tmp_path / "heatmap.pdf", content=cells + curve)
    heatmap, plot = pdf.find_figures(path, "1").figures
    assert heatmap.box == pytest.approx((0.25, 0.14, 0.7, 0.5))
    assert plot.box == pytest.approx((0.25, 0.722, 0.7, 0.8))


# Above the figures, the second caption is closer to the first figure than to its own.
@pytest.mark.parametrize("captions", [(335, 215), (438, 340)], ids=["below", "above"])
def test_every_figure_gets_its_own_caption(tmp_path: Path, captions: tuple[int, int]) -> None:
    names = ["Abb. 1: Vorhof", "Abb. 2: Kammer"]
    content = b"100 350 200 80 re S 100 230 200 90 re S "
    content += b"".join(write(name, 100, y) for name, y in zip(names, captions, strict=True))
    figures = pdf.find_figures(make_pdf(tmp_path / "slides.pdf", content=content), "1").figures
    assert [figure.caption for figure in figures] == names


def test_a_plot_comes_with_its_axes_but_without_the_text_around_it(tmp_path: Path) -> None:
    prose = "Die Kammer zieht sich zusammen und treibt das Blut in die Aorta"
    content = b"".join(write(prose, 50, y) for y in (330, 318, 306, 128, 116))
    for x, name in ((70, "Zeit"), (240, "Weg")):
        content += b"%d 200 120 100 re S %d 210 m %d 290 l S " % (x, x, x + 120)
        content += write("0", x, 188, 8) + write("50", x + 100, 188, 8) + write("9", x - 10, 285, 8)
        content += write(name, x + 50, 174) + write(f"Abb. {x}: {name}", x, 152)
    path = make_pdf(tmp_path / "paper.pdf", content=content)
    figures = pdf.find_figures(path, "1").figures
    words = [sorted(word["text"] for word in pdf.crop(path, 1, figure.box)[1]) for figure in figures]
    assert words == [["0", "50", "9", "Zeit"], ["0", "50", "9", "Weg"]]
    assert [figure.caption for figure in figures] == ["Abb. 70: Zeit", "Abb. 240: Weg"]


def names_in_figures(tmp_path: Path, content: bytes) -> list[str]:
    """What can be read in each figure of a page."""
    path = make_pdf(tmp_path / "slide.pdf", content=content)
    figures = pdf.find_figures(path, "1").figures
    return [" ".join(word["text"] for word in pdf.crop(path, 1, figure.box)[1]) for figure in figures]


PICTURE = b"0.2 0.6 0.3 rg 100 200 200 120 re f 0 0 0 rg "  # a filled box, like a photo


def test_a_heading_or_a_question_beside_a_picture_is_not_a_part_of_it(tmp_path: Path) -> None:
    around = write("Aufbau des Herzens", 130, 326, 14) + write("Was zeigt das Bild?", 110, 186)
    assert names_in_figures(tmp_path, PICTURE + around + write("Hier: Vene", 304, 250)) == [""]
    # but what a line leads to is, and what stands in it
    lines = b"300 260 m 320 260 l S 100 300 m 90 330 l S "
    names = write("Aorta", 324, 257) + write("Vena cava", 60, 334) + write("Kammer", 180, 250)
    [text] = names_in_figures(tmp_path, PICTURE + lines + names + write("Was zeigt das Bild?", 110, 186))
    assert sorted(text.split()) == ["Aorta", "Kammer", "Vena", "cava"]


def test_names_beside_a_drawing_belong_to_it_but_a_remark_or_a_list_does_not(tmp_path: Path) -> None:
    names = write("krank", 130, 188) + write("gesund", 230, 188)
    names += write("Test positiv", 44, 290) + write("Test negativ", 42, 230)
    [text] = names_in_figures(tmp_path, PICTURE + names + write("Neun von zehn stimmen", 140, 172))
    assert sorted(text.split()) == ["Test", "Test", "gesund", "krank", "negativ", "positiv"]
    lines = write("Miete steigt", 304, 270) + write("Sparen sinkt", 304, 256) + write("Rest gleich", 304, 242)
    assert names_in_figures(tmp_path, PICTURE + lines) == [""]


def test_a_chart_comes_with_all_its_names_but_without_the_claim_below(tmp_path: Path) -> None:
    chart = b"100 200 200 1 re f 120 200 40 90 re f 220 200 40 50 re f 100 200 m 100 300 l S "
    chart += b"".join(write(str(20 * i), 86, 198 + 30 * i, 8) for i in range(4))
    chart += write("Berlin", 126, 187) + write("Hamburg", 218, 187)
    chart += b"BT /F1 9 Tf 0 1 -1 0 82 220 Tm (Einwohner) Tj ET "
    around = write("Das misst man jedes Jahr neu", 60, 306) + write("Berlin liegt vorne", 160, 172)
    [text] = names_in_figures(tmp_path, chart + around)
    assert sorted(text.split()) == ["0", "20", "40", "60", "Berlin", "Einwohner", "Hamburg"]
    # below numbers, such a text is the name of the axis
    years = chart.replace(b"(Berlin)", b"(2025)").replace(b"(Hamburg)", b"(2026)")
    [text] = names_in_figures(tmp_path, years + write("Jahr", 190, 172) + write("Einwohner je Jahr", 160, 306))
    assert sorted(text.split()) == [
        "0",
        "20",
        "2025",
        "2026",
        "40",
        "60",
        "Einwohner",
        "Einwohner",
        "Jahr",
        "Jahr",
        "je",
    ]


def test_the_box_of_a_letter_is_where_the_letter_is() -> None:
    # The text stands on a line 400 points below the top of the page. The fonts of matplotlib claim to reach 4.6 below.
    for below, bottom in ((2.1, 402.1), (4.6, 402.2), (0, 402.2), (-3.3, 396.7)):
        box = {"x0": 50, "x1": 56, "y0": 100 - below, "top": 390 + below, "bottom": 400 + below}
        placed = pdf._placed({**box, "upright": True, "matrix": (1, 0, 0, 1, 50, 100), "height": 10, "width": 6})
        assert (placed["top"], placed["bottom"]) == pytest.approx((bottom - 10, bottom)), below
    for way in (1, -1):  # upwards, downwards
        box = {"x0": 54.6, "x1": 64.6} if way == 1 else {"x0": 55.4, "x1": 65.4}
        placed = pdf._placed({**box, "upright": False, "matrix": (0, way, -way, 0, 60, 100), "height": 6, "width": 10})
        assert placed["x1"] == pytest.approx(62.2 if way == 1 else 67.8)


def test_a_figure_takes_in_its_arcs_and_their_names(tmp_path: Path) -> None:
    states = b"100 200 40 30 re S 260 200 40 30 re S 100 200 m 100 200 l S "
    arc = b"120 230 m 160 300 240 300 280 230 c S "  # its middle is higher than its ends by 52 points
    [figure] = pdf.find_figures(make_pdf(tmp_path / "arc.pdf", content=states + arc), "1").figures
    assert figure.box == pytest.approx((0.25, 1 - 282.5 / 500, 0.75, 0.6), abs=0.01)
    assert names_in_figures(tmp_path, states + arc + write("dispatch", 180, 286)) == ["dispatch"]


@pytest.mark.parametrize(
    "template",
    [
        b"0 460 400 40 re f 0 0 400 20 re f ",  # a bar at the top and one at the bottom
        b"0 0 20 500 re f 0 440 m 400 440 l S ",  # one at the side that meets the line under the title
        b"5 5 m 395 5 l S 395 5 m 395 495 l S 395 495 m 5 495 l S 5 495 m 5 5 l S ",  # a frame of lines
    ],
)
def test_what_is_on_every_slide_is_no_figure(tmp_path: Path, template: bytes) -> None:
    path = make_pdf(tmp_path / "slide.pdf", content=template + PICTURE)
    assert [figure.box for figure in pdf.find_figures(path, "1").figures] == [pytest.approx((0.25, 0.36, 0.75, 0.6))]


def test_names_that_run_upwards_can_be_read(tmp_path: Path) -> None:
    content = b"100 200 m 100 320 l S 100 200 m 280 200 l S " + write("0", 92, 188, 8) + write("9", 90, 312, 8)
    content += b"BT /F1 9 Tf 0 1 -1 0 86 230 Tm (Auslenkung in cm) Tj ET "
    path = make_pdf(tmp_path / "plot.pdf", content=content)
    [figure] = pdf.find_figures(path, "1").figures
    labels = pdf.crop(path, 1, figure.box)[1]
    assert [word["text"] for [*place] in occlusion.find_labels(labels, "Auslenkung in cm") for word in place] == [
        "Auslenkung",
        "in",
        "cm",
    ]


def test_figures_side_by_side_share_a_caption_and_one_behind_a_tab_is_whole(tmp_path: Path) -> None:
    content = (
        b"60 250 120 80 re S 220 250 120 80 re S " + write("Abb. 3:", 120, 230) + write("Vorher und nachher", 180, 230)
    )
    figures = pdf.find_figures(make_pdf(tmp_path / "pair.pdf", content=content), "1").figures
    assert [figure.caption for figure in figures] == ["Abb. 3: Vorher und nachher"] * 2


def test_a_huge_page_is_never_drawn_at_full_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A mind map can take over a gigabyte at 200 dpi.
    create, sizes = pdfium.FPDFBitmap_CreateEx, []
    monkeypatch.setattr(pdfium, "FPDFBitmap_CreateEx", lambda *args: sizes.append(args[:2]) or create(*args))
    path = make_pdf(tmp_path / "mindmap.pdf", "0 0 4000 3000")
    assert pdf.crop(path, 1, (0.4, 0.4, 0.5, 0.5))[0].size == (1111, 833)
    pdf.crop(path, 1, (0, 0, 1, 1))
    assert sizes == [(1111, 833), (4000, 3000)]


def test_only_one_thread_at_a_time_works_with_pdfium(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two of them bring the whole server down.
    path, inside, together = make_pdf(tmp_path / "slides.pdf"), threading.Lock(), []

    def watched(function: Any) -> Any:
        def run(*args: Any) -> Any:
            if not inside.acquire(blocking=False):
                together.append(function)
                inside.acquire()
            try:
                time.sleep(0.002)
                return function(*args)
            finally:
                inside.release()

        return run

    for name in ("FPDF_LoadPage", "FPDF_RenderPageBitmap", "FPDF_ClosePage", "FPDF_CloseDocument"):
        monkeypatch.setattr(pdfium, name, watched(getattr(pdfium, name)))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: pdf.crop(path, 1, (0, 0, 1, 1)), range(8)))
    assert together == []


def test_an_open_page_range_goes_to_the_end() -> None:
    assert pdf.parse_pages("3-", 6) == [3, 4, 5, 6]
    assert pdf.parse_pages("1,5-", 6) == [1, 5, 6]
    with pytest.raises(ToolError, match="'-3' is not a page list"):
        pdf.parse_pages("-3", 6)


async def test_pdf_figures_names_the_pages_it_searched(client: Client, tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "text.pdf", pages=6, content=write("Herz", 50, 50))
    text = await call(client, "pdf_figures", path=str(path), pages="5-9")
    assert "No figures found on pages 5-6." in text and "The PDF has only 6 pages." in text
    text = await call(client, "pdf_figures", path=str(path), pages="4, 1-2")
    assert "No figures found on pages 1-2,4. Call again with show_page=true and cut" in text
    text = await call(client, "pdf_figures", path=str(path), pages="4", show_page=True)
    assert text == "No figures found on page 4. Cut out a region with stage_image."


async def test_a_region_with_a_figure_is_a_part_of_the_figure(client: Client, tmp_path: Path) -> None:
    path = str(make_pdf(tmp_path / "slides.pdf"))
    await call(client, "stage_image", source=path, name="ganz", figure="p1f1")
    await call(client, "stage_image", source=path, name="links", figure="p1f1", region=[0, 0, 0.5, 1])
    with Image.open(tmp_path / IMAGES / "ganz.png") as whole, Image.open(tmp_path / IMAGES / "links.png") as half:
        assert half.height == whole.height and half.width == pytest.approx(whole.width / 2, abs=1)
        assert max(ImageStat.Stat(ImageChops.difference(half, whole.crop((0, 0, *half.size)))).mean) < 5


# --- Labels --------------------------------------------------------------------------


def words_on_a_page(tmp_path: Path, *lines: tuple[str, float, float]) -> list[dict[str, Any]]:
    content = b"".join(write(text, x, y, 14) for text, x, y in lines)
    return pdf.crop(make_pdf(tmp_path / "labels.pdf", content=content), 1, (0, 0, 1, 1))[1]


def covered(labels: list[dict[str, Any]], place: list[dict[str, Any]]) -> list[str]:
    """The labels whose middle is under the mask on a place."""
    mask = occlusion.mask_on(place)
    return [
        label["text"]
        for label in labels
        if mask.left < label["left"] + label["width"] / 2 < mask.left + mask.width
        and mask.top < label["top"] + label["height"] / 2 < mask.top + mask.height
    ]


def test_signs_tell_labels_apart(tmp_path: Path) -> None:
    labels = words_on_a_page(tmp_path, ("Eingabe + -1 1 C++ C q0* q0 !A A", 40, 300))
    for i, label in enumerate(labels):
        [place] = occlusion.find_labels(labels, label["text"])
        assert covered(labels, place) == [label["text"]], i
    for missing in ("*", "x", "", " ", "$", "c", "a", "Ein"):
        assert occlusion.find_labels(labels, missing) == []
    # case, spaces and signs only count as long as something fits them
    assert occlusion.find_labels(labels, " eingabe") == occlusion.find_labels(labels, "Eingabe")
    assert occlusion.find_labels(labels, "(Eingabe)") == occlusion.find_labels(labels, "Eingabe")


def test_labels_of_two_lines_side_by_side_are_told_apart(tmp_path: Path) -> None:
    lines = [("rechter", 40, 300), ("linker", 100, 300), ("Vorhof", 40, 284), ("Vorhof", 100, 284)]
    labels = words_on_a_page(tmp_path, *lines, ("rechte", 40, 100), ("Kammer", 40, 84))
    for text in ("rechter Vorhof", "linker Vorhof", "rechte Kammer"):
        [place] = occlusion.find_labels(labels, text)
        assert covered(labels, place) == text.split()
    assert occlusion.find_labels(labels, "linker Kammer") == []


def test_a_text_is_found_everywhere_it_stands(tmp_path: Path) -> None:
    lines = ("linke Kammer", 40, 300), ("Kammer", 200, 300), ("die linke Kammer", 40, 100)
    labels = words_on_a_page(tmp_path, *lines)
    places = occlusion.find_labels(labels, "linke Kammer")
    assert [covered(labels, place) for place in places] == [["linke", "Kammer"]] * 2
    assert places[0][0]["top"] < places[1][0]["top"]
    # first where the word stands alone
    alone, *others = occlusion.find_labels(labels, "kammer")
    assert alone[0]["left"] > others[0][0]["left"] and len(others) == 2


def test_formulas_are_found_as_they_are_typed() -> None:
    def row(*texts: str) -> list[dict[str, Any]]:
        return [{"text": t, "left": i / 10, "top": 0.5, "width": 0.02, "height": 0.05} for i, t in enumerate(texts)]

    signs = row(
        "A∪B", "A∩B", "A\\B", "\u22121", "1", "+1", "i\u22121", "i+1", "q0", "q0\u2032", "K\u00a8orper", "A", "10"
    )
    typed = {
        "A ∩ B": "A∩B",
        "A \\ B": "A\\B",
        "-1": "\u22121",
        "i - 1": "i\u22121",
        "i + 1": "i+1",
        "q_0": "q0",
        "$q_{0}$": "q0",
    }
    typed |= {"q0'": "q0\u2032", "Körper": "K\u00a8orper", "1 0": "10"}
    for text, label in typed.items():
        [place] = occlusion.find_labels(signs, text)
        assert [word["text"] for word in place] == [label], text
    for missing in ("A * B", "A × B", "-10", "a", "i * 1"):
        assert occlusion.find_labels(signs, missing) == []
    # "10" is not the digits of two cells side by side, and those are not "10"
    cells = [{**cell, "left": i * 0.03} for i, cell in enumerate(row("1", "0", "10"))]
    assert [[word["text"] for word in place] for place in occlusion.find_labels(cells, "10")] == [["10"]]
    assert [[word["text"] for word in place] for place in occlusion.find_labels(cells, "1 0")] == [["1", "0"]]


def test_a_graph_node_is_found_by_its_whole_text() -> None:
    texts = {"a": "3 5", "b": "3", "c": "5", "d": "b", "e": "3"}
    box = {"top": 0.2, "width": 0.1, "height": 0.1}
    nodes = [{"name": name, "text": text, "left": i / 5, **box} for i, (name, text) in enumerate(texts.items())]
    for text, places in {"3 5": [0], "3": [1, 4], "b": [3], "e": [4], "f": []}.items():
        assert [word["left"] for [word] in occlusion.find_labels(nodes, text)] == pytest.approx([i / 5 for i in places])
    # the box of a node is its outline, that of a word ends at its letters
    word = {key: value for key, value in nodes[1].items() if key != "name"}
    assert occlusion.mask_on([nodes[1]]).width == pytest.approx(0.1)
    assert occlusion.mask_on([word]).width == pytest.approx(0.12)


# --- Graphs --------------------------------------------------------------------------


@needs_graphviz
@pytest.mark.parametrize("setting", ["pad=1", "graph [margin=1]", "rotate=90", "landscape=true", 'viewport="60,60,1"'])
def test_the_boxes_of_the_nodes_fit_whatever_the_graph_sets(setting: str) -> None:
    red = 'a [label="", shape=box, style=filled, color=red, fillcolor=red]'
    image, labels, _ = images.render_dot(f"digraph {{ {setting}; {red}; a -> b -> c }}")
    [a] = [label for label in labels if label["name"] == "a"]
    box = a["left"], a["top"], a["left"] + a["width"], a["top"] + a["height"]
    assert place_of(image, RED) == pytest.approx(box, abs=0.02)


@needs_graphviz
def test_a_brace_before_the_graph_opens_does_not_take_its_style() -> None:
    plain, labels, _ = images.render_dot("digraph { a -> b }")
    for head in ("// {\ndigraph", '/* { " */ digraph', "# {\ndigraph", 'digraph "a{b \\" {"'):
        image, same, _ = images.render_dot(head + " { a -> b }")
        assert image.tobytes() == plain.tobytes() and same == labels, head


@needs_graphviz
def test_a_transparent_background_becomes_white() -> None:
    plain, *_ = images.render_dot("digraph { a -> b }")
    for asked in ("bgcolor=transparent", 'graph [bgcolor="transparent"]'):
        image, *_ = images.render_dot(f"digraph {{ {asked}; a -> b }}")
        # Grey lines that are laid over white afterwards come out a shade off at their soft edges, and no more.
        assert max(most for _, most in ImageChops.difference(image, plain).getextrema()) <= 2


# --- Pictures ------------------------------------------------------------------------


@pytest.fixture
def photo() -> Image.Image:
    return Image.effect_noise((200, 150), 60).convert("RGB")


async def test_a_file_is_only_opened_as_a_picture(client: Client, tmp_path: Path) -> None:
    # Pillow would have Ghostscript run this as a program.
    program = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 20\n%%EndComments\nshowpage\n"
    (tmp_path / "slide.png").write_bytes(program)
    text = await fails(client, "stage_image", source=str(tmp_path / "slide.png"), name="slide")
    assert "slide.png' is not an image that can be opened (PNG, JPEG, " in text


async def test_pictures_are_decoded_outside_the_event_loop(
    client: Client, tmp_path: Path, photo: Image.Image, monkeypatch: pytest.MonkeyPatch
) -> None:
    flatten, threads = images.flatten, []
    monkeypatch.setattr(images, "flatten", lambda img: threads.append(threading.current_thread()) or flatten(img))
    photo.save(tmp_path / "foto.png")
    await call(client, "stage_image", source=str(tmp_path / "foto.png"), name="foto")
    assert len(threads) == 1 and threads[0] is not threading.current_thread()


async def test_a_cut_off_border_is_mentioned(client: Client, tmp_path: Path) -> None:
    slide = Image.new("RGB", (1000, 500), "white")
    slide.paste(RED, (208, 108, 792, 392))
    slide.save(tmp_path / "slide.png")
    text = await call(client, "stage_image", source=str(tmp_path / "slide.png"), name="slide")
    assert "(600x300 px)" in text and "this is region [0.2, 0.2, 0.8, 0.8] of the file" in text
    whole = await call(client, "stage_image", source=str(tmp_path / "slide.png"), name="slide", region=[0, 0, 1, 1])
    assert "(1000x500 px)" in whole and "this is region" not in whole


async def test_photos_of_phones_and_websites_stay_small(client: Client, tmp_path: Path, photo: Image.Image) -> None:
    photo.save(tmp_path / "phone.jpg", "MPO", save_all=True, append_images=[photo.resize((40, 30))])
    photo.save(tmp_path / "web.webp", quality=80)
    photo.save(tmp_path / "news.avif")
    photo.save(tmp_path / "drawing.webp", lossless=True)
    photo.save(tmp_path / "scan.tiff")
    saved = {"phone.jpg": "jpg", "web.webp": "jpg", "news.avif": "jpg", "drawing.webp": "png", "scan.tiff": "png"}
    for source, suffix in saved.items():
        name = source.partition(".")[0]
        text = await call(client, "stage_image", source=str(tmp_path / source), name=name)
        assert f"Saved {name}.{suffix} " in text


async def test_animations_keep_moving(client: Client, tmp_path: Path) -> None:
    frames = [Image.new("RGB", (60, 40), colour) for colour in ("red", "green", "blue")]
    for suffix in ("gif", "png", "webp"):
        path = tmp_path / f"herz.{suffix}"
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=200)
        text = await call(client, "stage_image", source=str(path), name="herz")
        assert f"Saved herz.{suffix} (60x40 px)" in text and "It is an animation" in text
        assert (tmp_path / IMAGES / f"herz.{suffix}").read_bytes() == path.read_bytes()
    part = await call(client, "stage_image", source=str(tmp_path / "herz.gif"), name="teil", region=[0, 0, 0.5, 1])
    assert "Saved teil.png (30x40 px)" in part and "Only the first frame of this animation was saved" in part
    wide = [frame.resize((1500, 50)) for frame in frames]
    wide[0].save(tmp_path / "wide.gif", save_all=True, append_images=wide[1:])
    text = await call(client, "stage_image", source=str(tmp_path / "wide.gif"), name="wide")
    assert "Saved wide.png (1200x40 px)" in text and "Only the first frame" in text


async def test_files_with_several_pictures_or_measured_values(client: Client, tmp_path: Path) -> None:
    pages = [Image.new("RGB", (60, 40), colour) for colour in ("red", "green", "blue")]
    pages[0].save(tmp_path / "scan.tif", save_all=True, append_images=pages[1:])
    text = await call(client, "stage_image", source=str(tmp_path / "scan.tif"), name="scan")
    assert "Saved scan.png (60x40 px)" in text and "Only the first of the 3 pictures in this file was saved." in text
    # a microscope saves numbers from 0 to 1, or from -20 to 80
    measured = Image.new("F", (60, 40), -20)
    measured.paste(80, (0, 0, 20, 40))
    measured.paste(30, (20, 0, 40, 40))
    measured.save(tmp_path / "werte.tiff")
    text = await call(client, "stage_image", source=str(tmp_path / "werte.tiff"), name="werte", region=[0, 0, 1, 1])
    assert "Only the first" not in text
    with Image.open(tmp_path / IMAGES / "werte.png") as saved:
        shades = [saved.convert("L").getpixel((x, 20)) for x in (10, 30, 50)]
    assert shades == pytest.approx([255, 127, 0], abs=1)


async def test_pictures_with_much_text_open_and_damaged_ones_are_explained(client: Client, tmp_path: Path) -> None:
    drawing = PngInfo()
    drawing.add_text("mxfile", "x" * 2_000_000, zip=True)  # draw.io keeps its document there
    Image.new("RGB", (40, 30), "red").save(tmp_path / "drawio.png", pnginfo=drawing)
    assert "Saved drawio.png" in await call(client, "stage_image", source=str(tmp_path / "drawio.png"), name="drawio")

    broken = tmp_path / "broken.png"
    Image.effect_noise((300, 200), 60).convert("RGB").save(broken)
    broken.write_bytes(b"????".join(broken.read_bytes().rsplit(b"IDAT", 1)))  # the last part of the pixels
    text = await fails(client, "stage_image", source=str(broken), name="broken")
    assert "broken.png' could not be read as an image: broken PNG file" in text


async def test_colours_look_the_same_without_their_profile(client: Client, tmp_path: Path) -> None:
    # Phones and Macs save in a colour space of their own. In this one, red and green have changed places.
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    swapped = srgb.replace(b"rXYZ", b"temp").replace(b"gXYZ", b"rXYZ").replace(b"temp", b"gXYZ")
    swapped = swapped.replace("sRGB".encode("utf-16-be"), "mine".encode("utf-16-be"))
    expected = {"swapped": (swapped, (60, 200, 50)), "srgb": (srgb, (200, 60, 50)), "broken": (b"?", (200, 60, 50))}
    for name, (profile, colour) in expected.items():
        path = tmp_path / f"{name}.jpg"
        Image.new("RGB", (40, 30), (200, 60, 50)).save(path, quality=95, icc_profile=profile)
        await call(client, "stage_image", source=str(path), name=name)
        with Image.open(tmp_path / IMAGES / f"{name}.jpg") as saved:
            assert saved.getpixel((20, 15)) == pytest.approx(colour, abs=4), name


async def test_a_web_link_does_not_lead_into_the_local_network(monkeypatch: pytest.MonkeyPatch) -> None:
    png = images.png_bytes(Image.new("RGB", (4, 4), "red"))
    leads_to = {
        "/moved": "https://8.8.8.8/picture",
        "/this-computer": "http://127.0.0.1/",
        "/by-name": "http://localhost/",
        "/router": "http://192.168.0.1/",
        "/twice": "http://8.8.8.8/router",
    }
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.path in leads_to:
            return httpx.Response(302, headers={"location": leads_to[request.url.path]})
        return httpx.Response(200, content=png)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs))
    assert await images._download("http://1.1.1.1/moved") == png
    for path in ("/this-computer", "/by-name", "/router", "/twice"):
        with pytest.raises(ToolError, match="in the local network"):
            await images._download(f"http://1.1.1.1{path}")
    assert set(asked) == {"1.1.1.1", "8.8.8.8"}
    # the user's own link may be local, and lead on from there
    assert await images._download("http://127.0.0.1:8000/router") == png


async def test_a_link_that_does_not_answer_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    async def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/silent":
            raise httpx.ReadTimeout("")
        await anyio.sleep(5)  # sends a byte now and then
        return httpx.Response(200)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs))
    monkeypatch.setattr(images, "MAX_DOWNLOAD_SECONDS", 0.1)
    for data, reason in ((b'<?xml version="1.0"?>\n<svg width="9">', "SVG file"), (b"\n<!DOCTYPE html>", "web page")):
        with pytest.raises(ToolError, match=f"'link' is an? {reason}"):
            images._from_image(data, "link", None)
    for path, reason in (("silent", "ReadTimeout"), ("slow", "TimeoutError")):
        with pytest.raises(ToolError, match=f"Could not download 'http://1.1.1.1/{path}': {reason}$"):
            await images._read(f"http://1.1.1.1/{path}")


def test_names_that_differ_in_case_are_different_files_everywhere(tmp_path: Path) -> None:
    # On a Mac "Herz.png" is "herz.png", on a phone it is missing then.
    store = images.ImageStore(tmp_path)
    names = [store.save(Image.new("RGB", (9, 9), c), n).name for n, c in (("Herz.PNG", "red"), ("herz", "blue"))]
    assert names == ["herz.png", "herz-2.png"]


# --- YouTube -------------------------------------------------------------------------

VIDEO = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "link",
    [
        VIDEO,
        f"https://www.youtube.com/watch?v={VIDEO}&t=10s",
        f"https://www.youtube.com/watch?feature=shared&v={VIDEO}",
        f"https://youtu.be/{VIDEO}?si=abcdefghijklmnop",
        f"youtube.com/shorts/{VIDEO}",
        f"https://www.youtube-nocookie.com/embed/{VIDEO}",
        f"https://m.youtube.com/live/{VIDEO}?feature=share",
    ],
)
def test_the_video_id_is_read_from_every_kind_of_link(link: str) -> None:
    assert video_id(link) == VIDEO


@pytest.mark.parametrize(
    "link",
    [f"https://example.com/watch?v={VIDEO}", "https://www.youtube.com/playlist?list=PL0123456789a", "kein Link", ""],
)
def test_other_links_are_refused(link: str) -> None:
    with pytest.raises(ToolError, match="not a link to a YouTube video"):
        video_id(link)


async def test_a_video_youtube_does_not_give_out_is_explained(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(self: YouTubeTranscriptApi, video: str) -> None:
        raise VideoUnavailable(video)

    monkeypatch.setattr(YouTubeTranscriptApi, "list", unavailable)
    failed, text = await text_of(client, "youtube_transcript", url=f"https://youtu.be/{VIDEO}")
    assert failed and "YouTube gave no transcript for this video: The video is no longer available" in text


async def test_a_video_is_fetched_once_and_a_lost_connection_is_explained(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = SimpleNamespace(snippets=[SimpleNamespace(start=0.0, duration=2.0, text="Willkommen zur Vorlesung")])
    spoken = SimpleNamespace(language_code="de", is_generated=True, fetch=lambda: said)
    answers = iter([ConnectionError("no route to host"), [spoken]])
    asked = []

    def listed(self: YouTubeTranscriptApi, video: str) -> Any:
        asked.append(video)
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(YouTubeTranscriptApi, "list", listed)
    failed, text = await text_of(client, "youtube_transcript", url="https://youtu.be/fetch_once1")
    assert failed and "YouTube could not be reached (ConnectionError). Is the computer online?" in text
    for url in ("https://youtu.be/fetch_once1", "https://www.youtube.com/watch?v=fetch_once1&t=30s"):
        failed, text = await text_of(client, "youtube_transcript", url=url)
        assert not failed and text.startswith("Willkommen zur Vorlesung")
    assert asked == ["fetch_once1"] * 2


async def test_a_connection_that_stops_answering_is_given_up(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:  # takes every connection and never says a word
        address = f"http://127.0.0.1:{silent.getsockname()[1]}/{{video_id}}"
        monkeypatch.setattr("youtube_transcript_api._transcripts.WATCH_URL", address)
        monkeypatch.setattr(youtube, "TIMEOUT_SECONDS", 0.2)
        rescue = threading.Timer(5, silent.close)
        rescue.start()
        text = await fails(client, "youtube_transcript", url="https://youtu.be/no_answer_1")
        rescue.cancel()
    assert "YouTube could not be reached (ReadTimeout)." in text


async def test_a_long_transcript_comes_in_parts(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    ten_hours = [(4.0 * i, 4.0 * i + 4, f"Satz {i} über Vorhof und Kammer") for i in range(9000)]
    monkeypatch.setitem(youtube._videos, (VIDEO, ""), youtube.Video(ten_hours, "de", False))
    outline = await call(client, "youtube_transcript", url=VIDEO)
    assert "Transcript too long." in outline and "[09:5" in outline and len(outline) < 31_000

    start, read = "0", []
    while start:
        interval = {"start_sec": int(start), "end_sec": 8000}
        text = await call(client, "youtube_transcript", url=VIDEO, intervals=[interval])
        assert len(text) < 31_000
        read += re.findall(r"Satz (\d+) ", text)
        start = "".join(re.findall(r"Call again for the rest, with start_sec=(\d+)", text))
    assert list(dict.fromkeys(read)) == [str(i) for i in range(2001)]

    parts = [{"start_sec": 0, "end_sec": 8000}, {"start_sec": 9000, "end_sec": 9100}]
    text = await call(client, "youtube_transcript", url=VIDEO, intervals=parts)
    assert re.search(r"with start_sec=\d+ and the intervals after this one\.", text)
    text = await call(client, "youtube_transcript", url=VIDEO, intervals=[{"start_sec": 40_000, "end_sec": 40_100}])
    assert text.startswith("No text in these intervals. The transcript ends at second 36000.")


def test_a_transcript_in_the_language_is_better_than_a_translation() -> None:
    offered = [SimpleNamespace(language_code=code) for code in ("de", "en", "zh-Hans")]

    def transcript(code: str, spoken: bool = False) -> SimpleNamespace:
        return SimpleNamespace(
            language_code=code,
            is_generated=spoken,
            translation_languages=offered,
            translate=lambda to: f"{code} in {to}",
        )

    french, english, american, heard = transcript("fr"), transcript("en"), transcript("en-US"), transcript("en", True)
    assert youtube.choose([french, english], "en-US") == (english, False)
    assert youtube.choose([english, american], "en-US") == (american, False)
    assert youtube.choose([french, american], "en-GB") == (american, False)
    assert youtube.choose([french, american, heard], "en") == (american, False)
    assert youtube.choose([french], "en-US") == ("fr in en", True)
    # what somebody wrote down is better than what YouTube heard
    assert youtube.choose([french, american, heard], None) == (american, False)
    assert youtube.choose([french, heard], None) == (heard, False)
    # a translation starts from the language of the video, not from another translation
    for language, code in (("de", "de"), ("de-DE", "de"), ("DE", "de"), ("zh-CN", "zh-Hans")):
        assert youtube.choose([french, heard], language) == (f"en in {code}", True)
    with pytest.raises(ToolError, match="Call again without 'language' for the one in 'en'"):
        youtube.choose([french, heard], "Klingonisch")


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (IpBlocked(VIDEO), "YouTube refuses requests from this internet connection for a while."),
        (YouTubeDataUnparsable(VIDEO), "YouTube sent something else than a transcript."),
        (KeyError("start"), "YouTube sent something else than a transcript."),
        ([], "YouTube sent an empty transcript."),
    ],
)
async def test_a_failure_of_youtube_is_explained_and_not_remembered(
    client: Client, monkeypatch: pytest.MonkeyPatch, answer: Any, message: str
) -> None:
    def fetch() -> Any:
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(snippets=answer)

    spoken = SimpleNamespace(language_code="de", is_generated=True, fetch=fetch)
    monkeypatch.setattr(YouTubeTranscriptApi, "list", lambda self, video: [spoken])
    assert message in await fails(client, "youtube_transcript", url="https://youtu.be/no_answer_2")
    assert message in await fails(client, "youtube_transcript", url="https://youtu.be/no_answer_2")
