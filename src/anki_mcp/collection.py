"""The tools that read and change the collection, and the journal that lets every change be undone."""

import json
import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from anki_mcp import numbering
from anki_mcp.anki import AnkiError, AnkiTimeout, canonical_deck, deck_query, similar_decks
from anki_mcp.images import dot_command, local_images, replace_images, upload_images
from anki_mcp.server import (
    BATCH_PREFIX,
    CREATED_TAG,
    EXPORTS,
    ORGANIZES,
    OVERWRITES,
    READ_ONLY,
    STYLES,
    SYNC,
    App,
    Ctx,
    app,
    confirm,
    tool,
)
from anki_mcp.text import cloze_ords, line_breaks_to_html, lint, repair, strip_html, to_markdown, truncate

MAX_EXPORT = 2000
MAX_SHOWN = 5  # notes named in a confirmation dialog
CHUNK = 100  # notes written per request
EXPORT_MARK = "<!-- Exported from Anki by anki-mcp."
# The plugin's name before version 3 (October 2026). Files and note types from then still carry it.
OLD_EXPORT_MARK = "<!-- Exported from Anki by anki-for-claude."
EDIT_SLACK = 60  # seconds between adding a note and a change that counts as the user's edit
BATCH_ID = re.compile(r"[0-9a-f]{8}")


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _nfc(value: str) -> str:
    """Anki stores every field in this form of Unicode, so 'ä' typed as 'a' + dots compares equal to 'ä'."""
    return unicodedata.normalize("NFC", value)


class Journal:
    """Append-only log of commits, updates and undos, so batches can be reverted."""

    def __init__(self, path: Path):
        self._path = path

    def append(self, entry: dict[str, Any]) -> None:
        line = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), **entry}
        data = (json.dumps(line, ensure_ascii=False) + "\n").encode()
        # One write to a file opened for appending: the lines of two servers cannot run into each other.
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)

    def entries(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        entries = []
        with self._path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:  # cut off by a crash: the other batches can still be undone
                    continue
                if isinstance(entry, dict) and "kind" in entry:
                    entries.append(entry)
        return entries


async def _deck_stats(a: App, ids: dict[str, int]) -> dict[str, dict[str, Any] | None]:
    """What getDeckStats says per deck: counts of the deck itself, without its subdecks. None where it says nothing."""
    try:
        # Keyed by deck id. An empty "Default" that Anki hides from its deck tree is left out.
        stats = await a.anki.invoke("getDeckStats", decks=list(ids))
        return {name: stats.get(str(deck_id), {}) for name, deck_id in ids.items()}
    except AnkiError:
        pass
    try:  # deck by deck: one deck Anki cannot count must not take the counts of all others away
        results = await a.anki.multi([("getDeckStats", {"decks": [name]}) for name in ids])
    except AnkiError as exc:
        results = [exc] * len(ids)
    return {
        name: None if isinstance(result, AnkiError) else result.get(str(deck_id), {})
        for (name, deck_id), result in zip(ids.items(), results, strict=True)
    }


@tool("Decks and note types", READ_ONLY)
async def overview(
    ctx: Ctx, deck: Annotated[str | None, Field(description="Only this deck and its subdecks")] = None
) -> str:
    """The decks with their card counts and the note types with their exact field names. Call it before drafting."""
    a = app(ctx)
    ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    note = ""
    if deck:
        want = deck.strip().strip(":").lower()
        # Every deck whose name contains it, anywhere in the tree: "GDB" finds "TUM::GDB" and its subdecks,
        # "Analysis" finds "Math::Analysis" and "TUM::Analysis 1".
        matches = {n: i for n, i in ids.items() if want in n.lower()}
        if not any(n.lower() == want or n.lower().endswith("::" + want) for n in matches):
            note = f"No deck is named '{deck}'."
        if not matches and (similar := similar_decks(deck, ids)):
            note += " Did you mean " + " or ".join(f"'{s}'" for s in similar) + "?"
            matches = {n: i for n, i in ids.items() if any(n == s or n.startswith(s + "::") for s in similar)}
        elif not matches:
            # Never fail here: an error makes Claude guess deck names again and again. Show what exists instead.
            note += f" These are all decks: pick one, or draft_add creates '{deck}' ('Parent::{deck}' for a subdeck)."
            matches = ids
        elif note:
            note += f" These decks contain '{deck}' in their name:"
        ids = matches
    by_name = await _deck_stats(a, ids)
    numbered = a.numbering.all()

    lines = [note, ""] if note else []
    if all(stats is None for stats in by_name.values()):
        lines.append("Decks (AnkiConnect gave no card counts): " + ", ".join(sorted(by_name, key=str.lower)))
    else:
        lines.append("Decks (full name: cards including subdecks, due today, new today):")
        empty: list[str] = []
        for name in sorted(by_name, key=str.lower):
            tree = [s or {} for n, s in by_name.items() if n == name or n.startswith(name + "::")]
            total = sum(s.get("total_in_deck", 0) for s in tree)
            if total == 0:
                if name != "Default":
                    empty.append(name)
                continue
            s = by_name[name] or {}
            due = s.get("learn_count", 0) + s.get("review_count", 0)
            line = f"{name}: {total} cards, {due} due, {s.get('new_count', 0)} new"
            if str(ids[name]) in numbered:
                line += f", card numbers up to #{numbered[str(ids[name])]}"
            lines.append(line)
        if empty:
            lines.append("Empty decks: " + ", ".join(empty))

    lines += ["", "Note types (name [kind]: fields in order):"]
    for nt in sorted(await a.note_types.all(), key=lambda n: n.name.lower()):
        lines.append(f"{nt.name} [{nt.label}]: " + " | ".join(nt.fields))
    if not dot_command():
        lines += ["", "Graphviz is not installed, so render_graph does not work (macOS: brew install graphviz)."]
    return "\n".join(lines)


async def _decks_of(a: App, infos: list[dict[str, Any]]) -> dict[int, str]:
    """Note id -> the deck of the note's first card. Empty if Anki does not say."""
    first = {info["cards"][0]: info["noteId"] for info in infos if info.get("cards")}
    if not first:
        return {}
    try:
        decks = await a.anki.invoke("getDecks", cards=list(first))
    except AnkiError:
        return {}
    return {first[card]: deck for deck, cards in decks.items() for card in cards if card in first}


@tool("Search notes", READ_ONLY)
async def search_notes(
    ctx: Ctx,
    query: Annotated[str, Field(description="Anki search, e.g. 'deck:GAD tag:heap' or 'nid:1234'")],
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    fields: Annotated[list[str] | None, Field(description="Only show these fields")] = None,
    max_chars: Annotated[int, Field(ge=20, le=2000, description="Characters shown per field")] = 120,
    offset: Annotated[int, Field(ge=0, description="Skip this many of the newest matches, to read on")] = 0,
) -> str:
    """Find notes with Anki's search syntax. One line per note, newest first. export_notes writes them to a file.

    A card number shows as #37 after the note type. Find that card with '"deck:Name" ">#37<"'.
    """
    a = app(ctx)
    ids = sorted(await a.anki.invoke("findNotes", query=query), reverse=True)
    if not ids:
        return f"No notes match '{query}'. If you expected hits, check the search syntax."
    shown = ids[offset : offset + limit]
    if not shown:
        return f"{_count(len(ids), 'note')} match '{query}', so there is none after the first {offset}."

    infos = [info for info in await a.anki.invoke("notesInfo", notes=shown) if info]
    decks = await _decks_of(a, infos)
    one_deck = next(iter(decks.values())) if len(set(decks.values())) == 1 and len(decks) == len(infos) else None
    which = f"the newest {len(shown)}" if not offset else f"{offset + 1} to {offset + len(shown)}, newest first"
    head = f"{len(ids)} notes match '{query}', showing {which}" + (f", all in deck {one_deck}" if one_deck else "")
    wanted = {f.lower() for f in fields} if fields else None
    lines = [head + ":"]
    for note in infos:
        parts = []
        for name, field in sorted(note["fields"].items(), key=lambda kv: kv[1]["order"]):
            text = truncate(strip_html(numbering.strip(field["value"])), max_chars)
            if text and (not wanted or name.lower() in wanted):
                parts.append(f"{name}: {text}")
        number = f"#{found[1]} " if (found := numbering.find(note)) else ""
        line = f"{note['noteId']} [{note['modelName']}] {number}" + " | ".join(parts)
        if not one_deck and note["noteId"] in decks:
            line += f" | deck: {decks[note['noteId']]}"
        tags = [t for t in note["tags"] if not t.startswith(BATCH_PREFIX)]
        if tags:
            line += " | tags: " + " ".join(tags)
        lines.append(line)
    if offset + len(shown) < len(ids):
        lines.append(f"More with offset={offset + len(shown)}.")
    return "\n".join(lines)


def _export_path(given: str) -> Path:
    path = Path(given).expanduser()
    if not path.is_absolute() or path.suffix.lower() != ".md":
        raise ToolError(f"'{given}': the file needs an absolute path on the user's computer ending in .md.")
    if not path.parent.is_dir():
        raise ToolError(f"The folder {path.parent} does not exist.")
    ours = (EXPORT_MARK, OLD_EXPORT_MARK)
    if path.exists() and not path.read_text(encoding="utf-8", errors="replace").startswith(ours):
        raise ToolError(f"{path} exists and was not written by this tool. Pick another file name.")
    return path


@tool("Export notes to a Markdown file", EXPORTS)
async def export_notes(
    ctx: Ctx,
    query: Annotated[str, Field(description="Anki search, e.g. 'deck:GAD'")],
    path: Annotated[str, Field(description="File to write: an absolute path on the user's computer ending in .md")],
) -> str:
    """Write every note that matches an Anki search (up to 2000) in full to a Markdown file, oldest first: for a
    summary, lecture notes or a printout. Formulas stand between $, cloze answers are bold.

    Writes a new file, or over a file this tool wrote before, never over anything else.
    """
    a = app(ctx)
    target = _export_path(path)
    ids = sorted(await a.anki.invoke("findNotes", query=query))
    if not ids:
        return f"No notes match '{query}', so no file was written. If you expected hits, check the search syntax."
    chosen = ids[:MAX_EXPORT]
    lines = [f"{EXPORT_MARK} Search: {query} -->", ""]
    for position, info in enumerate(await a.anki.invoke("notesInfo", notes=chosen), start=1):
        if not info:
            continue
        nt = await a.note_types.get(info["modelName"])
        hidden = (nt.io_fields or {}).get("occlusion")  # the masks of an image occlusion note are not text
        lines += [f"## {position}", ""]
        for name, field in sorted(info["fields"].items(), key=lambda kv: kv[1]["order"]):
            value = numbering.strip(field["value"])
            if value.strip() and name != hidden:
                lines += [f"**{name}:** {to_markdown(value)}", ""]
        tags = [t for t in info["tags"] if t != CREATED_TAG and not t.startswith(BATCH_PREFIX)]
        number = f", #{found[1]}" if (found := numbering.find(info)) else ""
        about = f"{info['modelName']}, note {info['noteId']}{number}"
        lines += [f"*{about}" + (f", tags {' '.join(tags)}" if tags else "") + "*", ""]
    target.write_text("\n".join(lines), encoding="utf-8")
    rest = (
        f" The {len(ids) - len(chosen)} newest matches are missing: narrow the search."
        if len(ids) > len(chosen)
        else ""
    )
    return f"Wrote {_count(len(chosen), 'note')} matching '{query}' to {target}.{rest}"


class UpdateIn(BaseModel):
    note_id: int
    fields: dict[str, str] = Field(description="Only the fields that change, with their full new content")


Planned = tuple[int, dict[str, str], dict[str, str]]  # note id, new fields, the same fields before


async def _write(a: App, planned: list[Planned]) -> tuple[list[dict[str, Any]], list[str]]:
    """Write fields and read them back. Returns the journal entries of what was saved, and what was not."""
    applied: list[dict[str, Any]] = []
    problems: list[str] = []
    for start in range(0, len(planned), CHUNK):
        chunk = planned[start : start + CHUNK]
        results = await a.anki.multi(
            [("updateNoteFields", {"note": {"id": nid, "fields": fields}}) for nid, fields, _ in chunk]
        )
        after = await a.anki.invoke("notesInfo", notes=[nid for nid, _, _ in chunk])
        for (nid, fields, before), result, info in zip(chunk, results, after, strict=True):
            if isinstance(result, AnkiError):
                problems.append(f"{nid}: {result}")
            elif info and all(_nfc(info["fields"][name]["value"]) == _nfc(v) for name, v in fields.items()):
                applied.append({"note_id": nid, "before": before, "after": fields, "mod_after": info["mod"]})
            else:
                problems.append(f"{nid}: not saved. Is the note open in Anki's browser or editor?")
    return applied, problems


EMPTIED = (
    "Cloze numbers that are gone. Their cards are empty now and stay until the user removes them in Anki "
    "(Tools > Empty Cards), with their review history. Put the number back if that was not meant:"
)


@tool("Update notes", OVERWRITES)
async def update_notes(
    ctx: Ctx,
    updates: Annotated[list[UpdateIn], Field(min_length=1, max_length=50)],
    force: Annotated[
        bool, Field(description="Needed for notes the user wrote: only for a change the user asked for")
    ] = False,
) -> str:
    """Change fields of existing notes. Keeps the review history, so prefer it over deleting and re-adding.

    Notes not created by this plugin need force=true: only for a change the user asked for, otherwise ask them
    first; they also confirm it in a dialog where their client can show one. Returns a batch id for undo.
    """
    a = app(ctx)
    infos = await a.anki.invoke("notesInfo", notes=[u.note_id for u in updates])

    errors: list[str] = []
    repairs: list[str] = []
    warnings: list[str] = []
    emptied: list[str] = []
    unchanged: list[int] = []
    foreign: list[dict[str, Any]] = []
    planned: list[Planned] = []
    for update, info in zip(updates, infos, strict=True):
        if not info:
            errors.append(f"{update.note_id}: there is no such note")
            continue
        if CREATED_TAG not in info["tags"] and not force:
            errors.append(
                f"{update.note_id}: the user wrote this note. If they asked for this change, call again with "
                "force=true; otherwise ask them first"
            )
            continue
        nt = await a.note_types.get(info["modelName"])
        fields, unknown = nt.normalize({name: numbering.strip(value) for name, value in update.fields.items()})
        if unknown:
            errors.append(f"{update.note_id}: unknown fields {unknown}. {nt.name} has: {', '.join(nt.fields)}")
            continue
        done = []
        for name, value in list(fields.items()):
            fixed, what = repair(value)
            fields[name] = _nfc(line_breaks_to_html(fixed.strip("\n")))
            if what:
                done.append(f"{name} {', '.join(what)}")
        if (found := numbering.find(info)) and found[0] in fields:
            fields[found[0]] += numbering.marker(found[1])
        current = {name: field["value"] for name, field in info["fields"].items()}
        fields = {name: value for name, value in fields.items() if value != _nfc(current[name])}
        if not fields:
            unchanged.append(update.note_id)
            continue
        if done:
            repairs.append(f"{update.note_id} " + "; ".join(done))
        if nt.kind != "io":
            warnings += [f"{update.note_id} {problem}" for problem in lint(fields)]
        if nt.kind != "basic":
            lost = sorted(set(cloze_ords(current)) - set(cloze_ords({**current, **fields})))
            if lost:
                emptied.append(f"{update.note_id}: " + ", ".join(f"c{n}" for n in lost))
        if CREATED_TAG not in info["tags"]:
            foreign.append(info)
        planned.append((update.note_id, fields, {name: current[name] for name in fields}))
    if errors:
        raise ToolError("Nothing was changed:\n" + "\n".join(errors))
    if foreign:
        shown = [_first_field(info) for info in foreign[:MAX_SHOWN]]
        if len(foreign) > MAX_SHOWN:
            shown.append(f"and {len(foreign) - MAX_SHOWN} more")
        await confirm(
            ctx,
            "update",
            f"Change {_count(len(foreign), 'note')} you wrote yourself? The review history stays, undo brings the "
            "old text back.\n" + "\n".join(f"- {line}" for line in shown),
        )

    # Images new to a note come from the images folder; images it already had are in Anki already.
    new_images = sorted(
        {
            name
            for _, fields, before in planned
            for value in fields.values()
            for name in local_images(value)
            if a.images.has(name) and not any(name in local_images(old) for old in before.values())
        }
    )
    stored = await upload_images(a, new_images)
    if len(stored) < len(new_images):
        raise ToolError("Nothing was changed: could not copy " + ", ".join(sorted(set(new_images) - set(stored))))
    planned = [(nid, {k: replace_images(v, stored) for k, v in f.items()}, before) for nid, f, before in planned]

    applied, problems = await _write(a, planned)

    lines = []
    if applied:
        batch_id = uuid4().hex[:8]
        a.journal.append({"batch_id": batch_id, "kind": "update", "updated": applied})
        them = "it" if len(applied) == 1 else "them"
        lines.append(
            f'Updated {_count(len(applied), "note")}. Batch id {batch_id}: undo("{batch_id}") restores {them}.'
        )
    if unchanged:
        lines.append(f"Already had this content, left as they are: {unchanged}")
    if problems:
        lines += ["Not updated:", *problems]
    if repairs:
        lines += ["Repaired (LaTeX that lost its backslash in JSON, a '<' HTML would misread):", *repairs]
    if emptied:
        lines += [EMPTIED, *emptied]
    if warnings:
        lines += ["Possible formatting problems, fix the real ones with update_notes:", *warnings]
    return "\n".join(lines)


def _tags(tags: list[str] | None) -> list[str]:
    """Tags without repeats. Anki tags cannot contain spaces, so 'a b' is two tags."""
    return list(dict.fromkeys(tag for item in tags or [] for tag in item.split()))


@tool("Tag, move or suspend notes", ORGANIZES)
async def organize_notes(
    ctx: Ctx,
    note_ids: Annotated[list[int], Field(min_length=1, max_length=500)],
    add_tags: Annotated[list[str] | None, Field(description="Tags to add, e.g. ['exam::2026']")] = None,
    remove_tags: Annotated[list[str] | None, Field(description="Tags to take off")] = None,
    deck: Annotated[
        str | None, Field(description="Move all cards of the notes to this deck (full name). Created if missing")
    ] = None,
    suspend: Annotated[
        bool | None, Field(description="true: suspend all cards of the notes. false: bring them back")
    ] = None,
    force: Annotated[
        bool, Field(description="Needed for notes the user wrote: only for a change the user asked for")
    ] = False,
) -> str:
    """Tag notes, move them to another deck, or suspend their cards so they are not asked for now.

    Fields and review history stay as they are. Notes not created by this plugin need force=true: only for a
    change the user asked for. Returns a batch id for undo.
    """
    a = app(ctx)
    adding, removing = _tags(add_tags), _tags(remove_tags)
    if not (adding or removing or deck or suspend is not None):
        raise ToolError("Pass what to change: add_tags, remove_tags, deck or suspend.")
    own = [tag for tag in adding + removing if tag == CREATED_TAG or tag.startswith(BATCH_PREFIX)]
    if own:
        raise ToolError(f"{', '.join(own)}: these tags are how the plugin knows its notes. They stay as they are.")
    infos = await a.anki.invoke("notesInfo", notes=note_ids)
    missing = [nid for nid, info in zip(note_ids, infos, strict=True) if not info]
    foreign = [info["noteId"] for info in infos if info and CREATED_TAG not in info["tags"]]
    if missing or (foreign and not force):
        lines = ["Nothing was changed."]
        if missing:
            lines.append(f"No such notes: {missing}")
        if foreign and not force:
            lines.append(
                f"Written by the user: {foreign}. If they asked for this change, call again with force=true; "
                "otherwise ask them first."
            )
        raise ToolError("\n".join(lines))

    cards = [card for info in infos for card in info.get("cards", [])]
    entry: dict[str, Any] = {"kind": "organize"}
    done = []
    if deck:
        decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
        target = canonical_deck(deck.strip().strip(":"), decks)
        if not target:
            raise ToolError("The deck has no name.")
        before = await a.anki.invoke("getDecks", cards=cards) if cards else {}
        moved = {old: in_deck for old, in_deck in before.items() if old != target and in_deck}
        if moved:
            await a.anki.invoke(
                "changeDeck", cards=[card for in_deck in moved.values() for card in in_deck], deck=target
            )
            entry |= {"moved": moved, "moved_to": target}
        count = sum(len(in_deck) for in_deck in moved.values())
        new = "" if target in decks else " (a new deck)"
        done.append(f"moved {_count(count, 'card')} to {target}{new}")
    for tags, action, key, has in (
        (adding, "addTags", "tags_added", False),
        (removing, "removeTags", "tags_removed", True),
    ):
        # Which notes each tag changes, so that undo takes back that much and no more. Anki ignores case in tags.
        changed = {
            tag: [i["noteId"] for i in infos if (tag.lower() in {t.lower() for t in i["tags"]}) == has] for tag in tags
        }
        changed = {tag: notes for tag, notes in changed.items() if notes}
        if changed:
            await a.anki.invoke(action, notes=note_ids, tags=" ".join(changed))
            entry[key] = changed
        if tags:
            verb = "added" if action == "addTags" else "took off"
            done.append(
                f"{verb} {' '.join(tags)} ({_count(len({n for notes in changed.values() for n in notes}), 'note')})"
            )
    if suspend is not None and cards:
        was = await a.anki.invoke("areSuspended", cards=cards)
        flipped = [card for card, state in zip(cards, was, strict=True) if state is not None and state != suspend]
        if flipped:
            await a.anki.invoke("suspend" if suspend else "unsuspend", cards=flipped)
            entry |= {"suspended": flipped, "suspend": suspend}
        done.append(f"{'suspended' if suspend else 'brought back'} {_count(len(flipped), 'card')}")

    summary = f"{_count(len(note_ids), 'note')}: " + ", ".join(done) + "."
    if len(entry) == 1:
        return summary + " They were like that already, so nothing changed."
    batch_id = uuid4().hex[:8]
    a.journal.append({"batch_id": batch_id, **entry})
    return f'{summary} Batch id {batch_id}: undo("{batch_id}") reverts it.'


async def _undo_organize(a: App, batch_id: str, entry: dict[str, Any]) -> str:
    """Take back the tags, the move and the suspension of a batch, as far as they still stand."""
    calls: list[tuple[str, dict[str, Any]]] = []
    calls += [("removeTags", {"notes": notes, "tags": tag}) for tag, notes in entry.get("tags_added", {}).items()]
    calls += [("addTags", {"notes": notes, "tags": tag}) for tag, notes in entry.get("tags_removed", {}).items()]
    if moved := entry.get("moved"):
        every = [card for in_deck in moved.values() for card in in_deck]
        there = set((await a.anki.invoke("getDecks", cards=every)).get(entry["moved_to"], []))
        for old, in_deck in moved.items():  # a card the user moved on since stays where they put it
            if back := [card for card in in_deck if card in there]:
                calls.append(("changeDeck", {"cards": back, "deck": old}))
    if flipped := entry.get("suspended"):
        calls.append(("unsuspend" if entry["suspend"] else "suspend", {"cards": flipped}))
    results = await a.anki.multi(calls) if calls else []
    failed = [str(result) for result in results if isinstance(result, AnkiError)]
    message = f"Undid batch {batch_id}: tags, decks and suspension are as before."
    return message + (" Except: " + "; ".join(failed) if failed else "")


@tool("Delete notes", OVERWRITES)
async def delete_notes(
    ctx: Ctx,
    note_ids: Annotated[list[int], Field(min_length=1, max_length=100)],
) -> str:
    """Delete notes created by this plugin. Their review history is lost for good.

    Only for cards that should not exist at all; fix wrong cards with update_notes instead. The user confirms in a
    dialog where their client can show one. Returns a batch id: undo adds the notes back with their fields, tags and
    deck, but without the review history.
    """
    a = app(ctx)
    infos = await a.anki.invoke("notesInfo", notes=note_ids)
    missing = [nid for nid, info in zip(note_ids, infos, strict=True) if not info]
    foreign = [nid for nid, info in zip(note_ids, infos, strict=True) if info and CREATED_TAG not in info["tags"]]
    if missing or foreign:
        lines = ["Nothing was deleted."]
        if missing:
            lines.append(f"No such notes: {missing}")
        if foreign:
            lines.append(f"Written by the user, so this plugin does not delete them: {foreign}")
        raise ToolError("\n".join(lines))
    # Keep what undo needs to add the notes back: fields, tags and the deck of each note's first card.
    first_cards = [info["cards"][0] if info.get("cards") else None for info in infos]
    card_infos = await a.anki.invoke("cardsInfo", cards=[c for c in first_cards if c is not None])
    deck_of = {card["cardId"]: card["deckName"] for card in card_infos if card}
    shown = [_first_field(info) for info in infos[:MAX_SHOWN]]
    if len(infos) > MAX_SHOWN:
        shown.append(f"and {len(infos) - MAX_SHOWN} more")
    await confirm(
        ctx,
        "delete",
        f"Delete {_count(len(note_ids), 'note')} from Anki? Their review history is lost for good; undo brings back "
        "only the content.\n" + "\n".join(f"- {line}" for line in shown),
    )
    deleted = [
        {
            "note_id": info["noteId"],
            "deck": deck_of.get(card, "Default"),
            "note_type": info["modelName"],
            "fields": {name: field["value"] for name, field in info["fields"].items()},
            "tags": info["tags"],
        }
        for info, card in zip(infos, first_cards, strict=True)
    ]
    await a.anki.invoke("deleteNotes", notes=note_ids)
    batch_id = uuid4().hex[:8]
    a.journal.append({"batch_id": batch_id, "kind": "delete", "deleted": deleted})
    return (
        f'Deleted {_count(len(note_ids), "note")}. Batch id {batch_id}: undo("{batch_id}") adds '
        f"{'it' if len(note_ids) == 1 else 'them'} back, without the review history."
    )


def _first_field(info: dict[str, Any]) -> str:
    fields = sorted(info["fields"].values(), key=lambda field: field["order"])
    return truncate(strip_html(numbering.strip(fields[0]["value"])), 80) if fields else str(info["noteId"])


async def _undo_commit(ctx: Ctx, batch_id: str, force: bool, known: bool) -> tuple[str, list[int]]:
    """Delete the notes of a commit, except those the user studied or edited since (unless forced)."""
    a = app(ctx)
    batch = f"tag:{BATCH_PREFIX}{batch_id}"
    ids = await a.anki.invoke("findNotes", query=batch)
    if not ids and not known:
        raise ToolError(f"There is no batch '{batch_id}'.")
    kept: list[int] = []
    if ids:
        studied = set(await a.anki.invoke("findNotes", query=f"{batch} -is:new"))
        # A note id is the time the note was added, in milliseconds; mod is the time of its last change, in seconds.
        infos = await a.anki.invoke("notesInfo", notes=ids)
        edited = {info["noteId"] for info in infos if info and info["mod"] > info["noteId"] // 1000 + EDIT_SLACK}
        kept = sorted(studied | edited)
        if force and kept:
            await confirm(
                ctx,
                "delete",
                f"Delete {_count(len(kept), 'card')} you studied or edited since batch {batch_id} was added? "
                "Their review history is lost for good.",
            )
            kept = []
    delete = [nid for nid in ids if nid not in kept]
    if delete:
        await a.anki.invoke("deleteNotes", notes=delete)
    message = f"Undid batch {batch_id}: deleted {_count(len(delete), 'note')}."
    if kept:
        message += (
            f" Left alone because the user studied or edited them since: {kept}. undo with force=true deletes them "
            "too, review history included: ask the user first."
        )
    return message, kept


async def _undo_delete(a: App, batch_id: str, entry: dict[str, Any], only: set[int] | None) -> tuple[str, list[int]]:
    """Add deleted notes back as new notes: same fields, tags and deck, but no review history.

    Returns the message and the old ids of the notes that could not be added.
    """
    notes = [note for note in entry["deleted"] if only is None or note["note_id"] in only]
    decks = set(await a.anki.invoke("deckNames"))
    for deck in sorted({note["deck"] for note in notes} - decks):
        await a.anki.invoke("createDeck", deck=deck)
    calls = [
        (
            "addNote",
            {
                "note": {
                    "deckName": note["deck"],
                    "modelName": note["note_type"],
                    "fields": note["fields"],
                    "tags": note["tags"],
                    "options": {"allowDuplicate": True},
                }
            },
        )
        for note in notes
    ]
    results = await a.anki.multi(calls) if calls else []
    added = [result for result in results if isinstance(result, int)]
    message = f"Undid batch {batch_id}: added {_count(len(added), 'deleted note')} back, without review history."
    failed = [
        (note["note_id"], result) for note, result in zip(notes, results, strict=True) if not isinstance(result, int)
    ]
    if failed:
        message += " Could not add back (call undo again for them once the cause is gone): "
        message += "; ".join(f"{nid}: {result}" for nid, result in failed)
    return message, [nid for nid, _ in failed]


# The block math_css adds, under the plugin's old name too.
_MATH_CSS_BLOCK = re.compile(r"\n?/\* (anki-mcp|anki-for-claude): long formulas.*?/\* end \1 \*/\n?", re.DOTALL)


async def _undo_styling(a: App, batch_id: str, entry: dict[str, Any]) -> str:
    restored, changed = [], []
    for item in entry["styled"]:
        try:
            current = (await a.anki.invoke("modelStyling", modelName=item["note_type"]))["css"]
        except AnkiError:
            continue
        if current == item["after"]:
            css = item["before"]
        else:  # the user changed the styling since: take out only what math_css added
            css = _MATH_CSS_BLOCK.sub("\n", current, count=1)
            if css == current:
                changed.append(item["note_type"])
                continue
        await a.anki.invoke("updateModelStyling", model={"name": item["note_type"], "css": css})
        restored.append(item["note_type"])
    message = f"Undid batch {batch_id}: removed the formula CSS from {', '.join(restored) or 'no note type'}."
    if changed:
        message += f" Not found any more in the styling of: {', '.join(changed)}."
    return message


async def _undo_update(
    ctx: Ctx, batch_id: str, entry: dict[str, Any], only: set[int] | None, force: bool
) -> tuple[str, list[int], list[int]]:
    """Give changed notes their fields from before the batch. Every write is read back.

    Returns the message, the notes left alone because they were edited since, and those Anki did not save.
    """
    a = app(ctx)
    updates = [update for update in entry["updated"] if only is None or update["note_id"] in only]
    infos = await a.anki.invoke("notesInfo", notes=[update["note_id"] for update in updates])
    planned: list[Planned] = []
    conflicts: list[int] = []
    overwritten = 0
    for update, info in zip(updates, infos, strict=True):
        if not info:
            continue  # deleted since
        edited = info["mod"] != update["mod_after"]
        if edited and not force:
            conflicts.append(update["note_id"])
            continue
        overwritten += edited
        before = {name: value for name, value in update["before"].items() if name in info["fields"]}
        planned.append((update["note_id"], before, {name: info["fields"][name]["value"] for name in before}))
    if overwritten:
        await confirm(
            ctx,
            "update",
            f"Give {_count(overwritten, 'note')} edited since batch {batch_id} the text from before it? What was "
            "changed in between is lost.",
        )
    applied, problems = await _write(a, planned)
    if only is None and (switched := entry.get("numbering")):  # number_cards switched a series on or off
        a.numbering.set(switched["deck_id"], switched["highest"])
    saved = {item["note_id"] for item in applied}
    message = f"Undid batch {batch_id}: restored {_count(len(applied), 'note')}."
    if conflicts:
        message += (
            f" Left alone because they were edited since: {conflicts}. undo with force=true restores them too, and "
            "what was changed since is lost: ask the user first."
        )
    if problems:
        message += " Not restored, call undo again for them:\n" + "\n".join(problems)
    return message, conflicts, [nid for nid, _, _ in planned if nid not in saved]


@tool("Undo a batch", OVERWRITES)
async def undo(
    ctx: Ctx,
    batch_id: Annotated[str, Field(description="As the tool that made the change returned it, e.g. '1a2b3c4d'")],
    force: Annotated[
        bool,
        Field(
            description="Also undo what the user studied or edited since: a commit's notes are deleted with their "
            "review history, changed notes get their old text back. Ask the user first"
        ),
    ] = False,
) -> str:
    """Revert a draft_commit, update_notes, organize_notes, delete_notes, number_cards or math_css by its batch
    id: added notes are deleted, changed fields, tags, decks and styling restored, deleted notes added back
    without their review history.

    Notes the user studied or edited since are left alone and listed. With force=true the user confirms in a
    dialog where their client can show one.
    """
    a = app(ctx)
    batch_id = batch_id.strip()
    if not BATCH_ID.fullmatch(batch_id):  # it becomes part of an Anki search, where 'x OR deck:*' means every note
        raise ToolError(f"'{batch_id}' is not a batch id. A batch id has eight characters, like '1a2b3c4d'.")
    entries = a.journal.entries()
    entry = next((e for e in reversed(entries) if e.get("batch_id") == batch_id and e["kind"] != "undo"), None)
    earlier = [e for e in entries if e["kind"] == "undo" and e.get("undo_of") == batch_id]
    # What an earlier undo left to do: the notes Anki did not take then, and with force those it left alone.
    left: set[int] | None = None
    if earlier:
        left = set(earlier[-1].get("failed", [])) | (set(earlier[-1].get("kept", [])) if force else set())
        if not left:
            message = f"Batch {batch_id} was already undone."
            if earlier[-1].get("kept"):
                message += " Some notes were left alone then; undo with force=true takes them too (ask the user first)."
            raise ToolError(message)

    kept: list[int] = []
    failed: list[int] = []
    if entry is None or entry["kind"] == "commit":  # a commit is found by its tag, also without the journal
        message, kept = await _undo_commit(ctx, batch_id, force, known=entry is not None or bool(earlier))
    elif entry["kind"] == "styling":
        message = await _undo_styling(a, batch_id, entry)
    elif entry["kind"] == "delete":
        message, failed = await _undo_delete(a, batch_id, entry, left)
    elif entry["kind"] == "organize":
        message = await _undo_organize(a, batch_id, entry)
    else:
        message, kept, failed = await _undo_update(ctx, batch_id, entry, left, force)

    record: dict[str, Any] = {"kind": "undo", "undo_of": batch_id, "kept": kept}
    if failed:
        record["failed"] = failed
    a.journal.append(record)
    return message


async def _numbering_plan(a: App, series: str, deck_id: int, remove: bool) -> tuple[list[Planned], int, list[int]]:
    """The fields number_cards would write, the highest number afterwards and the notes that cannot hold one."""
    infos = await numbering.notes(a.anki, deck_query(series))
    highest, skipped = 0, []
    if remove:
        changes = {
            info["noteId"]: {found[0]: numbering.strip(info["fields"][found[0]]["value"])}
            for info in infos
            if (found := numbering.find(info))
        }
    else:
        cards = [card for info in infos for card in info["cards"]]
        decks = await a.anki.invoke("getDecks", cards=cards) if cards else {}
        deck_of = {card: deck for deck, in_deck in decks.items() for card in in_deck}
        infos.sort(key=lambda info: (min(deck_of[card] for card in info["cards"]), info["noteId"]))
        note_types = {name: await a.note_types.get(name) for name in {info["modelName"] for info in infos}}
        changes, highest, skipped = numbering.plan(infos, note_types, a.numbering.get(deck_id) or 0)
    by_id = {info["noteId"]: info for info in infos}
    planned = [
        (nid, fields, {name: by_id[nid]["fields"][name]["value"] for name in fields}) for nid, fields in changes.items()
    ]
    return planned, highest, skipped


@tool("Number cards", OVERWRITES)
async def number_cards(
    ctx: Ctx,
    deck: Annotated[str, Field(description="A top-level deck. Its subdecks are numbered with it")],
    remove: Annotated[bool, Field(description="Take the numbers off again and stop numbering this deck")] = False,
) -> str:
    """Put a small number (#1, #2, ...) on every note of a deck, so the user can name a card: "Biology 37 is vague".
    From then on draft_commit numbers new notes of the deck by itself.

    Only when the user asks for card numbers. Safe to run again: it numbers the notes that have none (added by
    hand in Anki, say) and gives a copied note a new number. Existing numbers never change. Returns a batch id
    for undo.
    """
    a = app(ctx)
    ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    deck = canonical_deck(deck.strip().strip(":"), ids)  # Anki ignores case in deck names
    if deck not in ids:
        similar = similar_decks(deck, ids)
        raise ToolError(f"There is no deck '{deck}'." + (f" Did you mean '{similar[0]}'?" if similar else ""))
    if numbering.series_of(deck) != deck:
        raise ToolError(f"Numbers count per top-level deck. Call it with '{numbering.series_of(deck)}'.")
    deck_id = ids[deck]
    planned, _, _ = await _numbering_plan(a, deck, deck_id, remove)
    if planned:
        question = (
            f"Take the card numbers off {_count(len(planned), 'note')} in '{deck}'?"
            if remove
            else f"Write card numbers on {_count(len(planned), 'note')} in '{deck}'?"
        )
        await confirm(ctx, "number", f"{question} Review history stays, undo reverts it.")

    async with a.numbering.lock():
        was = a.numbering.state(deck_id)
        planned, highest, skipped = await _numbering_plan(a, deck, deck_id, remove)  # the dialog took a while
        applied, problems = await _write(a, planned)
        # OFF, not forgotten: the user said no to numbers here, so nothing suggests them for this deck again.
        a.numbering.set(deck_id, numbering.OFF if remove else highest)
    was_on = was is not None and was >= 0

    if remove:
        lines = [f"Card numbers of '{deck}' are off: removed from {_count(len(applied), 'note')}."]
    else:
        state = "stay on" if was_on else "are on"
        lines = [f"Card numbers of '{deck}' {state}: numbered {_count(len(applied), 'note')}, highest is #{highest}."]
    if applied:
        batch_id = uuid4().hex[:8]
        entry: dict[str, Any] = {"batch_id": batch_id, "kind": "update", "updated": applied}
        if remove or not was_on:
            entry["numbering"] = {"deck_id": deck_id, "highest": was}
        a.journal.append(entry)
        lines.append(f'Batch id {batch_id}: undo("{batch_id}") reverts it.')
    if skipped:
        lines.append(f"No field to put a number in, left alone: {_count(len(skipped), 'note')} {skipped[:10]}")
    if problems:
        lines += ["Not updated:", *problems[:20]]
    return "\n".join(lines)


MATH_CSS_MARK = "/* anki-mcp: long formulas"
OLD_MATH_CSS_MARK = "/* anki-for-claude: long formulas"  # before version 3, still in note types styled then
MATH_CSS = f"""
{MATH_CSS_MARK} scroll sideways instead of running off the card on a phone */
mjx-container[display="true"] {{
  overflow-x: auto;
  overflow-y: hidden;
  max-width: 100%;
  padding: 0.5em 0;
  margin: 0.5em 0 !important; /* half of MathJax's 1em moves inside, so tall formulas are not cut off */
}}
/* end anki-mcp */
"""


@tool("Let long formulas scroll on phones", STYLES)
async def math_css(
    ctx: Ctx,
    note_types: Annotated[list[str], Field(min_length=1, description="Note types to style, e.g. ['Basic', 'Cloze']")],
) -> str:
    """Add CSS to note types so that a display formula wider than the screen scrolls sideways on a phone instead
    of running off the card. Only their styling changes. Returns a batch id for undo."""
    a = app(ctx)
    for name in note_types:
        await a.note_types.get(name)  # fails with the list of note types if one does not exist
    styled, already = [], []
    for name in note_types:
        before = (await a.anki.invoke("modelStyling", modelName=name))["css"]
        if MATH_CSS_MARK in before or OLD_MATH_CSS_MARK in before:
            already.append(name)
            continue
        await a.anki.invoke("updateModelStyling", model={"name": name, "css": before.rstrip() + "\n" + MATH_CSS})
        after = (await a.anki.invoke("modelStyling", modelName=name))["css"]
        styled.append({"note_type": name, "before": before, "after": after})
    lines = []
    if styled:
        batch_id = uuid4().hex[:8]
        a.journal.append({"batch_id": batch_id, "kind": "styling", "styled": styled})
        names = ", ".join(item["note_type"] for item in styled)
        lines.append(f'Long formulas now scroll in {names}. Batch id {batch_id}: undo("{batch_id}") removes it.')
    if already:
        lines.append(f"Already set up: {', '.join(already)}.")
    return " ".join(lines)


@tool("Sync with AnkiWeb", SYNC)
async def sync(ctx: Ctx) -> str:
    """Sync the collection with AnkiWeb, so new cards reach the user's phone and reviews from the phone count."""
    try:
        await app(ctx).anki.invoke("sync", timeout=50)
    except AnkiTimeout:
        return "The sync is taking longer than usual and continues in Anki."
    return "Synced with AnkiWeb."
