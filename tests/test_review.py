"""The review view: what the server sends it, what it accepts from it, and what Claude gets to see."""

import base64
import io
import re
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from fake_anki import FakeAnki
from mcp.client import Client
from mcp.client.extension import advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID
from PIL import Image
from test_tools import BASIC, CLOZE, IMAGES, Dialog, call, draft_id, fails

from anki_mcp import review
from anki_mcp.anki import NoteType
from anki_mcp.drafts import DraftCard
from anki_mcp.images import ImageStore
from anki_mcp.review import MATH_SLOT, VIEW, card_view, field_html
from anki_mcp.safe_html import sanitize
from anki_mcp.server import mcp

pytestmark = pytest.mark.anyio

SHOWS_APPS = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})
VIEW_TOOLS = {"review_cards", "review_image", "review_submit"}


@pytest.fixture
async def claude(anki: FakeAnki) -> AsyncGenerator[Client, None]:
    """A client that shows MCP Apps, as the Claude app does."""
    async with Client(mcp, extensions=[SHOWS_APPS]) as c:
        yield c


async def view_call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content or {}


# --- safe HTML -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "safe"),
    [
        ("Hello <b>world</b><br>a &lt; b &amp; c", "Hello <b>world</b><br>a &lt; b &amp; c"),
        ('<img src="x.png" onerror="alert(1)">', '<img data-image="x.png">'),
        ("<IMG SRC='a b.png' width=300>", '<img data-image="a b.png">'),
        ('<img src="https://evil.example/x.png"> <img src="data:image/png;base64,AAA=">', "[image] [image]"),
        ('<img src="../secret.png"><img src="file:///etc/passwd">', "[image][image]"),
        ("<script>alert(1)</script>after", "after"),
        ("<svg><script>x</script><img src=x onerror=y></svg>ok", "ok"),
        ("<math><mi>x</mi></math>ok", "ok"),
        ("<style>body{display:none}</style><iframe src=x></iframe>ok", "ok"),
        ("<textarea><img src=x onerror=1></textarea>ok", "ok"),
        ('<noscript><p title="</noscript><img src=x onerror=alert(1)>">', ""),
        ("<scr<script>ipt>alert(1)</scr</script>ipt>", "ipt&gt;alert(1)ipt&gt;"),
        ('<a href="javascript:alert(1)">link</a>', "link"),
        ('<p onclick="x()" class="cloze" id="a">p</p>', "<p>p</p>"),
        ("<embed src=x><link rel=stylesheet href=x><meta http-equiv=refresh><base href=x><input onfocus=x>t", "t"),
        ('<div style="color:red; background:url(http://x); position:fixed">x</div>', '<div style="color:red">x</div>'),
        ('<div style="color:expression(alert(1))">x</div>', "<div>x</div>"),
        ('<span style="color: rgb(255, 0, 0); FONT-WEIGHT: bold">x</span>', None),
        ('<font color="#ff0000">rot</font>', '<span style="color:#ff0000">rot</span>'),
        ("<b><i>open", "<b><i>open</i></b>"),
        ("</b>stray<ul><li>a<li>b</ul>", "stray<ul><li>a<li>b</li></li></ul>"),
        (
            '<table><tr><td colspan="2" rowspan="x">c</td></tr></table>',
            '<table><tr><td colspan="2">c</td></tr></table>',
        ),
        ("a < b and c > d <3", "a &lt; b and c &gt; d &lt;3"),
        ("<!-- c --><?pi?><!DOCTYPE html>x", "x"),
    ],
)
def test_fields_are_written_out_again_from_a_short_list_of_tags(field: str, safe: str | None) -> None:
    if safe is None:
        safe = '<span style="color:rgb(255, 0, 0);font-weight:bold">x</span>'
    assert sanitize(field) == safe
    if "data-image" not in safe:  # an image has lost its src for good
        assert sanitize(safe) == safe  # nothing left to take out


def test_nothing_a_browser_would_run_survives() -> None:
    hostile = (
        "<img src=x onerror=alert(1)><svg/onload=alert(1)><body onload=alert(1)><details open ontoggle=alert(1)>"
        '<a href="javascript:alert(1)">x</a><form action="javascript:alert(1)"><button formaction=x>b</button>'
        "<object data=x></object><video src=x onerror=alert(1)></video><img src='x.png' style='x:y' srcset='e 1x'>"
        "<div style=\"background-image: url('javascript:alert(1)')\">d</div><marquee onstart=alert(1)>m</marquee>"
    )
    safe = sanitize(hostile)
    assert not re.search(r"\bon\w+\s*=|javascript:|<script|<svg|url\(|srcset|action|\bsrc=", safe, re.IGNORECASE)


# --- cards as the view shows them ----------------------------------------------------


def test_cloze_answers_are_marked_and_hints_dropped() -> None:
    assert field_html("{{c1::AES}} ist ein {{c2::SPN::Struktur}}") == (
        '<span class="cloze">AES</span> ist ein <span class="cloze">SPN</span>'
    )
    assert field_html("{{c1::<b>fett</b>}}") == '<span class="cloze"><b>fett</b></span>'
    nested = field_html("{{c1::außen {{c2::innen::tipp}} weiter}}")
    assert nested == '<span class="cloze">außen <span class="cloze">innen</span> weiter</span>'
    assert field_html("std::vector und {{c1::offen") == "std::vector und {{c1::offen"  # no cloze in Anki either
    assert field_html("x }} y") == "x }} y"
    # What Anki does with '}}' inside a formula is what the user has to see.
    early = field_html("{{c1::\\(\\frac{a}{b}}\\)}}")
    assert "\\frac{a}{b</span>" in early and early.endswith("}}")


def test_formulas_are_marked_without_their_delimiters() -> None:
    assert field_html("Laufzeit \\(O(n \\log n)\\)") == 'Laufzeit <span class="tex">O(n \\log n)</span>'
    assert field_html("\\[a &lt; b\\]") == '<span class="tex tex-block">a &lt; b</span>'
    assert field_html("\\({{c1::x^2}}\\)") == '<span class="tex"><span class="cloze">x^2</span></span>'


def card(note_type: str, **fields: str) -> DraftCard:
    return DraftCard(n=1, deck="Math", note_type=note_type, fields=fields)


def test_a_card_is_split_into_front_and_back(tmp_path: Path) -> None:
    images = ImageStore(tmp_path)
    basic = NoteType("Basic", "basic", ("Front", "Back", "Extra"), front=("Front",))
    view = card_view(card("Basic", Front="Was?", Back="Das", Extra="<br>"), basic, images)
    assert view == {"n": 1, "front": ["Was?"], "back": ["Das"], "low_res": None, "note": None}
    # Without the templates (a note type gone from Anki), the first field is the front.
    assert card_view(card("Gone", A="a", B="b"), None, images)["front"] == ["a"]
    cloze = NoteType("Cloze", "cloze", ("Text", "Back Extra"), front=("Text",))
    view = card_view(card("Cloze", **{"Text": "{{c1::a}}", "Back Extra": ""}), cloze, images)
    assert view["front"] == ['<span class="cloze">a</span>'] and view["back"] == []


def test_a_small_image_is_reported(tmp_path: Path) -> None:
    images = ImageStore(tmp_path)
    images.save(Image.new("RGB", (170, 44), "white"), "tiny")
    images.save(Image.new("RGB", (800, 600), "white"), "big")
    basic = NoteType("Basic", "basic", ("Front", "Back"), front=("Front",))
    view = card_view(card("Basic", Front='<img src="big.png">', Back='<img src="tiny.png">'), basic, images)
    assert view["low_res"] == {"width": 170, "height": 44}
    assert view["back"] == ['<img data-image="tiny.png">']
    view = card_view(card("Basic", Front='<img src="big.png"><img src="gone.png">', Back="b"), basic, images)
    assert view["low_res"] is None


# --- who gets which tools ------------------------------------------------------------


async def test_only_a_client_with_the_view_gets_its_tools(client: Client, claude: Client) -> None:
    # Claude must never hold the tools that decide for the user. A client that shows the view hides them
    # from Claude itself (visibility "app"); any other client would pass them on.
    plain = {tool.name: tool for tool in (await client.list_tools()).tools}
    shown = {tool.name: tool for tool in (await claude.list_tools()).tools}
    assert not VIEW_TOOLS & set(plain) and VIEW_TOOLS <= set(shown)
    assert set(shown) - set(plain) == VIEW_TOOLS
    for name in VIEW_TOOLS:
        assert shown[name].meta == {"ui": {"visibility": ["app"]}}
    assert shown["draft_review"].meta == {"ui": {"resourceUri": VIEW}, "ui/resourceUri": VIEW}
    assert plain["draft_review"].annotations.read_only_hint and not shown["review_submit"].annotations.read_only_hint


async def test_the_view_tools_refuse_a_client_without_the_view(client: Client, anki: FakeAnki) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic"))
    for name, args in (
        ("review_cards", {"cards": [1]}),
        ("review_image", {"card": 1, "name": "x.png"}),
        ("review_submit", {"keep": [1]}),
    ):
        assert "Only the review view" in await fails(client, name, draft_id=draft, **args)
    await call(client, "draft_commit", draft_id=draft)  # nothing was approved: no dialog here, as it cannot ask


async def test_the_view_is_one_page_that_loads_nothing(claude: Client) -> None:
    resources = {str(r.uri): r for r in (await claude.list_resources()).resources}
    assert resources[VIEW].mime_type == APP_MIME_TYPE
    page = (await claude.read_resource(VIEW)).contents[0]
    assert page.mime_type == APP_MIME_TYPE and page.text.startswith("<!doctype html>")
    # The privacy policy lists every request the plugin makes. The view makes none: the only addresses in
    # it are the names of XML namespaces, and what its styles refer to is written into them.
    namespaces = {"1999/xhtml", "1998/Math/MathML", "2000/svg"}
    assert set(re.findall(r"https?://[^\s\"'<>)]+", page.text)) == {f"http://www.w3.org/{name}" for name in namespaces}
    # Temml's parser has a method named fetch; what must not be there is a call of the browser's.
    assert not re.search(
        r"<(?:link|iframe|object|embed)\b|<script[^>]*\bsrc=|@import|(?<![.\w])fetch\((?!\)\{)|XMLHttpRequest|\beval\(",
        page.text,
    )
    assert not re.search(r"\burl\((?![\"']data:|%23)", page.text)


async def test_the_view_brings_what_renders_formulas(claude: Client) -> None:
    # The view can load no file, so Temml is part of the page: the library, its styles with their font, and
    # the extension for chemistry, which Anki's MathJax has as well.
    page = (await claude.read_resource(VIEW)).contents[0].text
    assert MATH_SLOT not in page and page.count("<!doctype html>") == 1
    assert "var temml=" in page and '__defineMacro("\\\\ce"' in page
    assert "url('data:font/woff2;base64," in page and "Copyright (c) 2020 Ron Kok" in page
    assert page.index("var temml=") < page.index("temml.render(")  # there before the view asks for it
    # A file of 256 KiB or more is held back by the plugin directory (test_files_fit_the_plugin_directory).
    assert Path(review.__file__).with_name("review_math.html").stat().st_size < 256 * 1024


# --- the review ----------------------------------------------------------------------


async def test_claude_gets_the_cards_as_text_where_the_view_cannot_show(client: Client) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic", echo=False))
    result = await client.call_tool("draft_review", {"draft_id": draft})
    text = result.content[0].text
    assert result.structured_content is None
    assert "cannot show the review view" in text and "#1 Basic" in text and "#2 Cloze (c1, c2)" in text
    assert "Show the cards to the user" in text
    assert "has no card #9" in await fails(client, "draft_review", draft_id=draft, cards=[9])


async def test_the_cards_reach_the_view_and_not_claude(claude: Client) -> None:
    added = await call(
        claude, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic", title="Lineare Algebra"
    )
    assert "call draft_review" in added and "Show the cards to the user" not in added
    assert "without seeing them, call draft_commit right away" in added  # the review is optional
    assert "In a run nobody watches (a scheduled task) without such words, leave the draft" in added
    draft = draft_id(added)
    result = await claude.call_tool("draft_review", {"draft_id": draft})
    text = result.content[0].text
    assert f'Draft {draft} "Lineare Algebra": 2 cards open for review in the chat' in text
    assert "invertierbar" not in text and "reflexiv" not in text  # Claude wrote the cards, it need not read them again
    # Claude Code hands Claude the data for the view instead of the text, so the text is in there too.
    sent = result.structured_content
    assert sent == {"draft_id": draft, "title": "Lineare Algebra", "deck": "Math", "cards": [1, 2], "message": text}

    cards = (await view_call(claude, "review_cards", draft_id=draft, cards=[1, 2, 7]))["cards"]
    assert [c["n"] for c in cards] == [1, 2]
    assert cards[0]["front"] == ['Warum ist <span class="tex">Q</span> invertierbar?']
    assert cards[0]["back"] == ['Aus <span class="tex">Q^TQ = I</span> folgt es']
    assert cards[1]["front"] == [
        'Eine Äquivalenzrelation ist <span class="cloze">reflexiv</span> und <span class="cloze">symmetrisch</span>'
    ]
    assert (await view_call(claude, "review_cards", draft_id="d_000000", cards=[1]))["cards"] == []


async def test_a_view_that_never_opens_is_replaced_by_text(claude: Client) -> None:
    # A client can say that it shows views and still not show this one: the Claude app does so for the server
    # of a plugin, in its chats and in its Code sessions. The view asks for its cards as soon as it is there,
    # so a draft that is asked for again without that has no view.
    draft = draft_id(await call(claude, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic", echo=False))
    first = await claude.call_tool("draft_review", {"draft_id": draft})
    assert first.structured_content and "call draft_review again" in first.content[0].text

    again = await claude.call_tool("draft_review", {"draft_id": draft})
    text = again.content[0].text
    assert again.structured_content is None
    assert text.startswith("The review view did not open in this client, so here are the cards as text.")
    assert "#1 Basic" in text and "#2 Cloze (c1, c2)" in text and "Show the cards to the user" in text

    # From then on this client gets text right away, and draft_add no longer points to the view.
    added = await call(claude, "draft_add", cards=[BASIC], deck="Math", note_type="Basic", allow_duplicate=True)
    assert "Show the cards to the user" in added and "draft_review" not in added
    other = await claude.call_tool("draft_review", {"draft_id": draft_id(added)})
    assert other.structured_content is None and "did not open in this client" in other.content[0].text


async def test_a_view_that_opened_is_opened_again(claude: Client) -> None:
    draft = draft_id(await call(claude, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic", echo=False))
    for _ in range(3):
        assert (await claude.call_tool("draft_review", {"draft_id": draft})).structured_content["cards"] == [1, 2]
        await view_call(claude, "review_cards", draft_id=draft, cards=[1, 2])  # the view is there


async def test_one_connection_can_show_the_view_in_one_place_and_not_in_another(claude: Client) -> None:
    # The Claude app serves all its chats over one connection. A view that opened in one of them says nothing
    # about the next, so only the draft whose view stayed away turns to text.
    add = {"deck": "Math", "note_type": "Basic", "echo": False, "allow_duplicate": True}
    shown, hidden, later = [draft_id(await call(claude, "draft_add", cards=[BASIC], **add)) for _ in range(3)]
    await claude.call_tool("draft_review", {"draft_id": shown})
    await view_call(claude, "review_cards", draft_id=shown, cards=[1])  # this view is there

    await claude.call_tool("draft_review", {"draft_id": hidden})
    for _ in range(2):  # also for the cards changed afterwards
        again = await claude.call_tool("draft_review", {"draft_id": hidden})
        assert again.structured_content is None and "did not open in this client" in again.content[0].text
    assert (await claude.call_tool("draft_review", {"draft_id": later})).structured_content["cards"] == [1]
    assert "call draft_review" in await call(claude, "draft_add", cards=[BASIC], **add)


async def test_what_the_user_decided_is_kept_on_the_draft(anki: FakeAnki) -> None:
    dialog = Dialog(("accept", False))
    async with Client(mcp, extensions=[SHOWS_APPS], elicitation_callback=dialog) as claude:
        cards = [{"fields": {"Front": f"Frage {i}", "Back": "a"}} for i in range(1, 6)]
        draft = draft_id(await call(claude, "draft_add", cards=cards, deck="Math", note_type="Basic", title="T"))
        change = [{"card": 4, "note": "  Antwort genauer  "}]
        message = await call(claude, "review_submit", draft_id=draft, keep=[1, 2, 9], discard=[3], change=change)
        assert message == f'Review of draft {draft} "T": 2 kept, 1 discarded, 1 to change:\n#4: Antwort genauer'

        shown = await call(claude, "draft_show", draft_id=draft)
        assert "#1 Basic, kept by the user in the review" in shown and "#3" not in shown
        assert "Change the user asked for in the review: Antwort genauer" in shown
        # Without numbers, a review shows what is still open: the card to change and the one never decided.
        assert (await claude.call_tool("draft_review", {"draft_id": draft})).structured_content["cards"] == [4, 5]
        views = (await view_call(claude, "review_cards", draft_id=draft, cards=[4, 5]))["cards"]
        assert [view["note"] for view in views] == ["Antwort genauer", None]

        # The cards the user kept are added without a dialog: they approved them with their own click.
        committed = await call(claude, "draft_commit", draft_id=draft)
        assert "Added 2 cards to Anki (#1-#2, deck Math)" in committed and dialog.messages == []
        assert f"Not committed yet, still in draft {draft}: #4-#5." in committed
        assert "The user asked for changes to #4 in the review" in committed

        # A changed card is a new card: its approval and the note are gone, and adding it asks again.
        await call(claude, "review_submit", draft_id=draft, keep=[5])
        edits = [{"card": 4, "fields": {"Back": "genauer"}}, {"card": 5, "fields": {"Back": "anders"}}]
        await call(claude, "draft_edit", draft_id=draft, edits=edits)
        shown = await call(claude, "draft_show", draft_id=draft)
        assert "review" not in shown
        assert "Added 2 cards" in await call(claude, "draft_commit", draft_id=draft)
        assert len(dialog.messages) == 1 and len(anki.notes) == 4


async def test_commit_after_a_review_adds_only_what_was_kept(claude: Client, anki: FakeAnki) -> None:
    cards = [{"fields": {"Front": f"Frage {i}", "Back": "a"}} for i in range(1, 4)]
    draft = draft_id(await call(claude, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    message = await call(claude, "review_submit", draft_id=draft, change=[{"card": 2, "note": "kürzer"}])
    assert message == f"Review of draft {draft}: 0 kept, 1 to change:\n#2: kürzer"
    text = await fails(claude, "draft_commit", draft_id=draft, confirm=False)
    assert "The user kept no card" in text and "changes to #2" in text and not anki.notes
    # Numbers still add any card, for a user who says so in the chat.
    assert "Added 1 card" in await call(claude, "draft_commit", draft_id=draft, cards=[3], confirm=False)


async def test_a_review_that_discards_everything_ends_the_draft(claude: Client) -> None:
    draft = draft_id(await call(claude, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
    assert "can only be kept, discarded or changed" in await fails(
        claude, "review_submit", draft_id=draft, keep=[1], discard=[1]
    )
    assert "No decision was sent" in await fails(claude, "review_submit", draft_id=draft, change=[])
    message = await call(claude, "review_submit", draft_id=draft, discard=[1, 2])
    assert message == f"Review of draft {draft}: all 2 cards discarded, the draft is deleted."
    assert await call(claude, "draft_show") == "No open drafts."
    # A view that is still open on it says so, instead of an error about an id the user never saw.
    assert "no longer open, so nothing was stored" in await fails(claude, "review_submit", draft_id=draft, keep=[1])
    assert "kept: 1" not in await call(claude, "draft_add", cards=[BASIC], deck="Math", note_type="Basic")
    only = draft_id(await call(claude, "draft_add", cards=[CLOZE], deck="Math", note_type="Basic"))
    assert await call(claude, "review_submit", draft_id=only, keep=[1]) == f"Review of draft {only}: 1 kept."


def picture(result: Any) -> Image.Image:
    assert not result.is_error, result.content
    block = result.content[0]
    assert block.type == "image"
    return Image.open(io.BytesIO(base64.b64decode(block.data)))


async def test_the_view_gets_the_images_of_its_cards(claude: Client, anki: FakeAnki, tmp_path: Path) -> None:
    store = ImageStore(tmp_path / IMAGES)
    store.folder.mkdir(parents=True)
    store.save(Image.new("RGB", (2400, 600), "white"), "wide")
    Image.new("RGB", (40, 30), "red").save(buffer := io.BytesIO(), format="JPEG")
    anki.media["alt.jpg"] = buffer.getvalue()  # the image of a note that is in Anki already
    (tmp_path / IMAGES / "geheim.png").write_bytes(b"")
    fields = {"Front": 'Was zeigt <img src="wide.png">?', "Back": '<img src="alt.jpg">'}
    draft = draft_id(await call(claude, "draft_add", cards=[{"fields": fields}], deck="Math", note_type="Basic"))

    wide = await claude.call_tool("review_image", {"draft_id": draft, "card": 1, "name": "wide.png"})
    assert picture(wide).size == (1000, 250) and wide.content[0].mime_type == "image/png"
    old = await claude.call_tool("review_image", {"draft_id": draft, "card": 1, "name": "alt.jpg"})
    assert picture(old).size == (40, 30) and old.content[0].mime_type == "image/jpeg"
    # Only the images of the card: the tool is no way to read other files.
    for name in ("geheim.png", "../wide.png", "/etc/passwd"):
        assert "has no image" in await fails(claude, "review_image", draft_id=draft, card=1, name=name)
    assert "has no image" in await fails(claude, "review_image", draft_id=draft, card=2, name="wide.png")


async def test_an_occlusion_card_shows_its_masks(claude: Client, tmp_path: Path) -> None:
    store = ImageStore(tmp_path / IMAGES)
    store.folder.mkdir(parents=True)
    store.save(Image.new("RGB", (400, 300), "white"), "herz")
    masks = [{"region": [0.1, 0.1, 0.4, 0.3]}, {"region": [0.5, 0.5, 0.9, 0.8]}]
    added = await claude.call_tool(
        "draft_add_occlusion", {"image": "herz.png", "masks": masks, "header": "Benenne", "deck": "Math"}
    )
    draft = draft_id(added.content[0].text)
    view = (await view_call(claude, "review_cards", draft_id=draft, cards=[1]))["cards"][0]
    assert view["front"] == ["Benenne", '<img data-image="herz.png">'] and view["back"] == []
    shown = picture(await claude.call_tool("review_image", {"draft_id": draft, "card": 1, "name": "herz.png"}))
    assert shown.size == (400, 300)
    assert shown.getpixel((100, 60)) != (255, 255, 255) and shown.getpixel((20, 280)) == (255, 255, 255)
