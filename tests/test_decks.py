"""A deck kept in card files: checking it, bringing it into Anki, and packing it into a file."""

import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fake_anki import FakeAnki
from helpers import BOTH_PROTOCOLS, Dialog, batch_id, call, draft_id, fails
from mcp.client import Client

from anki_mcp import apkg
from anki_mcp.server import mcp

pytestmark = pytest.mark.anyio

DATA = Path(__file__).parent / "data"
DECK = "Uni::OS"
THREADS = """# Threads

## basic | id: 01-01 | tags: races
Front: Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?
Back: **Both read 0 before either writes.** `n += 1` is three steps: read, add, write.
Explain: The second write overwrites the first.

## basic | id: 01-02
Front: Why does a second thread wait at a lock that another thread holds?
Back: **Only one thread owns a lock at a time.** The second one sleeps until the owner releases it.

## cloze | id: 01-03
Text: A {{c1::mutex}} lets only {{c2::one thread}} into the critical section.
"""
MEMORY = """## basic | id: 02-01 | tags: paging trap
Front: A page table has 1024 entries of 4 bytes. Why does it fit into exactly one 4 KiB page?
Back: **1024 times 4 bytes is 4096 bytes.** That is the size of one page.
"""
SLEEPS = "The second one sleeps until the owner releases it."
BLOCKED = "The second one is blocked until the owner releases it."


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A deck in two files, the way the skill lays it out."""
    cards = tmp_path / "os" / "cards"
    cards.mkdir(parents=True)
    (cards / "01-threads.md").write_text(THREADS, encoding="utf-8")
    (cards / "02-memory.md").write_text(MEMORY, encoding="utf-8")
    return tmp_path / "os"


def rewrite(folder: Path, old: str, new: str, file: str = "01-threads.md") -> None:
    path = folder / "cards" / file
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def state(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "cards" / "anki-state.json").read_text(encoding="utf-8"))


def note(anki: FakeAnki, number: str) -> dict[str, Any]:
    """The note of the card with this number."""
    found = [n for n in anki.notes.values() if n["fields"].get("ID", {}).get("value") == number]
    assert len(found) == 1, f"{len(found)} notes have the number {number}"
    return found[0]


def value(anki: FakeAnki, number: str, field: str) -> str:
    return note(anki, number)["fields"][field]["value"]


def edit(anki: FakeAnki, number: str, field: str, text: str) -> None:
    """What the user does in Anki's editor."""
    anki.clock += 60
    anki.updateNoteFields({"id": note(anki, number)["noteId"], "fields": {field: text}})


async def check(client: Client, folder: Path, **args: Any) -> str:
    return await call(client, "deck_check", path=str(folder), **args)


async def apply(client: Client, folder: Path, **args: Any) -> str:
    return await call(client, "deck_apply", path=str(folder), **{"confirm": False, **args})


@pytest.fixture
async def applied(client: Client, anki: FakeAnki, folder: Path) -> str:
    """The deck is in Anki, as its files say."""
    return await apply(client, folder, deck=DECK)


def later(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """Let time pass: Anki takes a note from a package only if it changed at least a second after its own."""
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + seconds)


def package_notes(path: Path) -> dict[str, dict[str, Any]]:
    """The notes of a package by their number: guid, time of the last change, tags, fields and deck."""
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(path) as package:
        package.extract("collection.anki2", tmp)
        db = sqlite3.connect(Path(tmp) / "collection.anki2")
        models, decks = (json.loads(text) for text in db.execute("SELECT models, decks FROM col").fetchone())
        rows = db.execute("SELECT id, guid, mid, mod, tags, flds FROM notes ORDER BY id").fetchall()
        homes = dict(db.execute("SELECT nid, did FROM cards ORDER BY ord DESC").fetchall())
        db.close()
    out = {}
    for nid, guid, mid, mod, tags, flds in rows:
        names = [f["name"] for f in sorted(models[str(mid)]["flds"], key=lambda f: f["ord"])]
        fields = dict(zip(names, flds.split("\x1f"), strict=True))
        deck = decks[str(homes[nid])]["name"]
        out[fields["ID"]] = {"guid": guid, "mod": mod, "tags": tags.split(), "fields": fields, "deck": deck}
    return out


# --- checking --------------------------------------------------------------------------------------------------------


async def test_the_page_of_a_deck_opens_for_the_user_when_asked(
    client: Client, anki: FakeAnki, folder: Path, shown_pages: list[Path]
) -> None:
    assert "For the user, all cards on one page" in await check(client, folder, deck=DECK) and not shown_pages
    text = await check(client, folder, deck=DECK, show=True)
    [page] = shown_pages
    assert page.name == "deck-Uni-OS.html" and f"now open in the user's browser: {page}" in text


async def test_a_deck_in_files_is_read_and_compared_and_nothing_changes(
    client: Client, anki: FakeAnki, folder: Path
) -> None:
    text = await check(client, folder, deck=DECK)
    assert f"Deck 'Uni::OS', 2 files in {folder / 'cards'}: 4 cards." in text
    assert "Against Anki: 4 new, 0 changed in the files" in text and "New: 01-01, 01-02, 01-03, 02-01" in text
    assert "When they agree, call deck_apply" in text
    page = Path(text.split("all cards on one page: ")[1].splitlines()[0])
    assert "Why does a second thread wait" in page.read_text(encoding="utf-8")
    assert not anki.notes and not anki.imported and not (folder / "cards" / "anki-state.json").exists()


async def test_a_single_file_is_a_deck_too(client: Client, anki: FakeAnki, folder: Path) -> None:
    file = folder / "cards" / "02-memory.md"
    assert "1 file in" in await check(client, file, deck=DECK)
    assert "added 1 note." in await apply(client, file, deck=DECK)
    assert value(anki, "02-01", "Back").startswith("<b>1024 times 4 bytes is 4096 bytes.</b>")
    assert (folder / "cards" / "02-memory.anki-state.json").is_file()


async def test_the_deck_is_named_once_and_remembered_next_to_the_files(
    client: Client, anki: FakeAnki, folder: Path
) -> None:
    assert "Pass deck: the name of the deck" in await fails(client, "deck_check", path=str(folder))
    await apply(client, folder, deck=DECK)
    assert state(folder)["deck"] == DECK and "Deck 'Uni::OS'" in await check(client, folder)


async def test_a_file_and_a_card_can_name_their_own_deck(client: Client, anki: FakeAnki, folder: Path) -> None:
    rewrite(folder, "## basic | id: 02-01", "deck: Uni::OS::Memory\n\n## basic | id: 02-01", "02-memory.md")
    rewrite(folder, "## cloze | id: 01-03", "## cloze | id: 01-03 | deck: Uni::OS::Locks")
    await apply(client, folder, deck=DECK)
    decks = {number: note(anki, number)["deck"] for number in ("01-01", "01-03", "02-01")}
    assert decks == {"01-01": "Uni::OS", "01-03": "Uni::OS::Locks", "02-01": "Uni::OS::Memory"}


@pytest.mark.parametrize(
    ("old", "new", "told"),
    [
        ("## basic | id: 01-02", "## basic", "01-threads.md, card line 8 (line 8): has no number. A card in a file"),
        ("id: 01-02", "id: 01-01", "01-threads.md, card 01-01 (line 8): the number 01-01 is taken"),
        ("id: 01-02", "id: 1/2", "'1/2' cannot be a number"),
        ("## basic | id: 01-02", "## Basic | id: 01-02", "Basic has no field for 'id: 01-02'"),
        ("## basic | id: 01-02", "## Vocabulary | id: 01-02", "no note type 'Vocabulary'"),
        ("Back: **Only one", "Bak: **Only one", "01-threads.md, card 01-02 (line 8): Back is empty"),
    ],
)
async def test_errors_in_the_files_stop_everything(
    client: Client, anki: FakeAnki, folder: Path, old: str, new: str, told: str
) -> None:
    rewrite(folder, old, new)
    text = await check(client, folder, deck=DECK)
    assert "Errors. Fix these in the files, then call this again. Nothing was compared yet:" in text
    assert told in text and "Against Anki" not in text
    refused = await fails(client, "deck_apply", path=str(folder), deck=DECK, confirm=False)
    assert "Nothing was changed." in refused and told in refused and not anki.notes


async def test_a_number_that_is_taken_twice_is_an_error(client: Client, anki: FakeAnki, folder: Path) -> None:
    rewrite(folder, "id: 02-01", "id: 01-01", "02-memory.md")
    text = await check(client, folder, deck=DECK)
    assert "02-memory.md, card 01-01 (line 1): the number 01-01 is taken" in text


async def test_what_is_no_deck_is_refused(client: Client, anki: FakeAnki, folder: Path, tmp_path: Path) -> None:
    assert "pass the absolute path" in await fails(client, "deck_check", path="os/cards", deck=DECK)
    assert "There is no file or folder" in await fails(client, "deck_check", path=str(tmp_path / "no"), deck=DECK)
    (tmp_path / "empty").mkdir()
    assert "has no card files" in await fails(client, "deck_check", path=str(tmp_path / "empty"), deck=DECK)
    (folder / "notes.md").write_text("# Notes\n\n## What the lecture skipped\n\nNothing yet.\n", encoding="utf-8")
    text = await check(client, folder / "notes.md", deck=DECK)
    assert "notes.md, holds no cards: its '##' lines name no note type" in text


async def test_a_damaged_state_file_is_not_guessed_at(client: Client, anki: FakeAnki, folder: Path) -> None:
    (folder / "cards" / "anki-state.json").write_text("{", encoding="utf-8")
    text = await fails(client, "deck_check", path=str(folder), deck=DECK)
    assert "anki-state.json cannot be read" in text and "Move it away" in text


async def test_cards_are_shown_as_pictures(client: Client, anki: FakeAnki, folder: Path, camera: list[str]) -> None:
    result = await client.call_tool("deck_check", {"path": str(folder), "deck": DECK, "preview_cards": ["01-02:01-03"]})
    texts = [c.text for c in result.content if c.type == "text"]
    assert sum(c.type == "image" for c in result.content) == 1 and "2 cards as on a phone" in texts[0]
    assert "01-02" in texts[1] and "01-03" in texts[1] and "01-01" not in texts[1]
    assert texts[0].count("all cards on one page") == 1
    shown = camera[-1]
    assert "Why does a second thread wait" in shown and "Two threads each run" not in shown
    missing = await fails(client, "deck_check", path=str(folder), deck=DECK, preview_cards=["09-09"])
    assert "the files have no card '09-09'" in missing


async def test_changed_names_the_cards_worth_a_look(
    client: Client, anki: FakeAnki, folder: Path, applied: str, camera: list[str]
) -> None:
    rewrite(folder, SLEEPS, BLOCKED)
    result = await client.call_tool("deck_check", {"path": str(folder), "preview_cards": ["changed"]})
    assert "1 card as on a phone" in result.content[0].text
    assert "is blocked until" in camera[-1] and "page table" not in camera[-1]


async def test_only_the_questions_for_a_blind_test(client: Client, folder: Path) -> None:
    rewrite(folder, "A {{c1::mutex}} lets", "A {{c1::mutex::kind of lock}} lets")
    text = await call(client, "deck_check", path=str(folder), deck=DECK, fronts=True)
    assert text.startswith("5 questions of 'Uni::OS' in mixed order, without the answers.")
    asked = text.split("\n\n")[1:]
    assert sorted(block.split("\n")[0] for block in asked) == [
        "01-01",
        "01-02",
        "01-03, gap 1",
        "01-03, gap 2",
        "02-01",
    ]
    assert "01-03, gap 1\nA [kind of lock] lets only one thread into the critical section." in asked
    assert "01-03, gap 2\nA mutex lets only [...] into the critical section." in asked
    assert "Both read 0" not in text and "4096" not in text
    assert text == await call(client, "deck_check", path=str(folder), deck=DECK, fronts=True)  # the same order again


# --- new cards -------------------------------------------------------------------------------------------------------


async def test_new_cards_go_into_anki_with_number_tags_and_order(client: Client, anki: FakeAnki, folder: Path) -> None:
    text = await apply(client, folder, deck=DECK)
    assert text.startswith("Deck 'Uni::OS': added 4 notes (5 cards).")
    assert "the note types Basic (Explain) and Cloze (Explain)" in text and "Backup" not in text
    assert "sync brings this to AnkiWeb" in text and len(anki.imported) == 2  # the note types, then the notes
    batch = batch_id(text)
    assert [n["fields"]["ID"]["value"] for n in anki.notes.values()] == ["01-01", "01-02", "01-03", "02-01"]
    first, gaps = note(anki, "01-01"), note(anki, "01-03")
    assert first["modelName"] == "Basic (Explain)" and first["deck"] == DECK
    assert first["tags"] == ["races", "mcp::created", f"mcp::batch::{batch}"]
    assert first["fields"]["Explain"]["value"] == "The second write overwrites the first."
    assert gaps["modelName"] == "Cloze (Explain)" and len(anki.cards_of(gaps["noteId"])) == 2
    assert first["guid"] == apkg.guid(DECK, "01-01")  # a package from the same files finds the note again
    known = state(folder)
    assert known["key"] == DECK and known["cards"]["01-01"]["nid"] == first["noteId"]
    assert known["cards"]["01-01"]["batch"] == batch and known["cards"]["02-01"]["tags"] == ["paging", "trap"]
    again = await check(client, folder)
    assert "4 the same" in again and "Anki has what the files say: there is nothing to bring in." in again
    assert "nothing was changed" in await apply(client, folder) and len(anki.imported) == 2


async def test_a_new_card_in_a_deck_that_is_there_is_the_only_one_added(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    more = "\n## basic | id: 02-02\nFront: Why is a page fault no error?\nBack: **The page is only not loaded yet.**\n"
    (folder / "cards" / "02-memory.md").write_text(MEMORY + more, encoding="utf-8")
    before = {nid: json.dumps(n, sort_keys=True) for nid, n in anki.notes.items()}
    text = await apply(client, folder)
    assert "added 1 note." in text and "Backup with the review history:" in text
    assert anki.exported[-1][0] == DECK and anki.exported[-1][2] is True
    assert {nid: json.dumps(n, sort_keys=True) for nid, n in anki.notes.items() if nid in before} == before
    assert note(anki, "02-02")["deck"] == DECK and len(anki.notes) == 5


@BOTH_PROTOCOLS
async def test_bringing_cards_in_asks_the_user_first(anki: FakeAnki, folder: Path, mode: str) -> None:
    dialog = Dialog(("decline", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog, mode=mode) as client:
        refused = await fails(client, "deck_apply", path=str(folder), deck=DECK)
        assert "did not confirm" in refused and not anki.notes and not anki.imported
        assert "added 4 notes" in await call(client, "deck_apply", path=str(folder), deck=DECK)
    assert dialog.messages[0].startswith("Bring the card files into Anki, deck Uni::OS: 4 new cards?")
    assert "This adds the note types Basic (Explain) and Cloze (Explain) for the card design." in dialog.messages[0]
    assert "A backup is made first, and undo takes the changes back." in dialog.messages[0]


async def test_undoing_the_import_makes_its_cards_new_again(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    assert "deleted 4 notes" in await call(client, "undo", batch_id=batch_id(applied))
    text = await check(client, folder)
    assert "4 new" in text and "Their import was undone, so deck_apply adds them again: 01-01" in text
    assert "added 4 notes" in await apply(client, folder)
    assert len(anki.notes) == 4 and state(folder)["cards"]["01-01"]["nid"] == note(anki, "01-01")["noteId"]
    assert "4 the same" in await check(client, folder)


async def test_the_list_of_batches_says_what_deck_apply_did(client: Client, anki: FakeAnki, applied: str) -> None:
    assert "deck_apply added 4 notes" in await call(client, "undo")


# --- changes in the files --------------------------------------------------------------------------------------------


async def test_a_card_changed_in_its_file_is_updated_and_keeps_all_else(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    changed = note(anki, "01-02")
    changed["studied"] = True
    anki.addTags([changed["noteId"]], "wichtig")
    others = {nid: json.dumps(n, sort_keys=True) for nid, n in anki.notes.items() if nid != changed["noteId"]}
    rewrite(folder, SLEEPS, BLOCKED)
    text = await check(client, folder)
    assert "1 changed in the files" in text and "3 the same" in text
    assert f"01-02 Back\n  Anki: **Only one thread owns a lock at a time.** {SLEEPS}\n  file: **Only one" in text
    done = await apply(client, folder)
    assert "updated 1 note." in done and "Backup with the review history:" in done
    assert value(anki, "01-02", "Back") == f"<b>Only one thread owns a lock at a time.</b> {BLOCKED}"
    assert changed["studied"] and "wichtig" in changed["tags"] and len(anki.imported) == 2  # no package for a change
    assert {nid: json.dumps(n, sort_keys=True) for nid, n in anki.notes.items() if nid in others} == others
    assert "4 the same" in await check(client, folder)
    assert "deck_apply changed 1 note" in await call(client, "undo")


async def test_an_update_that_was_undone_is_brought_in_again(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    rewrite(folder, SLEEPS, BLOCKED)
    done = await apply(client, folder)
    await call(client, "undo", batch_id=batch_id(done))
    assert SLEEPS in value(anki, "01-02", "Back")
    text = await check(client, folder)
    assert "1 changed in the files" in text and "0 changed by the user in Anki" in text
    await apply(client, folder)
    assert BLOCKED in value(anki, "01-02", "Back")


async def test_changing_a_note_the_user_wrote_says_so_in_the_dialog(
    anki: FakeAnki, folder: Path, tmp_path: Path
) -> None:
    dialog = Dialog(("accept", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog) as client:
        await call(client, "deck_apply", path=str(folder), deck=DECK)
        anki.removeTags([note(anki, "01-02")["noteId"]], "mcp::created")
        rewrite(folder, SLEEPS, BLOCKED)
        await call(client, "deck_apply", path=str(folder))
    assert "1 changed card? 1 of the changed notes you wrote yourself." in dialog.messages[1]


# --- changes in Anki -------------------------------------------------------------------------------------------------


async def test_what_the_user_changed_in_anki_goes_into_the_file(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    edit(anki, "01-02", "Back", "<b>Only one thread owns a lock.</b> The other one <i>waits</i>.")
    stored = json.dumps(anki.notes, sort_keys=True)
    text = await check(client, folder)
    assert "1 changed by the user in Anki" in text and "Their version wins: deck_apply writes it into the file." in text
    assert f"01-02 Back\n  file: **Only one thread owns a lock at a time.** {SLEEPS}\n  Anki: **Only one" in text
    done = await apply(client, folder)
    assert "wrote what the user changed in Anki into the files (01-02)" in done and "Backup" not in done
    now = (folder / "cards" / "01-threads.md").read_text(encoding="utf-8")
    line = "Back: **Only one thread owns a lock at a time.** " + SLEEPS
    assert now == THREADS.replace(line, "Back: **Only one thread owns a lock.** The other one *waits*.")
    assert json.dumps(anki.notes, sort_keys=True) == stored  # Anki was not touched
    assert "4 the same" in await check(client, folder)


async def test_formatting_a_file_cannot_hold_stays_in_anki(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    coloured = '<b>Only one thread owns a lock.</b> <span style="color: #c00">The other one waits.</span>'
    edit(anki, "01-02", "Back", coloured)
    done = await apply(client, folder)
    assert "Changed in Anki with formatting that a card file cannot hold." in done and "01-02 Back" in done
    assert "Back: **Only one thread owns a lock.** The other one waits.\n" in (
        folder / "cards" / "01-threads.md"
    ).read_text(encoding="utf-8")
    assert value(anki, "01-02", "Back") == coloured
    again = await check(client, folder)  # the two differ for good now, and that is no change
    assert "4 the same" in again and "nothing was changed" in await apply(client, folder)
    assert value(anki, "01-02", "Back") == coloured
    rewrite(folder, "The other one waits.", "The other one sleeps.")  # the next change in the file wins again
    assert "1 changed in the files" in await check(client, folder)
    await apply(client, folder)
    assert value(anki, "01-02", "Back") == "<b>Only one thread owns a lock.</b> The other one sleeps."


async def test_a_card_changed_on_both_sides_waits_for_the_user(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    rewrite(folder, SLEEPS, BLOCKED)
    edit(anki, "01-02", "Back", "<b>Only one thread owns a lock.</b> The other one waits.")
    text = await check(client, folder)
    assert "1 changed on both sides" in text and "Show the user both versions and ask" in text
    left = await apply(client, folder)
    assert "nothing was changed" in left and "Left alone, changed on both sides: 01-02." in left
    assert "The other one waits." in value(anki, "01-02", "Back")
    assert BLOCKED in (folder / "cards" / "01-threads.md").read_text(encoding="utf-8")
    assert "1 changed on both sides" in await check(client, folder)


async def test_use_anki_takes_the_users_version_of_such_a_card(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    rewrite(folder, SLEEPS, BLOCKED)
    edit(anki, "01-02", "Back", "<b>Only one thread owns a lock.</b> The other one waits.")
    assert "into the files (01-02)" in await apply(client, folder, use_anki=["01-02"])
    assert "The other one waits.\n" in (folder / "cards" / "01-threads.md").read_text(encoding="utf-8")
    assert "The other one waits." in value(anki, "01-02", "Back") and "4 the same" in await check(client, folder)


async def test_use_file_overwrites_it_and_the_dialog_says_so(anki: FakeAnki, folder: Path) -> None:
    dialog = Dialog(("accept", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog) as client:
        await call(client, "deck_apply", path=str(folder), deck=DECK)
        rewrite(folder, SLEEPS, BLOCKED)
        edit(anki, "01-02", "Back", "<b>Only one thread owns a lock.</b> The other one waits.")
        done = await call(client, "deck_apply", path=str(folder), use_file=["01-02"])
        assert "updated 1 note" in done and BLOCKED in value(anki, "01-02", "Back")
        await call(client, "undo", batch_id=batch_id(done))
        assert "The other one waits." in value(anki, "01-02", "Back")
        # What the user typed is back, and it is theirs: the file does not win a second time without a word.
        assert "1 changed by the user in Anki" in await call(client, "deck_check", path=str(folder))
    assert "On 1 card this overwrites what was changed in Anki." in dialog.messages[1]


async def test_only_cards_that_wait_can_be_named(client: Client, anki: FakeAnki, folder: Path, applied: str) -> None:
    text = await fails(client, "deck_apply", path=str(folder), use_file=["01-01"], use_anki=["01-02", "07-07"])
    assert "Nothing was changed." in text and "01-01: not a card that was changed on both sides or deleted" in text
    assert "01-02: not a card that was changed on both sides" in text and "07-07" in text
    both = await fails(client, "deck_apply", path=str(folder), use_file=["01-01"], use_anki=["01-01"])
    assert "01-01: named in use_file and in use_anki" in both


async def test_without_the_state_file_cards_are_found_by_their_numbers(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    (folder / "cards" / "anki-state.json").unlink()
    assert "4 the same" in await check(client, folder, deck=DECK)
    rewrite(folder, SLEEPS, BLOCKED)
    text = await check(client, folder, deck=DECK)
    assert "1 changed on both sides" in text and "01-02 Back (nothing says which of the two is newer)" in text
    assert "updated 1 note" in await apply(client, folder, deck=DECK, use_file=["01-02"])
    assert len(anki.notes) == 4 and state(folder)["cards"]["01-01"]["nid"] == note(anki, "01-01")["noteId"]


async def test_the_cards_of_a_priority_are_suspended_in_one_call(client: Client, anki: FakeAnki, folder: Path) -> None:
    rewrite(folder, "tags: paging trap", "tags: paging prio-C", "02-memory.md")
    rewrite(folder, "id: 01-02", "id: 01-02 | tags: prio-C")
    await call(client, "deck_apply", path=str(folder), deck=DECK, confirm=False)
    text = await call(client, "organize_notes", query=f'"deck:{DECK}" tag:prio-C', suspend=True)
    assert text.startswith("2 notes: suspended 2 cards.")
    assert [n["fields"]["ID"]["value"] for n in anki.notes.values() if n.get("suspended")] == ["01-02", "02-01"]
    await call(client, "undo", batch_id=batch_id(text))
    assert not any(n.get("suspended") for n in anki.notes.values())
    assert "finds no notes" in await fails(client, "organize_notes", query="tag:prio-X", suspend=True)
    assert "either note_ids or query" in await fails(client, "organize_notes", suspend=True)


# --- tags ------------------------------------------------------------------------------------------------------------


async def test_tags_follow_the_file_and_the_users_own_stay(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    there = note(anki, "02-01")
    anki.addTags([there["noteId"]], "wichtig")
    rewrite(folder, "tags: paging trap", "tags: paging prio-A", "02-memory.md")
    text = await check(client, folder)
    assert "1 changed in the files" in text and "02-01 tags +prio-A -trap" in text
    done = await apply(client, folder)
    assert "set the tags of 1 note" in done and "updated" not in done
    assert set(there["tags"]) == {"paging", "prio-A", "wichtig", "mcp::created", f"mcp::batch::{batch_id(applied)}"}
    assert state(folder)["cards"]["02-01"]["tags"] == ["paging", "prio-A"]
    assert "4 the same" in await check(client, folder)
    await call(client, "undo", batch_id=batch_id(done))
    assert "trap" in there["tags"] and "prio-A" not in there["tags"] and "wichtig" in there["tags"]


async def test_a_tag_is_the_same_however_anki_spells_it(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    there = note(anki, "02-01")
    there["tags"] = ["Paging", "TRAP", *there["tags"][2:]]  # Anki had the tags before, in capitals
    assert "4 the same" in await check(client, folder)


# --- cards that are gone on one side ------------------------------------------------------------------------------------


def without_the_second(folder: Path) -> None:
    rewrite(folder, THREADS[THREADS.index("## basic | id: 01-02") : THREADS.index("## cloze")], "")


async def test_a_card_that_left_the_files_stays_until_the_user_decides(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    without_the_second(folder)
    text = await check(client, folder)
    assert "1 no longer in the files" in text
    assert "No longer in the files, still in Anki: 01-02 (Why does a second thread wait" in text
    left = await apply(client, folder)
    assert "1 card left the files and are still in Anki: ask the user" in left and len(anki.notes) == 4
    done = await apply(client, folder, removed="suspend")
    there = note(anki, "01-02")
    assert "suspended 1 note that left the files" in done and there["suspended"] is True
    assert "01-02" not in state(folder)["cards"] and "0 no longer in the files" in await check(client, folder)
    await call(client, "undo", batch_id=batch_id(done))
    assert there["suspended"] is False


async def test_cards_that_left_the_files_are_deleted_on_the_users_word(anki: FakeAnki, folder: Path) -> None:
    dialog = Dialog(("accept", False), ("accept", False))
    async with Client(mcp, elicitation_callback=dialog) as client:
        await call(client, "deck_apply", path=str(folder), deck=DECK)
        without_the_second(folder)
        done = await call(client, "deck_apply", path=str(folder), removed="delete")
        assert "deleted 1 note that left the files" in done and len(anki.notes) == 3
        assert "adds the deleted notes back, without their review history" in done
        await call(client, "undo", batch_id=batch_id(done))
        assert len(anki.notes) == 4
    assert "1 note that left the files is deleted, with their review history." in dialog.messages[1]


async def test_keep_leaves_such_a_card_in_anki_for_good(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    without_the_second(folder)
    await apply(client, folder, removed="keep")
    assert len(anki.notes) == 4 and "01-02" not in state(folder)["cards"]
    assert "0 no longer in the files" in await check(client, folder)


async def test_a_card_deleted_in_anki_is_not_added_again_unasked(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    anki.deleteNotes([note(anki, "01-02")["noteId"]])
    text = await check(client, folder)
    assert "1 deleted in Anki" in text and "Deleted in Anki: 01-02. They stay deleted." in text
    left = await apply(client, folder)
    assert "Deleted in Anki and not added again: 01-02." in left and len(anki.notes) == 3
    assert "added 1 note." in await apply(client, folder, use_file=["01-02"])
    assert SLEEPS in value(anki, "01-02", "Back") and "4 the same" in await check(client, folder)


# --- pictures --------------------------------------------------------------------------------------------------------

TREE = """## basic | id: 03-01
Front: Which node does an in-order walk of this tree visit first? ![tree](tree-a.png)
Back: **The leftmost one.** In-order goes left, then the node, then right.
"""


@pytest.fixture
def with_tree(folder: Path) -> Path:
    (folder / "cards" / "03-trees.md").write_text(TREE, encoding="utf-8")
    (folder / "img").mkdir()
    shutil.copy(DATA / "tree-a.png", folder / "img" / "tree-a.png")
    return folder


async def test_pictures_are_stored_under_their_names_before_the_cards(
    client: Client, anki: FakeAnki, with_tree: Path
) -> None:
    text = await check(client, with_tree, deck=DECK)
    assert "Pictures that go to Anki: tree-a.png" in text and not anki.media
    await apply(client, with_tree, deck=DECK)
    assert anki.media["tree-a.png"] == (DATA / "tree-a.png").read_bytes()
    assert '<img src="tree-a.png"' in value(anki, "03-01", "Front") and "tree-a.png" in state(with_tree)["pictures"]
    assert "Pictures that go" not in await check(client, with_tree)


async def test_a_picture_that_changed_replaces_the_old_one(
    client: Client, anki: FakeAnki, with_tree: Path, applied: str
) -> None:
    shutil.copy(DATA / "tree-b.png", with_tree / "img" / "tree-a.png")
    stored = json.dumps(anki.notes, sort_keys=True)
    assert "Pictures that go to Anki: tree-a.png" in await check(client, with_tree)
    done = await apply(client, with_tree)
    assert anki.media["tree-a.png"] == (DATA / "tree-b.png").read_bytes() and "tree-a-1.png" not in anki.media
    assert json.dumps(anki.notes, sort_keys=True) == stored and "Backup" in done
    assert "Pictures that go" not in await check(client, with_tree)


async def test_a_picture_other_notes_show_is_not_overwritten(client: Client, anki: FakeAnki, with_tree: Path) -> None:
    anki.media["tree-a.png"] = b"another tree"
    anki.add_user_note('What is this? <img src="tree-a.png">', "A tree")
    text = await check(client, with_tree, deck=DECK)
    assert "picture tree-a.png: Anki has another picture under this name, on 1 note outside this deck" in text
    await fails(client, "deck_apply", path=str(with_tree), deck=DECK, confirm=False)
    assert anki.media["tree-a.png"] == b"another tree" and len(anki.notes) == 1


async def test_a_picture_anki_has_already_is_not_sent_again(client: Client, anki: FakeAnki, with_tree: Path) -> None:
    anki.media["tree-a.png"] = (DATA / "tree-a.png").read_bytes()
    assert "Pictures that go" not in await check(client, with_tree, deck=DECK)


async def test_a_picture_that_is_nowhere_is_an_error(client: Client, anki: FakeAnki, with_tree: Path) -> None:
    (with_tree / "img" / "tree-a.png").unlink()
    text = await check(client, with_tree, deck=DECK)
    assert "Errors." in text and "tree-a.png" in text


async def test_a_picture_anki_renamed_is_still_the_picture_of_the_card(
    client: Client, anki: FakeAnki, with_tree: Path, applied: str
) -> None:
    there = note(anki, "03-01")
    renamed = there["fields"]["Front"]["value"].replace("tree-a.png", "tree-a-" + "0f" * 20 + ".png")
    edit(anki, "03-01", "Front", renamed)  # a package brought another picture under the name
    assert "5 the same" in await check(client, with_tree)


# --- a deck that is in Anki ------------------------------------------------------------------------------------------


async def test_a_deck_in_anki_becomes_card_files(
    client: Client, anki: FakeAnki, folder: Path, applied: str, tmp_path: Path
) -> None:
    mine = anki.add_user_note("Was ist ein <b>Deadlock</b>?", "Alle warten im Kreis.")
    anki.notes[mine]["deck"] = DECK
    anki.addTags([mine], "klausur")
    out = tmp_path / "from-anki"
    text = await call(client, "deck_export", to=str(out), deck=DECK, format="text")
    assert f"Wrote 5 notes of 'Uni::OS' as card files to {out}" in text
    written = (out / "01-os.md").read_text(encoding="utf-8")
    assert written.startswith("# Uni::OS\n\ndeck: Uni::OS\n\n## basic | id: 01-01 | tags: races\nFront: Two threads")
    assert f"## Basic | nid: {mine} | tags: klausur\nFront: Was ist ein **Deadlock**?\nBack: Alle warten" in written
    assert "mcp::" not in written
    assert "5 the same" in await check(client, out)  # the deck is remembered, and nothing differs
    file = out / "01-os.md"
    file.write_text(written.replace("Alle warten im Kreis.", "Alle warten **im Kreis**."), encoding="utf-8")
    shown = await check(client, out)
    assert "1 changed in the files" in shown and f"note {mine} Back" in shown
    assert "updated 1 note" in await apply(client, out)
    assert anki.notes[mine]["fields"]["Back"]["value"] == "Alle warten <b>im Kreis</b>." and len(anki.notes) == 5


async def test_card_files_are_only_written_into_a_new_folder(
    client: Client, anki: FakeAnki, folder: Path, applied: str
) -> None:
    text = await fails(client, "deck_export", to=str(folder / "cards"), deck=DECK, format="text")
    assert "is not empty. Pick a new folder" in text
    assert "There is no deck 'Nope'" in await fails(
        client, "deck_export", to=str(folder / "new"), deck="Nope", format="text"
    )


async def test_a_deck_in_anki_is_exported_by_anki(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    target = tmp_path / "math.apkg"
    text = await call(client, "deck_export", to=str(target), deck="math", review_history=True)
    assert "Anki wrote the deck 'Math' with its review history" in text
    assert anki.exported == [("Math", str(target), True)]
    assert "ends in .apkg" in await fails(client, "deck_export", to=str(tmp_path / "math.zip"), deck="Math")
    assert "Pass one of cards" in await fails(client, "deck_export", to=str(target))


# --- without Anki ----------------------------------------------------------------------------------------------------


async def test_without_anki_the_files_are_checked_and_packed(no_anki: None, folder: Path, tmp_path: Path) -> None:
    target = tmp_path / "os.apkg"
    async with Client(mcp) as client:
        text = await check(client, folder, deck=DECK)
        assert "4 cards." in text and "No errors. Anki is not running here, so nothing was compared." in text
        assert "deck_export packs the card files into an .apkg file" in text
        refused = await fails(client, "deck_apply", path=str(folder), deck=DECK, confirm=False)
        assert "Anki is not running here, so nothing was compared or brought in." in refused
        done = await call(client, "deck_export", to=str(target), cards=str(folder), deck=DECK)
    assert f"Wrote 4 notes (5 cards) of deck 'Uni::OS' to {target}." in done and "open it with Anki" in done
    notes = package_notes(target)
    assert list(notes) == ["01-01", "01-02", "01-03", "02-01"]
    assert notes["01-01"]["guid"] == apkg.guid(DECK, "01-01") and notes["01-01"]["deck"] == DECK
    assert notes["02-01"]["tags"] == ["paging", "trap", "mcp::created"]
    assert notes["01-02"]["fields"]["Back"] == f"<b>Only one thread owns a lock at a time.</b> {SLEEPS}"
    assert state(folder)["cards"]["01-01"].keys() == {"packed", "changed", "sent"}


async def test_a_later_package_changes_only_the_cards_that_changed(
    no_anki: None, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "one.apkg", tmp_path / "two.apkg"
    async with Client(mcp) as client:
        monkeypatch.setattr("time.time", lambda: 1_800_000_000.0)
        await call(client, "deck_export", to=str(first), cards=str(folder), deck=DECK)
        rewrite(folder, SLEEPS, BLOCKED)
        monkeypatch.setattr("time.time", lambda: 1_800_000_500.0)
        text = await call(client, "deck_export", to=str(second), cards=str(folder))
    assert "1 of them are new or changed since the last time. Anki takes only those from the file" in text
    assert "their change and their own tags are overwritten" in text
    async with Client(mcp) as client:
        again = await call(client, "deck_export", to=str(second), cards=str(folder))
    assert "None of them changed since Anki got them last." in again
    old, new = package_notes(first), package_notes(second)
    assert {number: n["mod"] for number, n in old.items()} == dict.fromkeys(old, 1_800_000_000)
    assert new["01-02"]["mod"] == 1_800_000_500 and new["01-01"]["mod"] == new["02-01"]["mod"] == 1_800_000_000
    phone = FakeAnki()  # where the user opens the two files, and changes a card in between
    phone.importPackage(str(first))
    phone.clock = 1_800_000_200
    edit(phone, "01-01", "Explain", "My own words.")
    phone.importPackage(str(second))
    assert value(phone, "01-01", "Explain") == "My own words." and BLOCKED in value(phone, "01-02", "Back")
    assert len(phone.notes) == 4


async def test_pictures_of_the_cards_go_into_the_package(no_anki: None, with_tree: Path, tmp_path: Path) -> None:
    target = tmp_path / "os.apkg"
    async with Client(mcp) as client:
        text = await call(client, "deck_export", to=str(target), cards=str(with_tree), deck=DECK)
        assert "with 1 picture" in text
        shutil.copy(DATA / "tree-b.png", with_tree / "img" / "tree-a.png")
        again = await call(client, "deck_export", to=str(target), cards=str(with_tree))
    assert "1 of them are new or changed" in again  # the card with the picture
    with zipfile.ZipFile(target) as package:
        assert json.loads(package.read("media")) == {"0": "tree-a.png"}
        assert package.read("0") == (DATA / "tree-b.png").read_bytes()


async def test_a_package_is_not_written_over_another_file(no_anki: None, folder: Path, tmp_path: Path) -> None:
    (tmp_path / "notes.apkg").write_text("my notes", encoding="utf-8")
    async with Client(mcp) as client:
        text = await fails(client, "deck_export", to=str(tmp_path / "notes.apkg"), cards=str(folder), deck=DECK)
        assert "exists and is no Anki package" in text
        rewrite(folder, "## basic | id: 01-02", "## basic")
        wrong = await fails(client, "deck_export", to=str(tmp_path / "os.apkg"), cards=str(folder), deck=DECK)
    assert "No file was written." in wrong and "has no number" in wrong
    assert not (tmp_path / "os.apkg").exists()


async def test_a_draft_is_packed_without_anki(no_anki: None, tmp_path: Path) -> None:
    target = tmp_path / "draft.apkg"
    async with Client(mcp) as client:
        draft = draft_id(await call(client, "draft_add", cards_text=THREADS.split("\n", 2)[2], deck="Uni::OS"))
        text = await call(client, "deck_export", to=str(target), draft_id=draft)
        assert f"Wrote 3 notes (4 cards) of draft {draft} to {target}. The draft stays." in text
        assert "3 cards" in await call(client, "draft_show", draft_id=draft)
    notes = package_notes(target)
    assert len(notes) == 3 and all(n["deck"] == "Uni::OS" and "mcp::created" in n["tags"] for n in notes.values())


# --- the way between a package and Anki ---------------------------------------------------------------------------------


async def test_a_package_does_not_make_anki_look_changed_by_hand(
    client: Client, anki: FakeAnki, folder: Path, applied: str, tmp_path: Path
) -> None:
    """The deck is in Anki, a card changes in its file, and a package is written that the user never opens."""
    rewrite(folder, SLEEPS, BLOCKED)
    await call(client, "deck_export", to=str(tmp_path / "os.apkg"), cards=str(folder))
    text = await check(client, folder)
    assert "1 changed in the files" in text and "0 changed by the user in Anki" in text


async def test_what_a_package_brought_is_not_a_change_by_hand(
    client: Client, anki: FakeAnki, folder: Path, applied: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two packages are written. The user opens the first only, and the file is the newer one."""
    first, second = tmp_path / "one.apkg", tmp_path / "two.apkg"
    rewrite(folder, SLEEPS, BLOCKED)
    later(monkeypatch, 60)
    await call(client, "deck_export", to=str(first), cards=str(folder))
    rewrite(folder, BLOCKED, "The second one waits.")
    later(monkeypatch, 120)
    await call(client, "deck_export", to=str(second), cards=str(folder))
    anki.importPackage(str(first))
    assert BLOCKED in value(anki, "01-02", "Back")
    text = await check(client, folder)
    assert "1 changed in the files" in text and "0 changed by the user in Anki" in text and "0 changed on both" in text
    anki.importPackage(str(second))
    assert "4 the same" in await check(client, folder)
    edit(anki, "01-02", "Back", "<b>Only one thread owns a lock.</b>")  # and this one is by hand
    assert "1 changed by the user in Anki" in await check(client, folder)


async def test_a_package_keeps_the_tags_anki_has_on_a_note(
    client: Client, anki: FakeAnki, folder: Path, applied: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = note(anki, "01-02")
    anki.addTags([there["noteId"]], "wichtig")
    await apply(client, folder)  # sees the tag
    rewrite(folder, SLEEPS, BLOCKED)
    later(monkeypatch, 60)
    await call(client, "deck_export", to=str(tmp_path / "os.apkg"), cards=str(folder))
    anki.importPackage(str(tmp_path / "os.apkg"))
    assert BLOCKED in value(anki, "01-02", "Back")
    assert set(there["tags"]) == {"wichtig", "mcp::created", f"mcp::batch::{batch_id(applied)}"}
