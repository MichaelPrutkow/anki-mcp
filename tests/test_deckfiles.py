"""Card files: where they are, what the state remembers, and how a card stands to its note in Anki."""

from pathlib import Path
from typing import Any

import pytest

from anki_mcp import deckfiles
from anki_mcp.anki import NoteType
from anki_mcp.cardtext import Card
from anki_mcp.deckfiles import BOTH, BY_HAND, CHANGED, GONE, NEW, SAME, FileCard, Known, State, compare, digest
from anki_mcp.design import BASIC, CLOZE

BASIC_TYPE = NoteType(BASIC.name, "basic", BASIC.fields, id=BASIC.id)
ASKED = "Why does a second thread wait at a lock?"
SAID = "**The first one holds it.** Only one owns a lock."
HTML = "<b>The first one holds it.</b> Only one owns a lock."


def card(back: str = SAID, tags: tuple[str, ...] = ()) -> FileCard:
    made = FileCard(
        Card("basic", "01-01", tags=list(tags), fields={"Front": ASKED, "Back": back}), Path("a.md"), "D", BASIC_TYPE
    )
    made.render()
    return made


def info(back: str = HTML, tags: tuple[str, ...] = (), **fields: str) -> dict[str, Any]:
    values = {"Front": ASKED, "Back": back, "Explain": "", "ID": "01-01"} | fields
    return {"noteId": 7, "tags": list(tags), "fields": {name: {"value": value} for name, value in values.items()}}


def known(file: str = SAID, anki: str = HTML, **more: Any) -> Known:
    """As deck_apply left it: the file said this, and Anki had that."""
    return Known(7, digest(card(file).html), digest({"Front": ASKED, "Back": anki}), **more)


# --- where the files are ---------------------------------------------------------------------------------------------


def test_a_folder_with_a_cards_folder_means_that_one(tmp_path: Path) -> None:
    (tmp_path / "cards").mkdir()
    for name in ("02-b.md", "01-a.md", "notes.txt"):
        (tmp_path / "cards" / name).write_text("", encoding="utf-8")
    where = deckfiles.place(tmp_path)
    assert isinstance(where, deckfiles.Place)
    assert [file.name for file in where.files] == ["01-a.md", "02-b.md"]  # in the order of their names
    assert where.state == tmp_path / "cards" / "anki-state.json"
    (tmp_path / "img").mkdir()
    (tmp_path / "img" / "tree.png").write_bytes(b"png")
    assert where.picture("tree.png") == tmp_path / "img" / "tree.png"  # next to the cards folder
    assert where.picture("../img/tree.png") is None and where.picture("none.png") is None


def test_a_single_file_has_a_state_of_its_own(tmp_path: Path) -> None:
    file = tmp_path / "os.md"
    file.write_text("", encoding="utf-8")
    where = deckfiles.place(file)
    assert isinstance(where, deckfiles.Place) and where.files == [file]
    assert where.state == tmp_path / "os.anki-state.json"


def test_what_is_no_deck_says_why(tmp_path: Path) -> None:
    (tmp_path / "deck.txt").write_text("", encoding="utf-8")
    assert deckfiles.place(tmp_path / "deck.txt") == f"{tmp_path / 'deck.txt'} is no card file: card files end in .md."
    assert deckfiles.place(tmp_path / "none") == f"There is no file or folder {tmp_path / 'none'}."
    assert "has no card files" in str(deckfiles.place(tmp_path))


# --- the state -------------------------------------------------------------------------------------------------------


def test_the_state_is_read_back_as_it_was_saved(tmp_path: Path) -> None:
    state = State(tmp_path / "anki-state.json", "Uni::OS", "Uni::OS")
    state.cards["01-01"] = Known(7, "f", "a", tags=["trap"], batch="12345678", packed="p", changed=5, sent=["s"])
    state.cards["01-02"] = Known()
    state.pictures["tree.png"] = "abc"
    state.save()
    again = State.load(state.path)
    assert again == state and "Written by Anki MCP" in state.path.read_text(encoding="utf-8")
    assert State.load(tmp_path / "none.json") == State(tmp_path / "none.json")


@pytest.mark.parametrize("text", ["{", "[]", '{"cards": {"01-01": {"unknown": 1}}, "deck": "", "key": ""}'])
def test_a_file_that_is_no_state_is_refused(tmp_path: Path, text: str) -> None:
    (tmp_path / "anki-state.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="anki-state.json"):
        State.load(tmp_path / "anki-state.json")


def test_empty_fields_and_the_form_of_the_html_do_not_change_the_digest() -> None:
    assert digest({"Front": "a", "Back": ""}) == digest({"Front": "a"}) != digest({"Front": "b"})
    assert digest({"Front": "a", "Back": "b"}) == digest({"Back": "b", "Front": "a"})


# --- file, last time, Anki -------------------------------------------------------------------------------------------


def test_a_card_without_a_note_is_new_or_was_deleted() -> None:
    assert compare(card(), None, None).status == NEW
    assert compare(card(), None, Known()).status == NEW  # only ever went into a package
    assert compare(card(), None, known()).status == GONE
    undone = compare(card(), None, known(), undone=True)
    assert undone.status == NEW and undone.why == "its import was undone"


def test_what_shows_the_same_is_the_same() -> None:
    assert compare(card(), info(), known()).status == SAME
    assert compare(card(), info(), None).status == SAME  # no record, and nothing to tell
    spelled = info(HTML.replace("<b>", "<strong>").replace("</b>", "</strong>"))
    assert compare(card(), spelled, known()).status == SAME  # Anki's editor wrote it another way


def test_the_file_is_newer_if_anki_has_what_it_had() -> None:
    row = compare(card(SAID + " More."), info(), known())
    assert (row.status, row.differs) == (CHANGED, ["Back"])


def test_the_note_was_changed_by_hand_if_the_file_is_as_it_was() -> None:
    row = compare(card(), info("<b>Mine.</b>"), known())
    assert (row.status, row.differs, row.why) == (BY_HAND, ["Back"], "")


def test_both_changed_or_nothing_is_known() -> None:
    assert compare(card(SAID + " More."), info("<b>Mine.</b>"), known()).status == BOTH
    unknown = compare(card(), info("<b>Mine.</b>"), None)
    assert (unknown.status, unknown.why) == (BOTH, "nothing says which of the two is newer")
    packed_only = Known(sent=[digest(card().html)], changed=5, packed="p")  # the card went out, Anki has another text
    assert compare(card(), info("<b>Mine.</b>"), packed_only).status == BOTH


def test_an_update_that_was_undone_makes_the_file_newer_again() -> None:
    before = digest({"Front": ASKED, "Back": "<b>Old.</b>"})
    assert compare(card(), info("<b>Old.</b>"), known(before=before)).status == CHANGED
    assert compare(card(), info("<b>Old.</b>"), known()).status == BY_HAND  # without it, somebody typed that


def test_what_a_package_brought_is_not_typed_by_hand() -> None:
    second = card(SAID + " More.")
    sent = [digest(second.html)]
    third = card(SAID + " Even more.")
    row = compare(third, info(second.html["Back"]), known(sent=sent))  # Anki has the package, the file moved on
    assert row.status == CHANGED
    assert compare(second, info("<b>Mine.</b>"), known(sent=sent)).status == BY_HAND  # typed over the package
    assert compare(third, info("<b>Mine.</b>"), known(sent=sent)).status == BOTH


def test_formatting_only_anki_has_is_no_change_as_long_as_both_stay() -> None:
    coloured = '<b>The first one holds it.</b> <span style="color:red">Only one owns a lock.</span>'
    assert compare(card(), info(coloured), known(anki=coloured)).status == SAME
    assert compare(card(SAID + " More."), info(coloured), known(anki=coloured)).status == CHANGED
    assert compare(card(), info(coloured + " More."), known(anki=coloured)).status == BY_HAND


def test_tags_of_the_file_are_added_and_those_that_left_it_are_dropped() -> None:
    row = compare(card(tags=("trap", "prio-A")), info(tags=("Trap", "old", "mine")), known(tags=["trap", "old"]))
    assert (row.status, row.add, row.drop, row.differs) == (CHANGED, ["prio-A"], ["old"], [])
    assert compare(card(tags=("trap",)), info(tags=("TRAP", "mine")), known(tags=["trap"])).status == SAME


def test_the_card_number_the_plugin_put_into_a_field_does_not_count() -> None:
    numbered = info(Front=ASKED + '<div class="kartennr" style="font-size:9px">#12</div>')
    assert compare(card(), numbered, known()).status == SAME


# --- writing a card back ---------------------------------------------------------------------------------------------

FILE = """# Locks

Some words about the chapter.

## basic | id: 01-01 | tags: trap
Front: Why does a second thread wait at a lock?
Back: **The first one holds it.** Only one owns a lock.
Why: asked in two exams


## cloze | id: 01-02
Text: A {{c1::mutex}} lets one thread in.
"""


def read(file: Path) -> list[FileCard]:
    types = {"basic": BASIC_TYPE, "cloze": NoteType(CLOZE.name, "cloze", CLOZE.fields, id=CLOZE.id)}
    cards, problems = deckfiles.read(deckfiles.Place([file], file.with_suffix(".json"), []), types.__getitem__, "D")
    assert not problems
    return cards


def test_a_changed_card_is_written_in_its_place_and_all_else_stays(tmp_path: Path) -> None:
    file = tmp_path / "01.md"
    file.write_text(FILE, encoding="utf-8")
    first, second = read(file)
    row = compare(first, info("<b>Mine.</b> In two<br>lines.", Explain="And <i>why</i>."), known())
    assert row.status == BY_HAND and deckfiles.take_over(row) == []
    deckfiles.write_back([first])
    new = "Back: **Mine.** In two\nlines.\nExplain: And *why*.\nWhy: asked in two exams"
    assert file.read_text(encoding="utf-8") == FILE.replace(
        "Back: **The first one holds it.** Only one owns a lock.\nWhy: asked in two exams", new
    )
    assert [c.card.fields for c in read(file)] == [first.card.fields, second.card.fields]


def test_a_field_the_user_emptied_leaves_the_file(tmp_path: Path) -> None:
    file = tmp_path / "01.md"
    file.write_text(FILE.replace("Why: asked in two exams", "Explain: Because."), encoding="utf-8")
    first, _ = read(file)
    there = info(Explain="")
    row = compare(
        first, there, Known(7, digest(first.html), digest({"Front": ASKED, "Back": HTML, "Explain": "Because."}))
    )
    assert (row.status, row.differs) == (BY_HAND, ["Explain"])
    deckfiles.take_over(row)
    deckfiles.write_back([first])
    assert "Explain" not in file.read_text(encoding="utf-8") and len(read(file)) == 2


def test_a_file_that_changed_meanwhile_is_not_written(tmp_path: Path) -> None:
    file = tmp_path / "01.md"
    file.write_text(FILE, encoding="utf-8")
    first, _ = read(file)
    file.write_text(FILE.replace("id: 01-01", "id: 01-09"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed while it was read"):
        deckfiles.write_back([first])
