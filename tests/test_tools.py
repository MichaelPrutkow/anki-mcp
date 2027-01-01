import asyncio
import fcntl
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fake_anki import MODELS, STOCK_CSS, FakeAnki
from helpers import (
    BASIC,
    BOTH_PROTOCOLS,
    CLOZE,
    Dialog,
    add,
    batch_id,
    call,
    draft_id,
    fails,
    front,
    make_pdf,
    newest,
    number_of,
    saved_draft,
    write,
)
from mcp import types
from mcp.client import Client
from PIL import Image, ImageDraw

from anki_mcp import collection, drafts, numbering, server, stats
from anki_mcp.collection import Journal
from anki_mcp.drafts import Draft, DraftStore
from anki_mcp.files import locked
from anki_mcp.images import ImageStore, dot_command
from anki_mcp.server import mcp
from anki_mcp.stats import CardStats, score
from anki_mcp.text import lint, readable

pytestmark = pytest.mark.anyio

IMAGES = Path("Pictures/Anki MCP")


def refuse(**_: Any) -> None:
    raise ValueError("Anki does not want to")


needs_graphviz = pytest.mark.skipif(not dot_command(), reason="needs Graphviz")


async def test_overview_lists_decks_and_note_types(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("a", "b")
    text = await call(client, "overview")
    assert "Math: 1 card, 2 due, 1 new" in text  # one in learning, one to review
    assert "Empty decks: Math::Analysis" in text
    assert "Basic [basic]: Front | Back" in text
    assert "Image Occlusion [image occlusion]: Occlusion | Image | Header | Back Extra | Comments" in text


async def test_overview_shows_a_note_type_made_just_now(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Vokabeln" not in await call(client, "overview")
    vocabulary = {"name": "Vokabeln", "type": 0, "flds": [{"name": "Wort", "ord": 0}]}
    monkeypatch.setattr(anki, "findModelsByName", lambda modelNames: [*MODELS, vocabulary])
    assert "Vokabeln [basic]: Wort" in await call(client, "overview")


async def test_overview_finds_a_deck_by_its_short_name(client: Client, anki: FakeAnki) -> None:
    anki.decks |= {"TUM::GDB": 10, "TUM::GDB::Übung": 11, "TUM::Analysis 1": 12}
    text = await call(client, "overview", deck="gdb")
    assert "TUM::GDB" in text and "TUM::GDB::Übung" in text
    assert "Analysis" not in text and "No deck" not in text


async def test_overview_never_fails_on_an_unknown_deck(client: Client, anki: FakeAnki) -> None:
    anki.decks |= {"TUM::Analysis 1": 12}
    text = await call(client, "overview", deck="Analysis")
    assert "No deck" not in text and "TUM::Analysis 1" in text and "Math::Analysis" in text

    text = await call(client, "overview", deck="analy")
    assert "No deck is named 'analy'. These decks contain" in text and "TUM::Analysis 1" in text

    text = await call(client, "overview", deck="Datenbanken")
    assert "These are all decks" in text and "TUM::Analysis 1" in text and "Math::Analysis" in text
    assert "Basic [basic]: Front | Back" in text


async def test_draft_edit_and_commit_in_steps(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math::Analysis", note_type="Basic")
    draft = draft_id(text)
    assert "added #1-#2" in text and "none of them is in Anki yet" in text
    assert "#1 Basic\nFront: Warum ist \\(Q\\) invertierbar?" in text
    assert "#2 Cloze (c1, c2)" in text
    assert not anki.notes

    text = await call(
        client, "draft_edit", draft_id=draft, edits=[{"card": 1, "fields": {"Back": "Weil \\(Q^T = Q^{-1}\\)"}}]
    )
    assert "changed #1" in text and "Back: Weil" in text and "#2" not in text

    text = await call(client, "draft_commit", draft_id=draft, cards=[1])
    assert "Added 1 card to Anki (#1, deck Math::Analysis)" in text
    assert "Not committed yet, still in draft" in text and "#2" in text
    [note] = anki.notes.values()
    assert note["fields"]["Back"]["value"] == "Weil \\(Q^T = Q^{-1}\\)"
    assert "mcp::created" in note["tags"]

    text = await call(client, "draft_commit", draft_id=draft)
    assert "is finished and was deleted" in text
    assert len(anki.notes) == 2
    assert await call(client, "draft_show") == "No open drafts."

    text = await call(client, "undo", batch_id=batch_id(text))
    assert "deleted 1 note" in text
    assert len(anki.notes) == 1


async def test_a_card_gets_another_type_or_leaves_the_draft(client: Client) -> None:
    cards = [BASIC, CLOZE, {"fields": {"Front": "alt", "Back": "x"}}]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    edits = [{"card": 1, "note_type": "Cloze", "fields": {"Text": "{{c1::neu}}"}}, {"card": 3, "remove": True}]
    replace = [{"find": "alt", "replacement": "neu"}]
    text = await call(client, "draft_edit", draft_id=draft, edits=edits, replace=replace)
    assert "changed #1 and removed #3. 2 cards left" in text
    shown = await call(client, "draft_show", draft_id=draft)
    assert "#1 Cloze" in shown and "invertierbar" not in shown and "#3" not in shown


async def test_draft_add_reports_every_problem_and_adds_nothing(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("Warum ist \\(Q\\) invertierbar?", "x")
    cards = [
        BASIC,
        {"fields": {"Question": "x"}},
        {"fields": {"Front": "y"}, "deck": "Analysis"},
        {"fields": {"Text": "no gap"}, "note_type": "Cloze"},
        {"fields": {"Front": "z", "Back": '<img src="missing.png">'}},
    ]
    cards += [{"fields": {"Front": front}} for front in ("twice", "Twice")]
    text = await fails(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
    assert "Nothing was added" in text
    assert "cards[6]: another card in this draft has the same Front" in text and "cards[5]" not in text
    assert "cards[0]: Anki has a note with this first field already: leave the card out" in text
    assert "cards[1]: unknown fields ['Question']" in text
    assert "cards[2]: there is no deck 'Analysis'. Did you mean 'Math::Analysis'?" in text
    assert "cards[3]: a cloze card needs at least one {{c1::...}} in 'Text'" in text
    assert "cards[4]: no image missing.png" in text
    assert await call(client, "draft_show") == "No open drafts."


async def test_new_deck_is_created_on_commit(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC], deck="Physics::Optics", note_type="Basic")
    assert "New deck, created by draft_commit: Physics::Optics" in text
    await call(client, "draft_commit", draft_id=draft_id(text))
    assert "Physics::Optics" in anki.decks


async def test_a_new_deck_works_in_an_anki_in_another_language(client: Client, anki: FakeAnki) -> None:
    """The default deck has another name there, and a filtered deck, which takes no new notes, may come before it."""
    anki.decks = {"Benutzerdefiniertes Lernen": 5, "Math": 2, "Standard": 1}
    anki.filtered = {"Benutzerdefiniertes Lernen"}
    text = await call(client, "draft_add", cards=[BASIC], deck="Neu", note_type="Basic")
    assert "Added 1 card to Anki (#1, deck Neu)" in await call(client, "draft_commit", draft_id=draft_id(text))


async def test_formatting_slips_are_reported(client: Client) -> None:
    card = {"fields": {"Front": "Was ist D_{C,B}?", "Back": "{{c1::x}}}"}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "#1 Front: LaTeX outside \\( \\): 'D_{C,B}?'" in text


async def test_cards_about_drawn_topics_get_a_picture_hint(client: Client) -> None:
    dfs = {"fields": {"Front": "Welchen Knoten besucht DFS ab A als zweiten?", "Back": "B"}}
    paragraph = {"fields": {"Front": "Was ist ein Paragraph?", "Back": "Ein Absatz"}}
    text = await call(client, "draft_add", cards=[dfs, paragraph], deck="Math", note_type="Basic")
    assert "usually drawn, without a picture: #1 (dfs)." in text
    text = await call(client, "draft_add", cards=[paragraph], deck="Math", note_type="Basic")
    assert "usually drawn" not in text


async def test_the_picture_hint_names_the_topic_of_a_draft_once(client: Client, tmp_path: Path) -> None:
    heaps = [{"fields": {"Front": f"What does a heap do in case {n}?", "Back": "It sifts."}} for n in range(6)]
    text = await call(client, "draft_add", cards=heaps, deck="Math", note_type="Basic")
    assert "usually drawn, without a picture: 6 cards (heap)." in text
    # once a card of the draft shows a heap, the others are not asked for one each
    Image.new("RGB", (300, 200), "white").save(tmp_path / "heap.png")
    await call(client, "stage_image", source=str(tmp_path / "heap.png"), name="heap")
    drawn = {"fields": {"Front": 'Which value leaves this heap first?<br><img src="heap.png">', "Back": "The root."}}
    tree = {"fields": {"Front": "When is a search tree balanced?", "Back": "When its height is logarithmic."}}
    text = await call(client, "draft_add", cards=[drawn, *heaps, tree], deck="Math", note_type="Basic")
    assert "usually drawn, without a picture: #8 (tree)." in text


async def test_failed_card_stays_in_draft(client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch) -> None:
    text = await call(
        client, "draft_add", cards=[BASIC, {"fields": {"Front": "other", "Back": "b"}}], deck="Math", note_type="Basic"
    )
    draft = draft_id(text)
    anki.add_user_note("other", "b")  # becomes a duplicate after the draft was checked
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 1 card" in text
    assert "#2: Anki has a note with this first field already" in text
    shown = await call(client, "draft_show", draft_id=draft)
    assert "Last draft_commit failed: Anki has a note with this first field already" in shown
    text = await call(client, "draft_edit", draft_id=draft, edits=[{"card": 2, "fields": {"Front": "another"}}])
    assert "#2 Basic\nFront: another" in text and "Last draft_commit failed" not in text
    monkeypatch.setattr(anki, "addNote", refuse)
    assert "#2: Anki does not want to" in await call(client, "draft_commit", draft_id=draft)


async def test_images_are_named_shown_and_copied_on_commit(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    picture = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(picture).rectangle((50, 50, 250, 150), fill="black")
    picture.save(tmp_path / "slide.png")

    text = await call(client, "stage_image", source=str(tmp_path / "slide.png"), name="Mitralklappe Übersicht")
    assert "Write ![](mitralklappe-ubersicht.png) into the text of a card" in text
    assert 'or <img src="mitralklappe-ubersicht.png"> into a field that is HTML.' in text
    assert (tmp_path / IMAGES / "mitralklappe-ubersicht.png").exists()

    card = {"fields": {"Front": "Was zeigt das Bild?", "Back": 'Das Herz<br><img src="mitralklappe-ubersicht.png">'}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "Back: Das Herz\n  [image: mitralklappe-ubersicht.png]" in text
    assert f"The images are in {tmp_path / IMAGES}" in text

    await call(client, "draft_commit", draft_id=draft_id(text))
    assert "mitralklappe-ubersicht.png" in anki.media


async def test_same_name_different_picture_gets_a_number(client: Client, tmp_path: Path) -> None:
    for i, colour in enumerate(["red", "blue"]):
        Image.new("RGB", (100, 100), colour).save(tmp_path / f"p{i}.png")
    first = await call(client, "stage_image", source=str(tmp_path / "p0.png"), name="plot")
    second = await call(client, "stage_image", source=str(tmp_path / "p1.png"), name="plot")
    again = await call(client, "stage_image", source=str(tmp_path / "p0.png"), name="plot")
    assert "is not an absolute path" in await fails(client, "stage_image", source="p0.png", name="plot")
    assert "Saved plot.png" in first and "Saved plot-2.png" in second and "Saved plot.png" in again


async def test_a_picture_with_capitals_in_its_name_keeps_them(client: Client, tmp_path: Path) -> None:
    Image.new("RGB", (100, 100), "red").save(tmp_path / "p.png")
    await call(client, "stage_image", source=str(tmp_path / "p.png"), name="heart")
    (tmp_path / IMAGES / "heart.png").rename(tmp_path / IMAGES / "Heart.png")  # as versions before 3.6 saved it
    again = await call(client, "stage_image", source=str(tmp_path / "p.png"), name="Heart")
    assert "Saved Heart.png" in again and '<img src="Heart.png">' in again


@needs_graphviz
async def test_graph_nodes_are_found_by_what_they_say(client: Client) -> None:
    dot = """digraph {
        a [label="Linker Vorhof"]; b [label="rechte\\nKammer"]; c [label="x<y und y>z"]; "Vena cava";
        d [shape=none, label=<
          <TABLE>
            <TR><TD><B>Euler's</B></TD>

                <TD>H<SUB>2</SUB>O &amp; Eis</TD></TR>
          </TABLE>>]
    }"""
    assert "It has 5 text labels" in await call(client, "render_graph", dot=dot, name="herz")
    texts = ["Linker Vorhof", "rechte Kammer", "x<y und y>z", "Vena cava", "Euler's H2O & Eis"]
    masks = [{"label": text} for text in texts]
    text = await call(client, "draft_add_occlusion", image="herz.png", masks=masks, deck="Math")
    assert "Image Occlusion (5 masks, 5 cards" in text and "Still to be read" not in text
    masks = [{"label": "a"}, {"label": "Linker Vorhof"}]  # the same node, by its name and by its text
    text = await fails(client, "draft_add_occlusion", image="herz.png", masks=masks, deck="Math")
    assert "masks[1]: label 'Linker Vorhof' has a mask at each of its places already" in text
    text = await fails(client, "draft_add_occlusion", image="herz.png", masks=[{"label": "Aorta"}], deck="Math")
    assert "label 'Aorta' not found. Labels on the image: Euler's H 2 O & Eis, Linker Vorhof, Vena cava, " in text


@needs_graphviz
async def test_every_graph_is_as_wide_as_the_next_and_small_text_is_named(client: Client, tmp_path: Path) -> None:
    text = await call(client, "render_graph", dot="digraph { a -> b }", name="small")
    assert "Saved small.png (1000x" in text and "On a phone" not in text
    assert "Write ![](small.png) into the text of a card" in text and 'width="500"' in text
    row = "; ".join(f'n{i} [label="a long label {i}"]' for i in range(12))
    text = await call(client, "render_graph", dot=f"digraph {{ {row} }}", name="wide")
    assert "On a phone its text is only about" in text and "put fewer nodes side by side (rankdir)" in text
    tiny = await call(client, "render_graph", dot="digraph { a [fontsize=8]; a -> b }", name="tiny")
    assert "On a phone its text is only about 8 px tall" in tiny


@needs_graphviz
async def test_a_label_that_is_there_twice_takes_two_masks(client: Client) -> None:
    dot = "graph { a [label=5]; b [label=3]; c [label=5]; a -- b; a -- c }"
    await call(client, "render_graph", dot=dot, name="heap")
    five = {"label": "5", "group": 1}
    text = await call(client, "draft_add_occlusion", image="heap.png", masks=[five], deck="Math")
    assert "Still to be read on the image" in text and "\n'5' in 1 more place\n" in text
    text = await call(client, "draft_add_occlusion", image="heap.png", masks=[five, five], deck="Math")
    assert "Image Occlusion (2 masks, 1 card" in text and "Still to be read" not in text
    text = await fails(client, "draft_add_occlusion", image="heap.png", masks=[five] * 3, deck="Math")
    assert "masks[2]: label '5' has a mask at each of its places already" in text


async def test_labels_that_are_part_of_longer_ones(client: Client, tmp_path: Path) -> None:
    lines = [("Foreign Key", 40, 300), ("Primary Key", 40, 250), ("Key", 40, 200), ("1 2 3", 40, 150)]
    page = make_pdf(tmp_path / "keys.pdf", content=b"".join(write(text, x, y, 14) for text, x, y in lines))
    await call(client, "stage_image", source=str(page), name="keys", page=1)

    async def add(*labels: str) -> str:
        masks = [{"label": label} for label in labels]
        return await call(client, "draft_add_occlusion", image="keys.png", masks=masks, deck="Math")

    # in whatever order: all of them get their own mask, and nothing can be read any more
    everything = ["Key", "Primary Key", "Foreign Key", "1", "2", "3"]
    for labels in (everything, everything[::-1]):
        text = await add(*labels)
        assert "Image Occlusion (6 masks, 6 cards" in text and "Still to be read" not in text
    assert "\n'Key' in 2 more places\n" in await add("Key")
    assert "'Primary Key' in" not in await add("Key", "Key", "Key", "Primary Key")
    text = await fails(client, "draft_add_occlusion", image="keys.png", masks=[{"label": "Kay"}], deck="Math")
    assert text.endswith("masks[0]: label 'Kay' not found. Labels on the image: 1, 2, 3, Foreign, Key, Primary")


async def test_only_the_labels_like_the_missing_one_are_listed(client: Client, tmp_path: Path) -> None:
    lines = [(f"{i}.{k}", 40 + 50 * k, 60 + 40 * i) for i in range(1, 9) for k in range(1, 7)]
    content = b"".join(write(text, x, y, 10) for text, x, y in [*lines, ("Zellmembran", 40, 420)])
    page = make_pdf(tmp_path / "zelle.pdf", content=content)
    await call(client, "stage_image", source=str(page), name="zelle", page=1)
    masks = [{"label": "Zellmembrane"}]
    text = await fails(client, "draft_add_occlusion", image="zelle.png", masks=masks, deck="Math")
    assert text.endswith(", Zellmembran and 9 more")


async def test_files_outside_the_computer_get_a_clear_error(client: Client) -> None:
    text = await fails(client, "stage_image", source="/mnt/user-data/uploads/slides.pdf", name="x", page=1)
    assert "is not on the user's computer" in text
    text = await fails(client, "stage_image", source="/etc/passwd", name="x")
    assert "only .avif, .bmp, .gif, .jpeg, .jpg, .png, .tif, .tiff, .webp files can be opened" in text


@needs_graphviz
async def test_graph_and_occlusion(client: Client, tmp_path: Path) -> None:
    text = await call(client, "render_graph", dot="digraph { Vorhof -> Kammer -> Aorta }", name="herz")
    assert "Saved herz.png" in text and "text labels" in text

    masks = [{"label": "Kammer"}, {"label": "Aorta", "group": 5}, {"region": [0.1, 0.1, 0.3, 0.2], "group": 5}]
    text = await call(client, "draft_add_occlusion", image="herz.png", masks=masks, header="Blutfluss", deck="Math")
    assert "Image Occlusion (3 masks, 2 cards, all hidden, one asked), masks drawn in previews/herz-masks-" in text
    assert "Header: Blutfluss" in text and "Occlusion:" not in text
    [preview] = (tmp_path / IMAGES / "previews").iterdir()
    assert f"previews/{preview.name}" in text

    # a second card on the same image has its own picture of the masks
    text = await call(client, "draft_add_occlusion", image="herz.png", masks=[{"label": "Vorhof"}], deck="Math")
    assert len(list((tmp_path / IMAGES / "previews").iterdir())) == 2
    # and the draft it started takes other cards once they name their note type
    draft = draft_id(text)
    assert "Pass 'note_type'" in await fails(client, "draft_add", cards=[BASIC], draft_id=draft)
    assert "added #2" in await call(client, "draft_add", cards=[BASIC], draft_id=draft, note_type="Basic")
    other = {"fields": {"Front": "Und danach?", "Back": "Aorta"}}
    assert "added #3" in await call(client, "draft_add", cards=[other], draft_id=draft)

    text = await fails(client, "draft_add_occlusion", image="herz.png", masks=[{"label": "Kammer", "group": 0}])
    assert "group" in text

    text = await fails(client, "draft_add_occlusion", image="herz.png", masks=[{"label": "Lunge"}], deck="Math")
    assert "label 'Lunge' not found. Labels on the image: Aorta, Kammer, Vorhof" in text


async def test_user_notes_are_protected(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("Frage", "Antwort")
    text = await fails(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "neu"}}])
    assert "the user wrote this note" in text
    text = await fails(client, "delete_notes", note_ids=[nid])
    assert "Written by the user" in text

    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"back": "neu"}}], force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "neu"
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["fields"]["Back"]["value"] == "Antwort"

    text = await call(client, "delete_notes", note_ids=[nid], force=True)
    assert nid not in anki.notes
    await call(client, "undo", batch_id=batch_id(text))
    assert [note["fields"]["Front"]["value"] for note in anki.notes.values()] == ["Frage"]


def test_readable_turns_html_into_chat_text() -> None:
    html = 'Erst<br>dann <b>fett</b><ul><li>a &amp; b</li><li>c</li></ul><img src="x.png" width="200">'
    assert readable(html) == "Erst\ndann fett\n- a & b\n- c\n[image: x.png]"


def test_lint_finds_formatting_slips() -> None:
    assert lint({"Front": "$x^2$"}) == ["Front: '$x^2$' does not render in Anki, use \\( \\) or \\[ \\]"]
    assert lint({"Front": "\\(x"}) == ["Front: unbalanced \\( \\) or \\[ \\]"]
    assert (
        lint({"Front": "costs $5 and $10, \\(\\frac{1}{2}\\)<br>\\(a \\lt b\\)", "Back": "<pre><code>\\n</code></pre>"})
        == []
    )


async def test_stats_runs_on_a_fresh_collection(client: Client) -> None:
    assert await call(client, "stats") == "There are no cards in Anki yet."
    await add(client, "eins")
    text = await call(client, "stats", scope="deck:Math")
    assert "Scope: deck:Math\nCards: 1, of them new 1" in text
    assert "No weak cards" in text


async def test_tool_schemas_have_no_references(client: Client) -> None:
    # The Claude desktop app forwards only "properties" and "required" of each schema to chats.
    for tool in (await client.list_tools()).tools:
        schema = str(tool.input_schema)
        assert "$ref" not in schema and "$defs" not in schema, tool.name
        assert "title" not in tool.input_schema and "'title': '" not in schema, tool.name  # "Draft Id" says nothing new


async def test_a_damaged_draft_file_does_not_keep_the_tools_away(anki: FakeAnki, tmp_path: Path) -> None:
    folder = tmp_path / ".anki-mcp" / "drafts"
    folder.mkdir(parents=True)
    (folder / "d_00000a.json").write_bytes(b'{"id": "\xff"}')
    (folder / "d_00000b.json").write_text('{"id": "d_00000b", "deck": "Math", "updated": "2026-12-01T10:00:00"}')
    async with Client(mcp) as client:
        assert "no open drafts" in (await call(client, "draft_show")).lower()
        assert "its file is damaged" in await fails(client, "draft_show", draft_id="d_00000a")


async def test_the_address_of_ankiconnect_needs_no_http(anki: FakeAnki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANKI_CONNECT_URL", "localhost:9999")
    async with Client(mcp) as client:
        assert "Math" in await call(client, "overview")


# --- formulas, echo, tags and decks --------------------------------------------------

# What the server receives when Claude writes LaTeX with one backslash in a JSON array: "\t" is a tab, "\f" a form
# feed, "\n" a line break. These Python literals contain exactly those characters.
MANGLED = {"fields": {"Front": "Was enthält \\(\text{DOM}(P)\\)?", "Back": "\\(\forall t \neq s\\) und \\(a<b\\)"}}


async def test_latex_that_lost_its_backslash_is_repaired(client: Client) -> None:
    text = await call(client, "draft_add", cards=[MANGLED], deck="Math", note_type="Basic")
    assert "#1 Front \\text; Back \\forall, \\neq, < as &lt;" in text
    assert "Front: Was enthält \\(\\text{DOM}(P)\\)?" in text
    assert "Possible formatting problems" not in text


async def test_echo_false_reports_problems_but_not_the_cards(client: Client, anki: FakeAnki) -> None:
    sloppy = {"fields": {"Front": "Was ist D_{C,B}?", "Back": "Eine Matrix"}}
    text = await call(client, "draft_add", cards=[BASIC, sloppy], deck="Math", note_type="Basic", echo=False)
    assert "added #1-#2" in text and "#2 Front: LaTeX outside \\( \\)" in text
    assert "Warum ist" not in text and "echo=false" in text
    assert "Added 2 cards to Anki" in await call(client, "draft_commit", draft_id=draft_id(text))
    assert len(anki.notes) == 2


async def test_the_same_slip_of_many_cards_is_named_once(client: Client) -> None:
    cards = [{"fields": {"Vorderseite": str(i)}} for i in range(12)]
    text = await fails(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
    assert "cards[8], cards[9] and 2 more: unknown fields ['Vorderseite']. Basic has: Front, Back" in text
    assert text.count("Vorderseite") == 1


async def test_clozes_in_the_wrong_place_are_explained(client: Client) -> None:
    async def problem(note_type: str, **fields: str) -> str:
        card = {"fields": fields, "note_type": note_type}
        return await fails(client, "draft_add", cards=[card], deck="Math")

    extra = {"Text": "Paris", "Back Extra": "{{c1::Paris}}"}
    assert "needs at least one {{c1::...}} in 'Text'" in await problem("Cloze", **extra)


CARDS_TEXT = r"""## Basic | tags: kap3 tupelkalkuel
Front: Wie schreibt man \(\exists t \in R\,(P(t))\) ohne \(t \in R\) in der Klammer?
Back: \(\exists t\,(t \in R \land P(t))\)

## Cloze | deck: Math::Analysis
Text: \(\text{DOM}(P)\) enthält alle {{c1::Konstanten aus \(P\) }}.
Back Extra: Erste Zeile
zweite Zeile
"""


async def test_cards_text_needs_no_json_escaping(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards_text=CARDS_TEXT, deck="Math", note_type="Basic")
    assert "added #1-#2" in text and "#2 Cloze (c1), deck Math::Analysis" in text
    assert "Back Extra: Erste Zeile\nzweite Zeile" in text and "Tags: kap3 tupelkalkuel" in text
    await call(client, "draft_commit", draft_id=draft_id(text))
    first, second = (anki.notes[n] for n in sorted(anki.notes))
    assert first["fields"]["Back"]["value"] == r"\(\exists t\,(t \in R \land P(t))\)"
    assert second["fields"]["Back Extra"]["value"] == "Erste Zeile<br>zweite Zeile"
    assert second["deck"] == "Math::Analysis" and "kap3" not in second["tags"]

    bad = "Front: before any card\n## Basic\nQuestion: x\n## Nope\nFront: y"
    text = await fails(client, "draft_add", cards_text=bad, deck="Math")
    assert "line 1: text before the first card" in text
    assert "card 1 (line 2): line 3 is not 'Field: content'. Basic has: Front, Back" in text
    assert "card 2 (line 4): no note type 'Nope'" in text


async def test_cards_text_does_not_swallow_a_misspelled_field(client: Client, anki: FakeAnki) -> None:
    text = "## Cloze\nText: {{c1::Rom}} liegt am Tiber\nExtra: seit 753 v. Chr.\n## Basic\nFront: a\nTags: kap3"
    text = await fails(client, "draft_add", cards_text=text, deck="Math")
    assert "line 3, 'Extra:' is no field. Cloze has: Text, Back Extra." in text
    assert "line 6, 'Tags:' is no field" in text and "Tags, deck and id go into the '##' line" in text
    # A colon in the content is fine, and so is such a word at the start of a line that is indented.
    content = "## Basic\nFront: Was heißt das?\nBack: Merke: ja\nWichtig: nein\n Back to back: vielleicht"
    await call(client, "draft_add", cards_text=content, deck="Math")


async def test_cards_text_keeps_latex_that_lost_its_backslash(client: Client, anki: FakeAnki) -> None:
    # "\\frac" and "\\rho" sent with one backslash arrive as a form feed and a carriage return
    text = await call(
        client, "draft_add", cards_text="## Basic\r\nFront: q\r\nBack: \\(\frac{1}{2} + \rho\\)", deck="Math"
    )
    assert "\\frac, \\rho" in text and "Back: \\(\\frac{1}{2} + \\rho\\)" in text


async def test_tags_show_on_every_card_and_apply_per_call(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic", tags=["kap3"])
    draft = draft_id(text)
    assert "Tags: kap3" in text
    later = {"fields": {"Front": "Wozu dient \\(x\\)?", "Back": "y"}, "tags": ["extra"]}
    text = await call(client, "draft_add", cards=[later], draft_id=draft, tags=["woche3"])
    assert "Tags: kap3 woche3 extra" in text
    text = await call(client, "draft_show", draft_id=draft)
    assert "Tags of every card below: kap3" in text and "Tags: woche3 extra" in text
    await call(client, "draft_commit", draft_id=draft)
    tags = sorted(t for note in anki.notes.values() for t in note["tags"] if not t.startswith("mcp::"))
    assert tags == ["extra", "kap3", "kap3", "woche3"]


async def test_a_draft_survives_a_note_type_that_is_gone(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    gone = {"n": 1, "deck": "Math", "note_type": "Basic (old)", "fields": {"Front": "Alt", "Back": "a"}}
    fine = {"n": 2, "deck": "Math", "note_type": "Basic", "fields": {"Front": "Neu", "Back": "b"}}
    saved_draft(tmp_path, "d_01d000", [gone, fine], version=2)  # a field drafts had before, ignored now
    assert "#1 Basic (old)" in await call(client, "draft_show", draft_id="d_01d000")
    assert "has no card #9. It has #1-#2" in await fails(client, "draft_show", draft_id="d_01d000", cards=[9])
    assert "added #3" in await call(client, "draft_add", cards=[BASIC], draft_id="d_01d000")
    text = await call(client, "draft_commit", draft_id="d_01d000")
    assert "Added 2 cards" in text and "#1: Note type 'Basic (old)' does not exist" in text
    edit = {"card": 1, "note_type": "Basic", "fields": {"Front": "Alt", "Back": "a"}}
    await call(client, "draft_edit", draft_id="d_01d000", edits=[edit])
    assert "Added 1 card" in await call(client, "draft_commit", draft_id="d_01d000")
    assert len(anki.notes) == 3


async def test_a_stale_deck_path_points_to_the_deck_that_exists(client: Client, anki: FakeAnki) -> None:
    anki.decks["GDB"] = 9
    text = await call(client, "overview", deck="3 Semester::GDB")
    assert "No deck is named '3 Semester::GDB'. Did you mean 'GDB'?" in text
    text = await call(client, "draft_add", cards=[BASIC], deck="3 Semester::GDB", note_type="Basic")
    assert "New deck, created by draft_commit: 3 Semester::GDB. 'GDB' exists" in text
    text = await call(client, "draft_edit", draft_id=draft_id(text), edits=[{"card": 1, "deck": "GDB"}])
    assert "#1 Basic, deck GDB" in text and "New deck" not in text


async def test_replace_across_the_draft(client: Client) -> None:
    cards = [{"fields": {"Front": f"Frage {i} zu s. MatrNr", "Back": "s. MatrNr"}} for i in range(3)]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    replace = [
        {"find": "s. MatrNr", "replacement": "\\(s{.}\\text{MatrNr}\\)"},
        {"find": "nirgends", "replacement": "x"},
    ]
    text = await call(client, "draft_edit", draft_id=draft, replace=replace)
    assert "'s. MatrNr': 6 times in #1-#3" in text and "'nirgends': not found" in text
    assert "Back: \\(s{.}\\text{MatrNr}\\)" in text
    regex = {"find": r"Frage (\d)", "replacement": r"\(q_\1\)", "regex": True, "cards": [2]}
    text = await call(client, "draft_edit", draft_id=draft, replace=[regex], echo=False)
    assert "changed #2" in text and "Front:" not in text
    assert "Front: \\(q_1\\) zu" in await call(client, "draft_show", draft_id=draft, cards=[2])
    whole = {"find": r"Frage (\d)", "replacement": r"[\g<0>: \g<1>0]", "regex": True, "cards": [3]}
    text = await call(client, "draft_edit", draft_id=draft, replace=[whole])
    assert "Front: [Frage 2: 20] zu" in text


async def test_replace_finds_the_text_as_it_is_shown(client: Client, anki: FakeAnki) -> None:
    cards = [{"fields": {"Front": "Was macht R&amp;D?<br>Bei Q&A?", "Back": "eins<br>zwei: a &lt; b"}}]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    replace = [
        {"find": "R&D", "replacement": "F&amp;E"},
        {"find": "eins\nzwei: a < b", "replacement": "drei"},
        {"find": "\nBei Q&A?", "replacement": ""},
    ]
    text = await call(client, "draft_edit", draft_id=draft, replace=replace)
    assert text.count("1 time in #1") == 3 and "Front: Was macht F&E?\nBack: drei" in text
    text = await call(client, "draft_edit", draft_id=draft, replace=[{"find": "R&D", "replacement": "x"}])
    assert "'R&D': not found (the fields are HTML: & is &amp;" in text


async def test_replace_leaves_the_masks_of_a_picture_alone(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    masks = "{{c1::image-occlusion:rect:left=.1:top=.2:width=.3:height=.4}}<br>"
    fields = {"Occlusion": masks, "Image": '<img src="alt.png">', "Header": "left: top"}
    anki.media["alt.png"] = b"png"
    card = {"n": 1, "deck": "Math", "note_type": "Image Occlusion", "fields": fields, "allow_duplicate": True}
    saved_draft(tmp_path, "d_0cc1d0", [card])
    text = await call(client, "draft_edit", draft_id="d_0cc1d0", replace=[{"find": "left", "replacement": "links"}])
    assert "'left': 1 time in #1" in text and "Header: links: top" in text
    await call(client, "draft_commit", draft_id="d_0cc1d0")
    [note] = anki.notes.values()
    assert note["fields"]["Occlusion"]["value"] == masks


async def test_an_endless_regular_expression_is_stopped(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drafts, "MAX_SECONDS", 0.2)
    card = {"fields": {"Front": "a" * 40, "Back": "b"}}
    draft = draft_id(await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic"))
    started = time.monotonic()
    replace = [{"find": "(a+)+c", "replacement": "x", "regex": True}]
    assert "takes too long" in await fails(client, "draft_edit", draft_id=draft, replace=replace)
    assert time.monotonic() - started < 2
    assert "changed #1" in await call(
        client, "draft_edit", draft_id=draft, replace=[{"find": "aa", "replacement": "b"}]
    )


async def test_a_line_break_that_replace_moves_is_no_lost_backslash(client: Client, anki: FakeAnki) -> None:
    plain = "## Basic\nFront: Wann?\nBack: \\[x\nsim(a, b) = 1\\]\n"
    draft = draft_id(await call(client, "draft_add", cards_text=plain, deck="Math"))
    text = await call(client, "draft_edit", draft_id=draft, replace=[{"find": "1", "replacement": "2"}])
    assert "changed #1" in text and "Repaired" not in text
    # but one in the replacement itself is what JSON left of \\neq
    text = await call(client, "draft_edit", draft_id=draft, replace=[{"find": "= 2", "replacement": "\neq 2"}])
    assert "#1 Back \\neq" in text and "sim(a, b) \\neq 2" in text


async def test_the_same_question_about_another_picture_is_no_near_duplicate(client: Client, anki: FakeAnki) -> None:
    anki.media |= {f"baum{i}.png": b"png" for i in range(3)}
    question = "Welche Reihenfolge ergibt der Durchlauf in Postorder?"
    anki.add_user_note(f'{question}<br><img src="baum0.png">', "x")
    cards = [{"fields": {"Front": f'{question}<br><img src="baum{i}.png">', "Back": "y"}} for i in (1, 2)]
    text = await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
    assert "reads like" not in text
    reworded = {"fields": {"Front": f'{question[:-1]} hier?<br><img src="baum0.png">', "Back": "y"}}
    assert "#3 reads like note" in await call(client, "draft_add", cards=[reworded], draft_id=draft_id(text))


async def test_near_duplicates_and_long_answers_get_hints(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("Was ist ein Schlüsselkandidat in SQL?", "x")
    near = {"fields": {"Front": "Was ist ein Schlüsselkandidat?", "Back": "y"}}
    long = {"fields": {"Front": "Was gilt für die Hauptstadt?", "Back": " ".join(["Wort"] * 40)}}
    formula = {"fields": {"Front": "Wie lautet die Formel?", "Back": "\\(f(a, b, c) = g(x, y)\\)"}}
    text = await call(client, "draft_add", cards=[near, long, formula], deck="Math", note_type="Basic")
    assert "#1 reads like note" in text and "Schlüsselkandidat in SQL" in text
    assert "#2 Back has 40 words: aim for 20, split the card" in text
    assert "#2 reads like" not in text and "#3 the answer" not in text


async def test_update_notes_repairs_latex_too(client: Client, anki: FakeAnki) -> None:
    await call(
        client,
        "draft_commit",
        draft_id=draft_id(await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic")),
    )
    [nid] = anki.notes
    text = await call(
        client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "\\(\frac{1}{2} \\and x\\)"}}]
    )
    assert f"{nid} Back \\frac" in text and "does not know \\and (use \\land)" in text
    assert anki.notes[nid]["fields"]["Back"]["value"] == "\\(\\frac{1}{2} \\and x\\)"


async def test_notes_export_as_markdown(client: Client, tmp_path: Path) -> None:
    text = await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic", tags=["kap3"])
    await call(client, "draft_commit", draft_id=draft_id(text))
    target = tmp_path / "karten.md"
    assert "Wrote 2 notes" in await call(client, "export_notes", query="tag:kap3", path=str(target))
    markdown = target.read_text()
    assert "**Front:** Warum ist $Q$ invertierbar?" in markdown
    assert "**Text:** Eine Äquivalenzrelation ist **reflexiv** und **symmetrisch**" in markdown
    assert "tags kap3" in markdown and "mcp::" not in markdown
    assert "Wrote 2 notes" in await call(client, "export_notes", query="tag:kap3", path=str(target))
    (tmp_path / "eigen.md").write_text("meine Notizen")
    text = await fails(client, "export_notes", query="tag:kap3", path=str(tmp_path / "eigen.md"))
    assert "was not written by this tool" in text
    assert "No file was written" in await call(client, "export_notes", query="tag:nope", path=str(target))


async def test_math_css_is_added_once_and_undone(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "math_css", note_types=["Basic", "Cloze"])
    assert "Long formulas now scroll in Basic, Cloze" in text
    assert 'mjx-container[display="true"]' in anki.css["Basic"]
    assert "Already set up: Basic" in await call(client, "math_css", note_types=["Basic"])
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.css["Basic"] == STOCK_CSS
    assert "does not exist" in await fails(client, "math_css", note_types=["Nope"])
    anki.css["Basic"] += f"\n{collection.OLD_MATH_CSS_MARK} scroll */ /* end anki-for-claude */"
    assert "Already set up: Basic" in await call(client, "math_css", note_types=["Basic"])


async def test_a_sync_that_takes_long_is_no_error(client: Client, anki: FakeAnki) -> None:
    assert await call(client, "sync") == "Synced with AnkiWeb."
    anki.times_out_once = "sync"
    assert "still running in Anki, or Anki asks in a window" in await call(client, "sync")


async def test_stats_looks_at_the_clearest_cards_first(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    anki.weak_cards = list(range(1, 401))  # the first ones are the oldest
    anki.clearest_cards = [5]
    anki.cards = {3: {"flags": 1}, 5: {"lapses": 8}}
    text = await call(client, "stats", scope="deck:Math", weak_limit=3)
    assert "Weak notes: 3 of 300" in text and "\n1. note 3 " in text and "\n2. note 5 " in text
    assert "(400 candidate cards, only the 300 with the clearest signal were ranked, last 60 days)" in text


async def test_the_old_pictures_folder_is_taken_over(anki: FakeAnki, tmp_path: Path) -> None:
    old = tmp_path / "Pictures" / "Anki for Claude"
    old.mkdir(parents=True)
    (old / "herz.png").write_bytes(b"png")
    async with Client(mcp) as client:
        await client.list_tools()
    assert (tmp_path / IMAGES / "herz.png").read_bytes() == b"png"
    assert not old.exists()


@BOTH_PROTOCOLS
async def test_commit_asks_in_a_dialog_unless_told_not_to(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
        assert "did not confirm" in await fails(client, "draft_commit", draft_id=draft)
        assert not anki.notes and "2 cards" in await call(client, "draft_show", draft_id=draft)
        await call(client, "draft_commit", draft_id=draft, cards=[1])
        await call(client, "draft_commit", draft_id=draft, confirm=False)
    assert len(anki.notes) == 2 and not dialog.answers
    assert dialog.messages[1].startswith(f"Add 1 card from draft {draft} to Anki (deck Math)?")


@BOTH_PROTOCOLS
async def test_an_answer_counts_only_for_what_the_dialog_showed(anki: FakeAnki, tmp_path: Path, mode: str) -> None:
    def another_session() -> None:
        [file] = (tmp_path / ".anki-mcp" / "drafts").glob("d_*.json")
        file.write_text(file.read_text().replace("Aus ", "Nicht aus "))

    dialog = Dialog(("accept", False), ("decline", False), meanwhile=another_session)
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        draft = draft_id(await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic"))
        assert "did not confirm" in await fails(client, "draft_commit", draft_id=draft)
    assert not anki.notes and len(dialog.messages) == 2


@BOTH_PROTOCOLS
async def test_an_app_that_shows_no_dialog_is_not_a_user_who_refused(
    anki: FakeAnki, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """In a thread of a Claude project the app answers with "decline" after some milliseconds."""
    monkeypatch.setattr(server, "BY_ITSELF", 60)
    dialog = Dialog(("decline", False), ("cancel", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        nid = anki.add_user_note("mine", "b")
        text = await fails(client, "number_cards", deck="Math")
        assert "turned the confirmation dialog down by itself" in text and "did not confirm" not in text
        assert "directly" not in text and front(anki, nid) == "mine"
        draft = draft_id(await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic"))
        assert "Or they tell you to add the cards directly" in await fails(client, "draft_commit", draft_id=draft)
        await call(client, "draft_commit", draft_id=draft)  # a yes counts, however fast
    assert len(anki.notes) == 2


async def test_a_dialog_that_cannot_be_shown_is_no_yes(anki: FakeAnki) -> None:
    async def broken(context: Any, params: Any) -> Any:
        raise RuntimeError("no window")

    async with Client(mcp, elicitation_callback=broken, mode="legacy") as client:
        nid = anki.add_user_note("mine", "b")
        assert "could not be shown" in await fails(client, "number_cards", deck="Math")
    assert front(anki, nid) == "mine"


def test_only_an_app_that_shows_forms_is_asked() -> None:
    def can_ask(elicitation: types.ElicitationCapability | None) -> bool:
        session = SimpleNamespace(client_capabilities=types.ClientCapabilities(elicitation=elicitation))
        return server._can_ask(SimpleNamespace(request_context=SimpleNamespace(session=session)))

    links, forms = types.UrlElicitationCapability(), types.FormElicitationCapability()
    assert can_ask(types.ElicitationCapability()) and can_ask(types.ElicitationCapability(form=forms, url=links))
    assert not can_ask(types.ElicitationCapability(url=links)) and not can_ask(None)


@BOTH_PROTOCOLS
async def test_delete_asks_until_the_user_says_not_again(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("accept", True), ("cancel", False), ("accept", True), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        update = [{"note_id": anki.add_user_note("mine", "b"), "fields": {"Back": "c"}}]
        await call(client, "update_notes", updates=update, force=True)  # "don't ask again" is for updates only
        anki.notes.clear()
        cards = [{"fields": {"Front": f"<b>Frage</b> {i}", "Back": "a"}} for i in range(7)]
        text = await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
        await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
        first, *rest = sorted(anki.notes)
        assert "nothing was changed" in await fails(client, "delete_notes", note_ids=sorted(anki.notes))
        assert len(anki.notes) == 7
        await call(client, "delete_notes", note_ids=rest)
        await call(client, "delete_notes", note_ids=[first])  # no dialog any more
        own = anki.add_user_note("mine", "b")
        await call(client, "delete_notes", note_ids=[own], force=True)  # but one for a note of the user's
        assert "1 of them written by you" in dialog.messages[-1]
    assert not anki.notes and not dialog.answers
    assert "- Frage 0\n" in dialog.messages[1] and "and 2 more" in dialog.messages[1]


# --- card numbers --------------------------------------------------------------------


@BOTH_PROTOCOLS
async def test_numbering_user_notes_asks_first(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        nid = anki.add_user_note("mine", "b")
        assert "did not confirm" in await fails(client, "number_cards", deck="Math")
        assert front(anki, nid) == "mine"
        await call(client, "number_cards", deck="Math")
    assert number_of(anki, nid) == 1 and not dialog.answers
    assert dialog.messages[0].startswith("Write card numbers on 1 note in 'Math'?")


async def test_decks_without_numbering_stay_as_they_are(client: Client, anki: FakeAnki) -> None:
    text = await add(client, "What is a limit?")
    assert front(anki, newest(anki)) == "What is a limit?"
    assert "number" not in text


async def test_number_cards_numbers_a_deck_by_subdeck_then_age_and_only_once(client: Client, anki: FakeAnki) -> None:
    late = anki.addNote({"deckName": "Math::Analysis", "modelName": "Basic", "fields": {"Front": "sub"}})
    early = anki.add_user_note("top", "b")
    assert "numbered 2 notes, highest is #2" in await call(client, "number_cards", deck="Math")
    assert (number_of(anki, early), number_of(anki, late)) == (1, 2)
    assert front(anki, early) == "top" + numbering.marker(1)
    assert "numbered 0 notes" in await call(client, "number_cards", deck="Math")


async def test_number_cards_wants_the_top_level_deck(client: Client, anki: FakeAnki) -> None:
    assert "'Math'" in await fails(client, "number_cards", deck="Math::Analysis")
    assert "no deck" in await fails(client, "number_cards", deck="Physics")


async def test_cloze_and_occlusion_numbers_go_where_the_front_shows_them(client: Client, anki: FakeAnki) -> None:
    cloze = anki.addNote({"deckName": "Math", "modelName": "Cloze", "fields": {"Text": "{{c1::a}}"}})
    masks = {"Occlusion": "{{c1::image-occlusion:rect}}", "Header": "Name it"}
    occlusion = anki.addNote({"deckName": "Math", "modelName": "Image Occlusion", "fields": masks})
    await call(client, "number_cards", deck="Math")
    assert anki.notes[cloze]["fields"]["Text"]["value"] == "{{c1::a}}" + numbering.marker(1)
    assert anki.notes[occlusion]["fields"]["Header"]["value"] == "Name it" + numbering.marker(2)
    assert anki.notes[occlusion]["fields"]["Occlusion"]["value"] == masks["Occlusion"]


async def test_new_cards_are_numbered_and_deleted_numbers_do_not_return(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    assert "Card numbers: #1 is Math #1, #2 is Math #2" in await add(client, "first card", "second card")
    anki.deleteNotes([newest(anki)])
    await add(client, "third card")
    assert number_of(anki, newest(anki)) == 3
    anki.deleteNotes([newest(anki)])
    by_hand = anki.add_user_note("fourth card", "b")
    await call(client, "number_cards", deck="Math")
    assert number_of(anki, by_hand) == 4


async def test_cards_added_by_hand_are_reported_and_caught_up(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    by_hand = anki.add_user_note("typed in Anki", "b")
    assert "1 note in 'Math' has no card number" in await add(client, "from Claude")
    assert number_of(anki, by_hand) is None
    await call(client, "number_cards", deck="Math")
    assert number_of(anki, by_hand) == 2


async def test_a_copied_number_stays_with_the_older_note(client: Client, anki: FakeAnki) -> None:
    original = anki.add_user_note("original", "b")
    anki.changeDeck([original], "Math::Analysis")  # numbered after the notes of the top deck
    await call(client, "number_cards", deck="Math")
    copy = anki.add_user_note("copy" + numbering.marker(1), "b")
    await call(client, "number_cards", deck="Math")
    assert (number_of(anki, original), number_of(anki, copy)) == (1, 2)
    assert front(anki, copy) == "copy" + numbering.marker(2)


async def test_numbers_of_another_machine_are_taken_over(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("synced" + numbering.marker(7), "b")
    assert "numbering is off here" in await add(client, "before switching on")
    await call(client, "number_cards", deck="Math")
    assert sorted(number_of(anki, n) for n in anki.notes) == [7, 8]


async def test_another_deck_gets_a_hint_but_no_number(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    assert "'Default' has no card numbers" in await add(client, "elsewhere", deck="Default")
    assert number_of(anki, newest(anki)) is None


async def test_claude_never_sees_or_writes_the_number(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    await add(client, "What is a limit?")
    nid = newest(anki)

    shown = await call(client, "search_notes", query='"deck:Math" ">#1<"')
    assert "[Basic] #1 Front: What is a limit? |" in shown and "kartennr" not in shown

    await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": "Define a limit"}}])
    assert front(anki, nid) == "Define a limit" + numbering.marker(1)
    forged = "Define it" + numbering.marker(99)
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": forged}}])
    assert front(anki, nid) == "Define it" + numbering.marker(1)
    await call(client, "undo", batch_id=batch_id(text))
    assert front(anki, nid) == "Define a limit" + numbering.marker(1)


async def test_a_number_does_not_hide_a_duplicate(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    card = {"fields": {"Front": "What is a limit?", "Back": "b"}}
    waiting = draft_id(await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic"))
    await add(client, "What is a limit?")
    assert "duplicate" in await fails(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "duplicate" in await call(client, "draft_commit", draft_id=waiting)
    await add(client, "What is a limit?", allow_duplicate=True)
    assert len(anki.notes) == 2


async def test_numbers_come_off_again_and_undo_brings_them_back(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("mine", "b")
    await call(client, "number_cards", deck="Math")
    anki.clock += 100
    removed = await call(client, "number_cards", deck="Math", remove=True)
    assert front(anki, nid) == "mine"
    await call(client, "undo", batch_id=batch_id(removed))
    assert front(anki, nid) == "mine" + numbering.marker(1)
    await add(client, "numbered again")
    assert number_of(anki, newest(anki)) == 2


# --- what the tools promise ----------------------------------------------------------


async def test_tools_say_honestly_what_they_change(client: Client) -> None:
    # Clients run read-only tools without asking and several at once, so only tools that write nothing may say so.
    tools = {tool.name: tool.annotations for tool in (await client.list_tools()).tools}
    read_only = {name for name, annotations in tools.items() if annotations.read_only_hint}
    assert read_only == {"overview", "search_notes", "stats", "draft_show", "pdf_figures", "youtube_transcript"}
    assert not any(tools[name].destructive_hint for name in ("draft_add", "draft_edit", "stage_image", "export_notes"))
    assert tools["stage_image"].open_world_hint and not tools["render_graph"].open_world_hint


async def test_a_proxy_stays_out_of_the_way_to_anki_on_this_computer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made: list[dict[str, Any]] = []
    real_client = httpx.AsyncClient

    def client_for_anki(**kwargs: Any) -> httpx.AsyncClient:
        made.append(kwargs)
        return real_client(transport=FakeAnki().transport(), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_for_anki)
    monkeypatch.setenv("HOME", str(tmp_path))
    for url in ("http://localhost:8765", "http://192.168.1.5:8765"):
        monkeypatch.setenv("ANKI_CONNECT_URL", url)
        async with Client(mcp) as client:
            await client.list_tools()
    assert [kwargs["trust_env"] for kwargs in made] == [False, True]


async def test_every_request_to_anki_gets_its_own_connection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AnkiConnect closes a connection after its answer. Older versions do not announce it and can be a moment late."""

    async def answer_once(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        body = b'{"result": ["Default"], "error": null}'
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        await asyncio.sleep(0.05)
        writer.close()

    async with await asyncio.start_server(answer_once, "127.0.0.1", 0) as ankiconnect:
        port = ankiconnect.sockets[0].getsockname()[1]
        monkeypatch.setenv("ANKI_CONNECT_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HOME", str(tmp_path))
        async with server.lifespan(mcp) as app:
            for _ in range(3):
                assert await app.anki.invoke("deckNames") == ["Default"]


@needs_graphviz
@pytest.mark.parametrize(
    "attribute",
    [
        'image="FILE"',
        '"image"="FILE"',
        '"im"+"age"="FILE"',
        'image/**/="FILE"',
        '<image>="FILE"',
        'shape=custom, "shapefile"="FILE"',
        'label=<<TABLE><TR><TD><IMG SRC="FILE"/></TD></TR></TABLE>>',
    ],
)
async def test_graphs_cannot_read_files(client: Client, tmp_path: Path, attribute: str) -> None:
    Image.new("RGB", (300, 200), "red").save(tmp_path / "private.png")
    dot = f"digraph {{ a [{attribute.replace('FILE', str(tmp_path / 'private.png'))}] }}"
    assert "is not allowed" in await fails(client, "render_graph", dot=dot, name="x")


@needs_graphviz
async def test_a_graph_may_talk_about_images(client: Client) -> None:
    dot = 'digraph { image -> kernel; f [label="image = f(x)"] }'
    assert "Saved kern.png" in await call(client, "render_graph", dot=dot, name="kern")


# --- pictures ------------------------------------------------------------------------


async def test_transparent_pictures_get_a_white_background(client: Client, tmp_path: Path) -> None:
    picture = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(picture).line((40, 100, 160, 100), fill=(0, 0, 0, 255), width=6)
    picture.save(tmp_path / "drawing.png")
    await call(client, "stage_image", source=str(tmp_path / "drawing.png"), name="drawing")
    with Image.open(tmp_path / IMAGES / "drawing.png") as saved:
        assert saved.convert("RGB").getpixel((0, 0)) == (255, 255, 255)
        assert saved.size == (120 + 16 + 1, 6 + 16)  # cut down to the line and a margin


async def test_grey_pictures_with_16_bits_keep_their_greys(client: Client, tmp_path: Path) -> None:
    xray = Image.new("I;16", (100, 50))
    for x in range(100):
        for y in range(50):
            xray.putpixel((x, y), x * 655)
    xray.save(tmp_path / "xray.png")
    whole = {"source": str(tmp_path / "xray.png"), "name": "xray", "region": [0, 0, 1, 1]}
    await call(client, "stage_image", **whole)
    with Image.open(tmp_path / IMAGES / "xray.png") as saved:
        assert [saved.getpixel((x, 25)) for x in (0, 50, 99)] == [(0,) * 3, (127,) * 3, (252,) * 3]


async def test_a_photo_stays_a_jpeg(client: Client, tmp_path: Path) -> None:
    Image.effect_noise((400, 300), 60).convert("RGB").save(tmp_path / "foto.jpg", quality=90)
    text = await call(client, "stage_image", source=str(tmp_path / "foto.jpg"), name="foto")
    assert "Saved foto.jpg" in text and '<img src="foto.jpg">' in text
    as_png = tmp_path / "foto.png"
    with Image.open(tmp_path / IMAGES / "foto.jpg") as saved:
        saved.save(as_png)
    assert (tmp_path / IMAGES / "foto.jpg").stat().st_size < as_png.stat().st_size / 2


async def test_images_count_however_they_are_quoted_and_wherever_they_are(
    client: Client, anki: FakeAnki, tmp_path: Path
) -> None:
    Image.new("RGB", (60, 40), "red").save(tmp_path / "rot.png")
    await call(client, "stage_image", source=str(tmp_path / "rot.png"), name="rot")
    anki.media["alt.png"] = b"already in Anki"
    card = {"fields": {"Front": "Welche Farbe?", "Back": "<img src='rot.png'> <img src=alt.png>"}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "[image: rot.png]" in text and "[image: alt.png]" in text
    missing = {"fields": {"Front": "Und hier?", "Back": "<img src='fehlt.png'>"}}
    assert "no image fehlt.png" in await fails(client, "draft_add", cards=[missing], deck="Math", note_type="Basic")

    await call(client, "draft_commit", draft_id=draft_id(text))
    assert "rot.png" in anki.media and anki.media["alt.png"] == b"already in Anki"
    [note] = anki.notes.values()
    assert note["fields"]["Back"]["value"] == '<img src="rot.png"> <img src=alt.png>'


async def test_an_image_deleted_before_the_commit_holds_back_only_its_card(
    client: Client, anki: FakeAnki, tmp_path: Path
) -> None:
    Image.new("RGB", (60, 40), "red").save(tmp_path / "weg.png")
    await call(client, "stage_image", source=str(tmp_path / "weg.png"), name="weg")
    cards = [{"fields": {"Front": "Mit Bild", "Back": '<img src="weg.png">'}}, BASIC]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    (tmp_path / IMAGES / "weg.png").unlink()
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 1 card" in text and "#1: the image weg.png is no longer in" in text
    assert len(anki.notes) == 1


def test_startup_clears_what_nothing_uses_any_more(tmp_path: Path) -> None:
    folder = tmp_path / "drafts"
    folder.mkdir()
    (folder / "d_abc123.lock").touch()  # the lock of a draft that is gone
    half_written, being_written = folder / "d_abc123.json.1a2b3c4d.tmp", folder / "d_abc124.json.1a2b3c4d.tmp"
    half_written.touch()
    os.utime(half_written, (0, 0))
    being_written.touch()
    recent, old = (
        Draft(id=f"d_00000{i}", deck="Math", updated=datetime.now(UTC) - i * timedelta(days=10)) for i in (1, 2)
    )
    for draft in (recent, old):
        (folder / f"{draft.id}.json").write_text(draft.model_dump_json())
    DraftStore(folder)
    assert {file.name for file in folder.iterdir()} == {being_written.name, "d_000001.json"}

    store = ImageStore(tmp_path / "pictures")
    gone = store.save(Image.new("RGB", (10, 10)), "herz", labels=[{"text": "Aorta"}])
    kept = store.save(Image.new("RGB", (10, 10), "red"), "lunge", labels=[{"text": "Bronchus"}])
    old = store.save_preview(Image.new("RGB", (10, 10)), "herz-masks-0001.png")
    new = store.save_preview(Image.new("RGB", (10, 10)), "herz-masks-0002.png")
    os.utime(old, (0, 0))
    gone.path.unlink()
    store.tidy()
    assert not old.exists() and new.exists() and kept.path.exists()
    assert [file.name for file in (tmp_path / "pictures" / ".labels").iterdir()] == ["lunge.png.json"]


async def test_a_lock_file_lets_one_server_in_at_a_time(tmp_path: Path) -> None:
    order = []

    async def another_server() -> None:
        async with locked(tmp_path / "numbering.lock"):
            order.append("second")

    async with locked(tmp_path / "numbering.lock"):
        waiting = asyncio.create_task(another_server())
        await asyncio.sleep(0.1)
        order.append("first")
    await waiting
    assert order == ["first", "second"]


async def test_giving_up_on_a_lock_does_not_stop_the_server(tmp_path: Path) -> None:
    path = tmp_path / "numbering.lock"
    other_server = path.open("w")
    fcntl.flock(other_server, fcntl.LOCK_EX)
    release = threading.Timer(2, other_server.close)
    release.daemon = True
    release.start()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1), numbering.Counters(tmp_path / "numbering.json").lock():
            pass  # and this one hands out no numbers while the other does
    assert time.monotonic() - started < 1


async def test_a_damaged_counter_file_blocks_nothing(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    await add(client, "eins")
    await call(client, "number_cards", deck="Math")
    (tmp_path / ".anki-mcp/numbering.json").write_text('{"2": ')
    text = await add(client, "zwei")
    assert "Added 1 card" in text and "'Math' has card numbers, but numbering is off here" in text
    assert "numbered 1 note, highest is #2" in await call(client, "number_cards", deck="Math")


# --- decks, line breaks and what goes wrong on the way into Anki ---------------------


async def test_deck_names_are_spelled_as_anki_spells_them(client: Client, anki: FakeAnki) -> None:
    # Anki ignores case in deck names: "math::analysis" is "Math::Analysis", and "MATH::Neu" a new deck in "Math".
    text = await call(client, "draft_add", cards=[BASIC], deck="math::analysis", note_type="Basic")
    assert "deck Math::Analysis" in text and "New deck" not in text
    other = {"fields": {"Front": "Neu?", "Back": "ja"}, "deck": "MATH::Neu"}
    more = await call(client, "draft_add", cards=[other], draft_id=draft_id(text))
    assert "New deck, created by draft_commit: Math::Neu" in more
    await call(client, "draft_commit", draft_id=draft_id(text))
    assert sorted(note["deck"] for note in anki.notes.values()) == ["Math::Analysis", "Math::Neu"]
    assert "numbered 2 notes" in await call(client, "number_cards", deck="math")

    text = await call(client, "draft_add", cards=[CLOZE], deck="physik")
    anki.createDeck("Physik")  # made in Anki since, and with card numbers
    await call(client, "number_cards", deck="Physik")
    assert "#1 is Physik #1" in await call(client, "draft_commit", draft_id=draft_id(text))


async def test_a_deck_is_only_created_for_a_card_that_is_added(client: Client, anki: FakeAnki) -> None:
    card = {"fields": {"Front": "Schon da", "Back": "b"}}
    draft = draft_id(await call(client, "draft_add", cards=[card], deck="Physik", note_type="Basic"))
    anki.add_user_note("Schon da", "b")
    assert "Nothing was added" in await call(client, "draft_commit", draft_id=draft)
    assert "Physik" not in anki.decks


async def test_line_breaks_become_br_and_formulas_keep_theirs(client: Client, anki: FakeAnki) -> None:
    card = {"fields": {"Front": "Zwei Zeilen?", "Back": "eins\nzwei"}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    draft = draft_id(text)
    assert "#1 Back line breaks as <br>" in text
    # In plain text a line of a formula may start with "sim": that is not \nsim with its backslash lost.
    plain = "## Basic\nFront: Wann sind sie gleich?\nBack: \\[x\nsim(a, b) = 1\\]\n"
    assert "Repaired" not in await call(client, "draft_add", cards_text=plain, draft_id=draft)
    edit = {"card": 2, "fields": {"Front": "Wann sind a und b gleich?"}}
    assert "Repaired" not in await call(client, "draft_edit", draft_id=draft, edits=[edit])
    await call(client, "draft_commit", draft_id=draft)
    backs = [anki.notes[nid]["fields"]["Back"]["value"] for nid in sorted(anki.notes)]
    assert backs == ["eins<br>zwei", "\\[x sim(a, b) = 1\\]"]


async def test_cards_added_before_anki_stopped_answering_are_not_lost(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
    anki.times_out_once = "multi"  # the notes are added, but the answer does not arrive in time
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 2 cards" in text and "is finished and was deleted" in text
    assert "Card numbers: #1 is Math #1, #2 is Math #2" in text
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(text))


async def test_cards_can_be_taken_out_when_anki_does_not_come_back(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Neu", note_type="Basic"))
    anki.times_out_once = "addNote"
    find = anki.findNotes

    def busy(query: str) -> list[int]:
        if "batch" in query:
            raise ValueError("collection is busy")
        return find(query)

    with monkeypatch.context() as m:
        m.setattr(anki, "findNotes", busy)  # and what became of the cards cannot be seen either
        text = await fails(client, "draft_commit", draft_id=draft)
    assert "did not answer in time" in text and "some of them may be in Anki" in text
    assert "some of them may be in Anki" in await call(client, "draft_show", draft_id=draft)
    assert len(anki.notes) == 2
    assert f"{batch_id(text)} " in (listed := await call(client, "undo")) and "draft_commit was cut off" in listed
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(text))
    assert "Added 2 notes (3 cards)" in await call(client, "draft_commit", draft_id=draft)


async def test_cards_anki_adds_late_are_not_added_twice(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drafts, "SETTLE_SECONDS", 0)
    await call(client, "number_cards", deck="Math")
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
    anki.times_out_once = "addNote"
    find = anki.findNotes
    with monkeypatch.context() as m:  # Anki is still at the first card when the plugin looks
        m.setattr(anki, "findNotes", lambda query: find(query)[:1] if "batch" in query else find(query))
        text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 1 card to Anki (#1," in text and "Anki may still be adding them. Call draft_commit again" in text
    assert "some of them may be in Anki" in await call(client, "draft_show", draft_id=draft)

    more = {"fields": {"Front": "Neu?", "Back": "ja"}}
    await call(client, "draft_add", cards=[more], draft_id=draft)
    again = await call(client, "draft_commit", draft_id=draft)
    assert "#2 had been added to Anki by the draft_commit that was cut off" in again
    assert "Added 1 card to Anki (#3," in again and "is finished and was deleted" in again
    assert sorted(number_of(anki, nid) or 0 for nid in anki.notes) == [1, 2, 3]
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(text))


@BOTH_PROTOCOLS
async def test_a_late_card_counts_once_although_the_dialog_repeats_the_call(
    anki: FakeAnki, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(drafts, "SETTLE_SECONDS", 0)
    find = anki.findNotes
    async with Client(mcp, mode=mode, elicitation_callback=Dialog(("accept", False), ("accept", False))) as client:
        cards = [{"fields": {"Front": front, "Back": "b"}} for front in ("eins", "zwei")]
        draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
        anki.times_out_once = "addNote"
        with monkeypatch.context() as m:
            m.setattr(anki, "findNotes", lambda query: find(query)[:1] if "batch" in query else find(query))
            text = await call(client, "draft_commit", draft_id=draft)
        await call(client, "draft_add", cards=[{"fields": {"Front": "drei", "Back": "b"}}], draft_id=draft)
        assert "#2 had been added" in await call(client, "draft_commit", draft_id=draft)
        [line] = [line for line in (await call(client, "undo")).splitlines() if line.startswith(batch_id(text))]
    assert line.endswith('draft_commit added 2 notes, first "eins"')


async def test_a_cut_off_commit_waits_while_cards_still_appear(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drafts, "SETTLE_SECONDS", 0)
    find, looks = anki.findNotes, iter([1, 2, 3, 3])
    monkeypatch.setattr(
        anki, "findNotes", lambda query: find(query)[: next(looks)] if "batch" in query else find(query)
    )
    cards = [{"fields": {"Front": f"Frage {i}", "Back": "b"}} for i in range(4)]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    anki.times_out_once = "addNote"
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 3 cards to Anki (#1-#3," in text and "Anki may still be adding them" in text
    monkeypatch.setattr(anki, "findNotes", find)  # the fourth came last, and undo takes it for what it is
    assert "deleted 4 notes" in await call(client, "undo", batch_id=batch_id(text))


async def test_a_cut_off_commit_of_one_picture_does_not_take_another_for_it(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(drafts, "SETTLE_SECONDS", 0)
    Image.new("RGB", (600, 400), "red").save(tmp_path / "herz.png")
    await call(client, "stage_image", source=str(tmp_path / "herz.png"), name="herz", region=[0, 0, 1, 1])
    draft = None
    for i in range(3):
        mask = {"region": [0.1 * i, 0.1, 0.1 * i + 0.1, 0.2]}
        where = {"draft_id": draft} if draft else {"deck": "Math"}
        text = await call(client, "draft_add_occlusion", image="herz.png", masks=[mask], header=f"Teil {i}", **where)
        draft = draft_id(text)
    anki.times_out_once = "addNote"
    find = anki.findNotes
    with monkeypatch.context() as m:
        m.setattr(anki, "findNotes", lambda query: [] if "batch" in query else find(query))
        text = await call(client, "draft_commit", draft_id=draft, cards=[2])
    assert "Anki may still be adding them" in text
    again = await call(client, "draft_commit", draft_id=draft)
    assert "#2 had been added to Anki by the draft_commit that was cut off" in again
    assert "Added 2 cards to Anki (#1, #3," in again
    assert [note["fields"]["Header"]["value"] for note in anki.notes.values()] == ["Teil 1", "Teil 0", "Teil 2"]


@pytest.mark.parametrize("changed_since", [False, True])
async def test_a_cut_off_commit_tells_cards_with_the_same_question_apart(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch, changed_since: bool
) -> None:
    monkeypatch.setattr(drafts, "SETTLE_SECONDS", 0)
    cards = [{"fields": {"Front": "Nenne ein Beispiel", "Back": back}} for back in ("eins", "zwei")]
    text = await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic", allow_duplicate=True)
    anki.times_out_once = "addNote"
    find = anki.findNotes
    with monkeypatch.context() as m:
        m.setattr(anki, "findNotes", lambda query: [] if "batch" in query else find(query))
        await call(client, "draft_commit", draft_id=draft_id(text))
    first, second = anki.notes
    if changed_since:  # by the user, in Anki: still the card of the draft
        anki.notes[second]["fields"]["Back"]["value"] = "2"
        added = "#1-#2 had been added"
    else:
        del anki.notes[first]  # Anki had refused this one
        added = "#2 had been added"
    again = await call(client, "draft_commit", draft_id=draft_id(text))
    assert added in again and "is finished and was deleted" in again
    assert ("Added 1 card to Anki (#1," in again) is not changed_since
    assert len(anki.notes) == 2


async def test_the_commit_counts_notes_and_cards(client: Client, anki: FakeAnki) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
    assert "Added 2 notes (3 cards) to Anki (#1-#2, deck Math)" in await call(client, "draft_commit", draft_id=draft)


async def test_a_card_waits_if_its_note_type_changed_since(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[BASIC], deck="Math", note_type="Basic"))
    renamed = {**MODELS[0], "flds": [{"name": "Front", "ord": 0}, {"name": "Antwort", "ord": 1}]}
    monkeypatch.setattr(anki, "findModelsByName", lambda modelNames: [renamed, *MODELS[1:]])
    text = await call(client, "draft_commit", draft_id=draft)
    assert "#1: Basic has no field Back any more, only Front, Antwort" in text and not anki.notes


async def test_masks_are_not_put_on_another_picture(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    Image.new("RGB", (600, 400), "red").save(tmp_path / "herz.png")
    whole = {"source": str(tmp_path / "herz.png"), "name": "herz", "region": [0, 0, 1, 1]}
    await call(client, "stage_image", **whole)
    text = await call(
        client, "draft_add_occlusion", image="herz.png", masks=[{"region": [0, 0, 0.5, 0.5]}], deck="Math"
    )
    Image.new("RGB", (300, 400), "red").save(tmp_path / IMAGES / "herz.png")  # the user cut a part off
    text = await call(client, "draft_commit", draft_id=draft_id(text))
    assert "herz.png was changed since the masks were placed" in text and not anki.notes


async def test_a_card_may_be_a_duplicate_if_the_user_says_so(client: Client, anki: FakeAnki) -> None:
    card = {"fields": {"Front": "Doppelt", "Back": "b"}}
    draft = draft_id(await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic"))
    anki.add_user_note("Doppelt", "b")
    assert "duplicate" in await call(client, "draft_commit", draft_id=draft)
    await call(client, "draft_edit", draft_id=draft, edits=[{"card": 1, "allow_duplicate": True}])
    assert "Added 1 card" in await call(client, "draft_commit", draft_id=draft)


# --- existing notes ------------------------------------------------------------------


async def test_search_reads_on_and_names_the_decks(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei", deck="Math")
    await add(client, "drei")
    text = await call(client, "search_notes", query="deck:Math", limit=2)
    assert "3 notes for 'deck:Math', showing the newest 2:" in text
    assert "Front: drei | Back: b | deck: Math::Analysis" in text and text.endswith("More with offset=2.")
    text = await call(client, "search_notes", query="deck:Math", limit=2, offset=2)
    assert "showing 3 to 3, newest first, all in deck Math:" in text and "| deck:" not in text
    assert "none after the first 5" in await call(client, "search_notes", query="deck:Math", offset=5)


async def test_update_skips_what_is_unchanged_and_warns_of_lost_clozes(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic")
    await call(client, "draft_commit", draft_id=draft_id(text))
    basic, cloze = sorted(anki.notes)
    same = {"note_id": basic, "fields": {"Back": BASIC["fields"]["Back"]}}
    text = await call(client, "update_notes", updates=[same])
    assert f"Already had this content, left as they are: [{basic}]" in text and "Batch id" not in text

    shorter = {"note_id": cloze, "fields": {"Text": "Sie ist {{c1::reflexiv}}"}}
    text = await call(client, "update_notes", updates=[same, shorter])
    assert "Updated 1 note" in text and f"{cloze}: c2" in text and "Empty Cards" in text

    # "ä" as "a" and two dots: Anki stores it as one character, and that still counts as saved
    text = await call(client, "update_notes", updates=[{"note_id": basic, "fields": {"Back": "Ja\u0308\nnein"}}])
    assert "Updated 1 note" in text and "Not updated" not in text
    assert anki.notes[basic]["fields"]["Back"]["value"] == "J\u00e4<br>nein"


@BOTH_PROTOCOLS
async def test_changing_the_users_own_notes_asks_in_a_dialog(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        nid = anki.add_user_note("Meine <b>Frage</b>", "alt")
        update = [{"note_id": nid, "fields": {"Back": "neu"}}]
        assert "did not confirm" in await fails(client, "update_notes", updates=update, force=True)
        assert anki.notes[nid]["fields"]["Back"]["value"] == "alt"
        await call(client, "update_notes", updates=update, force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "neu" and not dialog.answers
    assert dialog.messages[0].startswith("Change 1 note you wrote yourself?") and "- Meine Frage" in dialog.messages[0]


async def test_notes_are_tagged_moved_and_suspended_and_undo_takes_it_back(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei", tags=["kap1"])
    first, second = sorted(anki.notes)
    anki.notes[second]["tags"].append("Klausur")
    text = await call(
        client,
        "organize_notes",
        note_ids=[first, second],
        add_tags=["klausur", "Mein Thema"],
        remove_tags=["kap1"],
        deck="math::Klausur",
        suspend=True,
    )
    assert "moved 2 cards to Math::Klausur (a new deck)" in text and "added klausur Mein_Thema (2 notes)" in text
    assert "took off kap1 (2 notes)" in text and "suspended 2 cards" in text
    assert all(anki.notes[nid]["deck"] == "Math::Klausur" and anki.notes[nid]["suspended"] for nid in (first, second))
    assert [tag for tag in anki.notes[first]["tags"] if not tag.startswith("mcp::")] == ["klausur", "Mein_Thema"]
    assert "nothing changed" in await call(client, "organize_notes", note_ids=[first], add_tags=["mein thema"])

    anki.changeDeck([second], "Default")  # the user moved it on
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[first]["deck"] == "Math::Analysis" and anki.notes[second]["deck"] == "Default"
    assert not anki.notes[first]["suspended"]
    assert [tag for tag in anki.notes[first]["tags"] if not tag.startswith("mcp::")] == ["kap1"]
    assert [tag for tag in anki.notes[second]["tags"] if not tag.startswith("mcp::")] == ["Klausur", "kap1"]

    text = await call(client, "organize_notes", note_ids=[first], deck="Noch neuer")
    anki.decks["Umbenannt"] = anki.decks.pop("Noch neuer")
    anki.notes[first]["deck"] = "Umbenannt"
    assert "1 card back in Math::Analysis" in await call(client, "undo", batch_id=batch_id(text))

    mine = anki.add_user_note("mine", "b")
    assert "No such notes: [7]" in await fails(client, "organize_notes", note_ids=[first, 7], add_tags=["nie"])
    assert "nie" not in anki.notes[first]["tags"]
    assert "Written by the user" in await fails(client, "organize_notes", note_ids=[mine], suspend=True)
    assert "suspended 1 card" in await call(client, "organize_notes", note_ids=[mine], suspend=True, force=True)
    assert "They stay as they are" in await fails(
        client, "organize_notes", note_ids=[first], remove_tags=["mcp::created"]
    )


async def test_a_tag_goes_without_its_subtags(client: Client, anki: FakeAnki) -> None:
    """Older versions of AnkiConnect take them off too."""
    await add(client, "eins", tags=["Klausur", "klausur::2025", "Klausuren"])
    [nid] = anki.notes

    def tags() -> list[str]:
        return sorted(tag for tag in anki.notes[nid]["tags"] if not tag.startswith("mcp::"))

    text = await call(client, "organize_notes", note_ids=[nid], add_tags=["Klausur::2026"], remove_tags=["Klausur"])
    assert tags() == ["Klausur::2026", "Klausuren", "klausur::2025"]
    await call(client, "undo", batch_id=batch_id(text))
    assert tags() == ["Klausur", "Klausuren", "klausur::2025"]

    text = await call(client, "organize_notes", note_ids=[nid], add_tags=["Graphen"])
    anki.addTags([nid], "Graphen::Dijkstra")  # the user's
    await call(client, "undo", batch_id=batch_id(text))
    assert tags() == ["Graphen::Dijkstra", "Klausur", "Klausuren", "klausur::2025"]


async def test_a_note_listed_twice_counts_once(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    twice = [{"note_id": nid, "fields": {"Back": back}} for back in ("x", "y")]
    assert f"twice: [{nid}]" in await fails(client, "update_notes", updates=twice)
    assert "1 note: added x (1 note)" in await call(client, "organize_notes", note_ids=[nid, nid], add_tags=["x"])
    text = await call(client, "delete_notes", note_ids=[nid, nid])
    assert "Deleted 1 note." in text
    await call(client, "undo", batch_id=batch_id(text))
    assert len(anki.notes) == 1


async def test_update_notes_wants_images_that_exist(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    update = [{"note_id": nid, "fields": {"Back": '<img src="baum.png">'}}]
    assert "no image baum.png in" in await fails(client, "update_notes", updates=update)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b"
    anki.media["baum.png"] = b"png"  # another note uses it
    assert "Updated 1 note" in await call(client, "update_notes", updates=update)

    Image.new("RGB", (30, 20)).save(tmp_path / "herz.png")
    await call(client, "stage_image", source=str(tmp_path / "herz.png"), name="herz")
    monkeypatch.setattr(anki, "storeMediaFile", refuse)
    update = [{"note_id": nid, "fields": {"Back": '<img src="herz.png">'}}]
    assert "Nothing was changed: could not copy herz.png" in await fails(client, "update_notes", updates=update)
    draft = draft_id(
        await call(
            client,
            "draft_add",
            cards=[{"fields": update[0]["fields"] | {"Front": "zwei"}}],
            deck="Math",
            note_type="Basic",
        )
    )
    assert "#1: could not copy herz.png to Anki" in await call(client, "draft_commit", draft_id=draft)
    assert len(anki.notes) == 1 and "baum.png" in anki.notes[nid]["fields"]["Back"]["value"]


async def test_what_the_user_types_during_a_change_stays(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collection, "CHUNK", 2)  # as with more notes than fit into one request
    await add(client, "eins", "zwei", "drei")
    read, first = anki.notesInfo, min(anki.notes)

    def read_and_type(notes: list[int]) -> list[dict[str, Any]]:
        infos = read(notes)
        anki.updateNoteFields({"id": first, "fields": {"Back": "vom Nutzer"}})
        return infos

    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in anki.notes]
    with monkeypatch.context() as m:
        m.setattr(anki, "notesInfo", read_and_type)
        text = await call(client, "update_notes", updates=updates)
    assert "Updated 2 notes" in text and f"{first}: changed in Anki in the meantime" in text
    # The batch did nothing to that note, so neither does its undo.
    assert "restored 2 notes" in await call(client, "undo", batch_id=batch_id(text), force=True)
    assert [note["fields"]["Back"]["value"] for note in anki.notes.values()] == ["vom Nutzer", "b", "b"]


async def test_a_field_renamed_in_anki_is_noticed_at_once(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    renamed = {**MODELS[0], "flds": [{"name": "Vorne", "ord": 0}, {"name": "Back", "ord": 1}]}
    monkeypatch.setattr(anki, "findModelsByName", lambda modelNames: [renamed, *MODELS[1:]])
    anki.notes[nid]["fields"]["Vorne"] = anki.notes[nid]["fields"].pop("Front")
    update = [{"note_id": nid, "fields": {"Vorne": "neu"}}]
    assert "Updated 1 note" in await call(client, "update_notes", updates=update)


async def test_search_shows_a_field_as_it_is_stored(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    anki.media["baum.png"] = b"png"
    back = 'Der <b>linke</b> Teilbaum<br><img src="baum.png">'
    cards = [{"fields": {"Front": f"Frage {i}", "Back": back}} for i in range(3)]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic"))
    await call(client, "draft_commit", draft_id=draft)
    text = await call(client, "search_notes", query="deck:Math", html=True, fields=["Back"])
    assert text.count(f"\nBack: {back}\n") == 2 and text.endswith(f"\nBack: {back}") and "Front" not in text
    text = await call(client, "search_notes", query="deck:Math", html=True)
    assert "[Basic] #3 | tags: mcp::created\nFront: Frage 2\n" in text and "kartennr" not in text
    assert "Teilbaum [image: baum.png]" in await call(client, "search_notes", query="deck:Math")


async def test_search_gives_long_fields_in_parts(client: Client, anki: FakeAnki) -> None:
    long = [anki.add_user_note(f"Frage {i}", "lang " * 6000) for i in range(3)]
    text = await call(client, "search_notes", query="deck:Math", html=True)
    assert "3 notes for 'deck:Math', showing the newest 1" in text and text.endswith("More with offset=1.")
    text = await call(client, "search_notes", query="deck:Math", html=True, offset=2)
    assert f"\n{long[0]} [Basic]\nFront: Frage 0\n" in text and "More with" not in text


async def test_a_search_without_matches_says_what_may_be_wrong(client: Client, anki: FakeAnki) -> None:
    anki.createDeck("French Words")
    text = await call(client, "search_notes", query="deck:French tag:verb")
    assert "There is no deck 'French'. Did you mean \"deck:French Words\"?" in text
    assert await call(client, "search_notes", query="deck:Math tag:x") == "No notes match 'deck:Math tag:x'."
    anki.createDeck("Teil\u00a01")
    text = await call(client, "search_notes", query='"deck:Teil 1"')
    assert text.endswith('The space in that deck\'s name is not a usual one: search for "deck:Teil_1".')


async def test_a_picture_shown_as_text_is_not_written_into_a_field(client: Client, anki: FakeAnki) -> None:
    anki.media |= {"baum.png": b"png", "neu.png": b"png"}
    nid = anki.add_user_note("Frage", 'Baum<br><img src="baum.png">[sound:a.mp3]')

    async def update(back: str) -> dict[str, Any]:
        return {"updates": [{"note_id": nid, "fields": {"Back": back}}], "force": True}

    text = await fails(client, "update_notes", **await update("Neuer Baum [image: baum.png]"))
    assert "'[image: baum.png]' in Back only stands for a picture" in text and "html=true" in text
    text = await call(client, "update_notes", **await update('Neuer Baum<br><img src="neu.png">'))
    assert f"put them back if that was not meant:\n{nid}: a.mp3, baum.png" in text


async def test_a_draft_takes_no_words_for_a_picture(client: Client, anki: FakeAnki) -> None:
    anki.media["baum.png"] = b"png"
    card = {"fields": {"Front": "Was ist das?", "Back": 'Ein Baum<br><img src="baum.png">'}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "[image: baum.png]" in text  # and that is how Claude may send it back
    edits = [{"card": 1, "fields": {"Back": "Ein B-Baum\n[image: baum.png]"}}]
    refused = await fails(client, "draft_edit", draft_id=draft_id(text), edits=edits)
    assert "'[image: baum.png]' only stands for a picture" in refused and "draft_edit's replace" in refused
    replace = [{"find": "Ein Baum", "replacement": "Ein B-Baum"}]
    assert "[image: baum.png]" in await call(client, "draft_edit", draft_id=draft_id(text), replace=replace)


async def test_update_notes_only_warns_about_what_it_brings(client: Client, anki: FakeAnki) -> None:
    table = "<table><tr><td>a</td></tr></table>"
    nid = anki.add_user_note("Frage", table)

    async def update(back: str) -> str:
        updates = [{"note_id": nid, "fields": {"Back": back}}]
        return await call(client, "update_notes", updates=updates, force=True)

    assert "Possible formatting problems" not in await update(table.replace("a</td>", "b</td>"))
    assert "Back: LaTeX outside" in await update(table + "x_{1}")


async def test_replace_says_when_a_field_is_not_there_yet(client: Client) -> None:
    text = await call(client, "draft_add", cards=[{"fields": {"Front": "a"}}], deck="Math", note_type="Basic")
    replace = [{"find": "a", "replacement": "b", "fields": ["Back"]}]
    text = await call(client, "draft_edit", draft_id=draft_id(text), replace=replace)
    assert "'a': back is empty on these cards: send it with 'edits'" in text


async def test_a_picture_changed_in_the_folder_does_not_reach_the_card_by_itself(
    client: Client, anki: FakeAnki, tmp_path: Path
) -> None:
    folder = tmp_path / IMAGES
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "baum.png").write_bytes(b"new")
    anki.media["baum.png"] = b"old"
    nid = anki.add_user_note("Frage", '<img src="baum.png">')
    update = [{"note_id": nid, "fields": {"Back": 'Baum <img src="baum.png">'}}]
    text = await call(client, "update_notes", updates=update, force=True)
    assert "The card keeps the picture Anki has as baum.png" in text and "under another name" in text
    (folder / "baum.png").write_bytes(b"old")
    update = [{"note_id": nid, "fields": {"Back": 'Der Baum <img src="baum.png">'}}]
    assert "keeps the picture" not in await call(client, "update_notes", updates=update, force=True)


async def test_characters_anki_drops_do_not_make_an_update_fail(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "a\x0bb\r\nc"}}])
    assert "Updated 1 note" in text and "Not updated" not in text
    assert anki.notes[nid]["fields"]["Back"]["value"] == "ab<br>c"


@BOTH_PROTOCOLS
async def test_what_the_user_changes_while_the_dialog_is_open_stays(anki: FakeAnki, mode: str) -> None:
    nid = anki.add_user_note("Frage", "alt")
    typed = {"id": nid, "fields": {"Back": "vom Nutzer"}}
    # They are asked again.
    dialog = Dialog(("accept", False), ("decline", False), meanwhile=lambda: anki.updateNoteFields(typed))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        update = [{"note_id": nid, "fields": {"Back": "neu"}}]
        assert "did not confirm" in await fails(client, "update_notes", updates=update, force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "vom Nutzer"


async def test_an_export_links_the_pictures(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    anki.media["ein baum.png"] = b"png"
    anki.add_user_note("Frage", '<img src="ein baum.png">')
    target = tmp_path / "karten.md"
    text = await call(client, "export_notes", query="deck:Math", path=str(target))
    assert "1 picture is linked from Anki's folder /Anki 2/User 1/collection.media" in text
    assert "/collection.media/ein%20baum.png" in target.read_text()


async def test_a_note_moved_into_another_numbered_deck_gets_a_number_there(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    for deck in ("Math", "Default"):
        await call(client, "number_cards", deck=deck)
    await add(client, "a1", "a2", deck="Math")
    await add(client, "b1", "b2", "b3", deck="Default")
    a1, a2, *_ = sorted(anki.notes)
    text = await call(client, "organize_notes", note_ids=[a2], deck="Default::Neu")
    assert f"New card numbers in 'Default': {a2} is #4." in text
    assert (number_of(anki, a2), front(anki, a2).count("kartennr")) == (4, 1)

    await call(client, "undo", batch_id=batch_id(text))
    assert number_of(anki, a2) == 2
    await add(client, "b4", deck="Default")
    assert number_of(anki, newest(anki)) == 5  # the 4 was given once
    for deck in ("Math::Neu", "Ohne Nummern"):
        assert "New card number" not in await call(client, "organize_notes", note_ids=[a1], deck=deck)
        assert number_of(anki, a1) == 1
    with monkeypatch.context() as m:
        m.setattr(anki, "changeDeck", refuse)
        assert "Not everything worked" in await fails(client, "organize_notes", note_ids=[a1], deck="Default")
    assert number_of(anki, a1) == 1

    draft = draft_id(await call(client, "draft_add", cards=[CLOZE], deck="Math"))
    await call(client, "draft_commit", draft_id=draft)
    cloze = newest(anki)
    anki.changeDeck(anki.cards_of(cloze)[1:], "Default")  # one of its cards stays, so the note counts in Math already
    assert "New card number" not in await call(client, "organize_notes", note_ids=[cloze], deck="Math")
    assert number_of(anki, cloze) == 3


@pytest.mark.parametrize("filtered", ["Custom Study Session", "Math::Analysis::Heute::Filter"])
async def test_a_card_lent_to_custom_study_belongs_to_its_own_deck(
    client: Client, anki: FakeAnki, filtered: str
) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    anki.createDeck("Math::Analysis::Heute")
    anki.borrow(nid, filtered)
    text = await call(client, "organize_notes", note_ids=[nid], deck="Neu")
    assert "moved 1 card to Neu" in text and anki.notes[nid]["deck"] == "Neu"
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["deck"] == "Math::Analysis"

    anki.borrow(nid, filtered)
    assert "nothing changed" in await call(client, "organize_notes", note_ids=[nid], deck="Math::Analysis")
    text = await call(client, "delete_notes", note_ids=[nid])
    await call(client, "undo", batch_id=batch_id(text))
    assert [note["deck"] for note in anki.notes.values()] == ["Math::Analysis"]


async def test_the_counter_follows_the_numbers_that_were_written(client: Client, anki: FakeAnki) -> None:
    first, second = anki.add_user_note("eins", "b"), anki.add_user_note("zwei", "b")
    anki.open_in_editor = {second}
    assert "numbered 1 note, highest is #1" in await call(client, "number_cards", deck="Math")
    anki.open_in_editor = set()
    await call(client, "number_cards", deck="Math")
    assert (number_of(anki, first), number_of(anki, second)) == (1, 2)

    anki.add_user_note("drei", "b")
    anki.times_out_once = "updateNoteFields"  # Anki writes #3, but the plugin never hears of it
    assert "takes back what was changed" in await fails(client, "number_cards", deck="Math")
    del anki.notes[newest(anki)]
    await add(client, "vier")
    assert number_of(anki, newest(anki)) == 4


def test_the_journal_survives_a_line_that_was_cut_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "journal.jsonl"
    path.write_text('{"kind": "update", "batch')
    write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: write(fd, data[:10]))  # a write may take only a part
    Journal(path).append({"kind": "commit", "batch_id": "0badc0de", "text": "ä" * 30})
    assert [(entry["batch_id"], entry["text"]) for entry in Journal(path).entries()] == [("0badc0de", "ä" * 30)]


async def test_search_says_when_no_note_has_the_field(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    text = await call(client, "search_notes", query="deck:Math", fields=["Rückseite"])
    assert "1 note for 'deck:Math'" in text
    assert "No field called rückseite in these notes. They have: Front, Back." in text


# --- more about card numbers ---------------------------------------------------------


async def test_overview_shows_which_decks_are_numbered(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("mine", "b")
    await call(client, "number_cards", deck="Math")
    assert "Math: 1 card, 2 due, 1 new, card numbers up to #1" in await call(client, "overview")


async def test_a_deck_whose_numbers_came_off_is_not_offered_them_again(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    assert "'Default' has no card numbers" in await add(client, "eins", deck="Default")
    assert "are off" in await call(client, "number_cards", deck="Default", remove=True)
    assert "card numbers" not in await add(client, "zwei", deck="Default")
    assert "are on" in await call(client, "number_cards", deck="Default")
    assert number_of(anki, newest(anki)) == 2


async def test_text_typed_into_the_number_is_moved_out_of_it(client: Client, anki: FakeAnki) -> None:
    # Typing at the end of the field in Anki's editor lands inside the number's <div>.
    nid = anki.add_user_note("top", "b")
    await call(client, "number_cards", deck="Math")
    typed = numbering.marker(1).replace("#1</div>", "#1 und mehr</div>")
    anki.notes[nid]["fields"]["Front"]["value"] = "top" + typed
    assert "[Basic] #1 Front: top und mehr |" in await call(client, "search_notes", query="deck:Math")
    assert "numbered 1 note," in await call(client, "number_cards", deck="Math")
    assert front(anki, nid) == "top und mehr" + numbering.marker(1)


# --- statistics ----------------------------------------------------------------------


def test_one_wrong_answer_weighs_less_than_many() -> None:
    once = CardStats(1, 1, 0, lapses=0, reviews=1, again=1, median_seconds=None, difficulty=None)
    often = CardStats(2, 2, 0, lapses=4, reviews=12, again=5, median_seconds=None, difficulty=0.8)
    assert score(once) < 0.2
    assert score(often) > 0.4


async def test_weak_notes_show_number_deck_and_only_red_flags(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    await add(client, "Schwer")
    nid = newest(anki)
    anki.weak_cards = [nid]
    now = int(time.time() * 1000)
    review = {"type": 1, "ease": 1, "time": 9000, "factor": 0, "lastIvl": 3}
    moved = [review | {"id": now, "type": kind, "ease": 0, "time": 0} for kind in (4, 5)]
    anki.reviews[str(nid)] = [review | {"id": now - 1000 * i} for i in range(4)] + moved
    anki.cards[nid] = {"flags": 3, "lapses": 4}  # green: the user's own marker, not "this card is wrong"
    text = await call(client, "stats", scope="deck:Math", days=365)
    assert "Last 365 days: 4 reviews" in text  # moved to another day by hand or by FSRS is no review
    assert f"1. note {nid} #1 · Math::Analysis · score" in text and "Front: Schwer |" in text
    assert "FLAGGED" not in text and "kartennr" not in text
    anki.cards[nid]["flags"] = 1
    assert "FLAGGED" in await call(client, "stats", scope="deck:Math", days=365)


async def test_a_card_flagged_red_comes_before_worse_ones(client: Client, anki: FakeAnki) -> None:
    await add(client, "Schlimm", "Rot")
    worst, red = sorted(anki.notes)
    anki.weak_cards = [worst, red]
    anki.cards = {worst: {"lapses": 8}, red: {"flags": 1, "lapses": 0}}
    text = await call(client, "stats", scope="deck:Math")
    assert "Weak notes: 2 of 2, first those flagged red" in text and "(2 candidate cards, last 60 days)" in text
    assert text.index(f"1. note {red}") < text.index(f"2. note {worst}")


async def test_the_true_retention_counts_what_anki_counts(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    now = int(time.time() * 1000)
    answers = [  # type, ease, factor, the interval before it in days or in negative seconds
        (1, 3, 2500, 5),  # a review
        (3, 1, 2500, 5),  # crammed before an exam
        (2, 3, 2500, -86400),  # learned again, a day later
        (0, 1, 0, -600),  # learned, ten minutes later
        (3, 1, 2500, -600),  # crammed, ten minutes later
        (3, 1, 0, 5),  # only previewed
    ]
    anki.reviews[str(newest(anki))] = [
        {"id": now - i, "type": kind, "ease": ease, "time": 0, "factor": factor, "lastIvl": waited}
        for i, (kind, ease, factor, waited) in enumerate(answers)
    ]
    text = await call(client, "stats", scope="deck:Math", days=1)
    assert "Last 1 day: 6 reviews" in text and "True retention: 67% on 3 review answers" in text


async def test_stats_reads_the_logs_of_many_cards_in_blocks(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, sizes = int(time.time() * 1000), []
    await add(client, "eins")
    for card in range(2500):
        anki.reviews[str(card)] = [{"id": now, "type": 1, "ease": 3, "time": 1000, "factor": 2500, "lastIvl": 9}]
    read = anki.getReviewsOfCards
    anki.getReviewsOfCards = lambda cards: sizes.append(len(cards)) or read(cards)
    assert "Last 60 days: 2500 reviews" in await call(client, "stats", weak_limit=0)
    assert max(sizes) == 100 and sum(sizes) == 2500
    monkeypatch.setattr(stats, "MAX_REVIEWED", 2000)
    text = await call(client, "stats", weak_limit=0)
    assert "2000 reviews" in text and "count 2000 of the 2500 cards reviewed: narrow the scope" in text


async def test_a_weak_note_says_what_is_wrong_with_it(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[CLOZE, BASIC], deck="Math", note_type="Basic", tags=["leech"])
    await call(client, "draft_commit", draft_id=draft_id(text))
    await add(client, "suspended", "never studied")
    cloze, basic, suspended, _ = sorted(anki.notes)
    anki.suspend([suspended])
    for nid in (cloze, basic, suspended):
        anki.notes[nid]["studied"] = True
    first, second = anki.cards_of(cloze)
    anki.more_cards[second]["studied"] = True
    anki.weak_cards = [first, second, basic, suspended]
    anki.cards = {first: {"lapses": 2}, second: {"lapses": 6}}
    now, day = int(time.time() * 1000), 86400_000
    review = {"type": 1, "ease": 3, "lastIvl": 3, "time": 30_000, "factor": 2500}
    anki.reviews = {
        str(second): [review | {"id": now, "factor": 800, "ease": 1}, review | {"id": now - 9 * day, "factor": 300}],
        str(basic): [review | {"id": now - day + 60_000, "time": 61_000}],  # with SM-2, whose ease is no difficulty
        str(first): [review | {"id": now - 9 * day}],
    }
    text = await call(client, "stats", scope="deck:Math", days=1)
    assert "suspended 1, leeches 3" in text and "never studied: 1" in text
    assert "Last 1 day: 2 reviews, 2 a day, 2 min a day" in text
    assert "Weak notes: 2 of 2" in text  # one card stands for its note, and what is suspended rests
    assert f"1. note {cloze} (c2) · Math · score 0.49 · again 100% of 1 · lapses 6 · D 0.70 · 30s · LEECH |" in text
    assert f"2. note {basic} · Math · score 0.08 · again 0% of 1 · lapses 1 · 61s · LEECH |" in text
    anki.reviews[str(basic)][0]["time"] = 200_000  # more than twice as long as the usual card
    anki.reviews[str(first)][0]["id"] = now
    assert "200s · SLOW,LEECH |" in await call(client, "stats", scope="deck:Math", days=1)


async def test_stats_of_a_scope_without_cards_name_the_deck(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "stats", scope="deck:Mat")
    assert text.startswith("No cards match 'deck:Mat'. There is no deck 'Mat'.") and "Scope" not in text
