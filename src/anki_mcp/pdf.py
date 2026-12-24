"""Figures in PDFs: finding them with their captions, cutting them out, and a page overview for Claude."""

import math
import re
import threading
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import pdfplumber
from mcp.server.mcpserver.exceptions import ToolError
from pdfplumber.utils.geometry import within_bbox
from pdfplumber.utils.text import extract_words
from PIL import Image, ImageDraw
from pypdfium2 import PdfDocument, PdfiumError

_CAPTION_WORD = r"^(abb\.?|abbildung|fig\.?|figure|grafik|tab\.?|tabelle|table)"
_CAPTION = re.compile(rf"{_CAPTION_WORD}\s*\d", re.IGNORECASE)
_CAPTION_NUMBER = re.compile(rf"{_CAPTION_WORD}\s*\d[\d.]*:?$", re.IGNORECASE)
_FIGURE_ID = re.compile(r"p(\d+)f\d+")
MERGE_GAP = 8.0  # points
CAPTION_GAP = 60.0  # points
TEXT_MARGIN = 3.0  # points
MIN_AREA, MAX_AREA = 0.015, 0.85  # of the page
# Letters in a line of text. More than that is running text, and so are several lines of at least the smaller number.
LABEL_LETTERS, TEXT_LETTERS = 40, 20
SIGN_LETTERS = 3  # at most this many in the numbers, units and signs at an axis: "20", "ms", "P*"
BULLETS = "•‣▪●■◦○□·►▶➢➤✓–—-*\uf0b7\uf0a7\uf0d8\uf0fc"  # the last ones are from Symbol and Wingdings
MAX_PAGES = 20
MAX_RENDER_PX = 4000  # more than any card shows; at full resolution a poster or mind map would take gigabytes

# PDFium crashes when two threads use it at once, and every tool call works in a thread of its own.
_PDFIUM = threading.Lock()

Box = tuple[float, float, float, float]  # left, top, right, bottom as fractions of the visible page
Area = list[float]  # left, top, right, bottom in points, counted like pdfplumber does
Point = tuple[float, float]
Line = list[Point]  # a curve has more than its two ends


@dataclass
class Figure:
    id: str
    page: int
    box: Box
    caption: str | None = None


@dataclass
class Search:
    pages: list[int]  # searched, at most MAX_PAGES
    left_out: int  # pages asked for beyond those
    page_count: int
    figures: list[Figure]


@dataclass
class _Phrase:
    """Words that follow each other in a row, up to a wide gap."""

    text: str
    area: Area
    size: float  # of the letters, in points
    letters: int
    turned: bool  # runs upwards or downwards


@contextmanager
def _open(path: Path) -> Generator[Any, None, None]:
    try:
        with pdfplumber.open(path) as pdf:
            yield pdf
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001  each page is read when asked for, and damage shows in all kinds of errors
        cause = exc.args[0] if exc.args and isinstance(exc.args[0], Exception) else exc
        raise ToolError(
            f"{path.name} could not be read as a PDF ({type(cause).__name__}). Is it damaged or password-protected?"
        ) from None


def page_of(figure_id: str) -> int:
    match = _FIGURE_ID.fullmatch(figure_id)
    if not match:
        raise ToolError(f"'{figure_id}' is not a figure id. Figure ids look like 'p3f1' and come from pdf_figures.")
    return int(match[1])


def parse_pages(spec: str, count: int) -> list[int]:
    pages: set[int] = set()
    try:
        for part in spec.split(","):
            first, dash, last = part.strip().partition("-")
            end = int(last) if last else count if dash else int(first)
            pages.update(range(max(int(first), 1), min(end, count) + 1))
    except ValueError:
        raise ToolError(f"'{spec}' is not a page list. Examples: '3', '2-5', '2-5,8', '3-'.") from None
    if not pages:
        raise ToolError(f"No pages selected. The PDF has {count} pages.")
    return sorted(pages)


def _visible(page: Any) -> Area:
    """The part of a page that PDFium shows. pdfplumber goes by the whole sheet and does not turn the CropBox."""
    sheet, shown = (
        (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        for x0, y0, x1, y1 in (page.page_obj.mediabox, page.page_obj.cropbox)
    )
    if shown[0] == shown[2] or shown[1] == shown[3]:  # an empty CropBox counts as none
        shown = sheet
    # What is hidden on the left, top, right and bottom. Every quarter turn of the page moves that on by one side.
    hidden = [shown[0] - sheet[0], sheet[3] - shown[3], sheet[2] - shown[2], shown[1] - sheet[1]]
    turns = page.rotation // 90
    left, top, right, bottom = (max(strip, 0) for strip in hidden[-turns:] + hidden[:-turns])
    return [page.bbox[0] + left, page.bbox[1] + top, page.bbox[2] - right, page.bbox[3] - bottom]


def _size(a: Area) -> float:
    return (a[2] - a[0]) * (a[3] - a[1])


def _join(a: Area, b: Area) -> Area:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _distance(a: Area, b: Area) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3], 0)


def _merge(areas: list[Area], gap: float) -> list[Area]:
    """Join areas that are at most the gap apart, until all are further apart than that.

    From left to right, each one only meets those that reach as far: plots can have tens of thousands of lines.
    """
    while True:
        behind: list[Area] = []
        reaching: list[Area] = []
        for area in sorted(areas):
            apart = []
            for other in reaching:
                if other[2] + gap < area[0]:
                    behind.append(other)
                elif other[1] <= area[3] + gap and area[1] <= other[3] + gap:
                    area = _join(area, other)
                else:
                    apart.append(other)
            reaching = [*apart, area]
        merged = behind + reaching
        if len(merged) == len(areas):
            return merged
        areas = merged  # what has grown may touch others now


def _placed(char: dict[str, Any]) -> dict[str, Any]:
    """A character with its box where the letter is: about a fifth of it is below the line that the text stands on.

    matplotlib and macOS write fonts that claim to reach much deeper, which puts the box up to half a letter too low.
    """
    upright, size = char["upright"], char["height"] if char["upright"] else char["width"]
    _, up, _, _, x, y = char["matrix"]
    below = y - char["y0"] if upright else char["x1"] - x if up > 0 else x - char["x0"]
    if 0.1 * size <= below <= 0.35 * size or below < -0.05 * size:  # further up it is a superscript
        return char
    off = below - 0.22 * size
    if upright:
        return {**char, "top": char["top"] - off, "bottom": char["bottom"] - off}
    off = off if up > 0 else -off
    return {**char, "x0": char["x0"] - off, "x1": char["x1"] - off}


def _words(page: Any, area: Area) -> list[Any]:
    """The words in a part of a page, also those that run upwards like the name of a y axis. pdfplumber reads them from
    top to bottom."""
    left, top, right, bottom = area
    chars = within_bbox([_placed(c) for c in page.chars], (left, top, right, bottom))
    up = [c for c in chars if not c["upright"] and c["matrix"][1] > 0]
    others = [c for c in chars if c["upright"] or c["matrix"][1] <= 0]
    return extract_words(others) + extract_words(up, char_dir_rotated="btt")


def _phrases(words: list[Any], gap: float) -> list[_Phrase]:
    """The words of a page in phrases. A space wider than the gap (in letter sizes) ends one: what comes behind it is
    another column, or the next number of an axis."""
    phrases: list[_Phrase] = []
    for word in words:
        area = [word["x0"], word["top"], word["x1"], word["bottom"]]
        size = word["height"] if word["upright"] else word["width"]
        letters = sum(char.isalpha() for char in word["text"])
        last = phrases[-1] if phrases else None
        space = gap * min(size, last.size) if last else 0
        if last and _CAPTION_NUMBER.match(last.text) and not re.match(_CAPTION_WORD, word["text"], re.IGNORECASE):
            space = CAPTION_GAP  # "Fig. 3:", then a tab
        if last and abs(area[3] - last.area[3]) < 3 and -3 < area[0] - last.area[2] < space:
            text = f"{last.text} {word['text']}"
            letters += last.letters
            phrases[-1] = _Phrase(text, _join(last.area, area), max(last.size, size), letters, last.turned)
        else:
            phrases.append(_Phrase(word["text"], area, size, letters, not word["upright"]))
    return phrases


def _next_line(a: _Phrase, b: _Phrase) -> bool:
    """Whether they stand right above each other in letters of one size, like two lines of a paragraph."""
    beside = a.area[0] > b.area[2] or b.area[0] > a.area[2]
    apart = max(a.area[1] - b.area[3], b.area[1] - a.area[3])
    return a is not b and not beside and apart < 0.8 * a.size and abs(a.size - b.size) < 0.5


def _split(phrases: list[_Phrase], captions: list[_Phrase]) -> tuple[list[_Phrase], list[Area]]:
    """Text that can belong to a drawing, and text that cannot: captions and running text, down to the last line."""
    labels: list[_Phrase] = []
    prose = list(captions)
    for p in phrases:
        lines = p.letters >= TEXT_LETTERS and any(q.letters >= TEXT_LETTERS and _next_line(p, q) for q in phrases)
        (prose if lines or p.letters > LABEL_LETTERS else labels).append(p)
    for line in prose:  # which gets longer on the way
        if following := [p for p in labels if _next_line(line, p)]:
            prose += following
            labels = [p for p in labels if p not in following]
    return labels, [p.area for p in prose]


def _from_line(point: Point, line: Line) -> float:
    """How far a point is from a line."""
    apart = math.inf
    for (x, y), end in pairwise(line):
        dx, dy = end[0] - x, end[1] - y
        along = ((point[0] - x) * dx + (point[1] - y) * dy) / (dx * dx + dy * dy or 1)
        along = min(max(along, 0), 1)
        apart = min(apart, math.hypot(x + along * dx - point[0], y + along * dy - point[1]))
    return apart


def _at_a_line(text: _Phrase, lines: list[Line]) -> bool:
    """Whether a text names a line: it is beside an arc, or where a line ends that meets no other there, such as an
    arrow, the line of a label or the tick of an axis."""
    x0, top, x1, bottom = text.area
    near = [line for line in lines if _distance(_around(line), text.area) <= MERGE_GAP + 1]
    if any(
        len(line) > 2 and _distance(_around(piece), text.area) <= MERGE_GAP for line in near for piece in pairwise(line)
    ):
        return True
    # A line of a paragraph can be over the end of a line too, but seldom with its middle or an end of its own.
    ends = [
        (x, y)
        for line in near
        for x, y in (line[0], line[-1])
        if _distance([x, y, x, y], text.area) <= MERGE_GAP
        and (top <= y <= bottom or min(abs(x - at) for at in (x0, (x0 + x1) / 2, x1)) <= text.size)
    ]
    return any(sum(_from_line(end, line) < 1 for line in near) == 1 for end in ends)


def _is_level(text: _Phrase, drawing: Area) -> bool:
    """Whether the middle of a text is above, below or beside a drawing. That of a heading or a list often is not."""
    x, y = (text.area[0] + text.area[2]) / 2, (text.area[1] + text.area[3]) / 2
    left, top, right, bottom = drawing
    half = text.size / 2
    return left - half <= x <= right + half or top - half <= y <= bottom + half


def _is_name(text: _Phrase, drawing: Area, signs: list[Area], labels: list[_Phrase]) -> bool:
    """Whether a text near a drawing names a part of it. Names come in twos and more, run upwards, or belong to the
    signs that were found at an axis. Any other text can be a heading, a question, a remark or a list."""
    left, top, right, bottom = drawing
    middle = (text.area[1] + text.area[3]) / 2
    below = sum(sign[1] >= bottom for sign in signs)
    axis = below + sum(sign[2] <= left for sign in signs) > 2

    def beside(p: _Phrase) -> bool:
        level = top <= (p.area[1] + p.area[3]) / 2 <= bottom and (p.area[0] < left or p.area[2] > right)
        return level and not any(abs(p.area[0] - q.area[0]) < 2 and _next_line(p, q) for q in labels)  # a list

    def in_row(p: _Phrase) -> bool:
        return p.area[1] < middle < p.area[3] and left - p.size <= p.area[0] and p.area[2] <= right + p.size

    if text.turned:
        return True
    if top <= middle <= bottom:
        return beside(text) and (axis or sum(_distance(p.area, drawing) <= MERGE_GAP and beside(p) for p in labels) > 1)
    return in_row(text) and ((axis if middle < top else below > 1) or sum(map(in_row, labels)) > 1)


def _grow(drawings: list[Area], labels: list[_Phrase], prose: list[Area], lines: list[Line]) -> list[Area]:
    """The drawings with the text at them: signs, names, and what a line leads to. The names of an axis stand behind
    its numbers, so they come in a second round.

    They do not grow over running text or another drawing.
    """
    grown = list(drawings)
    outside = [[text for text in prose if _distance(text, drawing)] for drawing in drawings]
    signs: list[list[Area]] = [[] for _ in drawings]
    for again in (False, True):
        before = list(grown)
        for label in labels:
            i = min(range(len(before)), key=lambda i: _distance(before[i], label.area))
            apart, sign = _distance(before[i], label.area), label.letters <= SIGN_LETTERS and label.text not in BULLETS
            wide = label.area[2] - label.area[0] > 1.05 * (before[i][2] - before[i][0])
            if wide or apart > (max(MERGE_GAP, 0.8 * label.size) if sign else MERGE_GAP):
                continue
            if apart and not sign and label.text.endswith(("?", ":")):  # a question, or what introduces the picture
                continue
            named = not apart or sign or ((signs[i] or not again) and _is_name(label, drawings[i], signs[i], labels))
            if not (named and _is_level(label, before[i])) and not _at_a_line(label, lines):
                continue
            area = _join(grown[i], label.area)
            others = outside[i] + grown[:i] + grown[i + 1 :]
            if all(_distance(area, other) for other in others):
                grown[i] = area
                signs[i] += [label.area] if sign and not again else []
    # Letters can reach out of the box their font gives them. So a side that moved goes a little further, up to the
    # next text.
    for i, area in enumerate(grown):
        room = min([TEXT_MARGIN, *(d for d in (_distance(area, p) for p in [l.area for l in labels] + prose) if d)])
        moved = zip(area, drawings[i], strict=True)
        grown[i] = [new + room * ((new > old) - (new < old)) for new, old in moved]
    return grown


def _pair(drawings: list[Area], captions: list[_Phrase]) -> dict[int, str]:
    """The caption above or below each drawing, by the index of the drawing: the closest pairs first, each used once.

    A caption can be closer to the next figure than to its own. So where more drawings get one if all captions are on
    the same side, that is how they are paired.
    """
    pairs = []
    for i, drawing in enumerate(drawings):
        for j, caption in enumerate(captions):
            x0, y0, x1, y1 = caption.area
            above, below = drawing[1] - y1, y0 - drawing[3]
            # Half a line of overlap is the margin of a grown drawing. More is text inside it, such as "see Fig. 2".
            if x0 < drawing[2] and x1 > drawing[0] and -0.5 * caption.size < max(above, below) <= CAPTION_GAP:
                pairs.append((max(above, below), below > above, i, j))
    best: dict[int, int] = {}
    for sides in ((True, False), (True,), (False,)):
        chosen: dict[int, int] = {}
        for _, side, i, j in sorted(pairs):
            if side in sides and i not in chosen and j not in chosen.values():
                chosen[i] = j
        best = max(best, chosen, key=len)
    for _, _, i, j in sorted(pairs):  # figures side by side can share one
        beside = [
            d for k, d in enumerate(drawings) if best.get(k) == j and d[1] < drawings[i][3] and drawings[i][1] < d[3]
        ]
        if i not in best and beside:
            best[i] = j
    return {i: captions[j].text for i, j in best.items()}


def _around(points: Sequence[Point]) -> Area:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _path(o: dict[str, Any]) -> Line:
    """Points along a drawn line. pdfplumber knows only the ends of its curves, and loops and arcs go beyond them."""
    points: Line = []
    for command, *ends in o["path"]:
        if command in "cvy" and points:
            first, last = points[-1], ends[-1]
            pull = first if command == "v" else ends[0], last if command == "y" else ends[-2]
            for t in (0.25, 0.5, 0.75):
                share = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3
                x, y = (sum(s * p[i] for s, p in zip(share, (first, *pull, last), strict=True)) for i in (0, 1))
                points.append((x, y))
            points.append(last)
        else:
            points += ends
    return points


def _open_lines(page: Any) -> list[Line]:
    """The lines of a page that go from one place to another: no outlines, no areas."""
    paths = [_path(o) for o in page.lines + page.curves if not o["fill"] and o["path"][-1][0] != "h"]
    return [path for path in paths if len(path) > 1 and path[0] != path[-1]]


def _clip(a: Area, b: Area) -> Area:
    return [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]


def _drawn(page: Any, visible: Area) -> list[Area]:
    """The pictures and lines of a page, as far as they are on it.

    Backgrounds are not, they would swallow it all. Nor are the bars and lines that go along an edge of every slide.
    """
    largest = MAX_AREA * _size(visible)
    width, height = visible[2] - visible[0], visible[3] - visible[1]
    areas = []
    for o in page.images + page.rects + page.lines + page.curves:
        shape = o["object_type"] != "image"
        area = _around(_path(o)) if o["object_type"] == "curve" else [o["x0"], o["top"], o["x1"], o["bottom"]]
        # The background of a text can go on for many pages, so what is on this one does not show how large it is.
        if shape and _size(area) > largest:
            continue
        x0, y0, x1, y1 = area = _clip(area, visible)
        across = x1 - x0 > 0.9 * width and max(y0 - visible[1], visible[3] - y1) > 0.8 * height
        down = y1 - y0 > 0.9 * height and max(x0 - visible[0], visible[2] - x1) > 0.8 * width
        if x0 <= x1 and y0 <= y1 and _size(area) <= largest and not (shape and (across or down)):
            areas.append(area)
    return areas


def _page_figures(page: Any, page_no: int) -> list[Figure]:
    visible = _visible(page)
    left, top, right, bottom = visible
    smallest, largest = MIN_AREA * _size(visible), MAX_AREA * _size(visible)
    drawings = [a for a in _merge(_drawn(page, visible), MERGE_GAP) if smallest < _size(a) <= largest]
    if not drawings:
        return []
    drawings.sort(key=lambda a: (round(a[1]), a[0]))

    words = _words(page, visible)
    captions = [p for p in _phrases(words, 1.5) if _CAPTION.match(p.text)]
    labels, prose = _split(_phrases(words, 0.7), captions)
    drawings = [_clip(a, visible) for a in _grow(drawings, labels, prose, _open_lines(page))]
    caption_of = _pair(drawings, captions)
    figures = []
    for i, area in enumerate(drawings):
        x0, x1 = ((x - left) / (right - left) for x in (area[0], area[2]))
        y0, y1 = ((y - top) / (bottom - top) for y in (area[1], area[3]))
        figures.append(Figure(f"p{page_no}f{i + 1}", page_no, (x0, y0, x1, y1), caption_of.get(i)))
    return figures


def find_figures(path: Path, pages: str) -> Search:
    """Raster images and clusters of vector graphics on the given pages, at most MAX_PAGES of them."""
    with _open(path) as pdf:
        wanted = parse_pages(pages, len(pdf.pages))
        selected = wanted[:MAX_PAGES]
        figures = [f for page_no in selected for f in _page_figures(pdf.pages[page_no - 1], page_no)]
        return Search(selected, len(wanted) - len(selected), len(pdf.pages), figures)


def figure_box(path: Path, figure_id: str) -> Box:
    page = page_of(figure_id)
    figures = find_figures(path, str(page)).figures
    for f in figures:
        if f.id == figure_id:
            return f.box
    found = ", ".join(f.id for f in figures) or "none"
    raise ToolError(f"There is no figure '{figure_id}'. Figures on page {page}: {found}.")


def _page(pdf: Any, page_no: int) -> Any:
    if not 1 <= page_no <= len(pdf.pages):
        raise ToolError(f"Page {page_no} does not exist. The PDF has {len(pdf.pages)} pages.")
    return pdf.pages[page_no - 1]


def _render(path: Path, page_no: int, box: Box, dpi: int) -> Image.Image:
    """A region of a page. Only the region is drawn: a whole poster can take over a gigabyte."""
    left, top, right, bottom = box
    try:
        # Everything is closed before the lock is released. Garbage collection would do it at any time, and closing
        # calls PDFium too.
        with _PDFIUM, PdfDocument(path) as pdf:
            page: Any = pdf[page_no - 1]
            width, height = page.get_size()
            scale = min(dpi / 72, MAX_RENDER_PX / max((right - left) * width, (bottom - top) * height, 1))
            cut_off = (left * width, (1 - bottom) * height, (1 - right) * width, top * height)
            with closing(page.render(scale=scale, crop=cut_off, prefer_bgrx=True)) as bitmap:
                return bitmap.to_pil().convert("RGB")
    except ValueError:
        raise ToolError("The region is less than a pixel wide or high. Pass a larger one.") from None
    except (PdfiumError, OSError) as exc:
        raise ToolError(f"Page {page_no} of {path.name} could not be drawn: {exc}") from None


def crop(path: Path, page_no: int, box: Box, dpi: int = 200) -> tuple[Image.Image, list[dict[str, Any]]]:
    """Render a region of a page. Returns the image and the words inside it, positioned relative to the crop."""
    with _open(path) as pdf:
        page = _page(pdf, page_no)
        left, top, right, bottom = _visible(page)
        x0, x1 = (left + x * (right - left) for x in (box[0], box[2]))
        y0, y1 = (top + y * (bottom - top) for y in (box[1], box[3]))
        # Half a point more: a word that ends exactly at the edge must not lose a letter to rounding.
        words = _words(page, [x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5])
    labels = [
        {
            "text": word["text"],
            "left": (word["x0"] - x0) / (x1 - x0),
            "top": (word["top"] - y0) / (y1 - y0),
            "width": (word["x1"] - word["x0"]) / (x1 - x0),
            "height": (word["bottom"] - word["top"]) / (y1 - y0),
        }
        for word in words
    ]
    return _render(path, page_no, box, dpi), labels


def overview(path: Path, page_no: int, figures: list[Figure], dpi: int = 100) -> Image.Image:
    """The page with the found figures as numbered boxes and a 10 % grid, so Claude can name any region."""
    image = _render(path, page_no, (0, 0, 1, 1), dpi)
    draw = ImageDraw.Draw(image)
    w, h = image.size
    for i in range(1, 10):
        x, y = w * i / 10, h * i / 10
        draw.line([(x, 0), (x, h)], fill=(120, 160, 255), width=1)
        draw.line([(0, y), (w, y)], fill=(120, 160, 255), width=1)
        draw.text((x + 2, 2), f"{i * 10}%", fill=(40, 80, 200))
        draw.text((2, y + 2), f"{i * 10}%", fill=(40, 80, 200))
    for f in figures:
        if f.page != page_no:
            continue
        left, top, right, bottom = f.box
        draw.rectangle((left * w, top * h, right * w, bottom * h), outline=(220, 30, 30), width=3)
        draw.text((left * w + 4, top * h + 4), f.id, fill=(220, 30, 30))
    return image
