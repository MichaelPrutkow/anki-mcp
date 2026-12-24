import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_anki import MODELS, FakeAnki
from helpers import BASIC, BOTH_PROTOCOLS, CLOZE, Dialog, add, batch_id, call, draft_id, fails, front, newest, number_of
from mcp.client import Client

from anki_mcp import numbering, undo
from anki_mcp.collection import Journal
from anki_mcp.server import mcp

pytestmark = pytest.mark.anyio


async def test_old_batches_without_journal_can_be_undone(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("old", "card")
    anki.notes[nid]["tags"] += ["mcp::created", "mcp::batch::0badc0de"]
    anki.notes[nid]["mod"] += 3600
    assert f"changed since: [{nid}]" in await call(client, "undo", batch_id="0badc0de")
    anki.notes[nid]["mod"] -= 3600
    text = await call(client, "undo", batch_id="0badc0de")
    assert "deleted 1 note" in text
    assert "already undone" in await fails(client, "undo", batch_id="0badc0de")
    assert "added 1 deleted note back" in await call(client, "undo", batch_id=batch_id(text))
    assert "deleted 1 note" in await call(client, "undo", batch_id="0badc0de")


def as_version_3_5(tmp_path: Path) -> None:
    """Write the journal again as version 3.5 wrote it, with less in it."""
    journal = tmp_path / ".anki-mcp" / "journal.jsonl"
    lines = {}
    for entry in Journal(journal).entries():
        for key in ("cards", "complete", "by", "deck_ids", "failed", "as", "new_notes", "new_cards"):
            entry.pop(key, None)
        entry.get("numbering", {}).pop("on", None)
        for note in entry.get("deleted", []):
            del note["cards"]
        if "created" in entry:
            entry["created"] = [note["note_id"] for note in entry["created"]]
        lines[entry.get("batch_id", entry.get("undo_of")), entry["kind"]] = json.dumps(entry)  # one line, not two
    journal.write_text("\n".join(lines.values()) + "\n")


async def test_card_numbers_of_an_older_version_can_be_undone(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    await add(client, "eins", "zwei", deck="Math")
    on = batch_id(await call(client, "number_cards", deck="Math"))
    off = batch_id(await call(client, "number_cards", deck="Math", remove=True))
    as_version_3_5(tmp_path)
    listed = await call(client, "undo")
    assert listed.count('changed numbers of 2 notes, first "eins"') == 2, listed
    assert "restored 2 notes" in await call(client, "undo", batch_id=off)
    assert [number_of(anki, nid) for nid in anki.notes] == [1, 2]
    assert "card numbers up to #2" in await call(client, "overview", deck="Math")
    assert "restored 2 notes" in await call(client, "undo", batch_id=on)
    assert [number_of(anki, nid) for nid in anki.notes] == [None, None]
    assert "card numbers" not in await call(client, "overview", deck="Math")


async def test_a_commit_takes_the_notes_with_it_that_an_older_version_brought_back(
    client: Client, anki: FakeAnki, tmp_path: Path
) -> None:
    added = batch_id(await add(client, "eins", "zwei"))
    await call(client, "undo", batch_id=batch_id(await call(client, "delete_notes", note_ids=[min(anki.notes)])))
    as_version_3_5(tmp_path)
    assert "deleted 2 notes" in await call(client, "undo", batch_id=added)
    assert not anki.notes


async def test_every_undo_of_an_update_can_be_taken_back(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("Frage", "alt")
    updates = [{"note_id": nid, "fields": {"Back": "neu"}}]
    changed = batch_id(await call(client, "update_notes", updates=updates, force=True))
    text = await call(client, "undo", batch_id=changed)
    redo = batch_id(text)
    assert text.endswith(f'undo("{redo}") takes that back.')
    assert f'already undone. undo("{redo}") takes that back.' in await fails(client, "undo", batch_id=changed)
    await call(client, "undo", batch_id=redo)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "neu"
    assert "restored 1 note" in await call(client, "undo", batch_id=changed)  # and so on


async def test_undo_takes_back_what_came_back_in_the_meantime(client: Client, anki: FakeAnki) -> None:
    first, second = anki.add_user_note("Eins", "alt"), anki.add_user_note("Zwei", "alt")

    async def update(text: str, *notes: int) -> str:
        updates = [{"note_id": nid, "fields": {"Back": text}} for nid in notes]
        return batch_id(await call(client, "update_notes", updates=updates, force=True))

    batch = await update("neu", first, second)
    later = await update("neuer", first)
    text = await call(client, "undo", batch_id=batch)
    assert "restored 1 note" in text and f"edited since: [{first}]" in text
    assert "restored 0 notes" in await call(client, "undo", batch_id=batch)
    await call(client, "undo", batch_id=batch_id(text))  # the second note is as the batch left it once more
    await call(client, "undo", batch_id=later)
    assert "restored 2 notes" in await call(client, "undo", batch_id=batch)
    assert [note["fields"]["Back"]["value"] for note in anki.notes.values()] == ["alt", "alt"]


async def test_no_number_is_there_twice_after_an_undo(client: Client, anki: FakeAnki) -> None:
    anki.createDeck("Bio")
    math, moved = anki.add_user_note("Mathe", "a"), anki.add_user_note("Bio?", "b")

    async def number(deck: str, **args: Any) -> str:
        return batch_id(await call(client, "number_cards", deck=deck, **args))

    move = batch_id(await call(client, "organize_notes", note_ids=[moved], deck="Bio", force=True))
    switched = await number("Math")
    await number("Bio")
    assert (number_of(anki, math), number_of(anki, moved)) == (1, 1)
    text = await call(client, "undo", batch_id=move)
    assert f"New card numbers in 'Math', the old ones are taken by now: {moved} is #2." in text
    assert (number_of(anki, math), number_of(anki, moved)) == (1, 2)

    # The same when the numbers of a deck are switched on again after a note with a number came in.
    off = await call(client, "undo", batch_id=switched)
    assert number_of(anki, math) is None
    third = anki.add_user_note("Chemie", "c")
    anki.createDeck("Chemie")
    anki.changeDeck([third], "Chemie")
    await number("Chemie")
    assert number_of(anki, third) == 1
    anki.changeDeck([third], "Math")
    text = await call(client, "undo", batch_id=batch_id(off))
    assert f"New card numbers in 'Math', the old ones are taken by now: {third} is #3." in text
    assert [number_of(anki, nid) for nid in (math, moved, third)] == [1, 2, 3]


async def test_numbers_that_come_back_are_there_once(client: Client, anki: FakeAnki) -> None:
    for deck in ("Bio", "Chemie"):
        anki.createDeck(deck)
    one, two, other = (anki.add_user_note(front, "b") for front in ("eins", "zwei", "Bio?"))
    anki.changeDeck([other], "Bio")
    await call(client, "number_cards", deck="Bio")
    off = await call(client, "undo", batch_id=batch_id(await call(client, "number_cards", deck="Math")))

    # One of them brings a number of another deck: it is not the one that keeps #2.
    await call(client, "organize_notes", note_ids=[one], deck="Bio", force=True)
    anki.changeDeck([one], "Math")
    assert (number_of(anki, one), number_of(anki, two)) == (2, None)
    text = await call(client, "undo", batch_id=batch_id(off))
    assert f"New card numbers in 'Math', the old ones are taken by now: {one} is #3." in text
    assert (number_of(anki, one), number_of(anki, two)) == (3, 2)

    # The deck was numbered anew while one of them was elsewhere: now that one gets the next number.
    off = await call(client, "number_cards", deck="Math", remove=True)
    anki.changeDeck([two], "Chemie")
    await call(client, "number_cards", deck="Math")
    await add(client, "drei", deck="Math")
    assert (number_of(anki, one), number_of(anki, newest(anki))) == (1, 2)
    anki.changeDeck([two], "Math")
    text = await call(client, "undo", batch_id=batch_id(off))
    assert f"New card numbers in 'Math', the old ones are taken by now: {two} is #3." in text
    assert [number_of(anki, nid) for nid in (one, two, newest(anki))] == [1, 3, 2]


async def test_a_number_that_comes_back_in_another_deck_is_there_once(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", deck="Math")
    await add(client, "zwei", deck="Bio")
    first, second = sorted(anki.notes)
    await call(client, "number_cards", deck="Math")
    await call(client, "number_cards", deck="Bio")
    off = batch_id(await call(client, "number_cards", deck="Math", remove=True))
    anki.changeDeck([first], "Bio")
    assert [number_of(anki, nid) for nid in (first, second)] == [None, 1]
    text = await call(client, "undo", batch_id=off)
    assert f"New card numbers in 'Bio', the old ones are taken by now: {first} is #2." in text
    assert [number_of(anki, nid) for nid in (first, second)] == [2, 1]


@pytest.mark.parametrize("lost", [None, "updateNoteFields"])
async def test_a_note_added_back_gets_the_next_number_if_its_own_is_taken(
    client: Client, anki: FakeAnki, lost: str | None
) -> None:
    await call(client, "number_cards", deck="Math")
    await add(client, "eins", "zwei")
    first, second = sorted(anki.notes)
    deleted = batch_id(await call(client, "delete_notes", note_ids=[first]))
    await call(client, "number_cards", deck="Math", remove=True)
    await call(client, "number_cards", deck="Math")  # counts from 1 again
    assert number_of(anki, second) == 1
    anki.times_out_once = lost
    text = await call(client, "undo", batch_id=deleted)
    assert text.startswith(f"Undid batch {deleted}: added 1 deleted note back")
    assert ("not checked any more: Anki did not" if lost else f"are taken by now: {newest(anki)} is #2.") in text
    assert (number_of(anki, second), number_of(anki, newest(anki))) == (1, 2)


async def test_an_undo_that_finds_nothing_to_do_can_be_called_again(
    client: Client, anki: FakeAnki, tmp_path: Path
) -> None:
    nid = anki.add_user_note("Frage", "alt")
    numbered = batch_id(await call(client, "number_cards", deck="Math"))
    removed = batch_id(await call(client, "number_cards", deck="Math", remove=True))
    assert f"Nothing of batch {numbered} is left to undo" in await call(client, "undo", batch_id=numbered)
    counters = json.loads((tmp_path / ".anki-mcp" / "numbering.json").read_text())
    assert list(counters.values()) == [numbering.OFF]  # that the user wants no numbers here is still known
    await call(client, "undo", batch_id=removed)
    assert number_of(anki, nid) == 1
    assert "restored 1 note" in await call(client, "undo", batch_id=numbered)
    assert number_of(anki, nid) is None


async def test_a_commit_undone_in_two_steps_is_undone_again_after_one_came_back(client: Client, anki: FakeAnki) -> None:
    text = await add(client, "a", "b")
    batch = batch_id(text)
    anki.notes[min(anki.notes)]["studied"] = True
    first = await call(client, "undo", batch_id=batch)
    second = await call(client, "undo", batch_id=batch, force=True)
    assert "deleted 1 note" in first and "deleted 1 note" in second
    ways_back = f'undo("{batch_id(first)}") and undo("{batch_id(second)}") take that back.'
    assert f"already undone. {ways_back}" in await fails(client, "undo", batch_id=batch)
    await call(client, "undo", batch_id=batch_id(first))
    [line] = [line for line in (await call(client, "undo")).splitlines() if line.startswith(batch)]
    assert "undone" not in line
    assert "deleted 1 note" in await call(client, "undo", batch_id=batch)
    assert not anki.notes


async def test_a_note_that_was_deleted_during_an_undo_can_still_get_its_text_back(
    client: Client, anki: FakeAnki
) -> None:
    text = await add(client, "a", "b")
    first, second = sorted(anki.notes)
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (first, second)]
    batch = batch_id(await call(client, "update_notes", updates=updates))
    deleted = batch_id(await call(client, "delete_notes", note_ids=[first]))
    text = await call(client, "undo", batch_id=batch)
    assert "restored 1 note" in text and "1 note no longer in Anki" in text
    refused = await fails(client, "undo", batch_id=batch)
    assert "already undone, except notes that are not in Anki now." in refused and batch_id(refused) == batch_id(text)
    await call(client, "undo", batch_id=deleted)
    assert "restored 1 note" in await call(client, "undo", batch_id=batch)
    assert not any("neu" in note["fields"]["Back"]["value"] for note in anki.notes.values())


async def test_older_batches_are_named_with_their_place(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    nid = anki.add_user_note("Frage", "0")
    for i in range(undo.MAX_LISTED + 2):
        await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": f"{i + 1}"}}], force=True)
    lines = (await call(client, "undo")).splitlines()
    assert len(lines) == undo.MAX_LISTED + 3
    assert (
        lines[-2] == f"2 older ones are in {tmp_path / '.anki-mcp' / 'journal.jsonl'}, one line each with its batch_id."
    )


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
    text = await call(client, "undo", batch_id=batch)
    assert "deleted 0 notes" in text and "force=true" in text
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch, force=True)
    assert not anki.notes


async def test_deleted_notes_come_back_with_undo(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[BASIC], deck="Math::Analysis", note_type="Basic", tags=["la"])
    added = batch_id(await call(client, "draft_commit", draft_id=draft_id(text)))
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
    assert "deleted 1 note" in await call(client, "undo", batch_id=added)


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
    assert not anki.notes and dialog.messages[0].startswith("Delete 1 note you studied")


@BOTH_PROTOCOLS
async def test_a_yes_to_a_forced_undo_counts_for_the_notes_it_was_about(anki: FakeAnki, mode: str) -> None:
    def study_another() -> None:  # one note again, but not the one the dialog is about
        anki.deleteNotes([first])
        anki.notes[second]["studied"] = True

    dialog = Dialog(("accept", False), ("decline", False), meanwhile=study_another)
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        batch = batch_id(await add(client, "eins", "zwei", confirm=False))
        first, second = sorted(anki.notes)
        anki.notes[first]["studied"] = True
        await fails(client, "undo", batch_id=batch, force=True)
        assert list(anki.notes) == [second] and len(dialog.messages) == 2

    def write_on() -> None:
        anki.updateNoteFields({"id": second, "fields": {"Back": "noch besser"}})

    dialog = Dialog(("accept", False), ("decline", False), meanwhile=write_on)
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        updates = [{"note_id": second, "fields": {"Back": "von Claude"}}]
        batch = batch_id(await call(client, "update_notes", updates=updates))
        anki.updateNoteFields({"id": second, "fields": {"Back": "vom Nutzer"}})
        await fails(client, "undo", batch_id=batch, force=True)
    assert anki.notes[second]["fields"]["Back"]["value"] == "noch besser" and len(dialog.messages) == 2


@BOTH_PROTOCOLS
async def test_a_deleted_note_comes_back_as_it_was_last(anki: FakeAnki, mode: str) -> None:
    def edit() -> None:
        anki.updateNoteFields({"id": nid, "fields": {"Back": "gerade verbessert"}})

    dialog = Dialog(("accept", False), meanwhile=edit)
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        await add(client, "eins", confirm=False)
        [nid] = anki.notes
        text = await call(client, "delete_notes", note_ids=[nid])
        assert not anki.notes
        await call(client, "undo", batch_id=batch_id(text))
    [note] = anki.notes.values()
    assert note["fields"]["Back"]["value"] == "gerade verbessert"


async def test_undo_takes_nothing_but_a_batch_id(client: Client, anki: FakeAnki) -> None:
    # The id becomes part of an Anki search, where "x OR deck:*" would mean every note of the collection.
    nid = anki.add_user_note("mine", "b")
    for forged in ("x OR deck:*", "*", "0badc0de OR deck:*", "0BADC0DE", ""):
        assert "is not a batch id" in await fails(client, "undo", batch_id=forged)
    assert nid in anki.notes
    assert "There is no batch '0badc0de'" in await fails(client, "undo", batch_id=" 0badc0de ")


async def test_what_anki_did_not_save_is_reported_and_undo_can_be_repeated(client: Client, anki: FakeAnki) -> None:
    await add(client, "Frage eins", "Frage zwei")
    first, second = sorted(anki.notes)
    anki.open_in_editor = {second}
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (first, second)]
    text = await call(client, "update_notes", updates=updates)
    assert "Updated 1 note" in text and f"{second}: not saved" in text

    anki.open_in_editor = {first}
    undone = await call(client, "undo", batch_id=batch_id(text))
    assert (
        "restored 0 notes" in undone
        and f"call undo again for these once the cause is gone:\n{first}: not saved" in undone
    )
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
    again = await call(client, "undo", batch_id=batch_id(text))
    assert "restored 0 notes" in again and "force=true" in again
    assert anki.notes[nid]["fields"]["Back"]["value"] == "vom Nutzer"
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text), force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b"


async def test_a_damaged_journal_line_does_not_take_undo_away(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    await add(client, "Frage")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "neu"}}])
    journal = tmp_path / ".anki-mcp" / "journal.jsonl"
    journal.write_text(journal.read_text() + '{"batch_id": "cut off by a crash\n[1, 2]\n\n')
    await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": "Andere Frage"}}])
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b"


CHANGES: list[tuple[str, dict[str, Any], str, str]] = [  # tool, arguments, and what Anki does for it and for its undo
    ("update_notes", {"updates": [{"note_id": 0, "fields": {"Back": "neu"}}]}, "updateNoteFields", "updateNoteFields"),
    ("organize_notes", {"note_ids": [0], "add_tags": ["x"], "deck": "Neu", "suspend": True}, "suspend", "unsuspend"),
    ("delete_notes", {"note_ids": [0]}, "deleteNotes", "addNote"),
    ("number_cards", {"deck": "Math"}, "updateNoteFields", "updateNoteFields"),
    ("math_css", {"note_types": ["Basic"]}, "updateModelStyling", "updateModelStyling"),
]


def state(anki: FakeAnki) -> Any:
    """What the user sees of the collection: a note that was deleted and added back has another id."""
    notes = [
        (n["deck"], sorted(n["tags"]), [f["value"] for f in n["fields"].values()], bool(n.get("suspended")))
        for n in anki.notes.values()
    ]
    return sorted(notes, key=str), {name: css.strip() for name, css in anki.css.items()}


@pytest.mark.parametrize("change", CHANGES, ids=lambda change: change[0])
async def test_a_change_whose_answer_got_lost_can_be_undone(
    client: Client, anki: FakeAnki, change: tuple[str, dict[str, Any], str, str]
) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    before = state(anki)
    tool, args, does, undoes = change
    args = json.loads(json.dumps(args).replace('"note_id": 0', f'"note_id": {nid}').replace("[0]", f"[{nid}]"))

    anki.times_out_once = does  # Anki makes the change, but the plugin never hears of it
    text = await fails(client, tool, **args)
    assert "did not answer in time" in text and "takes back what was changed" in text
    assert state(anki) != before
    anki.times_out_once = undoes  # and the same happens to the undo
    assert "did not answer in time" in await fails(client, "undo", batch_id=batch_id(text))
    await call(client, "undo", batch_id=batch_id(text))
    assert state(anki) == before


async def test_a_note_comes_back_next_to_one_that_says_the_same(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei")
    first, second = sorted(anki.notes)
    anki.updateNoteFields({"id": second, "fields": {"Front": "eins"}})
    for nid in (second, first):
        text = await call(client, "delete_notes", note_ids=[nid])
        assert "added 1 deleted note back" in await call(client, "undo", batch_id=batch_id(text))
    assert [front(anki, nid) for nid in anki.notes] == ["eins", "eins"]


@pytest.mark.parametrize("name", ["Default", "Standard"])  # as a German Anki calls it
async def test_the_default_deck_is_not_offered_for_deletion(client: Client, anki: FakeAnki, name: str) -> None:
    anki.decks = {name: 1, "Math": 2}
    text = await call(client, "undo", batch_id=batch_id(await add(client, "eins", deck=name)))
    assert "deleted 1 note" in text and "empty now" not in text
    assert "Empty decks: Math\n" in await call(client, "overview")


async def test_a_card_suspended_before_stays_suspended(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei")
    first, second = sorted(anki.notes)
    anki.suspend([first])
    text = await call(client, "organize_notes", note_ids=[first, second], suspend=True)
    assert "suspended 1 card" in text
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.areSuspended([first, second]) == [True, False]


async def test_an_undo_counts_even_if_anki_stops_answering_after_it(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(client, "eins", deck="Math")
    await call(client, "number_cards", deck="Math")
    text = await call(client, "delete_notes", note_ids=list(anki.notes))

    def busy(query: str) -> list[int]:
        raise ValueError("collection is busy")

    with monkeypatch.context() as m:
        m.setattr(anki, "addNote", lambda note, add=anki.addNote: m.setattr(anki, "findNotes", busy) or add(note))
        undone = await call(client, "undo", batch_id=batch_id(text))
    assert "added 1 deleted note back" in undone
    assert "empty decks were not checked any more: findNotes: collection is busy" in undone
    assert "already undone" in await fails(client, "undo", batch_id=batch_id(text))
    assert len(anki.notes) == 1


async def test_the_same_undo_twice_at_once_adds_a_note_back_once(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    text = await call(client, "delete_notes", note_ids=list(anki.notes))
    answers = await asyncio.gather(*(client.call_tool("undo", {"batch_id": batch_id(text)}) for _ in range(2)))
    assert len(anki.notes) == 1 and sorted(bool(answer.is_error) for answer in answers) == [False, True]


async def test_undo_works_after_one_of_the_notes_was_deleted(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei")
    first, second = sorted(anki.notes)
    text = await call(client, "organize_notes", note_ids=[first, second], add_tags=["x"], deck="Neu", suspend=True)
    del anki.notes[second]
    assert "1 card no longer in Anki" in await call(client, "undo", batch_id=batch_id(text))
    note = anki.notes[first]
    assert (note["deck"], note["suspended"], "x" in note["tags"]) == ("Math::Analysis", False, False)

    text = await call(client, "organize_notes", note_ids=[first], deck="Neu")
    anki.changeDeck([first], "Math::Analysis")  # by the user, so nothing is left to do
    assert "moved on" not in await call(client, "undo", batch_id=batch_id(text))
    assert note["deck"] == "Math::Analysis"


async def test_a_deleted_note_can_go_back_to_its_deck_later(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei", deck="Math")
    first, second = sorted(anki.notes)
    text = await call(client, "organize_notes", note_ids=[first, second], add_tags=["neu"], deck="Bio", suspend=True)
    organized = batch_id(text)
    deleted = batch_id(await call(client, "delete_notes", note_ids=[first]))
    text = await call(client, "undo", batch_id=organized)
    assert "1 card back in Math" in text and "1 card no longer in Anki" in text
    assert "(undone in part)" in await call(client, "undo")
    assert "except notes that are not in Anki now" in await fails(client, "undo", batch_id=organized)
    anki.suspend([second])  # what the user does from now on stays
    anki.addTags([second], "neu")

    await call(client, "undo", batch_id=deleted)
    assert "1 card back in Math" in await call(client, "undo", batch_id=organized)
    first = newest(anki)
    assert [anki.notes[nid]["deck"] for nid in (first, second)] == ["Math", "Math"]
    assert anki.areSuspended([first, second]) == [False, True]
    assert ["neu" in anki.notes[nid]["tags"] for nid in (first, second)] == [False, True]
    assert "already undone." in await fails(client, "undo", batch_id=organized)


async def test_a_step_that_fails_is_named_and_the_others_can_be_undone(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: Any) -> None:
        raise ValueError("An open editor did not save its note.")

    await add(client, "eins")
    [nid] = anki.notes
    with monkeypatch.context() as m:
        m.setattr(anki, "suspend", refuse)
        text = await fails(client, "organize_notes", note_ids=[nid], deck="Neu", suspend=True)
        assert "Not everything worked: Anki refuses this while a window with an editor is open" in text
        assert anki.notes[nid]["deck"] == "Neu"
        m.setattr(anki, "changeDeck", refuse)
        assert "Call undo again" in await fails(client, "undo", batch_id=batch_id(text))
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["deck"] == "Math::Analysis"

    monkeypatch.setattr(anki, "deleteNotes", refuse)
    assert f"Not deleted: [{nid}] (Anki refuses this" in await fails(client, "delete_notes", note_ids=[nid])


async def test_undo_takes_back_the_text_and_leaves_tags_and_numbers_given_since(client: Client, anki: FakeAnki) -> None:
    await add(client, "Frage", deck="Math")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": "Neue Frage"}}])
    anki.clock += 500
    anki.addTags([nid], "vom-Nutzer")
    anki.notes[nid]["mod"] = anki.clock
    numbered = await call(client, "number_cards", deck="Math")
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["fields"]["Front"]["value"] == "Frage" + numbering.marker(1)
    assert "vom-Nutzer" in anki.notes[nid]["tags"]

    # The other way round: taking the numbers off again leaves a text the user changed since as it is.
    anki.updateNoteFields({"id": nid, "fields": {"Front": "Vom Nutzer" + numbering.marker(1)}})
    await call(client, "undo", batch_id=batch_id(numbered))
    assert anki.notes[nid]["fields"]["Front"]["value"] == "Vom Nutzer"


async def test_a_deck_name_is_undone_the_way_anki_spelled_it(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    text = await call(client, "organize_notes", note_ids=[nid], deck="Math:: Neu ")
    assert "to Math::Neu (a new deck)" in text and anki.notes[nid]["deck"] == "Math::Neu"
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.notes[nid]["deck"] == "Math::Analysis"


async def test_formula_css_comes_off_even_if_the_styling_changed_since(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "math_css", note_types=["Basic"])
    anki.css["Basic"] = ".card { font-size: 24px; }\n" + anki.css["Basic"].split("\n", 1)[1] + "\n.own { color: red; }"
    assert "removed the formula CSS from Basic" in await call(client, "undo", batch_id=batch_id(text))
    assert "mjx-container" not in anki.css["Basic"]
    assert ".card { font-size: 24px; }" in anki.css["Basic"] and ".own { color: red; }" in anki.css["Basic"]


async def test_undo_of_switching_on_switches_off(client: Client, anki: FakeAnki) -> None:
    nid = anki.add_user_note("mine", "b")
    text = await call(client, "number_cards", deck="Math")
    await call(client, "undo", batch_id=batch_id(text))
    assert front(anki, nid) == "mine"
    await add(client, "not numbered")
    assert number_of(anki, newest(anki)) is None


async def test_undo_without_an_id_lists_the_batches(client: Client, anki: FakeAnki) -> None:
    assert "nothing to undo" in await call(client, "undo")
    added = batch_id(await add(client, "Was ist ein <b>Heap</b>?", "zwei"))
    first, second = sorted(anki.notes)
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (first, second)]
    changed = batch_id(await call(client, "update_notes", updates=updates))
    moved = batch_id(await call(client, "organize_notes", note_ids=[first], deck="Neu", add_tags=["x"]))
    anki.updateNoteFields({"id": second, "fields": {"Back": "vom Nutzer"}})
    await call(client, "undo", batch_id=changed)
    before = state(anki)
    head, undoing, *lines, _ = (await call(client, "undo")).splitlines()
    assert head.startswith("Nothing was changed.") and f"undo of {changed}: changed 1 note" in undoing
    lines = [re.sub(r"(?<= )[-0-9]{10} [:0-9]{5}(?=:)", "<time>", line) for line in lines]
    assert lines == [
        f"{moved} <time>: moved 1 card to Neu, added tag x",
        f'{changed} <time>: changed 2 notes, first "neu" (undone, except 1 note)',
        f'{added} <time>: draft_commit added 2 notes, first "Was ist ein Heap?"',
    ]
    assert state(anki) == before


async def test_undo_of_a_commit_leaves_a_copy_made_in_anki(client: Client, anki: FakeAnki) -> None:
    text = await add(client, "Frage")
    [original] = anki.notes.values()
    fields = {name: field["value"] for name, field in original["fields"].items()}
    options = {"allowDuplicate": True}
    note = {"deckName": "Math", "modelName": "Basic", "fields": fields, "tags": original["tags"], "options": options}
    copy = anki.addNote(note)
    text = await call(client, "undo", batch_id=batch_id(text))
    assert "deleted 1 note" in text and f"(copies made in Anki?): [{copy}]" in text
    assert list(anki.notes) == [copy]


async def test_undo_finds_the_notes_of_a_commit_without_their_tags(client: Client, anki: FakeAnki) -> None:
    text = await add(client, "Frage", deck="Neu")
    [note] = anki.notes.values()
    note["tags"] = []
    text = await call(client, "undo", batch_id=batch_id(text))
    assert "deleted 1 note" in text and "'Neu' is empty now, the user can delete it in Anki." in text
    assert not anki.notes


async def test_only_the_users_own_words_keep_a_note_from_undo(client: Client, anki: FakeAnki) -> None:
    added = await add(client, "eins", "zwei", "drei", "vier", deck="Math")
    one, two, three, four = sorted(anki.notes)
    anki.updateNoteFields({"id": two, "fields": {"Back": "vom Nutzer"}})  # within the first minute
    anki.updateNoteFields({"id": three, "fields": {"Back": "auch vom Nutzer"}})
    anki.updateNoteFields({"id": four, "fields": {"Front": "Vier, vom Nutzer"}})
    anki.clock += 500
    await call(client, "number_cards", deck="Math")  # writes a number next to the user's text
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (one, three)]
    text = await call(client, "update_notes", updates=updates)
    updates = [{"note_id": one, "fields": {"Front": "Eins"}}]
    await call(client, "update_notes", updates=updates)
    await call(client, "undo", batch_id=batch_id(text))  # three has the user's words again
    text = await call(client, "undo", batch_id=batch_id(added))
    assert "deleted 1 note" in text and f"studied or changed since: [{two}, {three}, {four}]" in text


async def test_an_undone_commit_can_be_brought_back_and_undone_again(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    added = await add(client, "eins", "zwei", deck="Math")
    before = state(anki)
    undone = await call(client, "undo", batch_id=batch_id(added))
    assert not anki.notes and "adds them back" in undone
    assert "added 2 deleted notes back" in await call(client, "undo", batch_id=batch_id(undone))
    assert state(anki) == before
    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(added))
    assert "already undone" in await fails(client, "undo", batch_id=batch_id(added))


async def test_a_forced_undo_can_be_undone(client: Client, anki: FakeAnki) -> None:
    await add(client, "Frage")
    [nid] = anki.notes
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "von Claude"}}])
    anki.updateNoteFields({"id": nid, "fields": {"Back": "vom Nutzer"}})
    forced = await call(client, "undo", batch_id=batch_id(text), force=True)
    assert anki.notes[nid]["fields"]["Back"]["value"] == "b" and "brings back what was changed since" in forced
    await call(client, "undo", batch_id=batch_id(forced))
    assert anki.notes[nid]["fields"]["Back"]["value"] == "vom Nutzer"


async def test_deleted_cards_come_back_suspended_and_in_their_decks(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = draft_id(await call(client, "draft_add", cards=[CLOZE], deck="Math::Analysis"))
    await call(client, "draft_commit", draft_id=draft)
    first, second = anki.cards_of(newest(anki))
    anki.suspend([second])
    anki.changeDeck([second], "Math")
    text = await call(client, "delete_notes", note_ids=[first])
    anki.decks["Math::Ana"] = anki.decks.pop("Math::Analysis")  # renamed
    await call(client, "undo", batch_id=batch_id(text))
    first, second = anki.cards_of(newest(anki))
    assert anki.getDecks([first, second]) == {"Math::Ana": [first], "Math": [second]}
    assert anki.areSuspended([first, second]) == [False, True]

    text = await call(client, "delete_notes", note_ids=[first])
    monkeypatch.setattr(anki, "cards_of", lambda nid: [nid])  # the note type makes one card now: which one is it?
    await call(client, "undo", batch_id=batch_id(text))
    assert anki.areSuspended([newest(anki)]) == [False]


async def test_changes_from_before_a_delete_can_still_be_undone(client: Client, anki: FakeAnki) -> None:
    added = await add(client, "eins")
    before = state(anki)
    [nid] = anki.notes
    changed = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "neu"}}])
    moved = await call(client, "organize_notes", note_ids=[nid], add_tags=["x"], deck="Neu", suspend=True)
    for _ in range(2):  # a new id each time
        anki.clock += 10
        await call(client, "undo", batch_id=batch_id(await call(client, "delete_notes", note_ids=list(anki.notes))))
    assert nid not in anki.notes and len(anki.notes) == 1
    assert "1 card back in Math::Analysis" in await call(client, "undo", batch_id=batch_id(moved))
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(changed))
    assert state(anki) == before
    assert "deleted 1 note" in await call(client, "undo", batch_id=batch_id(added))


async def test_a_deleted_note_whose_field_is_gone_is_shown_and_waits(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(client, "eins", "zwei")
    text = await call(client, "delete_notes", note_ids=sorted(anki.notes))
    renamed = {**MODELS[0], "flds": [{"name": "Front", "ord": 0}, {"name": "Antwort", "ord": 1}]}
    with monkeypatch.context() as m:
        m.setattr(anki, "findModelsByName", lambda modelNames: [renamed, *MODELS[1:]])
        undone = await call(client, "undo", batch_id=batch_id(text))
    assert "added 0 deleted notes back" in undone and not anki.notes
    assert "Basic has no field Back any more, only Front, Antwort. Its fields:\n  Front: eins\n  Back: b" in undone
    assert "added 2 deleted notes back" in await call(client, "undo", batch_id=batch_id(text))


async def test_a_text_whose_field_is_gone_is_shown_and_waits(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    fields = anki.notes[nid]["fields"]
    text = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Front": "neu", "Back": "neu"}}])
    fields["Antwort"] = fields.pop("Back")
    undone = await call(client, "undo", batch_id=batch_id(text))
    assert "restored 1 note" in undone and "They had\n  Back: b" in undone and front(anki, nid) == "eins"
    fields["Back"] = fields.pop("Antwort")
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(text))
    assert fields["Back"]["value"] == "b"


async def test_a_note_left_alone_can_be_forced_after_another_undo(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins", "zwei")
    edited, stuck = sorted(anki.notes)
    updates = [{"note_id": nid, "fields": {"Back": "neu"}} for nid in (edited, stuck)]
    batch = batch_id(await call(client, "update_notes", updates=updates))
    anki.updateNoteFields({"id": edited, "fields": {"Back": "vom Nutzer"}})
    anki.open_in_editor = {stuck}
    text = await call(client, "undo", batch_id=batch)
    assert f"edited since: [{edited}]" in text and f"{stuck}: not saved" in text
    anki.open_in_editor = set()
    text = await call(client, "undo", batch_id=batch)
    assert "restored 1 note" in text and f"edited since: [{edited}]" in text
    assert "restored 1 note" in await call(client, "undo", batch_id=batch, force=True)
    assert [note["fields"]["Back"]["value"] for note in anki.notes.values()] == ["b", "b"]


async def test_batches_undone_in_the_wrong_order_can_be_undone_again(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    changes: list[tuple[str, dict[str, Any], dict[str, Any], str]] = [
        ("organize_notes", {"note_ids": [nid], "deck": "Bio"}, {"note_ids": [nid], "deck": "Neu"}, "moved on since"),
        (
            "update_notes",
            {"updates": [{"note_id": nid, "fields": {"Back": "x"}}]},
            {"updates": [{"note_id": nid, "fields": {"Back": "y"}}]},
            "edited since",
        ),
    ]
    for tool, first, second, why in changes:
        older, newer = [batch_id(await call(client, tool, **args)) for args in (first, second)]
        assert why in await call(client, "undo", batch_id=older)
        await call(client, "undo", batch_id=newer)
        await call(client, "undo", batch_id=older)
        assert "already undone" in await fails(client, "undo", batch_id=older)
    assert anki.notes[nid]["deck"] == "Math::Analysis" and anki.notes[nid]["fields"]["Back"]["value"] == "b"


async def test_a_deletion_that_never_happened_adds_no_second_copy(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hangs(notes: list[int]) -> None:
        raise httpx.ReadTimeout("")

    added = await add(client, "eins")
    with monkeypatch.context() as patch:
        patch.setattr(anki, "deleteNotes", hangs)
        lost = batch_id(await fails(client, "delete_notes", note_ids=list(anki.notes)))
    # Then the note is deleted and brought back by others, so it has a new id.
    deleted = await call(client, "undo", batch_id=batch_id(added))
    await call(client, "undo", batch_id=batch_id(deleted))
    assert "1 note of the batch is in Anki already" in await call(client, "undo", batch_id=lost)
    assert len(anki.notes) == 1


async def test_a_field_filled_and_emptied_again_is_no_edit_of_the_user(client: Client, anki: FakeAnki) -> None:
    text = await call(client, "draft_add", cards=[{"fields": {"Text": "{{c1::a}}"}}], deck="Math", note_type="Cloze")
    added = await call(client, "draft_commit", draft_id=draft_id(text))
    [nid] = anki.notes
    changed = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back Extra": "Merksatz"}}])
    await call(client, "undo", batch_id=batch_id(changed))
    assert "deleted 1 note" in await call(client, "undo", batch_id=batch_id(added))


async def test_a_number_from_another_deck_stays(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    [nid] = anki.notes
    numbered = await call(client, "number_cards", deck="Math")
    anki.createDeck("Bio")
    anki.addNote({"deckName": "Bio", "modelName": "Basic", "fields": {"Front": "zwei", "Back": "b"}, "tags": []})
    await call(client, "number_cards", deck="Bio")
    await call(client, "organize_notes", note_ids=[nid], deck="Bio")
    await call(client, "undo", batch_id=batch_id(numbered))
    assert numbering.number_in(anki.notes[nid]["fields"]["Front"]["value"]) == 2


async def test_undo_waits_for_the_profile_with_the_notes(client: Client, anki: FakeAnki) -> None:
    added = await add(client, "eins")
    [nid] = anki.notes
    changed = await call(client, "update_notes", updates=[{"note_id": nid, "fields": {"Back": "neu"}}])
    moved = await call(client, "organize_notes", note_ids=[nid], add_tags=["x"], suspend=True)
    batches = [batch_id(text) for text in (moved, changed, added)]
    notes, anki.notes = anki.notes, {}
    for batch in batches:
        assert "another profile is open" in await fails(client, "undo", batch_id=batch)
    anki.notes = notes
    for batch in batches:
        assert "Undid batch" in await call(client, "undo", batch_id=batch)
    assert not anki.notes


async def test_deleted_notes_come_back_only_in_their_profile(client: Client, anki: FakeAnki) -> None:
    await add(client, "eins")
    deleted = batch_id(await call(client, "delete_notes", note_ids=[*anki.notes]))
    anki.profiles.reverse()
    text = await fails(client, "undo", batch_id=deleted)
    assert "in the Anki profile 'User 1', but 'User 2' is open, so nothing was added back" in text
    assert not anki.notes
    anki.profiles = ["User 1a", "User 2"]  # it was only renamed
    assert "added 1 deleted note back" in await call(client, "undo", batch_id=deleted)


async def test_undo_of_switching_on_names_the_numbers_given_since(client: Client, anki: FakeAnki) -> None:
    anki.add_user_note("eins", "b")
    text = await call(client, "number_cards", deck="Math")
    await add(client, "zwei", deck="Math")
    undone = await call(client, "undo", batch_id=batch_id(text))
    assert "New cards of 'Math' get no number any more, but 1 note keeps its number" in undone


async def test_undo_of_a_move_makes_no_batch_with_only_its_numbers(client: Client, anki: FakeAnki) -> None:
    await call(client, "number_cards", deck="Math")
    await add(client, "eins", deck="Bio")
    moved = batch_id(await call(client, "organize_notes", note_ids=[newest(anki)], deck="Math"))
    assert number_of(anki, newest(anki)) == 1
    anki.times_out_once = "updateNoteFields"
    assert "undo(" not in await fails(client, "undo", batch_id=moved)
    assert "1 card back in Bio, card numbers as before" in await call(client, "undo", batch_id=moved)
    assert number_of(anki, newest(anki)) is None
    listed = await call(client, "undo")
    assert "undo of" not in listed and f"{moved} " in listed  # it would bring the number back, but not the move


async def test_a_note_moved_on_by_the_user_keeps_deck_and_number(client: Client, anki: FakeAnki) -> None:
    for deck in ("Math", "Default"):
        await call(client, "number_cards", deck=deck)
    await add(client, "b1", deck="Default")
    await add(client, "a1", "a2", deck="Math")
    _, one, two = sorted(anki.notes)
    moved = batch_id(await call(client, "organize_notes", note_ids=[one, two], deck="Default"))
    anki.changeDeck([two], "Default::Später")
    text = await call(client, "undo", batch_id=moved)
    assert "1 card back in Math, card numbers as before. 1 card stays where it is, it was moved on since." in text
    assert (number_of(anki, one), number_of(anki, two)) == (1, 3)
    assert anki.notes[two]["deck"] == "Default::Später"

    anki.changeDeck([two], "Default")  # back to where the plugin had put it
    assert "1 card back in Math, card numbers as before." in await call(client, "undo", batch_id=moved)
    assert (number_of(anki, two), anki.notes[two]["deck"]) == (2, "Math")
    assert (await fails(client, "undo", batch_id=moved)).endswith("was already undone.")
