import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_SHAPE = re.compile(
    r"\{\{c(\d+)::image-occlusion:rect:left=([\d.]+):top=([\d.]+):width=([\d.]+):height=([\d.]+)(:oi=1)?\}\}"
)
WORD_PAD = 0.01  # of the image; the box of a word ends right at its letters
HIGH_PAD = 0.2  # of a word: the box that some fonts give it (matplotlib's) begins below the tops of its letters
# A PDF has a minus, a prime and a star of its own, and "q_0" is only a way to type q with a small 0.
_KEYBOARD = str.maketrans("\u2212\u2010\u2011\u2013\u2032\u2019\u2217", "----''*", "_^${}")
_WORD = re.compile(r"[^\W\d_]{2}")
MAX_SPREAD = 3  # the box around a label is at most this many times as large as its words

Label = dict[str, Any]  # text, left, top, width and height (fractions of the image), graph nodes also have a name


@dataclass
class Mask:
    left: float
    top: float
    width: float
    height: float
    group: int = 0


def build_field(masks: list[Mask], hide_all: bool) -> str:
    """Anki's Image Occlusion syntax. Coordinates are fractions of the image size."""
    oi = ":oi=1" if hide_all else ""
    return "<br>".join(
        f"{{{{c{m.group}::image-occlusion:rect:left={m.left:.4f}:top={m.top:.4f}"
        f":width={m.width:.4f}:height={m.height:.4f}{oi}}}}}"
        for m in masks
    )


def parse_field(value: str) -> tuple[list[Mask], bool]:
    masks, hide_all = [], False
    for m in _SHAPE.finditer(value):
        masks.append(Mask(float(m[2]), float(m[3]), float(m[4]), float(m[5]), int(m[1])))
        hide_all = hide_all or bool(m[6])
    return masks, hide_all


def _exact(text: str) -> str:
    return " ".join(text.split())


def _loose(text: str) -> str:
    """Without spaces: LaTeX slides have "A ∩ B" as one word or as three."""
    return _fold("".join(unicodedata.normalize("NFKC", text).translate(_KEYBOARD).split()))


def _letters(text: str) -> str:
    """Without punctuation and accents ("K¨orper" in many a LaTeX file), but with the signs of a formula."""
    parts = unicodedata.normalize("NFKD", text.translate(_KEYBOARD))
    return _fold("".join(c for c in parts if c.isalnum() or unicodedata.category(c) == "Sm"))


def _fold(text: str) -> str:
    return text if len(text) == 1 else text.casefold()  # the edge "a" is not the state "A"


def find_labels(labels: list[Label], text: str) -> list[list[Label]]:
    """All places that carry the text, each as the label or the words that spell it.

    Only the best kind of match counts: "q0'" must not end up on "q0" when both are there. And the places where the text
    stands alone come first: "Key" before the end of "Primary Key".
    """
    if not text.strip():
        return []
    # Punctuation counts in a formula: "a-b" is not "a*b", and "-1" not "1".
    keys = (_exact, _loose, _letters) if _WORD.search(text) else (_exact, _loose)
    for find in (_spelled, _nearby):
        for key in keys:
            if key(text) and (hits := find(labels, text, key)):
                return sorted(hits, key=lambda hit: _part_of_more(hit, labels))
    return []


def _part_of_more(hit: list[Label], labels: list[Label]) -> bool:
    """Whether more words stand before or after these in the same line."""
    words = [b for b in labels if "name" not in b and b not in hit]
    beside = [b for b in words if _follows(hit[-1], b) or _follows(b, hit[0])]
    return "name" not in hit[0] and any(_letters(b["text"]) for b in beside)


def _spelled(labels: list[Label], text: str, key: Callable[[str], str]) -> list[list[Label]]:
    """Labels, or words in a row, that spell the text. Or else graph nodes with this name."""
    wanted = key(text)
    hits = []
    for i, first in enumerate(labels):
        row, spelled = [first], key(first["text"])
        while spelled and len(spelled) < len(wanted) and i + len(row) < len(labels):
            word = labels[i + len(row)]
            if "name" in word or not _follows(row[-1], word):
                break
            row.append(word)
            spelled = key(" ".join(b["text"] for b in row))
        if spelled == wanted:
            hits.append(row)
    return hits or [[b] for b in labels if "name" in b and key(b["name"]) == wanted]


def _follows(a: Label, b: Label) -> bool:
    """Whether b is the next word in the line of a. From two letters apart on, it is another label."""
    shared = min(a["top"] + a["height"], b["top"] + b["height"]) - max(a["top"], b["top"])
    letter = (a["width"] + b["width"]) / len(a["text"] + b["text"])
    return shared > min(a["height"], b["height"]) / 2 and abs(b["left"] - a["left"] - a["width"]) < 2 * letter


def _nearby(labels: list[Label], text: str, key: Callable[[str], str]) -> list[list[Label]]:
    """Words that spell the text and stand close together, wherever they come in the reading order: labels of two
    lines side by side are read line by line."""
    places = [[b for b in labels if "name" not in b and key(b["text"]) == w] for w in map(key, text.split()) if w]
    rarest, *others = sorted(places, key=len)
    hits = []
    for word in rarest:
        hit = [word]
        for same in others:
            hit += sorted((b for b in same if b not in hit), key=lambda b: _area([*hit, b]))[:1]
        if len(hit) == len(places) and _area(hit) <= MAX_SPREAD * sum(_area([b]) for b in hit):
            hits.append(hit)
    closest: list[list[Label]] = []
    for hit in sorted(hits, key=_area):
        if not any(b in other for other in closest for b in hit):  # each word belongs to one label
            closest.append(hit)
    return [hit for hit in hits if hit in closest]


def _box(hit: list[Label]) -> tuple[float, float, float, float]:
    return (
        min(b["left"] for b in hit),
        min(b["top"] for b in hit),
        max(b["left"] + b["width"] for b in hit),
        max(b["top"] + b["height"] for b in hit),
    )


def _area(hit: list[Label]) -> float:
    left, top, right, bottom = _box(hit)
    return (right - left) * (bottom - top)


def mask_on(hit: list[Label]) -> Mask:
    pad = 0 if "name" in hit[0] else WORD_PAD  # the box of a graph node is its outline
    high = pad and max(pad, HIGH_PAD * min(b["height"] for b in hit))
    left, top, right, bottom = _box(hit)
    left, top, right, bottom = max(left - pad, 0), max(top - high, 0), min(right + pad, 1), min(bottom + pad, 1)
    return Mask(left, top, right - left, bottom - top)


def is_covered(hit: list[Label], masks: list[Mask]) -> bool:
    """Whether the middle of a place lies under one of the masks."""
    left, top, right, bottom = _box(hit)
    x, y = (left + right) / 2, (top + bottom) / 2
    return any(m.left <= x <= m.left + m.width and m.top <= y <= m.top + m.height for m in masks)


def draw_masks(image: Image.Image, masks: list[Mask]) -> Image.Image:
    """The image with every mask as a translucent box, labelled with its card (c1, c2, ...)."""
    canvas = image.convert("RGBA")
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    w, h = canvas.size
    font = ImageFont.load_default(size=max(14, h // 25))
    for m in masks:
        box = (m.left * w, m.top * h, (m.left + m.width) * w, (m.top + m.height) * h)
        draw.rectangle(box, fill=(255, 196, 0, 150), outline=(200, 120, 0, 255), width=2)
        draw.text((box[0] + 4, box[1] + 2), f"c{m.group}", fill=(0, 0, 0, 255), font=font)
    return Image.alpha_composite(canvas, layer).convert("RGB")
