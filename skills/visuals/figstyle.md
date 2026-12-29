# One look for every drawing

Save the first block as `figstyle.py` next to your drawing scripts. It needs matplotlib and Pillow:
`uv run --no-project --with matplotlib --with pillow --with numpy python pictures.py` runs a script without installing anything.

A card is about 340 px wide on a phone. A picture is 5 inches at 200 dpi, so 1000 px, and 15 pt text ends up as about 14 px there. `save` crops to what is drawn and pads to the full width, so that text has the same size on every card. It tells you when a picture got wider than that.

```python
"""One look for every picture that is drawn for a card. Needs matplotlib.

A card is about 340 px wide on a phone. A picture is 5 inches at 200 dpi, so 1000 px, and 15 pt text ends up as about
14 px there. Below 12.5 pt it gets hard to read. Everything is padded to the same width, so that text has the same
size on every card.

Rules: at most three colours and each with a meaning (blue: what it is about, orange: new or asked for, grey: empty or
not important). Labels next to the thing instead of a legend. No title that gives the answer away, and no telling file
name either, it is visible in Anki's editor.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import get_font_names
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch
from PIL import Image, ImageChops

BLUE, ORANGE, GREEN, RED, GREY, DARK = "#1f6fd6", "#e8710a", "#1e8e3e", "#d93025", "#8a8f98", "#1c1c1e"
LIGHT_BLUE, LIGHT_ORANGE, LIGHT_GREEN, LIGHT_RED, LIGHT_GREY = "#d6e6fb", "#fde3cc", "#d3efda", "#fbd9d6", "#eceef1"
SIZE, LINE = 15, 3.0
FONTS = [name for name in ("Inter", "Helvetica Neue", "Arial", "DejaVu Sans") if name in get_font_names()]

plt.rcParams.update({
    "font.family": FONTS, "font.size": SIZE, "mathtext.fontset": "cm",
    "text.color": DARK, "axes.labelcolor": DARK, "axes.edgecolor": DARK, "axes.linewidth": 1.6,
    "xtick.color": DARK, "ytick.color": DARK, "xtick.labelsize": 13, "ytick.labelsize": 13,
    "axes.spines.top": False, "axes.spines.right": False, "savefig.facecolor": "white",
})  # fmt: skip


def plot(width: float = 5, height: float = 3):
    """Axes for a curve or bars."""
    return plt.subplots(figsize=(width, height))


def sheet(width: float = 5, height: float = 3):
    """An empty area without axes. One unit is one inch, the origin is at the bottom left."""
    fig, ax = plt.subplots(figsize=(width, height))
    ax.set(xlim=(0, width), ylim=(0, height), aspect="equal")
    ax.axis("off")
    fig.subplots_adjust(0, 0, 1, 1)
    return fig, ax


def label(ax, x, y, text, color=DARK, size=SIZE, ha="center", va="center", weight="bold"):
    ax.text(x, y, text, color=color, fontsize=size, ha=ha, va=va, fontweight=weight, zorder=5)


def node(ax, x, y, text, fill="white", edge=DARK, radius=0.25):
    ax.add_patch(Circle((x, y), radius, fc=fill, ec=edge, lw=2.2, zorder=3))
    label(ax, x, y - 0.005, text, weight="normal")


def box(ax, x, y, text, width=1.0, height=0.42, fill=LIGHT_BLUE, edge=DARK):
    corner = (x - width / 2, y - height / 2)
    ax.add_patch(
        FancyBboxPatch(corner, width, height, "round,pad=0,rounding_size=.06", fc=fill, ec=edge, lw=2, zorder=3)
    )
    label(ax, x, y - 0.005, text, weight="normal")


def arrow(ax, start, end, color=DARK, width=2.2, bend=0.0, head=True, shrink=0):
    style = "-|>" if head else "-"
    ax.add_patch(FancyArrowPatch(start, end, arrowstyle=style, mutation_scale=16, color=color, lw=width, zorder=2,
                                 connectionstyle=f"arc3,rad={bend}", shrinkA=shrink, shrinkB=shrink))  # fmt: skip


def save(fig, path: Path, width: int = 1000, margin: int = 12) -> None:
    """Crop to what is drawn, then pad to the full width."""
    fig.savefig(path, dpi=200, bbox_inches="tight", pad_inches=0.1)
    plt.close(fig)
    picture = Image.open(path).convert("RGB")
    left, top, right, bottom = ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox()
    picture = picture.crop((max(left - margin, 0), max(top - margin, 0), right + margin, bottom + margin))
    if picture.width > width:
        print(f"{path.name} is {picture.width} px wide: text gets smaller than on the other cards")
    padded = Image.new("RGB", (max(width, picture.width), picture.height), "white")
    padded.paste(picture, ((padded.width - picture.width) // 2, 0))
    padded.quantize(128, dither=Image.Dither.NONE).save(path)
```

## Two examples

A curve with marked points, and a tree before and after a rotation with every node that stays in its place. Neither has a title, and the file names tell nothing.

```python
from pathlib import Path

import numpy as np

from figstyle import BLUE, DARK, GREY, LIGHT_ORANGE, LINE, ORANGE, arrow, label, node, plot, save, sheet

IMG = Path(__file__).parent


def curve() -> None:
    def f(x):
        return (x**3 / 3 - 2.5 * x**2 + 4 * x) / 2 + 2  # f' = (x - 1)(x - 4) / 2: top at 1, bottom at 4

    fig, ax = plot(5, 2.6)
    x = np.linspace(-0.45, 5.3, 300)
    ax.plot(x, f(x), color=BLUE, lw=LINE)
    for name, at, dy in (("P", 0.0, 0.42), ("Q", 1.0, 0.45), ("R", 2.5, 0.42), ("S", 4.0, -0.5)):
        ax.plot(at, f(at), "o", color=ORANGE, ms=11, zorder=4)
        label(ax, at + (0.28 if name == "R" else -0.22 if name == "P" else 0), f(at) + dy, name)
    ax.set(xticks=[], yticks=[], xlim=(-0.7, 5.6), ylim=(-0.5, 3.6))
    label(ax, 5.72, -0.5, "$x$", ha="left")
    label(ax, 5.38, f(5.3) + 0.05, "$f$", BLUE, ha="left")
    save(fig, IMG / "curve-a.png")


def trees() -> None:
    fig, ax = sheet(5, 2.2)
    a, b, c = (3.1, 1.85), (2.4, 1.1), (1.7, 0.35)
    for start, end in ((a, b), (b, c)):
        arrow(ax, start, end, GREY, head=False)
    node(ax, *a, "8")
    node(ax, *b, "5")
    node(ax, *c, "2", LIGHT_ORANGE, ORANGE)
    label(ax, c[0] + 0.36, c[1], "new", ORANGE, ha="left", weight="normal")
    save(fig, IMG / "tree-a.png")

    fig, ax = sheet(5, 1.5)
    a, b, c = (2.5, 1.15), (1.75, 0.35), (3.25, 0.35)
    for end in (b, c):
        arrow(ax, a, end, GREY, head=False)
    node(ax, *a, "5", edge=DARK)
    node(ax, *b, "2", LIGHT_ORANGE, ORANGE)
    node(ax, *c, "8")
    save(fig, IMG / "tree-b.png")


curve()
trees()
```
