import asyncio
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_anki import FakeAnki
from mcp import types
from mcp.client import Client
from PIL import Image, ImageDraw

from anki_mcp import numbering
from anki_mcp.drafts import DraftStore
from anki_mcp.files import locked
from anki_mcp.images import ImageStore
from anki_mcp.server import mcp
from anki_mcp.stats import CardStats, score
from anki_mcp.text import lint, readable

pytestmark = pytest.mark.anyio

IMAGES = Path("Pictures/Anki MCP")


async def call(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if c.type == "text")
    assert not result.is_error, text
    return text


async def fails(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    assert result.is_error
    return "\n".join(c.text for c in result.content if c.type == "text")


def draft_id(text: str) -> str:
    match = re.search(r"d_[0-9a-f]{6}", text)
    assert match, text
    return match[0]


def batch_id(text: str) -> str:
    match = re.search(r'undo\("([0-9a-f]{8})"\)', text)
    assert match, text
    return match[1]


BASIC = {"fields": {"Front": "Warum ist \\(Q\\) invertierbar?", "Back": "Aus \\(Q^TQ = I\\) folgt es"}}
CLOZE = {
    "fields": {"Text": "Eine Äquivalenzrelation ist {{c1::reflexiv}} und {{c2::symmetrisch}}"},
    "note_type": "Cloze",
}


async def test_overview_lists_decks_and_note_types(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("a", "b")
    text = await call(client, "overview")
    assert "Math: 1 cards" in text
    assert "Empty decks: Math::Analysis" in text
    assert "Basic [basic]: Front | Back" in text
    assert "Image Occlusion [image occlusion]: Occlusion | Image | Header | Back Extra | Comments" in text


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


async def test_draft_add_reports_every_problem_and_adds_nothing(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("Warum ist \\(Q\\) invertierbar?", "x")
    cards = [
        BASIC,
        {"fields": {"Question": "x"}},
        {"fields": {"Front": "y"}, "deck": "Analysis"},
        {"fields": {"Text": "no gap"}, "note_type": "Cloze"},
        {"fields": {"Front": "z", "Back": '<img src="missing.png">'}},
    ]
    text = await fails(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
    assert "Nothing was added" in text
    assert "cards[0]: cannot create note because it is a duplicate" in text
    assert "cards[1]: unknown fields ['Question']" in text
    assert "cards[2]: there is no deck 'Analysis'. Did you mean 'Math::Analysis'?" in text
    assert "cards[3]: cannot create note for unknown reason (a cloze card needs" in text
    assert "cards[4]: no image missing.png" in text
    assert await call(client, "draft_show") == "No open drafts."


async def test_new_deck_is_created_on_commit(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC], deck="Physics::Optics", note_type="Basic")
    assert "New deck, created by draft_commit: Physics::Optics" in text
    await call(client, "draft_commit", draft_id=draft_id(text))
    assert "Physics::Optics" in anki.decks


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


async def test_failed_card_stays_in_draft(client: Client, anki: FakeAnki) -> None:
    text = await call(
        client, "draft_add", cards=[BASIC, {"fields": {"Front": "other", "Back": "b"}}], deck="Math", note_type="Basic"
    )
    draft = draft_id(text)
    anki.add_user_note("other", "b")  # becomes a duplicate after the draft was checked
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 1 card" in text
    assert "#2: cannot create note because it is a duplicate" in text
    shown = await call(client, "draft_show", draft_id=draft)
    assert "Last draft_commit failed: cannot create note because it is a duplicate" in shown


async def test_images_are_named_shown_and_copied_on_commit(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    picture = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(picture).rectangle((50, 50, 250, 150), fill="black")
    picture.save(tmp_path / "slide.png")

    text = await call(client, "stage_image", source=str(tmp_path / "slide.png"), name="Mitralklappe Übersicht")
    assert 'Put <img src="Mitralklappe-Ubersicht.png"> into a card field' in text
    assert (tmp_path / IMAGES / "Mitralklappe-Ubersicht.png").exists()

    card = {"fields": {"Front": "Was zeigt das Bild?", "Back": 'Das Herz<br><img src="Mitralklappe-Ubersicht.png">'}}
    text = await call(client, "draft_add", cards=[card], deck="Math", note_type="Basic")
    assert "Back: Das Herz\n  [image: Mitralklappe-Ubersicht.png]" in text
    assert f"The images are in {tmp_path / IMAGES}" in text

    await call(client, "draft_commit", draft_id=draft_id(text))
    assert "Mitralklappe-Ubersicht.png" in anki.media


async def test_same_name_different_picture_gets_a_number(client: Client, tmp_path: Path) -> None:
    for i, colour in enumerate(["red", "blue"]):
        Image.new("RGB", (100, 100), colour).save(tmp_path / f"p{i}.png")
    first = await call(client, "stage_image", source=str(tmp_path / "p0.png"), name="plot")
    second = await call(client, "stage_image", source=str(tmp_path / "p1.png"), name="plot")
    again = await call(client, "stage_image", source=str(tmp_path / "p0.png"), name="plot")
    assert "is not an absolute path" in await fails(client, "stage_image", source="p0.png", name="plot")
    assert "Saved plot.png" in first and "Saved plot-2.png" in second and "Saved plot.png" in again


async def test_files_outside_the_computer_get_a_clear_error(client: Client) -> None:
    text = await fails(client, "stage_image", source="/mnt/user-data/uploads/slides.pdf", name="x", page=1)
    assert "is not on the user's computer" in text
    text = await fails(client, "stage_image", source="/etc/passwd", name="x")
    assert "only .gif, .jpeg, .jpg, .png, .webp files can be opened" in text


@pytest.mark.skipif(not shutil.which("dot") and not Path("/opt/homebrew/bin/dot").exists(), reason="needs Graphviz")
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


async def test_old_batches_without_journal_can_be_undone(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("old", "card")
    anki.notes[nid]["tags"] += ["mcp::created", "mcp::batch::0badc0de"]
    assert "deleted 1 note" in await call(client, "undo", batch_id="0badc0de")
    assert "already undone" in await fails(client, "undo", batch_id="0badc0de")


def test_readable_turns_html_into_chat_text() -> None:
    html = 'Erst<br>dann <b>fett</b><ul><li>a &amp; b</li><li>c</li></ul><img src="x.png" width="200">'
    assert readable(html) == "Erst\ndann fett\n- a & b\n- c\n[image: x.png]"


def test_lint_finds_formatting_slips() -> None:
    assert lint({"Front": "$x^2$"}) == ["Front: '$x^2$' does not render in Anki, use \\( \\) or \\[ \\]"]
    assert lint({"Front": "\\(x"}) == ["Front: unbalanced \\( \\) or \\[ \\]"]
    assert lint({"Text": "{{c1::\\frac{1}{2}}}"})[-1].startswith("Text: '}}}' ends the cloze too early")
    assert (
        lint({"Front": "costs $5 and $10, \\(\\frac{1}{2}\\)<br>\\(a \\lt b\\)", "Back": "<pre><code>\\n</code></pre>"})
        == []
    )


async def test_stats_runs_on_a_fresh_collection(client: Client) -> None:
    text = await call(client, "stats", scope="deck:Math")
    assert "Scope: deck:Math" in text
    assert "No weak cards" in text


async def test_tool_schemas_have_no_references(client: Client) -> None:
    # The Claude desktop app forwards only "properties" and "required" of each schema to chats.
    for tool in (await client.list_tools()).tools:
        schema = str(tool.input_schema)
        assert "$ref" not in schema and "$defs" not in schema, tool.name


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


CARDS_TEXT = r"""## Basic | tags: kap3 tupelkalkuel
Front: Wie schreibt man \(\exists t \in R\,(P(t))\) ohne \(t \in R\) in der Klammer?
Back: \(\exists t\,(t \in R \land P(t))\)

## cloze | deck: Math::Analysis
Text: \(\text{DOM}(P)\) enthält alle {{c1::Konstanten aus \(P\) }}.
Back Extra: Erste Zeile
zweite Zeile
"""


async def test_cards_text_needs_no_json_escaping(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards_text=CARDS_TEXT, deck="Math", note_type="Basic")
    assert "added #1-#2" in text and "#2 Cloze (c1), deck Math::Analysis" in text
    assert "Back Extra: Erste Zeile\n  zweite Zeile" in text and "Tags: kap3 tupelkalkuel" in text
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


def saved_draft(tmp_path: Path, draft: str, cards: list[dict[str, Any]], **values: Any) -> None:
    """A draft file as an earlier session left it."""
    stored = {"id": draft, "deck": "Math", "note_type": "Basic", "next_n": len(cards) + 1, "cards": cards, **values}
    stored["updated"] = datetime.now(UTC).isoformat()
    (tmp_path / ".anki-mcp" / "drafts" / f"{draft}.json").write_text(json.dumps(stored))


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


async def test_undo_leaves_cards_the_user_studied_or_edited(client: Client, anki: FakeAnki) -> None:
    cards = [{"fields": {"Front": f"Frage {i}", "Back": "a"}} for i in range(3)]
    text = await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
    batch = batch_id(await call(client, "draft_commit", draft_id=draft_id(text)))
    studied, edited, untouched = sorted(anki.notes)
    anki.notes[studied]["studied"] = True
    anki.clock += 3600
    anki.updateNoteFields({"id": edited, "fields": {"Back": "selbst geändert"}})

    text = await call(client, "undo", batch_id=batch)
    assert "deleted 1 note" in text and f"[{studied}, {edited}]" in text
    assert untouched not in anki.notes
    assert "force=true" in await fails(client, "undo", batch_id=batch)
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch, force=True)
    assert not anki.notes


async def test_near_duplicates_and_long_answers_get_hints(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("Was ist ein Schlüsselkandidat in SQL?", "x")
    near = {"fields": {"Front": "Was ist ein Schlüsselkandidat?", "Back": "y"}}
    long = {"fields": {"Front": "Was gilt für die Hauptstadt?", "Back": " ".join(["Wort"] * 20)}}
    formula = {"fields": {"Front": "Wie lautet die Formel?", "Back": "\\(f(a, b, c) = g(x, y)\\)"}}
    text = await call(client, "draft_add", cards=[near, long, formula], deck="Math", note_type="Basic")
    assert "#1 reads like note" in text and "Schlüsselkandidat in SQL" in text
    assert "#2 the answer has more than 15 words" in text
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
    assert "no file was written" in await call(client, "export_notes", query="tag:nope", path=str(target))


async def test_math_css_is_added_once_and_undone(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "math_css", note_types=["Basic", "Cloze"])
    assert "Long formulas now scroll in Basic, Cloze" in text
    assert 'mjx-container[display="true"]' in anki.css["Basic"]
    assert "Already set up: Basic" in await call(client, "math_css", note_types=["Basic"])
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.css["Basic"] == ".card { font-size: 20px; }"
    assert "does not exist" in await fails(client, "math_css", note_types=["Nope"])


async def test_stats_looks_at_the_clearest_cards_first(client: Client, anki: FakeAnki) -> None:
    anki.weak_cards = list(range(1, 401))
    anki.clearest_cards = [5]
    text = await call(client, "stats", scope="deck:Math", weak_limit=3)
    assert "400 candidates, ranked the 300 with the clearest signal" in text


async def test_deleted_notes_come_back_with_undo(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC], deck="Math::Analysis", note_type="Basic", tags=["la"])
    await call(client, "draft_commit", draft_id=draft_id(text))
    (nid,) = anki.notes
    text = await call(client, "delete_notes", note_ids=[nid])
    assert not anki.notes and "without the review history" in text
    del anki.decks["Math::Analysis"]

    assert "added 1 deleted note back" in await call(client, "undo", batch_id=batch_id(text))
    (note,) = anki.notes.values()
    assert note["deck"] == "Math::Analysis"
    assert note["fields"]["Front"]["value"] == BASIC["fields"]["Front"]
    assert "la" in note["tags"] and "mcp::created" in note["tags"]
    assert "already undone" in await fails(client, "undo", batch_id=batch_id(text))


async def test_the_old_pictures_folder_is_taken_over(anki: FakeAnki, tmp_path: Path) -> None:
    old = tmp_path / "Pictures" / "Anki for Claude"
    old.mkdir(parents=True)
    (old / "herz.png").write_bytes(b"png")
    async with Client(mcp) as client:
        await client.list_tools()
    assert (tmp_path / IMAGES / "herz.png").read_bytes() == b"png"
    assert not old.exists()


# 2026-07-28 answers with input_required and the client calls again; before it, the server asks the client directly.
BOTH_PROTOCOLS = pytest.mark.parametrize("mode", ["auto", "legacy"])


class Dialog:
    """A client's confirmation dialog: answers with the queued actions and records the messages."""

    def __init__(self, *answers: tuple[str, bool]) -> None:
        self.answers = list(answers)
        self.messages: list[str] = []

    async def __call__(self, context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        self.messages.append(params.message)
        action, dont_ask_again = self.answers.pop(0)
        content = {"dont_ask_again": dont_ask_again} if action == "accept" else None
        return types.ElicitResult(action=action, content=content)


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
async def test_delete_asks_until_the_user_says_not_again(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("cancel", False), ("accept", True))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        cards = [{"fields": {"Front": f"<b>Frage</b> {i}", "Back": "a"}} for i in range(7)]
        text = await call(client, "draft_add", cards=cards, deck="Math", note_type="Basic")
        await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
        first, *rest = sorted(anki.notes)
        assert "nothing was changed" in await fails(client, "delete_notes", note_ids=sorted(anki.notes))
        assert len(anki.notes) == 7
        await call(client, "delete_notes", note_ids=rest)
        await call(client, "delete_notes", note_ids=[first])  # no dialog any more
    assert not anki.notes and not dialog.answers
    assert "- Frage 0\n" in dialog.messages[0] and "and 2 more" in dialog.messages[0]


@BOTH_PROTOCOLS
async def test_force_undo_asks_only_for_studied_cards(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        text = await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic")
        batch = batch_id(await call(client, "draft_commit", draft_id=draft_id(text), confirm=False))
        studied, _ = sorted(anki.notes)
        anki.notes[studied]["studied"] = True
        assert "deleted 1 note" in await call(client, "undo", batch_id=batch)
        assert list(anki.notes) == [studied] and dialog.messages == []  # nothing studied was deleted, no dialog

        await fails(client, "undo", batch_id=batch, force=True)
        assert studied in anki.notes
        assert "deleted 1 note" in await call(client, "undo", batch_id=batch, force=True)
    assert not anki.notes and dialog.messages[0].startswith("Delete 1 card you studied")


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


def front(anki: FakeAnki, nid: int) -> str:
    return anki.notes[nid]["fields"]["Front"]["value"]


def number_of(anki: FakeAnki, nid: int) -> int | None:
    found = numbering.find(anki.notes[nid])
    return found[1] if found else None


async def add(client: Client, *fronts: str, deck: str = "Math::Analysis", **args: Any) -> str:
    cards = [{"fields": {"Front": f, "Back": "b"}} for f in fronts]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck=deck, note_type="Basic", **args))
    return await call(client, "draft_commit", draft_id=draft)


def newest(anki: FakeAnki) -> int:
    return max(anki.notes)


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


async def test_cards_added_by_hand_are_reported_and_caught_up(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    by_hand = anki.add_user_note("typed in Anki", "b")
    assert "1 notes in 'Math' have no card number" in await add(client, "from Claude")
    assert number_of(anki, by_hand) is None
    await call(client, "number_cards", deck="Math")
    assert number_of(anki, by_hand) == 2


async def test_a_copied_number_stays_with_the_older_note(client: Client, anki: FakeAnki) -> None:
    original = anki.add_user_note("original", "b")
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


async def test_undo_of_switching_on_switches_off(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("mine", "b")
    text = await call(client, "number_cards", deck="Math")
    await call(client, "undo", batch_id=batch_id(text))
    assert front(anki, nid) == "mine"
    await add(client, "not numbered")
    assert number_of(anki, newest(anki)) is None


# --- what the tools promise ----------------------------------------------------------


async def test_tools_say_honestly_what_they_change(client: Client) -> None:
    # Clients run read-only tools without asking and several at once, so only tools that write nothing may say so.
    tools = {tool.name: tool.annotations for tool in (await client.list_tools()).tools}
    read_only = {name for name, annotations in tools.items() if annotations.read_only_hint}
    assert read_only == {
        "overview",
        "search_notes",
        "stats",
        "draft_show",
        "draft_review",  # opens the review view; what the user decides there is written by review_submit
        "pdf_figures",
        "youtube_transcript",
    }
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


async def test_undo_takes_nothing_but_a_batch_id(client: Client, anki: FakeAnki) -> None:
    # The id becomes part of an Anki search, where "x OR deck:*" would mean every note of the collection.
    nid = anki.add_user_note("mine", "b")
    for forged in ("x OR deck:*", "*", "0badc0de OR deck:*", "0BADC0DE", ""):
        assert "is not a batch id" in await fails(client, "undo", batch_id=forged)
    assert nid in anki.notes
    assert "There is no batch '0badc0de'" in await fails(client, "undo", batch_id=" 0badc0de ")


async def test_graphs_cannot_read_files(client: Client) -> None:
    label = '<<TABLE><TR><TD><IMG SRC="/etc/passwd"/></TD></TR></TABLE>>'
    for dot in ('digraph { a [image="/etc/passwd"] }', f"digraph {{ a [label={label}] }}"):
        assert "is not allowed" in await fails(client, "render_graph", dot=dot, name="x")


# --- pictures ------------------------------------------------------------------------


async def test_transparent_pictures_get_a_white_background(client: Client, tmp_path: Path) -> None:
    picture = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(picture).line((40, 100, 160, 100), fill=(0, 0, 0, 255), width=6)
    picture.save(tmp_path / "drawing.png")
    await call(client, "stage_image", source=str(tmp_path / "drawing.png"), name="drawing")
    with Image.open(tmp_path / IMAGES / "drawing.png") as saved:
        assert saved.convert("RGB").getpixel((0, 0)) == (255, 255, 255)
        assert saved.size == (120 + 16 + 1, 6 + 16)  # cut down to the line and a margin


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
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    (drafts / "d_abc123.lock").touch()  # the lock of a draft that is gone
    half_written = drafts / "d_abc123.json.1a2b3c4d.tmp"
    half_written.touch()
    os.utime(half_written, (0, 0))
    DraftStore(drafts)
    assert list(drafts.iterdir()) == []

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
    assert backs == ["eins<br>zwei", "\\[x\nsim(a, b) = 1\\]"]


async def test_cards_added_before_anki_stopped_answering_are_not_lost(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    draft = draft_id(await call(client, "draft_add", cards=[BASIC, CLOZE], deck="Math", note_type="Basic"))
    anki.times_out_once = "multi"  # the notes are added, but the answer does not arrive in time
    text = await call(client, "draft_commit", draft_id=draft)
    assert "Added 2 cards" in text and "is finished and was deleted" in text
    assert "Card numbers: #1 is Math #1, #2 is Math #2" in text
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(text))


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
    assert "3 notes match 'deck:Math', showing the newest 2:" in text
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


async def test_what_anki_did_not_save_is_reported_and_undo_can_be_repeated(client: Client, anki: FakeAnki) -> None:
    await add(client, "Frage eins", "Frage zwei")
    first, second = sorted(anki.notes)
    anki.open_in_editor = {second}
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (first, second)]
    text = await call(client, "update_notes", updates=updates)
    assert "Updated 1 note" in text and f"{second}: not saved" in text

    anki.open_in_editor = {first}
    undone = await call(client, "undo", batch_id=batch_id(text))
    assert "restored 0 notes" in undone and f"call undo again for them:\n{first}: not saved" in undone
    anki.open_in_editor = set()
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[first]["fields"]["Back"]["value"] == "b"
    assert "already undone" in await fails(client, "undo", batch_id=batch_id(text))


async def test_undo_leaves_notes_edited_since_unless_forced(client: Client, anki: FakeAnki) -> None:
    await add(client, "Frage")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "von Claude"}}])
    anki.clock += 500
    anki.updateNoteFields({"id": nid, "fields": {"Back": "vom Nutzer"}})
    assert f"edited since: [{nid}]" in await call(client, "undo", batch_id=batch_id(text))
    assert "force=true" in await fails(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["fields"]["Back"]["value"] == "vom Nutzer"
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text), force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b"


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


async def test_a_damaged_journal_line_does_not_take_undo_away(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    await add(client, "Frage")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "neu"}}])
    journal = tmp_path / ".anki-mcp" / "journal.jsonl"
    journal.write_text(journal.read_text() + '{"batch_id": "cut off by a crash\n[1, 2]\n\n')
    await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": "Andere Frage"}}])
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b"


async def test_notes_are_tagged_moved_and_suspended_and_undo_takes_it_back(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei", tags=["kap1"])
    first, second = sorted(anki.notes)
    anki.notes[second]["tags"].append("Klausur")
    text = await call(
        client,
        "organize_notes",
        note_ids=[first, second],
        add_tags=["klausur wichtig"],
        remove_tags=["kap1"],
        deck="math::Klausur",
        suspend=True,
    )
    assert "moved 2 cards to Math::Klausur (a new deck)" in text and "added klausur wichtig (2 notes)" in text
    assert "took off kap1 (2 notes)" in text and "suspended 2 cards" in text
    assert all(anki.notes[nid]["deck"] == "Math::Klausur" and anki.notes[nid]["suspended"] for nid in (first, second))
    assert [tag for tag in anki.notes[first]["tags"] if not tag.startswith("mcp::")] == ["klausur", "wichtig"]
    assert "nothing changed" in await call(client, "organize_notes", note_ids=[first], add_tags=["wichtig"])

    anki.changeDeck([second], "Default")  # the user moved it on
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[first]["deck"] == "Math::Analysis" and anki.notes[second]["deck"] == "Default"
    assert not anki.notes[first]["suspended"]
    assert [tag for tag in anki.notes[first]["tags"] if not tag.startswith("mcp::")] == ["kap1"]
    assert [tag for tag in anki.notes[second]["tags"] if not tag.startswith("mcp::")] == ["Klausur", "kap1"]

    mine = anki.add_user_note("mine", "b")
    assert "Written by the user" in await fails(client, "organize_notes", note_ids=[mine], suspend=True)
    assert "suspended 1 card" in await call(client, "organize_notes", note_ids=[mine], suspend=True, force=True)
    assert "They stay as they are" in await fails(
        client, "organize_notes", note_ids=[first], remove_tags=["mcp::created"]
    )


async def test_formula_css_comes_off_even_if_the_styling_changed_since(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "math_css", note_types=["Basic"])
    anki.css["Basic"] = ".card { font-size: 24px; }\n" + anki.css["Basic"].split("\n", 1)[1] + "\n.own { color: red; }"
    assert "removed the formula CSS from Basic" in await call(client, "undo", batch_id=batch_id(text))
    assert "mjx-container" not in anki.css["Basic"]
    assert ".card { font-size: 24px; }" in anki.css["Basic"] and ".own { color: red; }" in anki.css["Basic"]


# --- more about card numbers ---------------------------------------------------------


async def test_overview_shows_which_decks_are_numbered(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("mine", "b")
    await call(client, "number_cards", deck="Math")
    assert "Math: 1 cards, 0 due, 1 new, card numbers up to #1" in await call(client, "overview")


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
    now = anki.clock * 1000
    anki.reviews[str(nid)] = [{"id": now - 1000 * i, "type": 1, "ease": 1, "time": 9000, "factor": 0} for i in range(4)]
    anki.cards[nid] = {"flags": 3, "lapses": 4}  # green: the user's own marker, not "this card is wrong"
    text = await call(client, "stats", scope="deck:Math", days=365)
    assert f"1. note {nid} #1 · Math::Analysis · score" in text and "Front: Schwer |" in text
    assert "FLAGGED" not in text and "kartennr" not in text
    anki.cards[nid]["flags"] = 1
    assert "FLAGGED" in await call(client, "stats", scope="deck:Math", days=365)
