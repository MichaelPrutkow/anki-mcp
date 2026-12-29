"""The preview: note types rendered without Anki, and what of a card may reach the page."""

import json
from pathlib import Path

import pytest
from fake_anki import MODELS, STOCK_CSS
from PIL import Image

from anki_mcp import design, preview
from anki_mcp.preview import Shape, opened, page, render, sides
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


def test_the_page_shows_pictures_from_the_computer_only(tmp_path: Path) -> None:
    Image.new("RGB", (4, 4)).save(tmp_path / "heart.png")
    shown = [("#1", '<img src="heart.png"> <img src="gone.png">')]
    document = page(
        shown,
        ".card { color: red; height: 46vh; }",
        lambda name: tmp_path / name if name == "heart.png" else None,
        None,
        night=True,
    )
    assert f'<img src="{(tmp_path / "heart.png").as_uri()}">' in document and '<img src="gone.png">' in document
    assert 'class="card nightMode" data-id="#1"' in document and "330px" in document and "MathJax" not in document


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
    # without an Anki on the computer: what a cloud session put into the plugin's folder
    monkeypatch.setenv("ANKI_WEB", str(tmp_path / "nowhere"))
    monkeypatch.setattr(preview.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(preview, "_site_web", lambda folder: [])
    assert preview.anki_web(tmp_path / "data") is None
    web.rename(tmp_path / "anki-web")
    assert preview.anki_web(tmp_path) == tmp_path / "anki-web"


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
