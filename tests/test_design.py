"""The plugin's card design: cards written as text, the note types they go into, the tool that sets the look up,
and the pictures of cards."""

import json
import re
from pathlib import Path

import pytest
from fake_anki import STOCK_CSS, FakeAnki
from helpers import BASIC, BOTH_PROTOCOLS, Dialog, batch_id, call, draft_id, fails, number_of
from mcp.client import Client
from PIL import Image

from anki_mcp import design, preview
from anki_mcp.look import RESTYLED, as_released, button_of, restyled
from anki_mcp.server import mcp

pytestmark = pytest.mark.anyio

EXAMPLES = Path(__file__).parent.parent / "skills" / "create-cards" / "examples.md"
DATA = Path(__file__).parent / "data"
TEXT = r"""## basic | tags: races
Front: Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?
Back: **Both read 0 before either writes.** `n += 1` is three steps: read, add, write.
Explain: The second write overwrites the first.

## cloze | id: 01-02
Text: A {{c1::mutex}} lets only {{c2::one thread}} into the critical section.
"""
MORE = """## basic
Front: Why does a second thread wait at a lock?
Back: **The first one holds it.** Only one thread owns a lock at a time.

## cloze
Text: A deadlock needs {{c1::a cycle}} of threads that wait for each other.
"""
BASIC_ID, CLOZE_ID = design.BASIC.id, design.CLOZE.id


def note_types(anki: FakeAnki) -> dict[str, int]:
    return {model["name"]: model["id"] for model in anki.models}


def fields(anki: FakeAnki, nid: int) -> dict[str, str]:
    return {name: field["value"] for name, field in anki.notes[nid]["fields"].items() if field["value"]}


def texts(result) -> str:
    return "\n".join(c.text for c in result.content if c.type == "text")


def pictures(result) -> int:
    return sum(c.type == "image" for c in result.content)


# --- notes in Anki as text -------------------------------------------------------------------------------------------


async def committed(client: Client, text: str = TEXT, deck: str = "Math") -> None:
    await call(client, "draft_commit", draft_id=draft_id(await call(client, "draft_add", cards_text=text, deck=deck)))


async def test_notes_are_read_and_changed_as_the_text_they_were_written_as(client: Client, anki: FakeAnki) -> None:
    await committed(client)
    first, second = sorted(anki.notes)
    shown = await call(client, "search_notes", query="deck:Math", text=True)
    assert shown.startswith("2 notes for 'deck:Math', showing the newest 2, all in deck Math:")
    assert shown.index(f"nid: {second}") < shown.index(f"nid: {first}")  # newest first, as in one line each
    assert f"## cloze | nid: {second} | id: 01-02 | tags: " in shown
    assert "\nText: A {{c1::mutex}} lets only {{c2::one thread}} into the critical section." in shown
    head = next(line for line in shown.split("\n") if f"nid: {first}" in line)
    assert head.startswith(f"## basic | nid: {first} | tags: ") and "races" in head and "deck:" not in head
    assert (
        "\nFront: Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?\n"
        "Back: **Both read 0 before either writes.** `n += 1` is three steps: read, add, write.\n"
        "Explain: The second write overwrites the first." in shown
    )
    assert "<" not in shown and "cannot hold" not in shown

    # only the field that changes goes back, in the same notation
    back = "**Both read 0 before either writes.** The steps are read, add and write, so $n$ ends as `1`."
    text = await call(client, "update_notes", notes_text=f"{head}\nBack: {back}")
    assert text.startswith("Updated 1 note.") and "card rules" not in text
    stored = fields(anki, first)
    assert stored["Back"].startswith("<b>Both read 0 before either writes.</b> The steps are read")
    assert "\\(n\\)" in stored["Back"] and '<code class="n">1</code>' in stored["Back"]
    assert stored["Explain"] == "The second write overwrites the first."  # a field that is not named stays
    again = await call(client, "search_notes", query=f"nid:{first}", text=True)
    assert f"\nBack: {back}\n" in again

    # what was read and is sent back as it is changes nothing, and the note id alone names the note
    whole = again[again.index("## basic") :]
    assert f"left as they are: [{first}]" in await call(client, "update_notes", notes_text=whole)
    assert f"left as they are: [{first}]" in await call(client, "update_notes", notes_text=f"## {first}\nBack: {back}")

    await call(client, "undo", batch_id=batch_id(text))
    assert "is three steps: read, add, write." in fields(anki, first)["Back"]


async def test_the_text_of_a_note_keeps_what_protects_notes(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    await committed(client, MORE)
    first, second = sorted(anki.notes)
    own = anki.add_user_note("Frage", 'Eine <font color="red">rote</font> <b>Antwort</b>')

    shown = await call(client, "search_notes", query=f"nid:{own}", text=True)
    assert f"## Basic | nid: {own}" in shown and "\nBack: Eine rote **Antwort**" in shown
    assert "cannot hold all the formatting of these fields" in shown and f"\n{own} Back" in shown
    assert "Pass text=true or html=true" in await fails(client, "search_notes", query="deck:Math", text=True, html=True)

    assert "the user wrote this note" in await fails(
        client, "update_notes", notes_text=f"## Basic | nid: {own}\nBack: neu"
    )
    assert "Updated 1 note" in await call(client, "update_notes", notes_text=f"## {own}\nBack: neu", force=True)
    assert anki.notes[own]["fields"]["Back"]["value"] == "neu"

    # the number of a card stays where it is and is never part of the text
    shown = await call(client, "search_notes", query=f"nid:{first}", text=True)
    assert "#1" not in shown and "kartennr" not in shown
    await call(
        client, "update_notes", notes_text=f"## basic | nid: {first}\nFront: Why does a second thread have to wait?"
    )
    assert number_of(anki, first) == 1 and "have to wait?" in anki.notes[first]["fields"]["Front"]["value"]

    # what is wrong comes back with the note it is in, and nothing is changed
    for text, problem in [
        ("## basic\nBack: neu", "names no note"),
        (f"## basic | nid: {first}\nRückseite: neu", "is not 'Field: content'. Basic (Explain) has: Front, Back"),
        (f"## basic | nid: {first}\nBack: a\n\n## {first}\nFront: b", f"In here twice: [{first}]"),
        ("## 42\nBack: neu", "42: there is no such note"),
        (f"## basic | nid: {first}\nBack: Der Baum [image: baum.png]", "write the picture as ![](name.png)"),
        (f"## basic | nid: {first}\nBack: ![](baum.png)", "no image baum.png in"),
    ]:
        assert problem in await fails(client, "update_notes", notes_text=text), text
    both = {"notes_text": f"## {first}\nBack: neu", "updates": [{"note_id": first, "fields": {"Back": "neu"}}]}
    assert "not both" in await fails(client, "update_notes", **both)
    assert "Pass the notes as 'notes_text' or as 'updates'." in await fails(client, "update_notes")
    assert "**The first one holds it.**" in await call(client, "search_notes", query=f"nid:{first}", text=True)

    # the card rules look at text that is new, and the '##' line changes neither tags nor deck
    long = " ".join(["Only one thread owns a lock at a time, and the others wait in a queue."] * 4)
    text = await call(client, "update_notes", notes_text=f"## cloze | nid: {second} | tags: mine\nText: {long}")
    assert "Updated 1 note" in text and "What the card rules say about the new text" in text
    assert f"{second} Text has no gap" in text and "organize_notes tags notes and moves them" in text
    assert "mine" not in anki.notes[second]["tags"]
    assert "Cloze numbers that are gone" in text and f"{second}: c1" in text


# --- cards as text ---------------------------------------------------------------------------------------------------


async def test_cards_text_goes_into_the_plugins_design(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards_text=TEXT, deck="Math")
    assert "added #1-#2" in text
    # the cards come back as they were written, not as HTML
    assert "#1 Basic (Explain)\nFront: Two threads each run `n += 1` once, starting at $n = 0$." in text
    assert "#2 Cloze (Explain) (c1, c2), id 01-02\nText: A {{c1::mutex}} lets" in text
    assert "draft_commit adds its note types Basic (Explain) and Cloze (Explain) with the cards" in text
    assert 'card_design(use="own")' in text
    assert not anki.imported and "Basic (Explain)" not in note_types(anki)  # a draft changes nothing in Anki

    text = await call(client, "draft_commit", draft_id=draft_id(text))
    assert text.startswith("New in Anki: the note types Basic (Explain) and Cloze (Explain)")
    assert note_types(anki)["Basic (Explain)"] == BASIC_ID and note_types(anki)["Cloze (Explain)"] == CLOZE_ID
    first, second = sorted(anki.notes)
    assert fields(anki, first) == {
        "Front": 'Two threads each run <code class="n">n += 1</code> once, starting at '
        '<span class="nb">\\(n = 0\\).</span> Why can the result be 1?',
        "Back": '<b>Both read 0 before either writes.</b> <code class="n">n += 1</code> is three steps: read, add, write.',
        "Explain": "The second write overwrites the first.",
    }
    assert fields(anki, second) == {
        "Text": "A {{c1::mutex}} lets only {{c2::one thread}} into the critical section.",
        "ID": "01-02",
    }
    assert anki.notes[first]["modelName"] == "Basic (Explain)" and "races" in anki.notes[first]["tags"]
    assert all("guid" not in note or "carrier" not in str(note) for note in anki.notes.values())
    assert len(anki.notes) == 2  # the two notes that brought the note types along are gone again


async def test_the_design_comes_once_and_its_undo_leaves_the_note_types(client: Client, anki: FakeAnki) -> None:
    text = await call(
        client, "draft_commit", draft_id=draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    )
    installed, committed = re.findall(r"batch (?:id )?([0-9a-f]{8})", text, re.IGNORECASE)
    listed = await call(client, "undo")
    assert (
        f"{installed} " in listed and "card design: added the note types Basic (Explain) and Cloze (Explain)" in listed
    )

    again = await call(client, "draft_add", cards_text=MORE, deck="Math")
    assert "does not have yet" not in again
    text = await call(client, "draft_commit", draft_id=draft_id(again))
    assert text.startswith("Added 2 cards") and len(anki.imported) == 1  # no second package, no second batch

    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(text))
    assert "deleted 2 notes" in await call(client, "undo", batch_id=committed)
    text = await call(client, "undo", batch_id=installed)
    assert "the choice of a card design is open again" in text
    assert (
        "The note types Basic (Explain) and Cloze (Explain) stay in Anki: AnkiConnect cannot delete a note type" in text
    )
    assert "Basic (Explain)" in note_types(anki) and not anki.notes


@BOTH_PROTOCOLS
async def test_the_dialog_of_the_first_commit_names_the_new_note_types(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
        assert "did not confirm" in await fails(client, "draft_commit", draft_id=draft)
        assert not anki.imported and not anki.notes
        await call(client, "draft_commit", draft_id=draft)
    assert "Basic (Explain) and Cloze (Explain)" in dialog.messages[0] and len(anki.notes) == 2


async def test_text_cards_are_edited_as_text(client: Client, anki: FakeAnki) -> None:
    draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    text = await call(
        client,
        "draft_edit",
        draft_id=draft,
        edits=[{"card": 1, "fields": {"Back": "**Both read 0.** Then each writes $0 + 1$."}}],
        replace=[{"find": "mutex", "replacement": "lock"}],
    )
    assert "Back: **Both read 0.** Then each writes $0 + 1$." in text and "{{c1::lock}}" in text
    await call(client, "draft_commit", draft_id=draft, confirm=False)
    first, second = sorted(anki.notes)
    assert fields(anki, first)["Back"] == '<b>Both read 0.</b> Then each writes <span class="nb">\\(0 + 1\\).</span>'
    assert fields(anki, second)["Text"].startswith("A {{c1::lock}} lets")


async def test_rule_errors_keep_cards_out_of_the_draft(client: Client, anki: FakeAnki) -> None:
    long = " ".join(["word"] * 46)
    broken = "## basic\nFront: Why is \\frac{1}{2} small?\nBack: **x**"
    text = await fails(client, "draft_add", cards_text=broken, deck="Math")
    assert "LaTeX outside a formula" in text
    assert await call(client, "draft_show") == "No open drafts."

    draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    edit = {"card": 1, "fields": {"Front": "Why is \\frac{1}{2} small?"}}
    text = await fails(client, "draft_edit", draft_id=draft, edits=[edit])
    assert "Nothing was changed" in text and "LaTeX outside a formula" in text

    # a long card is the user's choice
    text = await call(client, "draft_add", cards_text=f"## basic\nFront: {long}?\nBack: **x**", deck="Math")
    assert "Front has 46 words: aim for 20, split the card or move the rest into Explain" in text

    hinted = await call(client, "draft_add", cards_text="## basic\nFront: Is a heap a tree?\nBack: Yes.", deck="Math")
    assert "From the card rules" in hinted and "a yes/no question is a coin flip" in hinted
    assert "no bold short answer on the back" in hinted


async def test_a_users_own_note_types_keep_working(client: Client, anki: FakeAnki) -> None:
    # spelled as in Anki, a name always means that note type
    text = await call(client, "draft_add", cards_text="## Basic\nFront: Why?\nBack: Because.", deck="Math")
    assert "#1 Basic\n" in text and "card design" not in text

    text = await fails(client, "draft_add", cards_text="## Basic\nFront: Why?\nBack: x\nExplain: more", deck="Math")
    assert (
        "'Explain:' is no field. Basic has: Front, Back. Only the note types of the plugin's card design have it"
        in text
    )

    own = await call(client, "card_design", use="own")
    assert "'## basic' means Basic and '## cloze' means Cloze" in own
    long = " ".join(["word"] * 46)
    text = await call(client, "draft_add", cards_text=f"## basic\nFront: {long}?\nBack: Because it is.", deck="Math")
    assert "#1 Basic\n" in text and "Front has 46 words: aim for 20, split the card" in text
    await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
    assert not anki.imported and "Basic (Explain)" not in note_types(anki)

    assert "Card design: the user keeps their own note types" in await call(client, "overview")
    plugin = await call(client, "card_design", use="plugin")
    assert "Added to Anki: the note types Basic (Explain) and Cloze (Explain)" in plugin
    assert "#1 Basic (Explain)" in await call(
        client, "draft_add", cards_text="## basic\nFront: Why?\nBack: **So.**", deck="Math"
    )


async def test_cards_as_json_still_work_and_only_get_hints(client: Client, anki: FakeAnki) -> None:
    card = {"fields": {"Front": "Is a heap a tree?", "Back": "Ja, <b>immer</b>."}}
    text = await call(client, "draft_add", cards=[card, BASIC], deck="Math", note_type="Basic")
    assert "a yes/no question is a coin flip" in text and "#1 Basic\nFront: Is a heap a tree?" in text
    await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
    assert fields(anki, min(anki.notes))["Back"] == "Ja, <b>immer</b>."


async def test_the_overview_lists_only_what_anki_has(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "overview")
    assert "Basic (Explain) [" not in text
    assert (
        "Card design: the plugin's. In cards_text '## basic' is Basic (Explain), '## cloze' is Cloze (Explain)." in text
    )
    assert "are not in Anki yet: draft_commit adds them with the first cards" in text
    await call(client, "card_design", use="plugin")
    text = await call(client, "overview")
    assert "Basic (Explain) [basic]: Front | Back | Explain | Context | Gloss | Source | ID" in text
    assert "not in Anki yet" not in text


async def test_a_number_of_the_server_goes_into_the_id_field(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    await call(client, "draft_commit", draft_id=draft, confirm=False)
    first, second = sorted(anki.notes)
    assert re.fullmatch(r'<div class="kartennr"[^>]*>#1</div>', fields(anki, first)["ID"])
    assert "kartennr" not in fields(anki, first)["Front"]
    assert fields(anki, second)["ID"] == "01-02"  # a card with a number of its own keeps it


async def test_without_anki_cards_are_drafted_and_shown_but_not_committed(no_anki: None, camera: list[str]) -> None:
    async with Client(mcp) as client:
        text = await call(client, "draft_add", cards_text=TEXT, deck="Biology")
        assert "#1 Basic (Explain)" in text and "Anki is not running here, so the cards were not compared" in text
        assert "Once they approve: call deck_export, which writes the cards into a file for Anki." in text
        draft = draft_id(text)
        shown = await client.call_tool("draft_preview", {"draft_id": draft})
        assert pictures(shown) == 1 and "2 cards as on a phone" in texts(shown)
        text = await fails(client, "draft_commit", draft_id=draft)
        assert (
            "Anki is not running here, so nothing can be added to it. deck_export writes the draft into an .apkg"
            in text
        )
        assert "2 cards" in await call(client, "draft_show", draft_id=draft)


# --- the look ----------------------------------------------------------------------------------------------------------


async def test_card_design_shows_the_look_and_changes_nothing(
    client: Client, anki: FakeAnki, camera: list[str]
) -> None:
    result = await client.call_tool("card_design", {})
    text = texts(result)
    assert "Card design: the plugin's, which is the default. The user has not been asked yet" in text
    assert "Basic (Explain) and Cloze (Explain) are not in Anki yet" in text
    assert "The plugin's card design:" in text and "The user's own note type:" in text and pictures(result) == 2
    new, old = camera
    assert "Both read 0 before either of them writes." in new and design.CSS[:60] in new
    assert STOCK_CSS in old and "the same card in Basic" in old
    assert not anki.imported and anki.css["Basic"] == STOCK_CSS


async def test_the_design_is_installed_with_the_users_word_on_the_button(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "card_design", use="plugin", button="Erklärung")
    assert 'New cards get the plugin\'s design, the button says "Erklärung".' in text
    assert "Added to Anki: the note types Basic (Explain) and Cloze (Explain)." in text
    css = anki.css["Basic (Explain)"]
    assert button_of(css) == "Erklärung" and as_released(css) == "now" and css == design.styling("Erklärung")
    assert not anki.notes

    # the word alone: nothing else changes, and undo puts the old word back
    text = await call(client, "card_design", button="Why?")
    assert (
        "Styling updated: Basic (Explain), Cloze (Explain)." in text
        and button_of(anki.css["Cloze (Explain)"]) == "Why?"
    )
    await call(client, "undo", batch_id=batch_id(text))
    assert button_of(anki.css["Cloze (Explain)"]) == "Erklärung"
    assert "Nothing" not in await call(client, "card_design", use="plugin") and len(anki.imported) == 1


async def test_styling_the_user_changed_is_left_alone(client: Client, anki: FakeAnki, camera: list[str]) -> None:
    await call(client, "card_design", use="plugin")
    mine = design.styling() + "\n.card { font-size: 30px; }\n"
    anki.css["Basic (Explain)"] = mine
    assert as_released(mine) == ""
    text = await call(client, "card_design", use="plugin")
    assert "The styling of Basic (Explain) was changed by hand in Anki and stays as the user made it." in text
    assert anki.css["Basic (Explain)"] == mine

    text = await call(client, "card_design", button="Mehr")  # only the word is the plugin's to set there
    assert anki.css["Basic (Explain)"].startswith(mine) and button_of(anki.css["Basic (Explain)"]) == "Mehr"
    shown = texts(await client.call_tool("card_design", {}))
    assert (
        'Basic (Explain): in Anki, button "Mehr", styling changed by hand in Anki, so the plugin leaves it alone.'
        in shown
    )
    assert 'Cloze (Explain): in Anki, button "Mehr", styling as this version makes it.' in shown


async def test_a_styling_of_an_earlier_version_is_brought_up_to_date(
    client: Client, anki: FakeAnki, monkeypatch
) -> None:
    await call(client, "card_design", use="plugin", button="Erklärung")
    old = "/* the look of last year */\n.card { text-align: left; }\n"
    monkeypatch.setattr(design, "EARLIER", frozenset({design.fingerprint(old)}))
    anki.css["Basic (Explain)"] = design.with_button(old, "Erklärung")
    assert as_released(anki.css["Basic (Explain)"]) == "earlier"
    text = await call(client, "card_design", use="plugin")
    assert "Styling updated: Basic (Explain)." in text and anki.css["Basic (Explain)"] == design.styling("Erklärung")
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.css["Basic (Explain)"] == design.with_button(old, "Erklärung")


async def test_old_note_types_get_the_look_and_lose_it_again(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "card_design", restyle=["Basic", "Cloze"])
    assert "Basic, Cloze now have the plugin's look" in text and "needs no full sync" in text
    css = anki.css["Basic"]
    assert css.startswith(STOCK_CSS) and RESTYLED in css and "hr#answer ~ b" in css and css == restyled(STOCK_CSS)
    assert "Already in this look: Basic." in await call(client, "card_design", restyle=["Basic"])

    anki.css["Cloze"] += "\n.mine { color: red; }\n"  # the user goes on in Anki
    undone = await call(client, "undo", batch_id=batch_id(text))
    assert "the styling of Basic, Cloze is as before" in undone and anki.css["Basic"] == STOCK_CSS
    # where the user changed the styling since, only the plugin's part goes
    assert RESTYLED not in anki.css["Cloze"] and ".mine { color: red; }" in anki.css["Cloze"]

    for name in ("Image Occlusion", "Basic (Explain)"):
        assert "cannot be restyled" in await fails(client, "card_design", restyle=[name])
    assert "Note type 'Nope' does not exist" in await fails(client, "card_design", restyle=["Nope"])


async def test_a_note_type_of_that_name_is_not_overwritten(client: Client, anki: FakeAnki) -> None:
    anki.models.append(
        {"id": 5, "name": "Basic (Explain)", "type": 0, "flds": [{"name": "Front", "ord": 0}], "tmpls": []}
    )
    anki.css["Basic (Explain)"] = STOCK_CSS
    text = await fails(client, "card_design", use="plugin")
    assert "Anki has a note type called 'Basic (Explain)' that is not the plugin's" in text and not anki.imported


async def test_fields_that_were_renamed_in_anki_are_reported(client: Client, anki: FakeAnki, camera: list[str]) -> None:
    await call(client, "card_design", use="plugin")
    model = next(m for m in anki.models if m["id"] == BASIC_ID)
    model["flds"][2]["name"] = "Erklärung"
    text = texts(await client.call_tool("card_design", {}))
    assert "But the fields of 'Basic (Explain)' were changed in Anki" in text and "rename them back" in text


@BOTH_PROTOCOLS
async def test_setting_up_the_design_asks_first(anki: FakeAnki, mode: str) -> None:
    dialog = Dialog(("cancel", False), ("accept", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        assert "did not confirm" in await fails(client, "card_design", use="plugin")
        assert not anki.imported and "open" not in await call(client, "overview")
        await call(client, "card_design", use="plugin")
        await call(client, "card_design", restyle=["Basic"])
    assert dialog.messages[1].startswith("Add the note types Basic (Explain) and Cloze (Explain) to Anki?")
    assert dialog.messages[2] == "Give the note types Basic the new look? Only their styling changes."


# --- pictures of cards -------------------------------------------------------------------------------------------------


async def test_a_draft_is_shown_as_pictures_with_a_page_for_the_user(
    client: Client, anki: FakeAnki, camera: list[str], tmp_path: Path
) -> None:
    draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    result = await client.call_tool("draft_preview", {"draft_id": draft, "night": True})
    text = texts(result)
    assert "2 cards as on a phone, 375 px wide, dark mode." in text and "Everything renders and fits" in text
    assert pictures(result) == 1 and f"cards-{draft}-dark-1.png: #1, #2 c1 front, #2 c1, #2 c2 front, #2 c2" in text
    [page] = camera
    assert 'class="card nightMode"' in page and "<b>Both read 0 before either writes.</b>" in page
    assert '<span class="cloze" data-ordinal="1">[...]</span>' in page  # the front of the first gap
    assert "background: transparent" in page  # nothing behind the cards on a picture
    previews = tmp_path / "Pictures" / "Anki MCP" / "previews"
    written = previews / f"cards-{draft}-dark.html"
    assert (
        f"For the user, all cards on one page: {written}" in text
        and "The second write overwrites" in written.read_text()
        and "background: #000" in written.read_text()
    )

    only = await client.call_tool("draft_preview", {"draft_id": draft, "cards": [1]})
    assert sorted(file.name for file in previews.iterdir()) == [  # light and dark next to each other
        f"cards-{draft}-1.png",
        f"cards-{draft}-dark-1.png",
        f"cards-{draft}-dark.html",
        f"cards-{draft}.html",
    ]
    assert "1 card as on a phone" in texts(only) and "no card #9" in await fails(
        client, "draft_preview", draft_id=draft, cards=[9]
    )
    assert "Pass a draft_id, or a query" in await fails(client, "draft_preview")


async def test_the_page_opens_for_the_user_when_asked(
    client: Client, anki: FakeAnki, camera: list[str], shown_pages: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    added = await call(client, "draft_add", cards_text=TEXT, deck="Math")
    assert "Next: draft_preview." in added and "Once they approve: call draft_commit." in added
    draft = draft_id(added)
    await client.call_tool("draft_preview", {"draft_id": draft})
    assert not shown_pages  # a look for Claude alone opens nothing
    text = texts(await client.call_tool("draft_preview", {"draft_id": draft, "show": True}))
    [page] = shown_pages
    assert page.name == f"cards-{draft}.html" and f"now open in the user's browser: {page}" in text
    assert "For the user, all cards on one page" not in text
    monkeypatch.setattr(preview, "show", lambda page: False)  # a cloud session has nothing to open it with
    text = texts(await client.call_tool("draft_preview", {"draft_id": draft, "show": True}))
    assert f"No browser can be opened on this computer. Give the user the page as a file: {page}" in text


async def test_what_does_not_fit_is_listed(client: Client, anki: FakeAnki, camera: list[str]) -> None:
    card = "## basic\nFront: What is far too wide here?\nBack: **This.**"
    draft = draft_id(await call(client, "draft_add", cards_text=card, deck="Math"))
    text = texts(await client.call_tool("draft_preview", {"draft_id": draft}))
    assert "Does not fit or does not render, fix these before the user sees the cards:\n#1: code is too wide" in text


async def test_notes_in_anki_are_shown_in_their_own_note_types(
    client: Client, anki: FakeAnki, camera: list[str]
) -> None:
    anki.add_user_note(
        'Why? <script>alert(1)</script><img src="https://example.com/x.png" onerror="x()">', "<b>So.</b>"
    )
    await call(
        client,
        "draft_commit",
        draft_id=draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math")),
        confirm=False,
    )
    result = await client.call_tool("draft_preview", {"query": "deck:*"})
    assert "3 cards as on a phone" in texts(result) and pictures(result) == 2  # one page per styling
    stock = next(page for page in camera if STOCK_CSS in page)
    assert "alert(1)" not in stock and "onerror" not in stock and "example.com" not in stock and "<b>So.</b>" in stock
    assert "No notes match" in await fails(client, "draft_preview", query="deck:Nowhere")


async def test_a_preview_of_a_search_says_what_it_leaves_out(client: Client, anki: FakeAnki, camera: list[str]) -> None:
    for i in range(61):
        anki.add_user_note(f"Why {i}?", "So.")
    text = texts(await client.call_tool("draft_preview", {"query": "deck:*"}))
    assert "60 cards as on a phone" in text and "Only the first 60 of 61 notes that match" in text


async def test_without_a_browser_the_page_is_still_written(
    client: Client, anki: FakeAnki, monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(preview, "engine", lambda: "")
    draft = draft_id(await call(client, "draft_add", cards_text=TEXT, deck="Math"))
    result = await client.call_tool("draft_preview", {"draft_id": draft})
    assert pictures(result) == 0 and "No picture: this computer has neither Chrome" in texts(result)
    assert (tmp_path / "Pictures" / "Anki MCP" / "previews" / f"cards-{draft}.html").is_file()


@pytest.mark.skipif(not preview.engine(), reason="needs Chrome, Chromium, Edge, Brave or Anki's browser engine")
async def test_the_example_cards_fit_on_a_phone(tmp_path: Path) -> None:
    from anki_mcp.cardtext import read_cards, to_html

    def fields_of(kind: str) -> tuple[str, tuple[str, ...]]:
        return design.NOTE_TYPES[kind].name, design.NOTE_TYPES[kind].written

    cards, _ = read_cards(EXAMPLES.read_text(encoding="utf-8"), fields_of, preamble=True)
    shown = []
    for card in cards:
        shape = preview.Shape.of_design(design.NOTE_TYPES[card.kind])
        values = {name: to_html(text) for name, text in card.fields.items()} | {"ID": card.id}
        shown += preview.sides(card.id, shape, values)
    made = await preview.sheets([(design.styling(), shown)], lambda name: DATA / name, tmp_path, "examples", tmp_path)
    assert made.problems == [], made.problems
    assert len(made.pictures) == 2 and json.dumps([names for _, names in made.pictures]).count("01-") == len(shown)
    with Image.open(made.pictures[0][0]) as sheet:
        assert sheet.width == (preview.PHONE + 12) * 3 + 12 and sheet.height > 800
        assert sheet.convert("RGBA").getpixel((1, 1))[3] == 0  # see-through around the cards
        assert sheet.convert("RGBA").getpixel((100, 100)) == (255, 255, 255, 255)  # and white on a card
