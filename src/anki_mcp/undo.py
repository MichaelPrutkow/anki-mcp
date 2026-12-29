"""The undo tool. It takes back what the journal says a batch did, as far as that is still there to take back."""

import json
import re
from collections.abc import Awaitable, Callable, Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from anki_mcp import numbering
from anki_mcp.anki import AnkiError, deck_query, search_term
from anki_mcp.collection import (
    MATH_CSS_BLOCK,
    MAX_SHOWN,
    Planned,
    change_fields,
    home_decks,
    numbers_apart,
    numbers_of,
    remove_notes,
    tag_calls,
    updated,
    write_fields,
)
from anki_mcp.look import RESTYLE_BLOCK
from anki_mcp.server import BATCH_PREFIX, OVERWRITES, App, Ctx, app, confirm, tool
from anki_mcp.text import as_stored, count, strip_html, truncate

BATCH_ID = re.compile(r"[0-9a-f]{8}")
EDIT_SLACK = 60  # seconds between adding a note and a change that counts as the user's edit
MAX_LISTED = 20
REST = 0  # among the notes of a batch: whatever else it did, like switching numbers on or styling


class History:
    """The journal, put together for undo."""

    def __init__(self, entries: list[dict[str, Any]]):
        self.batches: dict[str, list[dict[str, Any]]] = {}  # batch id -> its entries, oldest first
        self.redo: dict[str, list[str]] = {}  # batch id -> the batches that bring back what its undos took
        self._left: dict[str, set[int]] = {}
        self._notes: dict[int, int] = {}
        self._cards: dict[int, int] = {}
        self.added: set[int] = set()  # every note the plugin knows it added
        self.untold: set[str] = set()  # tags of notes that are in Anki again, under ids the journal does not have
        for entry in entries:
            if entry["kind"] == "undo":
                if "new_notes" not in entry:  # the undo of a deletion did not name them before version 3.6
                    brought_back = self.batches.get(entry["undo_of"], [{}])[-1].get("deleted", [])
                    self.untold |= {tag for note in brought_back for tag in note["tags"]}
                self._notes |= dict(entry.get("new_notes", []))
                self._cards |= dict(entry.get("new_cards", []))
                self._take_back(entry)
            elif batch_id := entry.get("batch_id"):
                if (switched := entry.get("numbering")) and "on" not in switched:  # nor did number_cards say this
                    switched["on"] = any(numbers_of(update["after"]) for update in entry["updated"])
                    entry["by"] = "number_cards"
                self.batches.setdefault(batch_id, []).append(entry)
                notes = {_id(note) for key in ("created", "updated", "deleted") for note in entry.get(key, [])}
                self._left[batch_id] = self.left(batch_id) | notes
                self.added |= {_id(note) for note in entry.get("created", [])}
        self.added |= set(self._notes.values())

    def left(self, batch_id: str) -> set[int]:
        """The notes of a batch that undo has not taken back, by the ids they have now, and REST. Empty: undone."""
        return {self.note(nid) for nid in self._left.get(batch_id, {REST})}

    def notes_left(self, batch_id: str, notes: Iterable[int]) -> list[int]:
        """Those of the notes that undo has not taken back, by the ids they have now."""
        left = self.left(batch_id)
        return [nid for nid in map(self.note, notes) if REST in left or nid in left]

    def cards_left(self, batch_id: str, cards: Iterable[int]) -> list[int]:
        """The same for cards."""
        left = {self.card(card) for card in self._left.get(batch_id, {REST})}
        return [card for card in map(self.card, cards) if REST in left or card in left]

    def _take_back(self, undo: dict[str, Any]) -> None:
        batch_id = undo["undo_of"]
        left = {*undo.get("kept", []), *undo.get("failed", [])}
        done = self.left(batch_id) - {self.note(nid) for nid in left}
        self._left[batch_id] = left
        self.redo.setdefault(batch_id, [])
        if redo := undo.get("as"):
            self.redo[batch_id].append(redo)
            self._left[redo] = self.left(redo) | done  # with the notes that were as before already
        # An undo of an undo: the batch before it did all this again. And one of that takes it back again, and so on.
        again = True
        while batch_id := self.batches.get(batch_id, [{}])[-1].get("undo_of", ""):
            self._left[batch_id] = self.left(batch_id) | done if again else self.left(batch_id) - done
            again = not again

    def note(self, nid: int) -> int:
        """The id a note has now: undo adds a deleted note back under a new one, which is always higher."""
        while (new := self._notes.get(nid, 0)) > nid:
            nid = new
        return nid

    def card(self, card: int) -> int:
        while (new := self._cards.get(card, 0)) > card:
            card = new
        return card

    def written(self) -> dict[int, dict[str, set[str]]]:
        """Note id -> field -> the texts the plugin gave it. Notes from before 3.6 are missing: the journal had only
        their ids."""
        texts: dict[int, dict[str, set[str]]] = {}
        for entry in (entry for batch in self.batches.values() for entry in batch):
            if "undo_of" in entry:  # brought back an older text, which may have been the user's
                continue
            for note in entry.get("created", []):
                if isinstance(note, dict):
                    texts[self.note(note["note_id"])] = {
                        name: {as_stored(numbering.strip(value))} for name, value in note["fields"].items()
                    }
            for update in entry.get("updated", []):
                if (known := texts.get(self.note(update["note_id"]))) is None:
                    continue
                for name, value in update["after"].items():
                    before, after = (as_stored(numbering.strip(text)) for text in (update["before"][name], value))
                    if before != after:  # where only the number changed, the text may be the user's
                        known.setdefault(name, {""}).add(after)
        return texts


@dataclass
class Outcome:
    message: str = ""
    kept: list[int] = field(default_factory=list)  # notes left alone, which force takes too
    failed: list[int] = field(default_factory=list)  # notes Anki did not take: another call of undo tries them again
    problems: list[str] = field(default_factory=list)  # what went wrong with those
    record: dict[str, Any] = field(default_factory=dict)  # what else the journal needs to know
    nothing: bool = False  # nothing was there to take back. The undo of a later batch may bring it back
    then: list[Callable[[], Awaitable[str]]] = field(default_factory=list)  # to do afterwards, and to tell about


def _id(note: dict[str, Any] | int) -> int:
    """Before version 3.6 the journal listed only the ids of added notes."""
    return note if isinstance(note, int) else note["note_id"]


def _nothing_there(batch_id: str, history: History) -> ToolError:
    left = history.left(batch_id)
    if REST in left:  # never undone, or done again since
        return ToolError(
            f"None of the notes of batch {batch_id} is in Anki, so nothing was undone. Either they were deleted, or "
            "another profile is open in Anki."
        )
    but = ", except notes that are not in Anki now" if left else ""
    redo = [f'undo("{redo}")' for redo in history.redo[batch_id] if history.left(redo)]
    again = f" {' and '.join(redo)} {'takes' if len(redo) == 1 else 'take'} that back." if redo else ""
    return ToolError(f"Batch {batch_id} was already undone{but}.{again}")


async def _empty_decks(a: App, decks: set[str]) -> str:
    """Names the decks that have no card any more: only the user can delete a deck."""
    ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    names = sorted(name for name in decks if ids.get(name, 1) != 1)  # 1 is the default deck, which always stays
    found = await a.anki.multi([("findCards", {"query": deck_query(name)}) for name in names]) if names else []
    empty = [f"'{name}'" for name, cards in zip(names, found, strict=True) if cards == []]
    if not empty:
        return ""
    are, them = ("is", "it") if len(empty) == 1 else ("are", "them")
    return f" {', '.join(empty)} {are} empty now, the user can delete {them} in Anki."


async def _undo_commit(ctx: Ctx, batch_id: str, history: History, force: bool) -> Outcome:
    """Delete the notes of a commit, except those the user studied or edited since (unless forced)."""
    a = app(ctx)
    batch = history.batches.get(batch_id, [])
    tag = BATCH_PREFIX + batch_id
    tagged: list[int] = await a.anki.invoke("findNotes", query=f"tag:{tag}")
    if not tagged and not batch and batch_id not in history.redo:
        raise ToolError(f"There is no batch '{batch_id}'. Without a batch id, undo lists the latest ones.")
    ids = [history.note(_id(note)) for entry in batch for note in entry.get("created", [])]
    copies: list[int] = []
    known = any("created" in entry for entry in batch) and batch[-1].get("complete", True)
    if known and tag not in history.untold:
        copies = sorted(set(tagged) - set(ids))  # a copy made in Anki has the tag of the original
    else:  # nobody knows which notes Anki added before its answer got lost, or an undo of an older version
        ids += tagged
    ids = list(dict.fromkeys(ids))
    infos = [info for info in await a.anki.invoke("notesInfo", notes=ids) if info] if ids else []
    if not infos:
        raise _nothing_there(batch_id, history)
    there = ",".join(str(info["noteId"]) for info in infos)
    written = history.written()
    kept = {*await a.anki.invoke("findNotes", query=f"nid:{there} -is:new")}  # what the user studied or edited
    kept |= {info["noteId"] for info in infos if _edited(info, written.get(info["noteId"]))}
    if force and kept:
        await confirm(
            ctx,
            "undo-delete",
            f"Delete {count(len(kept), 'note')} you studied or edited since batch {batch_id} was added? Their review "
            "history is lost for good; undo brings back only the content.",
            about=str(sorted(kept)),
        )
        kept = set()
    outcome = Outcome(f"Undid batch {batch_id}: deleted 0 notes.", kept=sorted(kept))
    if delete := [info for info in infos if info["noteId"] not in kept]:
        removed = await remove_notes(a, delete, undo_of=batch_id)
        gone = len(delete) - len(removed.left)
        them = "it" if gone == 1 else "them"
        outcome.record["as"] = removed.batch_id
        outcome.message = f"Undid batch {batch_id}: deleted {count(gone, 'note')}."
        outcome.message += f' undo("{removed.batch_id}") adds {them} back, without the review history.'
        outcome.failed = removed.left
        outcome.problems = [f"{nid}: not deleted ({removed.reason})" for nid in removed.left]
        outcome.then.append(partial(_empty_decks, a, removed.decks))
    if kept:
        outcome.message += (
            f" Left alone because they were studied or changed since: {sorted(kept)}. undo with force=true deletes "
            "them too, review history included: ask the user first."
        )
    if copies:
        outcome.message += (
            f" Left alone because this batch did not add them, though they carry its tag (copies made in Anki?): "
            f"{copies}."
        )
    return outcome


def _edited(info: dict[str, Any], written: dict[str, set[str]] | None) -> bool:
    """Whether a note has a text that did not come from this plugin."""
    if written is None:
        # A note id is the time the note was added, in milliseconds; mod is the time of its last change, in seconds.
        return info["mod"] > info["noteId"] // 1000 + EDIT_SLACK
    return any(as_stored(text) not in written.get(name, {""}) for name, text in numbering.in_order(info))


async def _decks_now(a: App, entry: dict[str, Any]) -> tuple[dict[str, str], set[str]]:
    """The decks of a batch: the name each had then -> its name now (renamed or moved since). And all decks."""
    ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    by_id = {deck_id: name for name, deck_id in ids.items()}
    then: dict[str, int] = entry.get("deck_ids", {})
    return {old: by_id.get(deck_id, old) for old, deck_id in then.items()}, set(ids)


def _named_now(decks: dict[str, str], name: str) -> str:
    return decks.get(name, name)


def _content(note_type: str, fields: dict[str, str]) -> tuple[Any, ...]:
    return note_type, *sorted(fields.items())


async def _undo_delete(a: App, batch_id: str, entry: dict[str, Any], history: History) -> Outcome:
    """Add deleted notes back as new notes: same fields, tags, decks and suspension, but no review history."""
    if profile := entry.get("profile"):  # unlike other changes, this one could be undone in the wrong collection
        active = await a.anki.invoke("getActiveProfile")
        if active != profile and profile in await a.anki.invoke("getProfiles"):  # not just renamed
            raise ToolError(
                f"Batch {batch_id} deleted these notes in the Anki profile '{profile}', but '{active}' is open, so "
                "nothing was added back. Ask the user to switch the profile, then call this again."
            )
    left = history.left(batch_id)
    notes = [note for note in entry["deleted"] if history.note(note["note_id"]) in left]
    # Notes still there, because Anki never deleted them or an undo whose answer got lost added them back already.
    # Every note of the plugin has the tag of the batch that added it, so they are quick to find.
    tags = {tag for note in notes for tag in note["tags"] if tag.startswith(BATCH_PREFIX)}
    ids = ",".join(str(history.note(note["note_id"])) for note in notes)
    terms = ["nid:" + ids, *(search_term("tag", tag) for tag in tags)]
    there = {info["noteId"]: info for info in await numbering.notes(a.anki, " OR ".join(terms))}
    unknown = {  # content -> note, for the notes such an undo added: the journal does not know them
        _content(info["modelName"], {name: f["value"] for name, f in info["fields"].items()}): nid
        for nid, info in there.items()
        if nid not in history.added
    }
    types = {nt.name: nt for nt in await a.note_types.all(fresh=True)}
    decks, existing = await _decks_now(a, entry)
    now: dict[int, int] = {}  # id of a deleted note -> of the note it is now
    gone: list[dict[str, Any]] = []
    failed: list[tuple[dict[str, Any], str]] = []
    for note in notes:
        nid, nt = note["note_id"], types.get(note["note_type"])
        if (known := history.note(nid)) in there:
            now[nid] = known
        elif found := unknown.pop(_content(note["note_type"], note["fields"]), None):
            now[nid] = found
        elif nt is None:
            failed.append((note, f"there is no note type '{note['note_type']}' any more"))
        elif lost := [name for name, value in note["fields"].items() if value and name not in nt.fields]:
            failed.append((note, f"{nt.name} has no field {', '.join(lost)} any more, only {', '.join(nt.fields)}"))
        else:
            gone.append(note)
    already = len(now)

    home = {note["note_id"]: _named_now(decks, note["deck"]) for note in notes}
    calls: list[tuple[str, dict[str, Any]]] = [
        ("createDeck", {"deck": deck}) for deck in sorted({home[note["note_id"]] for note in gone} - existing)
    ]
    for note in gone:
        new = {"deckName": home[note["note_id"]], "modelName": note["note_type"], "fields": note["fields"]}
        calls.append(("addNote", {"note": {**new, "tags": note["tags"], "options": {"allowDuplicate": True}}}))
    results = (await a.anki.multi(calls))[-len(gone) :] if gone else []
    for note, result in zip(gone, results, strict=True):
        if isinstance(result, int):
            now[note["note_id"]] = result
        else:
            failed.append((note, str(result).removeprefix("addNote: ")))

    back = [note for note in notes if now.get(note["note_id"], 0) not in (0, history.note(note["note_id"]))]
    cards = await _restore_cards(a, [(note, now[note["note_id"]], home[note["note_id"]]) for note in back], decks)
    added = count(len(now) - already, "deleted note")
    message = f"Undid batch {batch_id}: added {added} back, without review history."
    if already:
        message += f" {count(already, 'note')} of the batch {'is' if already == 1 else 'are'} in Anki already."
    problems = []
    for note, reason in failed[:MAX_SHOWN]:
        content = [f"  {name}: {value}" for name, value in note["fields"].items() if value]
        problems.append("\n".join([f"{note['note_id']}: {reason}. Its fields:", *content]))
    if len(failed) > MAX_SHOWN:
        problems.append(f"and {len(failed) - MAX_SHOWN} more")
    record = {"new_notes": [(old, new) for old, new in now.items() if old != new], "new_cards": cards}
    failures = [note["note_id"] for note, _ in failed]
    outcome = Outcome(message, failed=failures, problems=problems, record=record)
    if back:
        places = {deck for note in back for deck in (note["deck"], *(card["deck"] for card in note.get("cards", [])))}
        arrived = f"nid:{','.join(str(now[note['note_id']]) for note in back)}"
        outcome.then.append(partial(numbers_apart, a, [_named_now(decks, deck) for deck in places], arrived))
    return outcome


async def _restore_cards(
    a: App, notes: list[tuple[dict[str, Any], int, str]], decks: dict[str, str]
) -> list[tuple[int, int]]:
    """Suspend the cards of notes (as deleted, new id, deck) that were added back and put them into their decks, as
    they were. Returns the ids of the old and new cards."""
    infos = await a.anki.invoke("notesInfo", notes=[nid for _, nid, _ in notes]) if notes else []
    pairs: list[tuple[int, int]] = []
    suspend: list[int] = []
    move: dict[str, list[int]] = {}
    for (note, _, deck), info in zip(notes, infos, strict=True):
        before, after = note.get("cards", []), info.get("cards", [])
        if len(before) != len(after):  # the note type makes other cards now, so nobody knows which is which
            suspend += after if before and all(card["suspended"] for card in before) else []
            continue
        for old, new in zip(before, after, strict=True):
            pairs.append((old["id"], new))
            if old["suspended"]:
                suspend.append(new)
            if (own := _named_now(decks, old["deck"])) != deck:
                move.setdefault(own, []).append(new)
    calls: list[tuple[str, dict[str, Any]]] = [("changeDeck", {"cards": c, "deck": deck}) for deck, c in move.items()]
    if suspend:
        calls.append(("suspend", {"cards": suspend}))
    results = await a.anki.multi(calls) if calls else []
    if errors := [str(result) for result in results if isinstance(result, AnkiError)]:
        raise ToolError(
            f"The notes are back, but not every card is suspended or in its deck as before: {'; '.join(errors)}. Call "
            "undo again."
        )
    return pairs


async def _undo_update(ctx: Ctx, batch_id: str, entry: dict[str, Any], history: History, force: bool) -> Outcome:
    a = app(ctx)
    left = history.left(batch_id)
    updates = [update for update in entry["updated"] if history.note(update["note_id"]) in left]
    infos = await a.anki.invoke("notesInfo", notes=[history.note(update["note_id"]) for update in updates])
    if updates and not any(infos):
        raise _nothing_there(batch_id, history)
    there = [(update, info) for update, info in zip(updates, infos, strict=True) if info]
    switched = entry.get("numbering") if REST in left else None  # number_cards switched a series on or off
    before = a.numbering.state(switched["deck_id"]) if switched else None
    outcome = await _restore_fields(ctx, batch_id, there, force, switched)
    if gone := [update["note_id"] for update, info in zip(updates, infos, strict=True) if not info]:
        outcome.message += f" {count(len(gone), 'note')} no longer in Anki."
        outcome.failed += gone  # the undo of a deletion may bring them back
    if switched and before == a.numbering.state(switched["deck_id"]):
        switched = None
    if not (switched or outcome.record or outcome.kept or outcome.failed):
        message = f"Nothing of batch {batch_id} is left to undo: its notes are as they were before it."
        return Outcome(message, nothing=True)
    if switched and switched["on"]:
        outcome.then.append(partial(_still_numbered, a, switched["deck_id"]))
    elif switched or any(numbers_of(update["before"]) for update, _ in there):
        outcome.then.append(partial(_numbers_back, a, there, switched["deck_id"] if switched else 0))
    return outcome


async def _still_numbered(a: App, deck_id: int) -> str:
    """After the numbers of a series were switched off again: names the notes that got theirs in another way."""
    decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    deck = next((name for name, known in decks.items() if known == deck_id), None)
    left = len(await a.anki.invoke("findNotes", query=numbering.numbered_query(deck))) if deck else 0
    if not left:
        return ""
    keep = "keeps its number" if left == 1 else "keep their numbers"
    return (
        f" New cards of '{deck}' get no number any more, but {count(left, 'note')} {keep}: number_cards with "
        "remove=true takes the numbers off."
    )


async def _numbers_back(a: App, there: list[tuple[dict[str, Any], dict[str, Any]]], deck_id: int) -> str:
    """After notes (what the batch did to each, and what Anki had before the undo) got their numbers back: another card
    may have the same by now. The deck is the one that is numbered again, or 0."""
    said, deck = "", ""
    if deck_id:  # others may have come in meanwhile, or got a number since
        ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
        deck = next((name for name, known in ids.items() if known == deck_id), "")
        # Its own are the notes that have their number from then, or got it back just now.
        own = [i["noteId"] for u, i in there if (now := numbering.find(i)) is None or now[1] in numbers_of(u["before"])]
        if deck:
            said = await numbers_apart(a, [deck], f"{deck_query(deck)} -nid:{','.join(map(str, own)) or 0}")
    if back := [info for update, info in there if numbers_of(update["before"]) and not numbering.find(info)]:
        # They may be in another series now, or theirs was numbered anew.
        decks = await home_decks(a, [card for info in back for card in info["cards"]])
        others = {numbering.series_of(name) for name in decks.values()} - {deck}
        said += await numbers_apart(a, others, f"nid:{','.join(str(info['noteId']) for info in back)}")
    return said


async def _restore_fields(
    ctx: Ctx,
    batch_id: str,
    updates: list[tuple[dict[str, Any], dict[str, Any]]],
    force: bool = False,
    switched: dict[str, Any] | None = None,
    as_batch: bool = True,
) -> Outcome:
    """Give changed notes (what the batch did to each, and what Anki has now) their fields from before the batch. As a
    batch of its own, it can be undone."""
    a = app(ctx)
    planned: list[Planned] = []
    outcome = Outcome()
    overwritten = 0
    for update, info in updates:
        nid = info["noteId"]
        current = {name: field["value"] for name, field in info["fields"].items()}
        if lost := [f"{name}: {value}" for name, value in update["before"].items() if name not in current]:
            outcome.failed.append(nid)
            gone = f"{nid}: {info['modelName']} has not all of its fields any more. They had"
            outcome.problems.append("\n  ".join([gone, *lost]))
        back = {
            name: numbering.taken_back(value, update["after"][name], current[name])
            for name, value in update["before"].items()
            if name in current
        }
        edited = any(loses_text for _, loses_text in back.values())
        if edited and not force:
            outcome.kept.append(nid)
            continue
        overwritten += edited
        if fields := {name: value for name, (value, _) in back.items() if value != as_stored(current[name])}:
            planned.append((nid, fields, {name: current[name] for name in fields}))
    if overwritten:
        await confirm(
            ctx,
            "undo-update",
            f"Give {count(overwritten, 'note')} edited since batch {batch_id} the text from before it? What was "
            "changed in between is gone then; another undo brings it back.",
            about=json.dumps(updated(planned)),
        )
    async with a.numbering.lock() if switched else nullcontext():
        about: dict[str, Any] = {}
        if switched and switched["on"] == (a.numbering.get(switched["deck_id"]) is not None):
            now = {"highest": a.numbering.state(switched["deck_id"]), "on": not switched["on"]}
            about = {"numbering": {**switched, **now}}
        else:  # or somebody switched the numbers again since
            switched = None
        if planned and as_batch:
            redo, saved, problems = await change_fields(a, planned, undo_of=batch_id, **about)
        else:
            redo, (saved, problems) = "", await write_fields(a, planned)
        if switched:
            a.numbering.set(switched["deck_id"], switched["highest"])
    outcome.record |= {"as": redo} if redo else {}
    outcome.failed += [nid for nid, _, _ in planned if nid not in set(saved)]
    outcome.problems += problems
    outcome.message = f"Undid batch {batch_id}: restored {count(len(saved), 'note')}."
    if redo and saved:
        outcome.message += (
            f' undo("{redo}") {"brings back what was changed since" if overwritten else "takes that back"}.'
        )
    if outcome.kept:
        outcome.message += (
            f" Left alone because they were edited since: {outcome.kept}. undo with force=true gives them the old text "
            "too: ask the user first."
        )
    return outcome


async def _undo_organize(ctx: Ctx, batch_id: str, entry: dict[str, Any], history: History) -> Outcome:
    """Take back the tags, the move and the suspension of a batch, as far as they still stand."""
    a = app(ctx)
    added, removed = (
        {tag: history.notes_left(batch_id, notes) for tag, notes in entry.get(key, {}).items()}
        for key in ("tags_added", "tags_removed")
    )
    numbered = {history.note(update["note_id"]): update for update in entry.get("updated", [])}
    numbered = {nid: numbered[nid] for nid in history.notes_left(batch_id, numbered)}
    moved = {deck: history.cards_left(batch_id, in_deck) for deck, in_deck in entry.get("moved", {}).items()}
    flipped = history.cards_left(batch_id, entry.get("suspended", []))

    notes = sorted({*numbered, *(nid for tagged in (*added.values(), *removed.values()) for nid in tagged)})
    infos = {i["noteId"]: i for i in (await a.anki.invoke("notesInfo", notes=notes) if notes else []) if i}
    cards = list(dict.fromkeys([*flipped, *(card for in_deck in moved.values() for card in in_deck)]))
    # Cards deleted since: Anki says None for them here, and refuses a whole call that names one of them.
    states = await a.anki.invoke("areSuspended", cards=cards) if cards else []
    there = {card for card, state in zip(cards, states, strict=True) if state is not None}
    if not there and not infos:
        raise _nothing_there(batch_id, history)

    calls = tag_calls([*infos.values()], off=added, on=removed)
    done = ["tags as before"] if calls else []
    decks, _ = await _decks_now(a, entry)
    target = _named_now(decks, entry.get("moved_to", ""))
    moved_on: list[int] = []
    returned: dict[str, list[int]] = {}
    homes = await home_decks(a, sorted(there)) if moved else {}
    for name, in_deck in moved.items():
        old = _named_now(decks, name)
        # A card the user moved on since stays where they put it.
        back = [card for card in in_deck if homes.get(card) in (target, old)]
        moved_on += [card for card in in_deck if card in there and card not in back]
        if back:
            returned[old] = back
            calls.append(("changeDeck", {"cards": back, "deck": old}))
            done.append(f"{count(len(back), 'card')} back in {old}")
    if left := [card for card in flipped if card in there]:
        calls.append(("unsuspend" if entry["suspend"] else "suspend", {"cards": left}))
        done.append(f"{count(len(left), 'card')} {'no longer' if entry['suspend'] else 'again'} suspended")
    results = await a.anki.multi(calls) if calls else []
    if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
        raise ToolError(f"Not everything is back as it was: {'; '.join(failed)}. Call undo again once that is solved.")

    outcome = Outcome()
    stayed = [nid for nid in numbered if nid in infos and {*moved_on}.intersection(infos[nid]["cards"])]
    if numbered:  # the notes got a number of the deck they were moved to
        back = [(update, infos[nid]) for nid, update in numbered.items() if nid in infos and nid not in stayed]
        # A batch would bring back the numbers, but neither the tags nor the move.
        outcome = await _restore_fields(ctx, batch_id, back, as_batch=False)
        done.append("card numbers as before")
    outcome.message = f"Undid batch {batch_id}: {', '.join(done) or 'nothing was left to take back'}."
    if returned:
        arrived = f"cid:{','.join(str(card) for back in returned.values() for card in back)}"
        outcome.then.append(partial(numbers_apart, a, returned, arrived))
    if moved_on:
        stay = "stays where it is, it was" if len(moved_on) == 1 else "stay where they are, they were"
        outcome.message += f" {count(len(moved_on), 'card')} {stay} moved on since."
    if gone := [card for card in cards if card not in there]:
        outcome.message += f" {count(len(gone), 'card')} no longer in Anki."
    # The user may put the first back, and the undo of a deletion the others. Then undo works for these.
    outcome.failed += [*moved_on, *stayed, *gone, *(nid for nid in notes if nid not in infos)]
    if target:
        outcome.then.append(partial(_empty_decks, a, {target}))
    return outcome


async def _undo_styling(a: App, batch_id: str, entry: dict[str, Any]) -> Outcome:
    styled = entry["styled"]
    design = entry.get("by") == "card_design"
    now = await a.anki.multi([("modelStyling", {"modelName": item["note_type"]}) for item in styled]) if styled else []
    calls, restored, missing = [], [], []
    for item, styling in zip(styled, now, strict=True):
        name, current = item["note_type"], None if isinstance(styling, AnkiError) else styling["css"]
        css = item["before"]
        if current and current != item["after"]:  # the user changed it since: take out only what the plugin added
            block = RESTYLE_BLOCK if design else MATH_CSS_BLOCK
            css = block.sub("\n", current, count=1)
        if current is None or css == current:
            missing.append(name)
        else:
            calls.append(("updateModelStyling", {"model": {"name": name, "css": css}}))
            restored.append(name)
    results = await a.anki.multi(calls) if calls else []
    if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
        raise ToolError(f"Not every styling is back as it was: {'; '.join(failed)}. Call undo again.")
    if not design:
        message = f"Undid batch {batch_id}: removed the formula CSS from {', '.join(restored) or 'no note type'}."
        if missing:
            message += f" Not found any more in the styling of: {', '.join(missing)}."
        return Outcome(message)
    parts = [f"the styling of {', '.join(restored)} is as before"] if restored else []
    if "look" in entry and entry["look"] != a.look.choice:
        a.look.choose(entry["look"])
        parts.append(
            "new cards go where they went before" if entry["look"] else "the choice of a card design is open again"
        )
    message = f"Undid batch {batch_id}: {', '.join(parts) or 'nothing was left of it'}."
    if missing:
        message += f" Changed by hand since, left as it is: {', '.join(missing)}."
    if installed := entry.get("installed"):
        message += (
            f" The note types {' and '.join(installed)} stay in Anki: AnkiConnect cannot delete a note type. They "
            "hold no cards unless some were added since, and the user can delete them under Tools > Manage Note Types."
        )
    return Outcome(message)


def _named(notes: list[Any], key: str) -> str:
    """How many notes, and the text of the first one."""
    first = next(iter(notes[0][key].values()), "") if notes and isinstance(notes[0], dict) else ""
    text = truncate(strip_html(numbering.strip(first), names=True), 60)
    return count(len(notes), "note") + (f', first "{text}"' if text else "")


def _described(batch: list[dict[str, Any]]) -> str:
    entry = batch[-1]
    if (kind := entry["kind"]) == "commit":
        # By id: where a dialog makes draft_commit start again, what it logged before the question is there twice.
        created = {_id(note): note for one in batch for note in one.get("created", [])}
        by = entry.get("by", "draft_commit")
        what = f"{by} added {_named([*created.values()], 'fields')}" if created else f"{by} was cut off"
    elif kind == "delete":
        what = f"deleted {_named(entry['deleted'], 'fields')}"
    elif kind == "styling" and entry.get("by") == "card_design":
        added = f"added the note types {' and '.join(entry['installed'])}" if entry.get("installed") else ""
        restyled = ", ".join(item["note_type"] for item in entry["styled"])
        what = "card design: " + " and ".join(part for part in (added, restyled and f"styled {restyled}") if part)
    elif kind == "styling":
        what = f"math_css for {', '.join(item['note_type'] for item in entry['styled'])}"
    elif kind == "organize":
        moved = sum(len(cards) for cards in entry.get("moved", {}).values())
        parts = [f"moved {count(moved, 'card')} to {entry['moved_to']}"] if moved else []
        parts += [f"added tag {tag}" for tag in entry.get("tags_added", {})]
        parts += [f"took off tag {tag}" for tag in entry.get("tags_removed", {})]
        if "suspended" in entry:
            verb = "suspended" if entry["suspend"] else "brought back"
            parts.append(f"{verb} {count(len(entry['suspended']), 'card')}")
        what = ", ".join(parts)
    else:
        by = {"number_cards": "changed numbers of", "deck_apply": "deck_apply changed"}
        verb = by.get(entry.get("by", ""), "changed")
        what = f"{verb} {_named(entry['updated'], 'after')}"
    return f"undo of {entry['undo_of']}: {what}" if "undo_of" in entry else what


def _latest(history: History, journal: Path) -> str:
    # Without those that changed nothing: Anki refused all of it, say.
    batches = [
        item for item in history.batches.items() if item[1][-1].get("updated") != [] or "numbering" in item[1][-1]
    ]
    if not batches:
        return "This plugin has not changed anything in Anki yet, so there is nothing to undo."
    lines = ["Nothing was changed. The latest batches, newest first:"]
    for batch_id, batch in batches[: -MAX_LISTED - 1 : -1]:
        when = datetime.fromisoformat(batch[0]["ts"]).astimezone()  # the user's time
        left, state = history.left(batch_id), ""
        if REST not in left:
            state = f" (undone, except {count(len(left), 'note')})" if left else " (undone)"
            if left and batch[-1]["kind"] == "organize":  # some of these are cards
                state = " (undone in part)"
        lines.append(f"{batch_id} {when:%Y-%m-%d %H:%M}: {_described(batch)}{state}")
    if (older := len(batches) - MAX_LISTED) > 0:
        lines.append(f"{older} older ones are in {journal}, one line each with its batch_id.")
    return "\n".join([*lines, "Call undo with the id of the one the user means, of several the newest first."])


@tool("Undo a batch", OVERWRITES)
async def undo(
    ctx: Ctx,
    batch_id: Annotated[
        str | None,
        Field(
            description="As the tool that made the change returned it, e.g. '1a2b3c4d'. Without it nothing changes and "
            "the latest batches are listed"
        ),
    ] = None,
    force: Annotated[
        bool,
        Field(
            description="Also undo what the user studied or edited since: a commit's notes are deleted with their "
            "review history, changed notes get their old text back. Ask the user first"
        ),
    ] = False,
) -> str:
    """Revert a draft_commit, deck_apply, update_notes, organize_notes, delete_notes, number_cards, card_design or
    math_css by its batch id: added notes are deleted, changed fields, tags, decks and styling restored, deleted
    notes added back without their review history. Call it without a batch id to find the id of an earlier change.

    Notes the user studied or edited since are left alone and listed. With force=true the user confirms in a
    dialog where their client can show one.
    """
    a = app(ctx)
    if batch_id is None:
        return _latest(History(a.journal.entries()), a.journal.path)
    batch_id = batch_id.strip()
    if not BATCH_ID.fullmatch(batch_id):  # it becomes part of an Anki search, where 'x OR deck:*' means every note
        raise ToolError(
            f"'{batch_id}' is not a batch id. A batch id has eight characters, like '1a2b3c4d'. Without one, undo "
            "lists the latest batches."
        )
    async with a.undoing:  # two calls for one batch at a time would add its notes back twice
        return await _undo(ctx, batch_id, History(a.journal.entries()), force)


async def _undo(ctx: Ctx, batch_id: str, history: History, force: bool) -> str:
    a = app(ctx)
    entry = history.batches.get(batch_id, [{"kind": "commit"}])[-1]
    if (kind := entry["kind"]) != "commit" and not history.left(batch_id):
        raise _nothing_there(batch_id, history)
    if kind == "commit":  # a commit is found by its tag, also without the journal
        outcome = await _undo_commit(ctx, batch_id, history, force)
    elif kind == "styling":
        outcome = await _undo_styling(a, batch_id, entry)
    elif kind == "delete":
        outcome = await _undo_delete(a, batch_id, entry, history)
    elif kind == "organize":
        outcome = await _undo_organize(ctx, batch_id, entry, history)
    else:
        outcome = await _undo_update(ctx, batch_id, entry, history, force)

    if outcome.nothing:
        return outcome.message
    left = {"kept": sorted(set(outcome.kept)), "failed": sorted(set(outcome.failed))}
    a.journal.append({"kind": "undo", "undo_of": batch_id, **left, **outcome.record})
    try:  # only now: the journal has to know of an undo that is done, whatever happens here
        for step in outcome.then:
            outcome.message += await step()
    except (AnkiError, ToolError) as exc:
        outcome.message += f" Card numbers and empty decks were not checked any more: {exc}"
    if outcome.problems:
        outcome.message += " Not undone, call undo again for these once the cause is gone:"
    return "\n".join([outcome.message, *outcome.problems])
