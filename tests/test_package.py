"""Packages: what is in the file, and what Anki's own library does with it.

The second half needs the anki library and is skipped without it: uv run --with anki pytest tests/test_package.py
"""

import copy
import itertools
import json
import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import pytest

from anki_mcp import apkg, design, preview
from anki_mcp.cardtext import Card, read_cards, to_html

EXAMPLES = Path(__file__).parent.parent / "skills" / "create-cards" / "examples.md"
DATA = Path(__file__).parent / "data"
PICTURES = {name: DATA / name for name in ("curve-a.png", "tree-a.png", "tree-b.png")}


def example_cards() -> list[Card]:
    def fields_of(kind: str) -> tuple[str, tuple[str, ...]]:
        return design.NOTE_TYPES[kind].name, design.NOTE_TYPES[kind].written

    cards, problems = read_cards(EXAMPLES.read_text(encoding="utf-8"), fields_of, preamble=True)
    assert not problems
    return cards


def packed(cards: list[Card], deck: str = "Examples") -> list[apkg.Packed]:
    return [
        apkg.Packed(
            apkg.guid("examples", card.id),
            design.NOTE_TYPES[card.kind],
            {name: to_html(text) for name, text in card.fields.items()} | {"ID": card.id},
            card.tags,
            deck,
        )
        for card in cards
    ]


def opened(path: Path, tmp_path: Path) -> sqlite3.Connection:
    with zipfile.ZipFile(path) as package:
        package.extract("collection.anki2", tmp_path)
    return sqlite3.connect(tmp_path / "collection.anki2")


def test_a_package_holds_the_note_types_notes_cards_and_pictures(tmp_path: Path) -> None:
    path = tmp_path / "deck.apkg"
    assert apkg.build(path, packed(example_cards()), PICTURES) == (18, 19)  # the note with two gaps makes two cards
    with zipfile.ZipFile(path) as package:
        media = json.loads(package.read("media"))
        assert sorted(media.values()) == sorted(PICTURES)
        for number, name in media.items():
            assert package.read(number) == PICTURES[name].read_bytes()
    db = opened(path, tmp_path)
    models = json.loads(db.execute("select models from col").fetchone()[0])
    assert {int(key): model["name"] for key, model in models.items()} == {
        1767225600001: "Basic (Explain)",
        1767225600002: "Cloze (Explain)",
    }
    basic = models["1767225600001"]
    assert [field["name"] for field in basic["flds"]] == [
        "Front",
        "Back",
        "Explain",
        "Context",
        "Gloss",
        "Source",
        "ID",
    ]
    assert basic["mod"] == design.CHANGED and basic["css"] == design.styling() and basic["tmpls"][0]["name"] == "Card 1"
    assert models["1767225600002"]["type"] == 1 and models["1767225600002"]["tmpls"][0]["name"] == "Cloze"
    decks = {
        deck["name"]: int(key) for key, deck in json.loads(db.execute("select decks from col").fetchone()[0]).items()
    }
    assert set(decks) == {"Default", "Examples"}
    guid, tags, flds = db.execute("select guid, tags, flds from notes order by id").fetchone()
    assert guid == apkg.guid("examples", "01-01") and re.fullmatch(r"am-[0-9a-f]{16}", guid)
    assert tags == " why " and flds.split("\x1f")[0].startswith("Binary search needs") and flds.endswith("\x1f01-01")
    assert {did for (did,) in db.execute("select did from cards")} == {decks["Examples"]}
    assert [due for (due,) in db.execute("select due from cards order by id")] == list(range(1, 20))


def test_the_same_card_always_gets_the_same_guid_and_a_deck_of_its_own() -> None:
    assert apkg.guid("course", "01-01") == apkg.guid("course", "01-01") != apkg.guid("other course", "01-01")


def test_only_the_note_types_that_are_used_go_in_and_a_note_without_a_deck_goes_to_the_default(tmp_path: Path) -> None:
    note = apkg.Packed("am-1", design.CLOZE, {"Text": "{{c2::b}} and {{c1::a}} and {{c2::c}}"})
    assert apkg.build(tmp_path / "one.apkg", [note], {}, css="/* mine */") == (1, 2)
    db = opened(tmp_path / "one.apkg", tmp_path)
    [model] = json.loads(db.execute("select models from col").fetchone()[0]).values()
    assert (model["name"], model["css"]) == ("Cloze (Explain)", "/* mine */")
    assert db.execute("select did, ord from cards order by ord").fetchall() == [
        (apkg.DEFAULT_DECK, 0),
        (apkg.DEFAULT_DECK, 1),
    ]


def test_pictures_of_the_notes_are_listed_once_and_links_are_not_files() -> None:
    notes = [
        apkg.Packed("a", design.BASIC, {"Front": '<img src="a.png"> <img src="https://example.com/b.png">'}),
        apkg.Packed("b", design.BASIC, {"Back": '<img src="a.png"><img src="c.png">'}),
    ]
    assert apkg.pictures_in(notes) == ["a.png", "c.png"]


# --- with Anki's own library -----------------------------------------------------------------------------------------


@pytest.fixture
def anki_col(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    pytest.importorskip("anki", reason="needs the anki library: uv run --with anki pytest")
    from anki.collection import Collection

    # Anki takes a note from a package only if it was changed later, in whole seconds: every build is a minute on
    clock = itertools.count(2_000_000_000, 60)
    monkeypatch.setattr(apkg.time, "time", lambda: next(clock))
    col = Collection(str(tmp_path / "collection.anki2"))
    yield col
    col.close()


def bring_in(col: Any, tmp_path: Path, notes: list[apkg.Packed], css: str = "") -> Any:
    """Import a package the way a double click on the file does."""
    from anki.collection import ImportAnkiPackageOptions, ImportAnkiPackageRequest

    path = tmp_path / "deck.apkg"
    apkg.build(path, notes, PICTURES, css)
    request = ImportAnkiPackageRequest(package_path=str(path), options=ImportAnkiPackageOptions())
    log = col.import_anki_package(request).log
    col.models._clear_cache()  # the library keeps the note types it has read once
    return log


def by_number(col: Any) -> dict[str, Any]:
    return {note["ID"]: note for note in map(col.get_note, col.find_notes("deck:*"))}


def progress(col: Any) -> dict[str, list[tuple[int, ...]]]:
    return {
        number: [(c.type, c.queue, c.ivl, c.reps, c.did) for c in note.cards()]
        for number, note in by_number(col).items()
    }


def schema(col: Any) -> int:
    return col.db.scalar("select scm from col")  # a new value means a full sync


def shown(side: str) -> str:
    """A card side without what Anki adds around it and what only differs in spelling."""
    noise = r'<style>.*?</style>|<a class=hint.*?</a>|<div[^>]*class=hint[^>]*>| data-cloze="[^"]*"|\s+'
    return re.sub(noise, "", side, flags=re.DOTALL)


def test_anki_takes_the_package_as_it_was_built(anki_col: Any, tmp_path: Path) -> None:
    cards, before = example_cards(), schema(anki_col)
    notes = packed(cards)
    log = bring_in(anki_col, tmp_path, notes)
    assert len(log.new) == 18 and anki_col.card_count() == 19
    assert schema(anki_col) == before  # no full sync for a new note type
    there = by_number(anki_col)
    for card, note in zip(cards, notes, strict=True):
        made = design.NOTE_TYPES[card.kind]
        assert there[card.id].fields == [note.fields.get(name, "") for name in made.fields]
        assert there[card.id].note_type()["id"] == made.id
    order = [anki_col.get_note(nid)["ID"] for nid in anki_col.db.list("select nid from cards order by due")]
    assert list(dict.fromkeys(order)) == [card.id for card in cards]  # new cards come in the order of the file
    assert (Path(anki_col.media.dir()) / "curve-a.png").read_bytes() == PICTURES["curve-a.png"].read_bytes()


def test_the_preview_renders_a_card_the_way_anki_does(anki_col: Any, tmp_path: Path) -> None:
    cards = example_cards()
    notes = packed(cards)
    bring_in(anki_col, tmp_path, notes)
    there = by_number(anki_col)
    for card, note in zip(cards, notes, strict=True):
        shape = preview.Shape.of_design(design.NOTE_TYPES[card.kind])
        for anki_card in there[card.id].cards():
            theirs = anki_card.render_output()
            front, back = preview.render(shape, note.fields, anki_card.ord + 1)
            assert (shown(front), shown(back)) == (shown(theirs.question_text), shown(theirs.answer_text)), card.id


def test_a_later_package_changes_the_text_and_keeps_the_progress(anki_col: Any, tmp_path: Path) -> None:
    cards = example_cards()
    bring_in(anki_col, tmp_path, packed(cards))
    anki_col.decks.set_current(anki_col.decks.id("Examples"))
    for _ in range(8):
        card = anki_col.sched.getCard()
        card.start_timer()
        anki_col.sched.answerCard(card, 4)
    learned, before = progress(anki_col), schema(anki_col)
    assert sum(reps for cards_of in learned.values() for _, _, _, reps, _ in cards_of) == 8

    changed = copy.deepcopy(cards)
    changed[0].fields["Back"] = "**Changed.**"
    log = bring_in(anki_col, tmp_path, packed(changed))
    assert len(log.new) == 0 and by_number(anki_col)["01-01"]["Back"] == "<b>Changed.</b>"
    assert progress(anki_col) == learned and schema(anki_col) == before
    assert anki_col.note_count() == 18


def test_a_package_does_not_take_back_what_the_user_styled(anki_col: Any, tmp_path: Path) -> None:
    notes = packed(example_cards())
    bring_in(anki_col, tmp_path, notes)
    basic = anki_col.models.by_name("Basic (Explain)")
    assert basic["css"] == design.styling()
    basic["css"] += "\n.card { font-size: 30px; }\n"
    anki_col.models.update_dict(basic)
    bring_in(anki_col, tmp_path, notes, css=design.styling("Why?"))
    assert anki_col.models.by_name("Basic (Explain)")["css"].endswith(".card { font-size: 30px; }\n")
    # the note type the user left alone is as old as the package's: Anki keeps its own there too
    assert "Why?" not in anki_col.models.by_name("Cloze (Explain)")["css"]
