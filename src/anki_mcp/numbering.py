"""Card numbers: a small grey "#37" on a note, so the user can say "card 37 is too vague".

Numbering is switched on per series, a top-level deck with its subdecks. The number is HTML at the end of a field.
Claude never writes it: the server adds it to new notes, keeps it through edits and hides it from what Claude reads.
The collection is the truth. The counter file only remembers the highest number handed out, so that the number of
a deleted note does not come back.
"""

import asyncio
import fcntl
import json
import os
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from anki_mcp.anki import AnkiClient, NoteType, deck_query
from anki_mcp.text import strip_html

CLASS = "kartennr"
_MARKER = re.compile(rf'<div\b[^>]*\bclass="{CLASS}"[^>]*>\s*#(\d+)\s*</div>', re.IGNORECASE)


class Counters:
    """The series that are numbered, by deck id, each with the highest number handed out."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = asyncio.Lock()

    def all(self) -> dict[str, int]:
        return json.loads(self._path.read_text(encoding="utf-8")) if self._path.exists() else {}

    def get(self, deck_id: int) -> int | None:
        return self.all().get(str(deck_id))

    def set(self, deck_id: int, highest: int | None) -> None:
        """None switches the series off."""
        counters = self.all()
        if highest is None:
            counters.pop(str(deck_id), None)
        else:
            counters[str(deck_id)] = highest
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(counters), encoding="utf-8")
        os.replace(tmp, self._path)

    @asynccontextmanager
    async def lock(self) -> AsyncGenerator[None, None]:
        """Held while numbers are handed out. Every Claude session runs its own server, hence the file lock."""
        async with self._lock:
            with self._path.with_suffix(".lock").open("w") as file:
                await asyncio.to_thread(fcntl.flock, file, fcntl.LOCK_EX)
                yield


def series_of(deck: str) -> str:
    return deck.split("::", 1)[0]


def marker(number: int) -> str:
    return f'<div class="{CLASS}" style="text-align:right;font-size:11px;opacity:.4">#{number}</div>'


def strip(value: str) -> str:
    """A field without its number."""
    return _MARKER.sub("", value)


def find(info: dict[str, Any]) -> tuple[str, int] | None:
    """The field of a note (as notesInfo returns it) that holds its number, and the number."""
    for name, field in info["fields"].items():
        if match := _MARKER.search(field["value"]):
            return name, int(match[1])
    return None


def _field_for(nt: NoteType, values: dict[str, str]) -> str | None:
    """The field a new number goes into: one the front of the card shows."""
    if nt.kind == "io":
        name = (nt.io_fields or {}).get("header")
    elif nt.kind == "cloze":
        name = next((f for f in nt.fields if "{{c" in values.get(f, "")), None)
    else:
        name = nt.fields[0]
    return None if name is None or "hidden" in name.lower() else name


async def notes(anki: AnkiClient, query: str) -> list[dict[str, Any]]:
    ids = await anki.invoke("findNotes", query=query)
    return [info for info in await anki.invoke("notesInfo", notes=ids) if info] if ids else []


def _numbered(series: str) -> str:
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
    highest: dict[str, int] = {}
    given: list[tuple[int, int] | None] = []
    for deck, nt, fields in new:
        series = series_of(deck)
        stored = counters.get(ids[series]) if series in ids else None
        name = _field_for(nt, fields)
        if stored is None or name is None:
            given.append(None)
            continue
        if series not in highest:
            highest[series] = max(stored, _highest(await notes(anki, _numbered(series))))
        highest[series] += 1
        fields[name] = fields.get(name, "") + marker(highest[series])
        given.append((ids[series], highest[series]))
    return given


async def hints(anki: AnkiClient, counters: Counters, decks: list[str]) -> list[str]:
    """What number_cards could still do for the series of these decks. Silent for users without card numbers."""
    ids: dict[str, int] = await anki.invoke("deckNamesAndIds")
    lines = []
    for series in sorted({series_of(deck) for deck in decks} & set(ids)):
        numbered = len(await anki.invoke("findNotes", query=_numbered(series)))
        on = counters.get(ids[series]) is not None
        if on:
            missing = len(await anki.invoke("findNotes", query=deck_query(series))) - numbered
            if missing:
                lines.append(f"{missing} notes in '{series}' have no card number; number_cards adds them.")
        elif numbered:
            lines.append(f"'{series}' has card numbers, but numbering is off here; number_cards switches it on.")
        elif counters.all():
            lines.append(f"'{series}' has no card numbers, other decks do. number_cards switches them on: ask first.")
    return lines


async def copies(anki: AnkiClient, new: list[tuple[NoteType, dict[str, str]]]) -> list[bool]:
    """Which of these new notes repeat the first field of a numbered note of their type. Anki's duplicate check
    compares the field including the number, so it misses them."""
    taken: dict[str, set[str]] = {}
    for nt, _ in new:
        if nt.name not in taken:
            infos = await notes(anki, f'"note:{nt.name}" {CLASS}')
            taken[nt.name] = {strip_html(strip(info["fields"][nt.fields[0]]["value"])) for info in infos}
    return [strip_html(fields.get(nt.fields[0], "")) in taken[nt.name] for nt, fields in new]


def plan(
    ordered: list[dict[str, Any]], note_types: dict[str, NoteType], highest: int
) -> tuple[dict[int, dict[str, str]], int, list[int]]:
    """What numbers a series needs: notes without one get the next, in the given order. Of notes sharing a number
    the oldest keeps it. Existing numbers never move.

    Returns the changed fields per note id, the highest number and the notes no field of which can hold one.
    """
    found = {info["noteId"]: find(info) for info in ordered}
    keeper: dict[int, int] = {}
    for nid in sorted(found):
        if current := found[nid]:
            keeper.setdefault(current[1], nid)
    highest = max(highest, _highest(ordered))
    changes: dict[int, dict[str, str]] = {}
    skipped: list[int] = []
    for info in ordered:
        nid, current = info["noteId"], found[info["noteId"]]
        if current and keeper[current[1]] == nid:
            continue
        values = {name: field["value"] for name, field in info["fields"].items()}
        name = current[0] if current else _field_for(note_types[info["modelName"]], values)
        if name is None:
            skipped.append(nid)
            continue
        highest += 1
        changes[nid] = {name: strip(values[name]) + marker(highest)}
    return changes, highest, skipped
