"""Card numbers: a small grey "#37" on a note, so the user can say "card 37 is too vague".

Numbering is switched on per series, a top-level deck with its subdecks. The number is HTML at the end of a field.
Claude never writes it: the server adds it to new notes, keeps it through edits and hides it from what Claude reads.
The collection is the truth. The counter file only remembers the highest number handed out, so that the number of
a deleted note does not come back.
"""

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from itertools import count as count_from
from pathlib import Path
from typing import Any

from anki_mcp.anki import AnkiClient, NoteType, deck_query, search_term
from anki_mcp.files import locked, write_atomic
from anki_mcp.text import as_stored, count, strip_html, truncate

CLASS = "kartennr"
# Typing after the number in Anki's editor puts the text into the div, and the editor may wrap the number in
# tags or add a <br>. Group 2 is what follows the number inside the div.
_MARKER = re.compile(
    rf"""<div\b[^>]*\bclass=["']{CLASS}["'][^>]*>(?:\s|<[^>]+>)*#(\d+)(.*?)</div>""", re.IGNORECASE | re.DOTALL
)
OFF = -1  # stored for a series whose numbers the user took off: off, and no hints to switch it on


class Counters:
    """The series that are numbered, by deck id, each with the highest number handed out."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = asyncio.Lock()

    def _read(self) -> dict[str, int]:
        try:
            counters = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # damaged: the cards have their numbers, and hints() says what to do
            return {}
        return counters if isinstance(counters, dict) else {}

    def all(self) -> dict[str, int]:
        """The numbered series."""
        return {deck_id: highest for deck_id, highest in self._read().items() if highest >= 0}

    def get(self, deck_id: int) -> int | None:
        """The highest number of a numbered series, None for any other deck."""
        return self.all().get(str(deck_id))

    def state(self, deck_id: int) -> int | None:
        """What is stored for the deck, to put it back with set(): the highest number, OFF or None."""
        return self._read().get(str(deck_id))

    def declined(self, deck_id: int) -> bool:
        return self.state(deck_id) == OFF

    def set(self, deck_id: int, highest: int | None) -> None:
        """None forgets the deck, OFF remembers that the user wants no numbers there."""
        counters = self._read()
        if highest is None:
            counters.pop(str(deck_id), None)
        else:
            counters[str(deck_id)] = highest
        write_atomic(self._path, json.dumps(counters))

    @asynccontextmanager
    async def lock(self) -> AsyncGenerator[None, None]:
        """Held while numbers are handed out. Every Claude session runs its own server, hence the file lock."""
        async with self._lock, locked(self._path.with_suffix(".lock")):
            yield


def series_of(deck: str) -> str:
    return deck.split("::", 1)[0]


def marker(number: int) -> str:
    return f'<div class="{CLASS}" style="text-align:right;font-size:11px;opacity:.4">#{number}</div>'


def _typed_after(m: re.Match[str]) -> str:
    """Text the user typed into the number's div, with its markup. Empty for an untouched number."""
    return m[2] if strip_html(m[2]) else ""


def strip(value: str) -> str:
    """A field without its number. Text typed into the number's div stays."""
    return _MARKER.sub(_typed_after, value)


def intact(value: str) -> bool:
    """Whether every number in the field is still a div of its own."""
    return not any(_typed_after(m) for m in _MARKER.finditer(value))


def number_in(value: str) -> int | None:
    match = _MARKER.search(value)
    return int(match[1]) if match else None


def in_order(info: dict[str, Any]) -> list[tuple[str, str]]:
    """The fields of a note (as notesInfo returns it) in the note type's order, without the number."""
    fields = sorted(info["fields"].items(), key=lambda item: item[1]["order"])
    return [(name, strip(field["value"])) for name, field in fields]


def shown(info: dict[str, Any]) -> list[tuple[str, str]]:
    """The fields that say something, as one line of plain text each. The masks of a picture are only numbers."""
    texts = [(name, strip_html(value, names=True)) for name, value in in_order(info)]
    return [(name, text) for name, text in texts if text and text != "[masks]"]


def title(info: dict[str, Any]) -> str:
    """What names a note in a list: its first field, or for a picture with masks the picture and its header."""
    texts = [text for _, text in shown(info)]
    masked = "[masks]" in {strip_html(value) for _, value in in_order(info)[:1]}
    return truncate(" ".join(texts[: 2 if masked else 1]) or str(info["noteId"]), 80)


def find(info: dict[str, Any]) -> tuple[str, int] | None:
    """The field of a note (as notesInfo returns it) that holds its number, and the number."""
    for name, field in info["fields"].items():
        if (number := number_in(field["value"])) is not None:
            return name, number
    return None


def taken_back(before: str, after: str, current: str) -> tuple[str, bool]:
    """What a field becomes when a batch that changed it from 'before' to 'after' is undone, and whether that would
    lose text somebody wrote since.

    The number counts apart from the text: undoing number_cards takes the number off a text that was edited since
    without touching the text. A number the note got since stays, it may stand in another series now.
    """
    before, after, current = as_stored(before), as_stored(after), as_stored(current)
    if current in (before, after):
        return before, False
    old, new, now = strip(before), strip(after), strip(current)
    text = now if old == new else old  # the batch changed only the number, or also the text
    number = number_in(before) if number_in(current) == number_in(after) else number_in(current)
    return text + (marker(number) if number is not None else ""), now not in (text, new)


def _field_for(nt: NoteType, values: dict[str, str]) -> str | None:
    """The field a new number goes into: one the front of the card shows.

    Never a field with "hidden" in its name: add-ons like Image Occlusion Enhanced keep ids there ("ID (hidden)").
    """
    if nt.designed:  # the plugin's note types show the field ID in a corner of the card
        return None if strip_html(values.get("ID", "")) else "ID"  # a card from a file brings its own number
    if nt.kind == "io":
        name = (nt.io_fields or {}).get("header")
    elif nt.kind == "cloze":
        name = next((f for f in nt.fields if "{{c" in values.get(f, "")), None)
    else:
        # The first field the front template shows; the first field if the templates are unknown.
        name = next((f for f in nt.front if "hidden" not in f.lower()), nt.fields[0])
    return None if name is None or "hidden" in name.lower() else name


async def notes(anki: AnkiClient, query: str) -> list[dict[str, Any]]:
    ids = await anki.invoke("findNotes", query=query)
    return [info for info in await anki.invoke("notesInfo", notes=ids) if info] if ids else []


def numbered_query(series: str) -> str:
    """Anki search for the notes of a series that have a number."""
    return f"{deck_query(series)} {CLASS}"


def _highest(infos: list[dict[str, Any]]) -> int:
    return max((found[1] for info in infos if (found := find(info))), default=0)


async def allocate(
    anki: AnkiClient, counters: Counters, new: list[tuple[str, NoteType, dict[str, str]]]
) -> list[tuple[int, int] | None]:
    """Give new notes (deck, note type, fields) of numbered series their numbers, writing them into the fields.

    Returns (series deck id, number) per note, None where it gets none. Call it under counters.lock() and
    counters.set() what was really added.
    """
    ids: dict[str, int] = await anki.invoke("deckNamesAndIds")
    numbered = counters.all()
    highest: dict[str, int] = {}
    given: list[tuple[int, int] | None] = []
    for deck, nt, fields in new:
        series = series_of(deck)
        stored = numbered.get(str(ids[series])) if series in ids else None
        name = _field_for(nt, fields)
        if stored is None or name is None:
            given.append(None)
            continue
        if series not in highest:
            highest[series] = max(stored, _highest(await notes(anki, numbered_query(series))))
        highest[series] += 1
        fields[name] = fields.get(name, "") + marker(highest[series])
        given.append((ids[series], highest[series]))
    return given


async def hints(anki: AnkiClient, counters: Counters, decks: list[str]) -> list[str]:
    """What number_cards could still do for the series of these decks. Silent for users without card numbers."""
    ids: dict[str, int] = await anki.invoke("deckNamesAndIds")
    lines = []
    for series in sorted({series_of(deck) for deck in decks} & set(ids)):
        numbered = len(await anki.invoke("findNotes", query=numbered_query(series)))
        on = counters.get(ids[series]) is not None
        if on:
            missing = len(await anki.invoke("findNotes", query=deck_query(series))) - numbered
            if missing:
                have = "has" if missing == 1 else "have"
                lines.append(f"{count(missing, 'note')} in '{series}' {have} no card number; number_cards adds them.")
        elif numbered:
            lines.append(f"'{series}' has card numbers, but numbering is off here; number_cards switches it on.")
        elif counters.all() and not counters.declined(ids[series]):
            lines.append(f"'{series}' has no card numbers, other decks do. number_cards switches them on: ask first.")
    return lines


async def copies(anki: AnkiClient, new: list[tuple[NoteType, dict[str, str]]]) -> list[bool]:
    """Which of these new notes repeat the first field of a numbered note of their type. Anki's duplicate check
    compares the field including the number, so it misses them."""
    taken: dict[str, set[str]] = {}
    for nt, _ in new:
        if nt.name not in taken:
            infos = await notes(anki, f"{search_term('note', nt.name)} {CLASS}")
            taken[nt.name] = {strip_html(strip(info["fields"][nt.fields[0]]["value"]), names=True) for info in infos}
    return [strip_html(fields.get(nt.fields[0], ""), names=True) in taken[nt.name] for nt, fields in new]


def plan(
    ordered: list[dict[str, Any]], note_types: dict[str, NoteType], highest: int
) -> tuple[dict[int, dict[str, str]], int, list[int]]:
    """What numbers a series needs: notes without one get the next, in the given order. Of notes sharing a number
    the oldest keeps it. Existing numbers never move; one with text typed into its div is written anew after
    that text.

    Returns the changed fields per note id, the highest number before them and the notes no field of which can hold
    one.
    """
    found = {info["noteId"]: find(info) for info in ordered}
    keeper: dict[int, int] = {}
    for nid in sorted(found):
        if current := found[nid]:
            keeper.setdefault(current[1], nid)
    highest = max(highest, _highest(ordered))
    following = count_from(highest + 1)
    changes: dict[int, dict[str, str]] = {}
    skipped: list[int] = []
    for info in ordered:
        nid, current = info["noteId"], found[info["noteId"]]
        values = {name: field["value"] for name, field in info["fields"].items()}
        if current and keeper[current[1]] == nid:
            if not intact(values[current[0]]):
                changes[nid] = {current[0]: strip(values[current[0]]) + marker(current[1])}
            continue
        name = current[0] if current else _field_for(note_types[info["modelName"]], values)
        if name is None:
            skipped.append(nid)
            continue
        changes[nid] = {name: strip(values[name]) + marker(next(following))}
    return changes, highest, skipped
