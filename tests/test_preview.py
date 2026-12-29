"""The preview: note types rendered without Anki, and what of a card may reach the page."""

import base64
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_anki import MODELS, STOCK_CSS
from PIL import Image

from anki_mcp import design, preview
from anki_mcp.preview import Shape, opened, page, render, sides, typeset
from anki_mcp.safe_html import sanitize, sanitize_css

pytestmark = pytest.mark.anyio

BASIC = Shape.of_model({**MODELS[0], "css": STOCK_CSS})
CLOZE = Shape.of_model({**MODELS[1], "css": STOCK_CSS})


@pytest.mark.parametrize(
    ("field", "kept"),
    [
        ('<b onclick="x()">bold</b> <script>alert(1)</script>text', "<b>bold</b> text"),
        ('<img src="heart.png" onerror="x()" width="900">', '<img src="heart.png">'),
        ('<img src="https://example.com/a.png"> <img src="data:image/png;base64,AAAA">', "[image] [image]"),
        ('<img src="../../secret.png">', "[image]"),
        ('<a href="javascript:x()">link</a>', "<a>link</a>"),
        (
            '<div class="q" id="answer" style="color: red; position: fixed; background: url(x)">x</div>',
            '<div class="q" id="answer" style="color:red">x</div>',
        ),
        ('<font color="#ff0000">red</font>', '<span style="color:#ff0000">red</span>'),
        ("<iframe src=x>inside</iframe><style>.card{}</style>after", "after"),
        ("<td colspan=2 rowspan=x>cell</td>", '<td colspan="2">cell</td>'),
        ("a &lt; b <unknown>kept text</unknown>", "a &lt; b kept text"),
        ("<b>open <i>both", "<b>open <i>both</i></b>"),
        (r"\(a &lt; b\) {{c1::gap}} <br> <hr id=answer>", r'\(a &lt; b\) {{c1::gap}} <br> <hr id="answer">'),
    ],
)
def test_only_harmless_formatting_reaches_the_page(field: str, kept: str) -> None:
    assert sanitize(field) == kept


def test_a_styling_fetches_nothing() -> None:
    css = '@import url("https://example.com/font.css");\n.card { background: url(https://example.com/x.png); }\n.a { background: url("_paper.png") }'
    assert sanitize_css(css) == '\n.card { background: none; }\n.a { background: url("_paper.png") }'
    assert "</style>" not in sanitize_css(".card::after { content: '</style><script>x</script>' }")


def test_the_design_and_every_example_survive_unchanged() -> None:
    for made in design.NOTE_TYPES.values():
        assert sanitize(made.front) == made.front and sanitize(made.back) == made.back
    pinned = json.loads((Path(__file__).parent / "data" / "examples-html.json").read_text(encoding="utf-8"))
    for card in pinned.values():
        for value in card.values():
            assert sanitize(value) == value


def test_a_stock_note_type_is_rendered_like_anki_does() -> None:
    front, back = render(BASIC, {"Front": "Why?", "Back": "<b>So.</b>"})
    assert front == "Why?" and back == 'Why?\n\n<hr id="answer">\n\n<b>So.</b>'
    assert sides("#1", BASIC, {"Front": "Why?", "Back": "<b>So.</b>"}) == [("#1", back)]  # the back repeats the front

    fields = {"Text": r"{{c1::Rome::city}} is on the {{c2::Tiber}}, \(x = {{c1::1}}\)", "Back Extra": "since 753 BC"}
    front, back = render(CLOZE, fields, 1)
    assert (
        front
        == r'<span class="cloze" data-ordinal="1">[city]</span> is on the <span class="cloze-inactive" data-ordinal="2">Tiber</span>, \(x = [...]\)'
    )
    assert back.startswith('<span class="cloze" data-ordinal="1">Rome</span> is on the') and back.endswith(
        r"\(x = 1\)<br>" + "\nsince 753 BC"
    )
    assert [name for name, _ in sides("#2", CLOZE, fields)] == ["#2 c1 front", "#2 c1", "#2 c2 front", "#2 c2"]


def test_sections_and_filters_of_a_users_template() -> None:
    shape = Shape(
        ("Front", "Back", "Extra"),
        "{{#Extra}}<i>{{text:Extra}}</i>{{/Extra}}{{^Extra}}no extra{{/Extra}} {{Front}} {{type:Back}}",
        "{{FrontSide}}<hr id=answer>{{Back}}{{#Extra}}{{hint:Extra}}{{/Extra}}",
        "",
    )
    front, back = render(shape, {"Front": "Q", "Back": "A", "Extra": "<b>more</b> &amp; more"})
    assert front == "<i>more &amp; more</i> Q "
    assert back.endswith(
        '<hr id=answer>A<a class=hint href="#">Extra</a><div class=hint style="display: none"><b>more</b> &amp; more</div>'
    )
    assert opened(back).endswith("<hr id=answer>A<div class=hint><b>more</b> &amp; more</div>")
    assert (
        render(shape, {"Front": "Q", "Back": "A", "Extra": "<br>"})[0] == "no extra Q "
    )  # an empty field, as Anki sees it


def test_pictures_from_the_computer_are_inside_the_page(tmp_path: Path) -> None:
    Image.new("RGB", (4, 4)).save(tmp_path / "heart.png")
    shown = [("#1", '<img src="heart.png"> <img src="heart.png"> <img src="gone.png">')]
    document = page(
        shown,
        ".card { color: red; height: 46vh; }",
        lambda name: tmp_path / name if name == "heart.png" else None,
        None,
        night=True,
    )
    inside = base64.b64encode((tmp_path / "heart.png").read_bytes()).decode()
    assert document.count(f'<img data-name="heart.png" src="data:image/png;base64,{inside}">') == 2
    assert '<img src="gone.png">' in document and str(tmp_path) not in document  # no path of this computer
    assert 'class="card nightMode" data-id="#1"' in document and "330px" in document and "MathJax" not in document


def test_the_page_fits_a_phone_and_a_picture_has_nothing_behind_the_cards() -> None:
    for_the_user = page([("#1", "x")], "", lambda _: None, None)
    assert "width=device-width" in for_the_user and "html { background: #e5e5ea; }" in for_the_user
    assert "columns: 3; max-width: 1149px" in for_the_user and "(max-width: 785px) { body { columns: 1;" in for_the_user
    assert "html { background: #000; }" in page([("#1", "x")], "", lambda _: None, None, night=True)
    for_a_picture = page([("#1", "x")], "", lambda _: None, None, 2, night=True, ground=False)
    assert "html { background: transparent; }" in for_a_picture and "columns: 2; }" in for_a_picture
    assert "@media" not in for_a_picture


def test_mathjax_comes_from_the_folder_of_an_anki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    web = tmp_path / "web"
    (web / "js/vendor/mathjax").mkdir(parents=True)
    (web / "js/vendor/mathjax/tex-chtml-full.js").write_text("// MathJax")
    (web / "css").mkdir()
    (web / "css/reviewer.css").write_text(".cloze { font-weight: bold; }")
    monkeypatch.setenv("ANKI_WEB", str(web))
    assert preview.anki_web(tmp_path) == web
    document = page([("#1", r"\(x\)")], "", lambda _: None, web)
    assert (
        ".cloze { font-weight: bold; }" in document
        and f"{web.as_uri()}/js/vendor/mathjax/tex-chtml-full.js" in document
    )
    plain = page([("#1", "no formula")], "", lambda _: None, web)  # a page without formulas does not load it
    assert ".cloze { font-weight: bold; }" in plain and "tex-chtml-full.js" not in plain
    # without an Anki on the computer: what a cloud session put into the plugin's folder
    monkeypatch.setenv("ANKI_WEB", str(tmp_path / "nowhere"))
    monkeypatch.setattr(preview.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(preview, "_site_web", lambda folder: [])
    assert preview.anki_web(tmp_path / "data") is None
    web.rename(tmp_path / "anki-web")
    assert preview.anki_web(tmp_path) == tmp_path / "anki-web"


def test_a_page_with_formulas_is_set_once_and_needs_nothing_else(tmp_path: Path, monkeypatch) -> None:
    web = tmp_path / "web"
    fonts = web / "js/vendor/mathjax/output/chtml/fonts/woff-v2"
    fonts.mkdir(parents=True)
    (web / "js/vendor/mathjax/tex-chtml-full.js").write_text("// MathJax")
    (web / "css").mkdir()
    (web / "css/reviewer.css").write_text("")
    (fonts / "MathJax_Main-Regular.woff").write_bytes(b"main")
    document = page([("#1", r"\(x\)")], "", lambda _: None, web)
    opened_by = []

    def chrome(browser: str, file: Path, *options: str) -> str:
        """What Chrome prints: the page with the formula set, MathJax's styles, and every script still there."""
        opened_by.append((browser, file.read_text(encoding="utf-8"), options))
        there = f"{web.as_uri()}/js/vendor/mathjax/output/chtml/fonts/woff-v2"
        styles = (
            f'<style id="MJX-CHTML-styles">@font-face {{ font-family: MJXTEX; src: url("{there}/MathJax_Main-Regular.woff") '
            f'format("woff"); }} @font-face {{ font-family: MJXNONE; src: url("{there}/gone.woff") format("woff"); }}</style>'
        )
        set_page = document.replace(r"\(x\)", "<mjx-container>x</mjx-container>").replace(
            "</style>", "</style>" + styles, 1
        )
        return set_page.replace("<body>", '<body data-report="{&quot;found&quot;:[],&quot;height&quot;:40}">')

    monkeypatch.setattr(preview, "browser", lambda: "/a/chrome")
    monkeypatch.setattr(preview, "_chrome", chrome)
    done = typeset(document, web)
    assert done and opened_by[0][0] == "/a/chrome" and opened_by[0][1] == document and "--dump-dom" in opened_by[0][2]
    assert "<mjx-container>x</mjx-container>" in done and "data-report" not in done
    assert f'src: url("data:font/woff;base64,{base64.b64encode(b"main").decode()}")' in done
    assert "tex-chtml-full.js" not in done and "MathJax =" not in done and done.count("<script") == 1
    assert "a.hint" in done  # what opens a hint is all that is left of the scripts
    assert done.count("file:") == 1 and "gone.woff" in done  # a font that is not there keeps its name
    # nothing to set, a page that did not finish, no browser at all
    assert typeset(page([("#1", "plain")], "", lambda _: None, web), web) is None and len(opened_by) == 1
    monkeypatch.setattr(preview, "_chrome", lambda browser, file, *options: document)
    assert typeset(document, web) is None
    monkeypatch.setattr(preview, "browser", lambda: None)
    monkeypatch.setattr(preview, "_anki_python", lambda: None)
    assert typeset(document, web) is None


def test_the_page_opens_with_what_the_desktop_has(
    show_for_real: Callable[[Path], bool], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[list[str]] = []
    ends: list[int | None] = [0]

    class Opener:
        def __init__(self, command: list[str], **how: object) -> None:
            assert how["stdin"] == how["stdout"] == how["stderr"] == subprocess.DEVNULL  # the server's own pipes
            started.append(command)

        def wait(self, timeout: float) -> int:
            if ends[0] is None:
                raise subprocess.TimeoutExpired("open", timeout)
            return ends[0]

    def nothing_there(command: list[str], **how: object) -> None:
        raise FileNotFoundError(command[0])

    file = tmp_path / "cards.html"
    monkeypatch.setattr(preview.subprocess, "Popen", Opener)
    monkeypatch.setattr(preview.sys, "platform", "darwin")
    assert show_for_real(file) and started == [["open", str(file)]]
    monkeypatch.setattr(preview.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert not show_for_real(file) and len(started) == 1  # a cloud session has no desktop: nothing is started
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert show_for_real(file) and started[1] == ["xdg-open", str(file)]
    ends[0] = 3
    assert not show_for_real(file)  # the desktop has nothing that opens a page
    ends[0] = None
    assert show_for_real(file)  # an opener that stays for as long as the browser runs
    monkeypatch.setattr(preview.subprocess, "Popen", nothing_there)
    assert not show_for_real(file)


@pytest.mark.skipif(
    not (preview.engine() and preview.anki_web(Path.home() / ".anki-mcp")),
    reason="needs a browser and an Anki's MathJax",
)
async def test_a_browser_sets_the_formulas_into_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "typeset", typeset)  # the real one
    Image.new("RGB", (40, 30), "red").save(tmp_path / "dot.png")
    shape = Shape.of_design(design.NOTE_TYPES["basic"])
    fields = {
        "Front": r'Why is \(x^2\) never negative? <img src="dot.png">',
        "Back": r"<b>A square.</b> \[x \cdot x \ge 0\]",
    }
    shown = sides("#1", shape, {name: fields.get(name, "") for name in shape.fields})
    made = await preview.sheets(
        [(design.styling(), shown)], lambda name: tmp_path / name, tmp_path, "cards", Path.home() / ".anki-mcp"
    )
    written = made.page.read_text(encoding="utf-8")
    assert made.problems == [] and written.count("<mjx-container") == 2 and "data:font/woff;base64," in written
    assert "file:" not in written and "tex-chtml-full.js" not in written and str(tmp_path) not in written
    assert 'data-name="dot.png" src="data:image/png;base64,' in written and written.count("<script") == 1
    with Image.open(made.pictures[0][0]) as sheet:
        assert sheet.convert("RGBA").getpixel((1, 1))[3] == 0


async def test_many_cards_come_twelve_sides_a_picture_and_five_pictures_a_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def photograph(document: str, target: Path, columns: int = 3, scale: int = 1) -> list[str]:
        Image.new("RGB", (30, 20), "white").save(target)
        return []

    monkeypatch.setattr(preview, "photograph", photograph)
    monkeypatch.setattr(preview, "engine", lambda: "a browser")
    shown = [(f"#{n}", f"card {n}") for n in range(1, 71)]
    made = await preview.sheets(
        [("/* one */", shown[:65]), ("/* two */", shown[65:])], lambda _: None, tmp_path, "cards", tmp_path
    )
    assert [len(names) for _, names in made.pictures] == [12, 12, 12, 12, 12]
    assert "Not on a picture yet, ask for them next: #61 to #70." in made.note
    assert made.page.read_text().count("<iframe") == 2  # one frame per styling
    (tmp_path / "cards-9.png").write_bytes(b"old")
    await preview.sheets([("", shown[:3])], lambda _: None, tmp_path, "cards", tmp_path)
    assert sorted(p.name for p in tmp_path.glob("cards-*.png")) == [
        "cards-1.png"
    ]  # pictures of the run before are gone
    # dark mode has files of its own, and a page that is there is not written again
    (tmp_path / "cards-dark-7.png").write_bytes(b"old")
    dark = await preview.sheets([("", shown[:3])], lambda _: None, tmp_path, "cards", tmp_path, night=True)
    assert dark.page == tmp_path / "cards-dark.html" and "nightMode" in dark.page.read_text()
    assert sorted(p.name for p in tmp_path.glob("cards-*.png")) == ["cards-1.png", "cards-dark-1.png"]
    await preview.sheets([("", shown[:3])], lambda _: None, tmp_path, "cards", tmp_path)
    assert (tmp_path / "cards-dark-1.png").is_file()  # the light run leaves the dark pictures
    other = await preview.sheets(
        [("", shown[:3])], lambda _: None, tmp_path, "shown", tmp_path, written=tmp_path / "cards.html"
    )
    assert other.page == tmp_path / "cards.html" and not (tmp_path / "shown.html").exists()
