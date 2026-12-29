"""Cards as pictures, the way a phone shows them, before they are in Anki or after.

The cards are laid out on a page with the note type's own templates and styling, with MathJax and reviewer.css
from the user's Anki, so that formulas and margins look as they do there. A browser without a window takes the
picture: any installed Chrome, Chromium, Edge or Brave, or else the engine that every Anki brings along. The page
also says what does not fit: a formula that runs off, code that is too wide, a picture that is missing.

The page for the user is one file that opens on every device: its pictures are inside, and so are its formulas, set
by that browser. A picture of cards has nothing behind them, so it sits on a light and on a dark chat alike.
"""

import asyncio
import base64
import html
import importlib.util
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anki_mcp import design
from anki_mcp.safe_html import sanitize, sanitize_css

PHONE = 375  # px, the width of most iPhones
PER_SHEET = 12  # card sides on one picture
COLUMNS = 3
_EMPTY = re.compile(r"^(?:\s|</?(?:br|div)\s?/?>)*$")
_CLOZE = re.compile(r"\{\{c(\d+)::(.*?)\}\}", re.DOTALL)
_GAP = re.compile(r"\{\{c(\d+)::")
_MATH = re.compile(r"\\\(.*?\\\)|\\\[.*?\\\]", re.DOTALL)
_SECTION = re.compile(r"\{\{([#^])\s*([^{}]+?)\s*\}\}(.*?)\{\{/\s*\2\s*\}\}", re.DOTALL)
_VALUE = re.compile(r"\{\{([^{}#/^]+)\}\}")
_TAG = re.compile(r"<[^>]*>")
_HINT_SHUT = re.compile(r"<a class=hint[^>]*>.*?</a>(<div class=hint) style=\"display: none\"", re.DOTALL)
_SCRIPT = re.compile(r"<script\b.*?</script>", re.DOTALL)
_FONT = re.compile(r'url\("file:[^"]*/([\w-]+\.woff2?)"\)')  # how MathJax's styles name a font of its folder
_QT = Path(__file__).with_name("qt_photo.py")
ANKI_DEFAULT = (  # the styling of the note types Anki comes with
    ".card { font-family: arial; font-size: 20px; line-height: 1.5; text-align: center; color: black; "
    "background-color: white; }"
)


@dataclass(frozen=True)
class Shape:
    """What a note type gives its cards: the two sides of its first template, and the styling."""

    fields: tuple[str, ...]
    front: str
    back: str
    css: str
    cloze: bool = False

    @classmethod
    def of_design(cls, made: design.Design, css: str = "") -> "Shape":
        return cls(made.fields, made.front, made.back, css or design.styling(), made.cloze)

    @classmethod
    def of_model(cls, model: dict[str, Any]) -> "Shape":
        """From a note type as AnkiConnect returns it. Its templates and styling are the user's, or from a deck
        they downloaded, so only harmless formatting is kept."""
        names = tuple(f["name"] for f in sorted(model["flds"], key=lambda f: f["ord"]))
        first = min(model.get("tmpls") or [{}], key=lambda t: t.get("ord") or 0)
        front, back = sanitize(first.get("qfmt") or ""), sanitize(first.get("afmt") or "")
        return cls(names, front, back, sanitize_css(model.get("css") or ""), model.get("type") == 1)


def _gaps(value: str, number: int, answer: bool) -> str:
    """The text of a cloze card. Anki puts no markup into a formula, so a gap there is neither bold nor blue."""

    def gap(m: re.Match[str], markup: bool) -> str:
        text, _, hint = m[2].partition("::")
        if int(m[1]) != number:
            return f'<span class="cloze-inactive" data-ordinal="{m[1]}">{text}</span>' if markup else text
        shown = text if answer else f"[{hint or '...'}]"
        return f'<span class="cloze" data-ordinal="{m[1]}">{shown}</span>' if markup else shown

    value = _MATH.sub(lambda f: _CLOZE.sub(lambda m: gap(m, False), f[0]), value)
    return _CLOZE.sub(lambda m: gap(m, True), value)


def render(shape: Shape, fields: dict[str, str], number: int = 1) -> tuple[str, str]:
    """Front and back of a card, by the part of Anki's template language that note types use: fields, sections
    that depend on a field, FrontSide, and the filters cloze, hint, text and type."""

    def side(template: str, answer: bool, front: str = "") -> str:
        def section(m: re.Match[str]) -> str:
            empty = _EMPTY.match(fields.get(m[2], "")) is not None
            return side(m[3], answer, front) if empty == (m[1] == "^") else ""

        def value(m: re.Match[str]) -> str:
            *filters, name = (part.strip() for part in m[1].split(":"))
            if name == "FrontSide":
                return front
            text = fields.get(name, "")
            for kind in reversed(filters):
                if kind == "cloze":
                    text = _gaps(text, number, answer)
                elif kind == "hint" and text:
                    text = f'<a class=hint href="#">{name}</a><div class=hint style="display: none">{text}</div>'
                elif kind == "text":
                    text = html.escape(html.unescape(_TAG.sub("", text)), quote=False)
                elif kind == "type":
                    text = ""  # a box to type into, which a picture cannot use
            return text

        return _VALUE.sub(value, _SECTION.sub(section, template))

    front = side(shape.front, False)
    return front, side(shape.back, True, front)


def opened(back: str) -> str:
    """The back of a card after the button was tapped."""
    return _HINT_SHUT.sub(r"\1", back)


def sides(name: str, shape: Shape, fields: dict[str, str], open_it: bool = True) -> list[tuple[str, str]]:
    """What to show of a note: every back, with the explanation open, and the front where the back does not
    repeat it. A note with gaps makes one card per gap."""
    first = fields.get(shape.fields[0], "") if shape.fields else ""
    numbers = sorted({int(n) for n in _GAP.findall(first)}) if shape.cloze else [1]
    repeats = "{{FrontSide}}" in shape.back or shape.front.split("{{#", 1)[0] in shape.back
    out = []
    for number in numbers or [1]:
        front, back = render(shape, fields, number)
        back = opened(back) if open_it else back
        label = f"{name} c{number}" if shape.cloze else name
        out += [(f"{label} front", front)] if shape.cloze or not repeats else []
        out.append((label, back))
    return out


_CHECKS = r"""
const found = [], say = (card, text) => found.push(card.dataset.id + ': ' + text);
for (const card of document.querySelectorAll('.card')) {
  const edge = card.getBoundingClientRect().right - 12;
  for (const f of card.querySelectorAll('mjx-container')) {
    if (f.querySelector('mjx-merror, [data-mjx-error]')) say(card, 'broken formula: ' + f.textContent.slice(0, 60));
    if (f.scrollWidth > f.clientWidth + 3) say(card, `formula ${f.scrollWidth} px wide, ${f.clientWidth} fit`);
    else if (f.getBoundingClientRect().right > edge) say(card, 'formula runs off the card');
  }
  for (const c of card.querySelectorAll('pre')) if (c.scrollWidth > c.clientWidth + 1) say(card, 'code is too wide');
  for (const t of card.querySelectorAll('table')) if (t.getBoundingClientRect().right > edge) say(card, 'table is too wide');
  for (const i of card.querySelectorAll('img')) if (!i.naturalWidth) say(card, 'picture is missing: ' + (i.dataset.name || i.getAttribute('src').split('/').pop()));
  const prose = card.cloneNode(true);
  prose.querySelectorAll('pre, code, mjx-container').forEach(e => e.remove());
  const left = WITH_MATH ? /\\\(|\\\[|\*\*|==\w|```|\{\{c\d|\}\}|[\ue000-\uf8ff]/ : /\*\*|==\w|```|\{\{c\d|[\ue000-\uf8ff]/;
  if (left.test(prose.textContent)) say(card, 'markup shows as text: ' + prose.textContent.match(left)[0]);
  const more = card.querySelector('.more'), height = card.offsetHeight - (more ? more.offsetHeight + 14 : 0);
  if (height > 640) say(card, `${height} px high without the explanation, a phone shows 640`);
}
const cells = [...document.querySelectorAll('.cell')].map(cell => cell.getBoundingClientRect().bottom + scrollY);
document.body.dataset.report = JSON.stringify({found, height: Math.ceil(Math.max(0, ...cells)) + 12});
"""


_TAP = """<script>
for (const a of document.querySelectorAll('a.hint'))
  a.onclick = () => { a.style.display = 'none'; a.nextSibling.style.display = 'block'; return false; };
</script>"""  # a hint opens when it is tapped, as in Anki


def page(
    shown: list[tuple[str, str]],
    css: str,
    locate: Callable[[str], Path | None],
    web: Path | None,
    columns: int = 0,
    night: bool = False,
    ground: bool = True,
) -> str:
    """The page with these card sides (a name and the HTML of each). 'locate' says where a picture is, and the
    picture becomes part of the page. 'web' is Anki's folder with MathJax and reviewer.css: without it formulas
    stay as they were typed. Without 'columns' there are as many as the window has room for, up to three. Without
    'ground' nothing is behind the cards, for a picture that is see-through around them."""
    inside: dict[Path, str] = {}

    def picture(m: re.Match[str]) -> str:
        file = locate(html.unescape(m[1]))
        if not file:
            return m[0]
        if file not in inside:
            kind = mimetypes.guess_type(file.name)[0] or "image/png"
            inside[file] = f"data:{kind};base64,{base64.b64encode(file.read_bytes()).decode()}"
        return f'<img data-name="{html.escape(file.name)}" src="{inside[file]}"'

    cells = "".join(
        f'<div class="cell"><div class="name">{html.escape(name)}</div>'
        f'<div class="card{" nightMode" if night else ""}" data-id="{html.escape(name)}">{side}</div></div>'
        for name, side in shown
    )
    reviewer = (web / "css/reviewer.css").read_text(encoding="utf-8") if web else ""
    scripts = ""
    if web and _MATH.search(cells):  # MathJax is 1.3 MB, so only a page with formulas loads it
        mathjax = (web / "js/vendor/mathjax").resolve().as_uri()
        config = {
            "tex": {"displayMath": [["\\[", "\\]"]], "packages": {"[+]": ["noerrors", "mathtools"], "[-]": ["textmacros"]},
                    "processEscapes": False, "processEnvironments": False, "processRefs": False},
            "loader": {"load": ["[tex]/noerrors", "[tex]/mathtools"], "paths": {"mathjax": mathjax}},
            "options": {"enableMenu": False},
        }  # fmt: skip
        scripts = f'<script>MathJax = {json.dumps(config)}</script><script src="{mathjax}/tex-chtml-full.js"></script>'
    cells = re.sub(r'<img src="([^"]*)"', picture, cells)
    ready = "MathJax.startup.promise" if scripts else "Promise.resolve()"
    checks = _CHECKS.replace("WITH_MATH", "true" if web else "false")
    css = css.replace("46vh", "330px")  # of a phone, not of this page
    wide, narrow = 3 * PHONE + 24, 2 * PHONE + 12  # three and two cards next to each other
    layout = f"body {{ margin: 0; padding: 12px; column-gap: 12px; columns: {columns}; }}"
    if not columns:
        layout = f"""body {{ margin: 0 auto; padding: 12px; column-gap: 12px; columns: 3; max-width: {wide}px; }}
@media (max-width: {wide + 23}px) {{ body {{ columns: 2; max-width: {narrow}px; }} }}
@media (max-width: {narrow + 23}px) {{ body {{ columns: 1; max-width: {PHONE}px; }} }}"""
    behind = ("#000" if night else "#e5e5ea") if ground else "transparent"
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Card preview</title><style>{reviewer}{css}
html {{ background: {behind}; }}
{layout}
.cell {{ break-inside: avoid; padding-bottom: 12px; }}
.cell .card {{ width: {PHONE}px; max-width: 100%; margin: 0; border-radius: 10px; box-shadow: 0 0 0 1px rgba(128, 128, 128, .35); }}
.cell .name {{ font: 11px/16px -apple-system, "Segoe UI", sans-serif; color: #8e8e93; padding-left: 4px; }}
</style>{scripts}
<body>{cells}{_TAP}<script>
addEventListener('load', () => {ready}.then(() => {{ {checks} }}));
</script></body>"""


def _site_web(folder: Path) -> list[Path]:
    return sorted(folder.glob("lib/python3*/site-packages/_aqt/data/web"))


def anki_web(data: Path) -> Path | None:
    """The folder with MathJax and reviewer.css: of the Anki that runs this server, of an installed Anki (25.07 or
    newer), or what a cloud session unpacked into the plugin's folder from the package aqt. ANKI_WEB names another."""
    found: list[Path] = []
    if os.environ.get("ANKI_WEB"):
        found.append(Path(os.environ["ANKI_WEB"]).expanduser())
    spec = importlib.util.find_spec("_aqt")  # a folder without code: only its place is known
    found += [Path(place) / "data/web" for place in (spec.submodule_search_locations or []) if spec] if spec else []
    home = Path.home()
    bundled = "Anki.app/Contents/Frameworks/Python.framework/Versions/Current"
    for folder in (
        Path("/Applications") / bundled,
        home / "Applications" / bundled,
        Path("/usr/local/share/anki/python"),
        home / ".local/share/anki/python",
        home / "Library/Application Support/AnkiProgramFiles/.venv",
        Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "AnkiProgramFiles/.venv",
    ):
        found += _site_web(folder)
    found.append(data / "anki-web")
    return next((folder for folder in found if (folder / "js/vendor/mathjax/tex-chtml-full.js").is_file()), None)


def browser() -> str | None:
    """A browser that can take a picture of a page without showing a window. ANKI_MCP_BROWSER names another one."""
    names = ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")
    apps = ("Google Chrome", "Chromium", "Microsoft Edge", "Brave Browser")
    found = [shutil.which(name) for name in names]
    found += [f"{root}/Applications/{app}.app/Contents/MacOS/{app}" for root in ("", Path.home()) for app in apps]
    # The Chromium that Playwright brought: Claude's cloud sessions have it, and no other browser.
    found += [
        "/opt/pw-browsers/chromium",
        *map(str, sorted(Path.home().glob(".cache/ms-playwright/chromium-*/*/chrome"))),
    ]
    given = os.environ.get("ANKI_MCP_BROWSER")
    return given or next((path for path in found if path and Path(path).exists()), None)


def _anki_python() -> str | None:
    """A Python that has the browser engine of Anki: this one, or the one of an installed Anki."""
    if importlib.util.find_spec("PyQt6") and importlib.util.find_spec("PyQt6.QtWebEngineWidgets"):
        return sys.executable
    home = Path.home()
    bundled = "Anki.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
    places = [
        Path("/Applications") / bundled,
        home / "Applications" / bundled,
        Path("/usr/local/share/anki/python/bin/python3"),
        home / ".local/share/anki/python/bin/python3",
        home / "Library/Application Support/AnkiProgramFiles/.venv/bin/python",
        Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "AnkiProgramFiles/.venv/bin/python",
    ]
    return next((str(place) for place in places if place.is_file()), None)


def engine() -> str:
    """What takes the pictures on this computer: "a browser", "Anki's browser engine", or nothing."""
    return "a browser" if browser() else "Anki's browser engine" if _anki_python() else ""


def show(page: Path) -> bool:
    """Open the page in the user's browser. False where there is no desktop to open it on, as in a cloud session."""
    if sys.platform == "darwin":
        command = ["open", str(page)]
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        command = ["xdg-open", str(page)]
    else:
        return False
    quiet = subprocess.DEVNULL  # this server talks to its client over its own input and output
    try:
        opener = subprocess.Popen(command, stdin=quiet, stdout=quiet, stderr=quiet, start_new_session=True)
    except OSError:
        return False
    try:
        return opener.wait(timeout=5) == 0
    except subprocess.TimeoutExpired:
        return True  # some desktops keep the opener alive for as long as the browser runs


def photograph(document: str, target: Path, columns: int = COLUMNS, scale: int = 1) -> list[str] | None:
    """Take the picture of a page and return what does not fit on its cards. None if nothing on this computer can
    take it. The first run measures the page, the second one takes a window of that size."""
    width = (PHONE + 12) * columns + 12
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "page.html"
        file.write_text(document, encoding="utf-8")
        if chrome := browser():
            return _with_chrome(chrome, file, target, width, scale)
        if python := _anki_python():
            return _with_qt(python, file, target, width)
    return None


def _chrome(chrome: str, file: Path, *options: str) -> str:
    """Let a Chrome without a window open the page, and return what it prints."""
    command = [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
               f"--user-data-dir={file.parent}/profile", "--virtual-time-budget=20000", "--no-first-run",
               "--proxy-server=127.0.0.1:9"]  # nothing listens there, so no card can load anything  # fmt: skip
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        command.append("--no-sandbox")  # Chrome refuses to run as root with it, as in a container
    done = subprocess.run(
        [*command, *options, file.as_uri()],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return done.stdout


def _with_chrome(chrome: str, file: Path, target: Path, width: int, scale: int) -> list[str]:
    try:
        found = re.search(r'data-report="([^"]*)"', _chrome(chrome, file, f"--window-size={width},1000", "--dump-dom"))
        if not found:
            return ["the page did not finish, so there is no picture"]
        report = json.loads(html.unescape(found[1]))
        size = f"--window-size={width},{report['height']}"
        see_through = "--default-background-color=00000000"  # where the page has no ground of its own
        _chrome(chrome, file, size, f"--force-device-scale-factor={scale}", see_through, f"--screenshot={target}")
    except (OSError, subprocess.TimeoutExpired) as problem:
        return [f"the browser did not take the picture ({type(problem).__name__})"]
    return report["found"]


def _with_qt(python: str, file: Path, target: Path, width: int) -> list[str]:
    try:
        done = subprocess.run(
            [python, str(_QT), str(file), str(target), str(width)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as problem:
        return [f"Anki's browser engine did not take the picture ({type(problem).__name__})"]
    if done.returncode != 0 or not target.is_file():
        return ["Anki's browser engine did not take the picture"]
    return [line for line in done.stdout.splitlines() if line and line != "fits"]


def typeset(document: str, web: Path) -> str | None:
    """The page as a browser leaves it once the formulas are set, with MathJax's fonts inside and without its
    script: one file that shows the same on every device. None if the page has no formulas or nothing on this
    computer can set them. Then the page stays as it is, and its formulas only show on this computer."""
    if "tex-chtml-full.js" not in document:
        return None
    with tempfile.TemporaryDirectory() as folder:
        file, done = Path(folder) / "page.html", Path(folder) / "set.html"
        file.write_text(document, encoding="utf-8")
        try:
            if chrome := browser():
                text = _chrome(chrome, file, "--window-size=1173,1000", "--dump-dom")
            elif python := _anki_python():
                command = [python, str(_QT), str(file), str(done), "1173"]
                subprocess.run(command, capture_output=True, timeout=120, check=False)
                text = done.read_text(encoding="utf-8") if done.is_file() else ""
            else:
                return None
        except (OSError, subprocess.TimeoutExpired):
            return None
    if "data-report=" not in text:  # the page did not finish
        return None
    fonts = {file.name: file for file in (web / "js/vendor/mathjax").rglob("*.woff*")}

    def font(m: re.Match[str]) -> str:
        if m[1] not in fonts:
            return m[0]
        data = base64.b64encode(fonts[m[1]].read_bytes()).decode()
        return f'url("data:font/{fonts[m[1]].suffix[1:]};base64,{data}")'

    text = _SCRIPT.sub(lambda m: m[0] if m[0] == _TAP else "", text)  # MathJax has done its work
    return re.sub(r' data-report="[^"]*"', "", _FONT.sub(font, text), count=1)


@dataclass
class Sheets:
    """What a preview made."""

    pictures: list[tuple[Path, list[str]]]  # each picture and the names of the cards on it
    page: Path  # all cards on one page, for the user to open
    problems: list[str]  # what does not fit, by card
    note: str = ""  # why there is no picture, or why formulas are not set


async def sheets(
    groups: list[tuple[str, list[tuple[str, str]]]],
    locate: Callable[[str], Path | None],
    folder: Path,
    name: str,
    data: Path,
    night: bool = False,
    most: int = 5,
    scale: int = 1,
    written: Path | None = None,
) -> Sheets:
    """Write the page '<name>.html' and the pictures '<name>-1.png' and so on into the folder. In dark mode the
    name ends in '-dark', so that both can be there.

    The card sides come grouped by their styling: one page can only have one. 'most' is how many pictures are
    taken at once. Claude reads every picture, and each costs as much as two pages of text. 'written' is the page
    if another call has made it, and then none is written.
    """
    folder.mkdir(parents=True, exist_ok=True)
    name += "-dark" if night else ""
    for old in folder.glob(f"{name}-*.png"):
        if old.stem[len(name) + 1 :].isdigit():  # not the dark ones of the same cards
            old.unlink()
    web = anki_web(data)
    if not written:
        whole = [page(shown, css, locate, web, night=night) for css, shown in groups]
        if web and engine():
            whole = [await asyncio.to_thread(typeset, document, web) or document for document in whole]
        # One file for the user. Several stylings stand below each other, each in a frame of its own.
        frames = "".join(
            f'<iframe srcdoc="{html.escape(document)}" style="width:100%;height:95vh;border:0"></iframe>'
            for document in whole
        )
        written = folder / f"{name}.html"
        phone = '<meta name="viewport" content="width=device-width, initial-scale=1">'
        written.write_text(
            whole[0] if len(whole) == 1 else f"<!doctype html><meta charset=utf-8>{phone}{frames}", encoding="utf-8"
        )
    parts = [(css, shown[at : at + PER_SHEET]) for css, shown in groups for at in range(0, len(shown), PER_SHEET)]
    out = Sheets([], written, [])
    if not engine():
        out.note = (
            "No picture: this computer has neither Chrome, Chromium, Edge or Brave nor an Anki with its browser "
            "engine. The page is written, the user can open it."
        )
        return out
    if not web:
        out.note = (
            "No Anki was found on this computer, so formulas show as they were typed. Step 9 of the check-setup skill "
            "says how to get them drawn without Anki."
        )
    for number, (css, shown) in enumerate(parts[:most], start=1):
        picture = folder / f"{name}-{number}.png"
        columns = min(COLUMNS, len(shown))
        document = page(shown, css, locate, web, columns, night, ground=False)
        found = await asyncio.to_thread(photograph, document, picture, columns, scale)
        out.problems += found or []
        if picture.is_file():
            out.pictures.append((picture, [label for label, _ in shown]))
    if len(parts) > most:
        left = [label for _, shown in parts[most:] for label, _ in shown]
        out.note += f" Not on a picture yet, ask for them next: {left[0]} to {left[-1]}."
    return out
