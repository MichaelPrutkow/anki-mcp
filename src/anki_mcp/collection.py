"""The tools that read and change the collection, and the journal that lets every change be undone."""

import base64
import json
import os
import re
from collections import Counter
from collections.abc import Generator, Iterable
from contextlib import contextmanager, nullcontext, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, NamedTuple
from uuid import uuid4

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from anki_mcp import numbering, rules
from anki_mcp.anki import (
    DESIGN_IDS,
    AnkiError,
    AnkiTimeout,
    NoteType,
    canonical_deck,
    canonical_tag,
    deck_query,
    folded,
    no_match,
    similar_decks,
)
from anki_mcp.cardtext import PLUGIN_FIELDS, Card, blocks, body, faithful, same_look, to_text, write_card
from anki_mcp.cardtext import head as read_head
from anki_mcp.images import dot_command, in_media, local_images, replace_images, upload_images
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
from anki_mcp.text import (
    PLACEHOLDER,
    REPAIRED,
    as_stored,
    cloze_ords,
    count,
    lint,
    prepare,
    render,
    strip_html,
    to_markdown,
    truncate,
)

MAX_EXPORT = 2000
MAX_HTML = 40_000  # characters search_notes shows of fields in full
MAX_SHOWN = 5  # notes named in a confirmation dialog
CHUNK = 250  # notes written per request
EXPORT_MARK = "<!-- Exported from Anki by anki-mcp."
# The plugin's name before version 3 (October 2026). Files and note types from then still carry it.
OLD_EXPORT_MARK = "<!-- Exported from Anki by anki-for-claude."


class Journal:
    """Append-only log of changes and undos, so batches can be reverted."""

    def __init__(self, path: Path):
        self.path = path

    def append(self, entry: dict[str, Any]) -> None:
        line = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), **entry}
        # The line break before it: a crash may have cut off the last line.
        data = ("\n" + json.dumps(line, ensure_ascii=False) + "\n").encode()
        # One write to a file opened for appending: the lines of two servers cannot run into each other.
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            while data:  # a full disk takes only a part, and then raises an error
                data = data[os.write(fd, data) :]
            os.fsync(fd)  # on disk before the change it describes
        finally:
            os.close(fd)

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        entries = []
        with self.path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:  # cut off by a crash: the other batches can still be undone
                    continue
                if isinstance(entry, dict) and "kind" in entry:
                    entries.append(entry)
        return entries


@contextmanager
def journaled(a: App, entry: dict[str, Any]) -> Generator[str, None, None]:
    """Log a change before it is made, and give it its batch id.

    If Anki's answer gets lost, the change may be made all the same. So undo does not trust the entry: it looks at
    what is in the collection and takes back what it finds of the change.
    """
    batch_id = uuid4().hex[:8]
    a.journal.append({"batch_id": batch_id, **entry})
    try:
        yield batch_id
    except AnkiError as exc:
        raise ToolError(
            f'{exc} The change may have been made all the same, or a part of it: undo("{batch_id}") takes back what '
            "was changed."
        ) from None


Planned = tuple[int, dict[str, str], dict[str, str]]  # note id, new fields, the same fields before


async def write_fields(a: App, planned: list[Planned]) -> tuple[list[int], list[str]]:
    """Write fields and read them back. Returns the notes Anki saved and what went wrong with the others.

    A note that changed in Anki since the change was planned (the user corrected it while a dialog was open, say) is
    left alone.
    """
    saved: list[int] = []
    problems: list[str] = []
    for start in range(0, len(planned), CHUNK):
        chunk = []
        there = await a.anki.invoke("notesInfo", notes=[nid for nid, _, _ in planned[start : start + CHUNK]])
        for (nid, fields, before), info in zip(planned[start : start + CHUNK], there, strict=True):
            now = {name: field["value"] for name, field in info["fields"].items()} if info else {}
            if not info:
                problems.append(f"{nid}: no longer in Anki")
            elif any(as_stored(now.get(name, "")) != as_stored(before[name]) for name in fields):
                problems.append(f"{nid}: changed in Anki in the meantime, nothing was overwritten. Read it again")
            else:
                chunk.append((nid, fields))
        if not chunk:
            continue
        writes = [("updateNoteFields", {"note": {"id": nid, "fields": fields}}) for nid, fields in chunk]
        *results, infos = await a.anki.multi([*writes, ("notesInfo", {"notes": [nid for nid, _ in chunk]})])
        if isinstance(infos, AnkiError):
            raise infos
        for (nid, fields), result, info in zip(chunk, results, infos, strict=True):
            if isinstance(result, AnkiError):
                problems.append(f"{nid}: {result}")
            elif info and all(as_stored(info["fields"][name]["value"]) == as_stored(v) for name, v in fields.items()):
                saved.append(nid)
            else:
                problems.append(f"{nid}: not saved. Is the note open in Anki's browser or editor?")
    return saved, problems


def updated(planned: list[Planned]) -> list[dict[str, Any]]:
    return [{"note_id": nid, "before": before, "after": fields} for nid, fields, before in planned]


async def change_fields(a: App, planned: list[Planned], **about: Any) -> tuple[str, list[int], list[str]]:
    """Write fields as a batch. Returns its id, the notes Anki saved and what went wrong with the others."""
    with journaled(a, {"kind": "update", "updated": updated(planned), **about}) as batch_id:
        saved, problems = await write_fields(a, planned)
    if problems:  # the last entry of a batch counts: undo must not touch the notes that were left alone
        entry = {"kind": "update", "updated": updated([item for item in planned if item[0] in set(saved)]), **about}
        a.journal.append({"batch_id": batch_id, **entry})
    return batch_id, saved, problems


async def home_decks(a: App, cards: list[int]) -> dict[int, str]:
    """Card id -> the deck it belongs to. A card in a filtered deck (Custom Study) is only lent to it, and Anki lets
    nothing be added or moved there: its deck is the one it came from."""
    if not cards:
        return {}
    these = "cid:" + ",".join(str(card) for card in cards)
    in_decks, lent = await a.anki.multi(
        [("getDecks", {"cards": cards}), ("findCards", {"query": f"deck:filtered {these}"})]
    )
    for result in (in_decks, lent):
        if isinstance(result, AnkiError):
            raise result
    deck_of = {card: deck for deck, in_deck in in_decks.items() for card in in_deck}
    if lent:
        filtered = {deck_of[card] for card in lent}
        decks = {name: i for name, i in (await a.anki.invoke("deckNamesAndIds")).items() if name not in filtered}
        # By its id, a deck finds its own cards and those it has lent, and none of its subdecks.
        found = await a.anki.multi([("findCards", {"query": f"did:{i} {these}"}) for i in decks.values()])
        for name, own in zip(decks, found, strict=True):
            if isinstance(own, AnkiError):
                raise own
            deck_of |= dict.fromkeys(own, name)
    return deck_of


class Removed(NamedTuple):
    batch_id: str
    left: list[int]  # notes that are still there
    reason: str  # why they are
    decks: set[str]  # the decks the notes were in


async def remove_notes(a: App, infos: list[dict[str, Any]], **about: Any) -> Removed:
    """Delete notes, once the journal has what undo needs to add them back."""
    note_ids = [info["noteId"] for info in infos]
    cards = [card for info in infos for card in info["cards"]]
    decks, ids = await home_decks(a, cards), await a.anki.invoke("deckNamesAndIds")
    states = await a.anki.invoke("areSuspended", cards=cards) if cards else []
    suspended = {card for card, state in zip(cards, states, strict=True) if state}
    kept = [
        {
            "note_id": info["noteId"],
            "deck": next((decks[card] for card in info["cards"]), "Default"),
            "note_type": info["modelName"],
            "fields": {name: field["value"] for name, field in info["fields"].items()},
            "tags": info["tags"],
            "cards": [{"id": card, "deck": decks[card], "suspended": card in suspended} for card in info["cards"]],
        }
        for info in infos
    ]
    used = {name: ids[name] for name in set(decks.values()) if name in ids}
    entry = {"kind": "delete", "deleted": kept, "deck_ids": used, **about}
    with suppress(AnkiError):  # AnkiConnect from before July 2024 does not know it
        entry["profile"] = await a.anki.invoke("getActiveProfile")
    with journaled(a, entry) as batch_id:
        result, after = await a.anki.multi([("deleteNotes", {"notes": note_ids}), ("notesInfo", {"notes": note_ids})])
        if isinstance(after, AnkiError):
            raise after
    left = [info["noteId"] for info in after if info]
    return Removed(batch_id, left, str(result) if isinstance(result, AnkiError) else "Anki kept them", set(used))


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
        want = folded(deck).strip(": ")
        # Every deck whose name contains it, anywhere in the tree: "GDB" finds "TUM::GDB" and its subdecks,
        # "Analysis" finds "Math::Analysis" and "TUM::Analysis 1".
        matches = {n: i for n, i in ids.items() if want in folded(n)}
        if not any(folded(n) == want or folded(n).endswith("::" + want) for n in matches):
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
                if ids[name] != 1:  # the default deck, which always stays, whatever it is called
                    empty.append(name)
                continue
            s = by_name[name] or {}
            due = s.get("learn_count", 0) + s.get("review_count", 0)
            line = f"{name}: {count(total, 'card')}, {due} due, {s.get('new_count', 0)} new"
            if str(ids[name]) in numbered:
                line += f", card numbers up to #{numbered[str(ids[name])]}"
            lines.append(line)
        if empty:
            lines.append("Empty decks: " + ", ".join(empty))

    lines += ["", "Note types (name [kind]: fields in order):"]
    for nt in sorted(await a.note_types.all(fresh=True), key=lambda n: n.name.lower()):
        if nt.in_anki:
            lines.append(f"{nt.name} [{nt.label}]: " + " | ".join(nt.fields))
    lines += ["", _card_design(a)]
    if not dot_command():
        lines += ["", "Graphviz is not installed, so render_graph does not work (macOS: brew install graphviz)."]
    return "\n".join(lines)


def _card_design(a: App) -> str:
    """Which note types new cards get, in one line."""
    kinds = {kind: a.note_types.of_kind(kind, own=a.look.own) for kind in ("basic", "cloze")}
    means = ", ".join(f"'## {kind}' is {nt.name}" for kind, nt in kinds.items() if nt)
    if a.look.own:
        return f"Card design: the user keeps their own note types. In cards_text {means}."
    line = f"Card design: the plugin's. In cards_text {means}."
    if coming := [nt.name for nt in kinds.values() if nt and not nt.in_anki]:
        line += (
            f" {' and '.join(coming)} are not in Anki yet: draft_commit adds them with the first cards, and "
            "card_design returns a picture of the design to show the user before that."
        )
    return line


async def _decks_of(a: App, infos: list[dict[str, Any]]) -> dict[int, str]:
    """Note id -> the deck of the note's first card."""
    first = {info["cards"][0]: info["noteId"] for info in infos if info.get("cards")}
    return {first[card]: deck for card, deck in (await home_decks(a, list(first))).items()}


@tool("Search notes", READ_ONLY)
async def search_notes(
    ctx: Ctx,
    query: Annotated[
        str, Field(description="Anki search, e.g. 'deck:GAD tag:heap', '\"deck:Biology 1\"' or 'nid:1234'")
    ],
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    fields: Annotated[list[str] | None, Field(description="Only show these fields")] = None,
    max_chars: Annotated[int, Field(ge=20, le=2000, description="Characters shown per field")] = 120,
    offset: Annotated[int, Field(ge=0, description="Skip this many of the newest matches, to read on")] = 0,
    html: Annotated[
        bool,
        Field(
            description="Show the fields in full, as the HTML that Anki stores: for a field whose formatting a "
            "card's text cannot hold, which text=true names"
        ),
    ] = False,
    text: Annotated[
        bool,
        Field(
            description="Show the fields in full, as card text: what update_notes takes as notes_text. Read a note "
            "like this before changing it: the one line per note leaves pictures and formatting out"
        ),
    ] = False,
) -> str:
    """Find notes with Anki's search syntax. One line per note, newest first; text=true shows them in full, the way
    update_notes takes them. export_notes writes them to a file.

    A card number shows as #37 after the note type. Find that card with '"deck:Name" ">#37<"'.
    """
    a = app(ctx)
    if html and text:
        raise ToolError("Pass text=true or html=true, not both.")
    ids = sorted(await a.anki.invoke("findNotes", query=query), reverse=True)
    if not ids:
        return await no_match(a.anki, "notes", query)
    wanted_ids = ids[offset : offset + limit]
    if not wanted_ids:
        return f"{count(len(ids), 'note')} for '{query}', so there is none after the first {offset}."

    infos = [info for info in await a.anki.invoke("notesInfo", notes=wanted_ids) if info]
    decks: dict[int, str] = {}
    with suppress(AnkiError):  # the notes are worth showing without their decks too
        decks = await _decks_of(a, infos)
    one_deck = next(iter(decks.values())) if len(set(decks.values())) == 1 and len(decks) == len(infos) else None
    wanted = {f.strip().lower() for f in fields or []}
    notes: list[str] = []
    partly: list[str] = []  # notes with a field that card text cannot hold in full
    length = 0
    for info in infos:
        if text:
            deck = "" if one_deck else decks.get(info["noteId"], "")
            note, lossy = await _as_card_text(a, info, deck, wanted)
            if notes and length + len(note) > MAX_HTML:
                break
            if lossy:
                partly.append(f"{info['noteId']} {', '.join(lossy)}")
            length += len(note)
            notes.append("\n" + note)
            continue
        named = numbering.in_order(info) if html else numbering.shown(info)
        content = [(name, value) for name, value in named if value and (not wanted or name.lower() in wanted)]
        number = f"#{found[1]} " if (found := numbering.find(info)) else ""
        head = f"{info['noteId']} [{info['modelName']}] {number}"
        about = [] if one_deck or info["noteId"] not in decks else [f"deck: {decks[info['noteId']]}"]
        if tags := [tag for tag in info["tags"] if not tag.startswith(BATCH_PREFIX)]:
            about.append("tags: " + " ".join(tags))
        if html:
            note = "\n".join(["", " | ".join([head.strip(), *about]), *(f"{name}: {v}" for name, v in content)])
        else:
            note = head + " | ".join([*(f"{name}: {truncate(text, max_chars)}" for name, text in content), *about])
        if html and notes and length + len(note) > MAX_HTML:
            break
        length += len(note)
        notes.append(note)
    seen = offset + (len(notes) if len(notes) < len(infos) else len(wanted_ids))
    which = f"the newest {seen}" if not offset else f"{offset + 1} to {seen}, newest first"
    head = f"{count(len(ids), 'note')} for '{query}', showing {which}"
    lines = [f"{head}, all in deck {one_deck}:" if one_deck else f"{head}:"]
    known = {name.lower(): name for info in infos for name in info["fields"]}
    if unknown := sorted(wanted - set(known)):
        lines.append(f"No field called {', '.join(unknown)} in these notes. They have: {', '.join(known.values())}.")
    lines += notes
    if seen < len(ids):
        lines += ["", f"More with offset={seen}."] if html or text else [f"More with offset={seen}."]
    if partly:
        lines += ["", HELD_BACK, *partly]
    return "\n".join(lines)


HELD_BACK = (
    "A card's text cannot hold all the formatting of these fields (a colour, a size, a link). Changing one of them "
    "with notes_text drops it: read the note with html=true and send that field in 'updates' if it has to stay:"
)
_NUMBER = re.compile(r"[\w.-]{1,20}")


async def _as_card_text(a: App, info: dict[str, Any], deck: str, wanted: set[str]) -> tuple[str, list[str]]:
    """A note as the card text update_notes takes, and its fields whose formatting that text cannot hold."""
    nt = await a.note_types.of(info)
    masks = (nt.io_fields or {}).get("occlusion")  # the masks of an image occlusion note are not text
    values = {name: value for name, value in numbering.in_order(info) if name in nt.written and name != masks}
    number = strip_html(info["fields"]["ID"]["value"]).strip() if nt.designed and "ID" in info["fields"] else ""
    card = Card(DESIGN_IDS.get(nt.id, nt.name), deck=deck, nid=info["noteId"])
    card.id = number if _NUMBER.fullmatch(number) else ""
    card.tags = [tag for tag in info["tags"] if not tag.startswith(BATCH_PREFIX)]
    shown = {name: value for name, value in values.items() if value.strip() and (not wanted or name.lower() in wanted)}
    card.fields = {name: to_text(value) for name, value in shown.items()}
    return write_card(card, nt.written), [name for name, value in shown.items() if not faithful(value)]


def _export_path(given: str) -> Path:
    path = Path(given).expanduser()
    if not path.is_absolute() or path.suffix.lower() != ".md":
        raise ToolError(f"'{given}': the file needs an absolute path on the user's computer ending in .md.")
    if not path.parent.is_dir():
        raise ToolError(f"The folder {path.parent} does not exist.")
    if path.exists():
        with path.open(encoding="utf-8", errors="replace") as file:
            if not file.readline().startswith((EXPORT_MARK, OLD_EXPORT_MARK)):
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
        return await no_match(a.anki, "notes", query) + " No file was written."
    chosen = ids[:MAX_EXPORT]
    media = ""
    with suppress(AnkiError):  # an old AnkiConnect: the pictures are named then, but not linked
        media = await a.anki.invoke("getMediaDirPath")
    pictures: set[str] = set()
    lines = [f"{EXPORT_MARK} Search: {query} -->", ""]
    for position, info in enumerate(await a.anki.invoke("notesInfo", notes=chosen), start=1):
        if not info:
            continue
        nt = await a.note_types.of(info)
        hidden = (nt.io_fields or {}).get("occlusion")  # the masks of an image occlusion note are not text
        lines += [f"## {position}", ""]
        for name, value in numbering.in_order(info):
            if value.strip() and name != hidden:
                lines += [f"**{name}:** {to_markdown(value, media)}", ""]
                pictures |= set(local_images(value))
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
    if pictures:
        linked = f"linked from Anki's folder {media}: the file needs them there" if media else "named, not included"
        rest += f" {count(len(pictures), 'picture')} {'is' if len(pictures) == 1 else 'are'} {linked}."
    return f"Wrote {count(len(chosen), 'note')} matching '{query}' to {target}.{rest}"


class UpdateIn(BaseModel):
    note_id: int
    fields: dict[str, str] = Field(description="Only the fields that change, with their full new content (HTML)")


MAX_UPDATES = 50
NOTES_TEXT = (
    "The notes as card text, the way search_notes(text=true) shows them. Each note starts with its line "
    "'## basic | nid: <note id>' ('## <note id>' is enough), then only the fields that change, as 'Field: content' "
    "lines with their full new content. A field is light Markdown: **bold**, ==marked==, `code`, ``` blocks with "
    "the language, $formula$ and $$formula$$, | tables |, '- ' lists, ![](picture.png), {{c1::gaps}}. LaTeX needs "
    "no doubled backslashes"
)


class Written(NamedTuple):
    """A note of a notes_text. Which of its lines are fields depends on the note type the note has in Anki."""

    note_id: int
    card: Card  # what its '##' line says
    lines: list[tuple[int, str]]


def _notes_of(text: str) -> list[Written]:
    """The notes of a notes_text, each named by the id in its '##' line."""
    found, problems = blocks(text)
    written = []
    for number, top, lines in found:
        card, _ = read_head(top)  # the line may name the note type, the deck and the tags as search_notes shows them
        if note_id := card.nid or (int(card.kind) if card.kind.isdigit() else 0):
            written.append(Written(note_id, card, lines))
        else:
            problems.append(
                f"line {number}: '##{top}' names no note. Write '## basic | nid: <note id>', as search_notes with "
                "text=true shows it"
            )
    if problems:
        raise ToolError("Nothing was changed. Fix these in notes_text and send it again:\n" + "\n".join(problems))
    if len(written) > MAX_UPDATES:
        raise ToolError(
            f"Nothing was changed: notes_text has {len(written)} notes and one call takes {MAX_UPDATES}. Send the "
            "rest in another call. A whole deck is better changed as card files: deck_export writes them, deck_apply "
            "brings the changes in."
        )
    return written


def _rule_findings(nt: NoteType, texts: dict[str, str]) -> list[str]:
    card = Card(nt.name, fields={name: text for name, text in texts.items() if text.strip()})
    return [finding.text for finding in rules.check(card, nt.fields, nt.kind == "cloze", strict=nt.designed)]


def _new_findings(nt: NoteType, was: dict[str, str], now: dict[str, str]) -> list[str]:
    """What the card rules say about the new text of a note and did not say about the old one. A back that was
    too long with 45 words is no news with 47, so the numbers in a finding do not count."""
    known = {re.sub(r"\d+", "", text) for text in _rule_findings(nt, was)}
    return [text for text in _rule_findings(nt, now) if re.sub(r"\d+", "", text) not in known]


EMPTIED = (
    "Cloze numbers that are gone. Their cards are empty now and stay until the user removes them in Anki "
    "(Tools > Empty Cards), with their review history. Put the number back if that was not meant:"
)
LOST = "No longer on the card, put them back if that was not meant:"
_SOUND = re.compile(r"\[sound:([^\]]+)\]")


def _media(fields: dict[str, str]) -> set[str]:
    """The pictures and sounds of a note."""
    return {name for value in fields.values() for name in (*local_images(value), *_SOUND.findall(value))}


async def _other_pictures(a: App, names: set[str]) -> list[str]:
    """Which of these pictures look different in the images folder than in Anki."""
    ordered = sorted(name for name in names if a.images.has(name))
    if not ordered:
        return []
    files = await a.anki.multi([("retrieveMediaFile", {"filename": name}) for name in ordered])
    return [
        name
        for name, data in zip(ordered, files, strict=True)
        if isinstance(data, str) and base64.b64decode(data) != (a.images.folder / name).read_bytes()
    ]


HEAD_ONLY_NAMES = "The tags and the deck in a '##' line change nothing here: organize_notes tags notes and moves them."


@tool("Update notes", OVERWRITES)
async def update_notes(
    ctx: Ctx,
    notes_text: Annotated[str | None, Field(description=NOTES_TEXT)] = None,
    updates: Annotated[
        list[UpdateIn] | None,
        Field(min_length=1, max_length=MAX_UPDATES, description="The notes with their fields as HTML, instead"),
    ] = None,
    force: Annotated[
        bool, Field(description="Needed for notes the user wrote: only for a change the user asked for")
    ] = False,
) -> str:
    """Change fields of existing notes. Keeps the review history, so prefer it over deleting and re-adding.

    Pass the notes as 'notes_text': read them with search_notes(text=true), change the text and send the '##' line
    of each note with the fields that change. A field is replaced as a whole, and one that is not named stays.
    'updates' takes fields as HTML instead: for formatting that a card's text cannot hold, and to empty a field.
    Notes not created by this plugin need force=true: only for a change the user asked for, otherwise ask them
    first; they also confirm it in a dialog where their client can show one. Returns a batch id for undo.
    """
    a = app(ctx)
    if (updates is None) == (notes_text is None):
        raise ToolError(
            "Pass the notes as 'notes_text' or as 'updates'" + (", not both." if updates is not None else ".")
        )
    sent: list[tuple[int, dict[str, str] | Written]] = [(update.note_id, update.fields) for update in updates or []]
    sent += [(note.note_id, note) for note in (_notes_of(notes_text) if notes_text is not None else [])]
    repeated = [nid for nid, times in Counter(note_id for note_id, _ in sent).items() if times > 1]
    if repeated:
        raise ToolError(f"Nothing was changed: put all changes of a note into one update. In here twice: {repeated}")
    infos = await a.anki.invoke("notesInfo", notes=[note_id for note_id, _ in sent])

    errors: list[str] = []
    repairs: list[str] = []
    warnings: list[str] = []
    judged: list[str] = []  # what the card rules say about text that is new
    emptied: list[str] = []
    lost: list[str] = []
    kept: set[str] = set()  # pictures the note had before
    unchanged: list[int] = []
    foreign: list[dict[str, Any]] = []
    planned: list[Planned] = []
    retagged = False
    elsewhere: list[tuple[dict[str, Any], str]] = []  # notes whose '##' line names a deck
    for (note_id, source), info in zip(sent, infos, strict=True):
        if not info:
            errors.append(f"{note_id}: there is no such note")
            continue
        if CREATED_TAG not in info["tags"] and not force:
            errors.append(
                f"{note_id}: the user wrote this note. If they asked for this change, call again with "
                "force=true; otherwise ask them first"
            )
            continue
        nt = await a.note_types.of(info)
        as_text = isinstance(source, Written)
        if isinstance(source, Written):
            masks = (nt.io_fields or {}).get("occlusion")  # they are no text
            names = [name for name in nt.written if name != masks]
            if wrong := body(source.card, source.lines, names, known=PLUGIN_FIELDS, called=nt.name):
                errors += [f"{note_id}: {problem}" for problem in wrong]
                continue
            fields = dict(source.card.fields)
            tags = {tag.lower() for tag in info["tags"] if not tag.startswith(BATCH_PREFIX)}
            retagged |= bool(source.card.tags) and {tag.lower() for tag in source.card.tags} != tags
            if source.card.deck:
                elsewhere.append((info, source.card.deck))
        else:
            fields, unknown = nt.normalize({name: numbering.strip(value) for name, value in source.items()})
            if unknown:
                errors.append(f"{note_id}: unknown fields {unknown}. {nt.name} has: {', '.join(nt.fields)}")
                continue
        current = {name: field["value"] for name, field in info["fields"].items()}
        done, typed, meant = [], {}, {}
        for name, value in fields.items():
            if as_text:
                meant[name], typed[name], what = render(value)
            else:
                typed[name], what = prepare(value)
            if what:
                done.append(f"{name} {', '.join(what)}")
            if (shown := PLACEHOLDER.search(value)) and shown[0] not in current[name]:
                errors.append(
                    f"{note_id}: '{shown[0]}' in {name} only stands for a picture where a note is shown in one line. "
                    "Read the note with search_notes(text=true) and write the picture as ![](name.png)"
                    if as_text
                    else f"{note_id}: '{shown[0]}' in {name} only stands for a picture where a note is shown as "
                    "text. Read the field with search_notes(html=true) and send its <img>"
                )
        fields = {name: as_stored(value) for name, value in typed.items()}
        kept |= _media(current) & _media(fields)
        if (found := numbering.find(info)) and found[0] in fields:
            fields[found[0]] += numbering.marker(found[1])
        if as_text:  # text that was read and sent back shows the same, however Anki spells its HTML
            fields = {name: value for name, value in fields.items() if not same_look(value, current[name])}
        else:
            fields = {name: value for name, value in fields.items() if value != as_stored(current[name])}
        if not fields:
            unchanged.append(note_id)
            continue
        if done:
            repairs.append(f"{note_id} " + "; ".join(done))
        if nt.kind != "io":
            old = lint({name: numbering.strip(current[name]) for name in fields})  # the user's own table, say
            new = lint({name: typed[name] for name in fields}, as_text=as_text)
            warnings += [f"{note_id} {problem}" for problem in new if problem not in old]
        if as_text and nt.kind != "io":
            was = {name: to_text(numbering.strip(current[name])) for name in nt.written}
            now = was | {name: meant[name] for name in fields}
            judged += [f"{note_id} {finding}" for finding in _new_findings(nt, was, now)]
        after = {**current, **fields}
        if nt.kind != "basic" and (gone := sorted(set(cloze_ords(current)) - set(cloze_ords(after)))):
            emptied.append(f"{note_id}: " + ", ".join(f"c{n}" for n in gone))
        if gone := sorted(_media(current) - _media(after)):
            lost.append(f"{note_id}: " + ", ".join(gone))
        if CREATED_TAG not in info["tags"]:
            foreign.append(info)
        planned.append((note_id, fields, {name: current[name] for name in fields}))
    # Images new to a note come from the images folder, or are in Anki already because another note uses them.
    new_images = {
        name
        for _, fields, before in planned
        for value in fields.values()
        for name in local_images(value)
        if not any(name in local_images(old) for old in before.values())
    }
    in_folder = sorted(name for name in new_images if a.images.has(name))
    if missing := new_images - set(in_folder) - await in_media(a, new_images - set(in_folder)):
        errors.append(f"no image {', '.join(sorted(missing))} in {a.images.folder}. Create it first")
    if errors:
        raise ToolError("Nothing was changed:\n" + "\n".join(errors))
    notices = [
        f"The card keeps the picture Anki has as {name}. The one in {a.images.folder} looks different: to use it, save "
        "it under another name and send its <img>."
        for name in await _other_pictures(a, kept)
    ]
    if elsewhere and not retagged:
        with suppress(AnkiError):  # worth a line, not a failed update
            homes = await _decks_of(a, [info for info, _ in elsewhere])
            retagged = any(folded(deck) != folded(homes.get(info["noteId"], deck)) for info, deck in elsewhere)
    if retagged:
        notices.append(HEAD_ONLY_NAMES)
    if not planned:
        return "\n".join([f"Already had this content, left as they are: {unchanged}", *notices])
    if foreign:
        shown = [numbering.title(info) for info in foreign[:MAX_SHOWN]]
        if len(foreign) > MAX_SHOWN:
            shown.append(f"and {len(foreign) - MAX_SHOWN} more")
        await confirm(
            ctx,
            "update",
            f"Change {count(len(foreign), 'note')} you wrote yourself? The review history stays, undo brings the "
            "old text back.\n" + "\n".join(f"- {line}" for line in shown),
            about=json.dumps(updated(planned)),
        )

    stored = await upload_images(a, in_folder)
    if len(stored) < len(in_folder):
        raise ToolError("Nothing was changed: could not copy " + ", ".join(sorted(set(in_folder) - set(stored))))
    planned = [(nid, {k: replace_images(v, stored) for k, v in f.items()}, before) for nid, f, before in planned]

    batch_id, saved, problems = await change_fields(a, planned)
    lines = []
    if saved:
        them = "it" if len(saved) == 1 else "them"
        lines.append(f'Updated {count(len(saved), "note")}. Batch id {batch_id}: undo("{batch_id}") restores {them}.')
    if unchanged:
        lines.append(f"Already had this content, left as they are: {unchanged}")
    if problems:
        lines += ["Not updated:", *problems]
    if repairs:
        lines += [REPAIRED, *repairs]
    if emptied:
        lines += [EMPTIED, *emptied]
    if lost:
        lines += [LOST, *lost]
    lines += notices
    if warnings:
        lines += ["Possible formatting problems, fix the real ones with update_notes:", *warnings]
    if judged:
        lines += ["What the card rules say about the new text, fix what is a real problem:", *judged]
    return "\n".join(lines)


def _tags(tags: list[str] | None) -> list[str]:
    """Tags without repeats, spelled as Anki will store them."""
    return list(dict.fromkeys(tag for item in tags or [] if (tag := canonical_tag(item))))


def tag_calls(
    infos: list[dict[str, Any]], off: dict[str, list[int]], on: dict[str, list[int]]
) -> list[tuple[str, dict[str, Any]]]:
    """The calls that take tags off notes and then put others on; both are tag -> notes. Older versions of AnkiConnect
    take the subtags off with a tag, so the ones a note had are put on again."""
    subtags: dict[str, list[int]] = {}
    for info in infos:
        gone = {tag.casefold() for tag, notes in off.items() if info["noteId"] in notes}
        for tag in info["tags"]:
            if tag.casefold() not in gone and tag.casefold().startswith(tuple(f"{one}::" for one in gone)):
                subtags.setdefault(tag, []).append(info["noteId"])
    calls = [("removeTags", {"notes": notes, "tags": tag}) for tag, notes in off.items() if notes]
    return calls + [("addTags", {"notes": n, "tags": tag}) for tag, n in (*subtags.items(), *on.items()) if n]


async def _numbers_in(a: App, deck: str, infos: list[dict[str, Any]]) -> tuple[int, list[Planned], dict[int, int]]:
    """For notes that move into another numbered deck: the next numbers there, because their old ones may be taken.
    Call it under numbering.lock(). Returns the deck's id for the counter, the changed fields and the new numbers."""
    contents = [{name: numbering.strip(f["value"]) for name, f in info["fields"].items()} for info in infos]
    new = [(deck, await a.note_types.of(info), fields) for info, fields in zip(infos, contents, strict=True)]
    given = await numbering.allocate(a.anki, a.numbering, new)
    planned: list[Planned] = []
    numbers: dict[int, int] = {}
    deck_id = 0
    for info, fields, number in zip(infos, contents, given, strict=True):
        if number:
            deck_id, numbers[info["noteId"]] = number
            before = {name: f["value"] for name, f in info["fields"].items() if f["value"] != fields[name]}
            planned.append((info["noteId"], {name: fields[name] for name in before}, before))
    return deck_id, planned, numbers


def _given(numbers: dict[int, int]) -> str:
    shown = ", ".join(f"{nid} is #{number}" for nid, number in list(numbers.items())[:20])
    return shown + (f" and {len(numbers) - 20} more" if len(numbers) > 20 else "")


async def numbers_apart(a: App, decks: Iterable[str], search: str) -> str:
    """For notes that undo brought into numbered decks: one whose number another card there has by now gets the next
    one. The search finds these notes. Returns what to say about it."""
    if not a.numbering.all():
        return ""
    ids: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    arrived = {*await a.anki.invoke("findNotes", query=search)}
    said = ""
    for series in sorted({numbering.series_of(deck) for deck in decks}):
        if a.numbering.get(ids.get(series, 0)) is None:
            continue
        async with a.numbering.lock():
            taken: set[int] = set()
            clash = []
            infos = await numbering.notes(a.anki, numbering.numbered_query(series))
            for info in sorted(infos, key=lambda info: (info["noteId"] in arrived, info["noteId"])):
                if found := numbering.find(info):
                    if found[1] in taken and info["noteId"] in arrived:
                        clash.append(info)
                    taken.add(found[1])
            deck_id, planned, numbers = await _numbers_in(a, series, clash) if clash else (0, [], {})
            if planned:
                _, saved, _ = await change_fields(a, planned, by="number_cards")
                if numbers := {nid: numbers[nid] for nid in saved}:
                    a.numbering.set(deck_id, max(numbers.values()))
                    said += f" New card numbers in '{series}', the old ones are taken by now: {_given(numbers)}."
    return said


@tool("Tag, move or suspend notes", ORGANIZES)
async def organize_notes(
    ctx: Ctx,
    note_ids: Annotated[list[int] | None, Field(min_length=1, max_length=500)] = None,
    query: Annotated[
        str | None,
        Field(description="In place of note_ids: an Anki search, e.g. '\"deck:Biology\" tag:prio-C'. Up to 500 notes"),
    ] = None,
    add_tags: Annotated[
        list[str] | None, Field(description="Tags to add, one per item, e.g. ['exam::2026', 'hard']")
    ] = None,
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
    """Tag notes, move them to another deck, or suspend their cards so they are not asked for now. The notes are
    named by their ids or by an Anki search, such as all with the tag prio-C in a deck.

    Fields and review history stay as they are; a note moved into another deck with card numbers gets the next number
    there. Notes not created by this plugin need force=true: only for a change the user asked for. Returns a batch id
    for undo.
    """
    a = app(ctx)
    adding, removing = _tags(add_tags), _tags(remove_tags)
    if not (adding or removing or deck or suspend is not None):
        raise ToolError("Pass what to change: add_tags, remove_tags, deck or suspend.")
    own = [tag for tag in adding + removing if tag == CREATED_TAG or tag.startswith(BATCH_PREFIX)]
    if own:
        raise ToolError(f"{', '.join(own)}: these tags are how the plugin knows its notes. They stay as they are.")
    if bool(note_ids) == bool(query):
        raise ToolError("Pass either note_ids or query.")
    if query:
        note_ids = sorted(await a.anki.invoke("findNotes", query=query))
        if not note_ids or len(note_ids) > 500:
            found = "no notes" if not note_ids else f"{len(note_ids)} notes, and one call takes 500"
            raise ToolError(f"Nothing was changed: '{query}' finds {found}.")
    note_ids = list(dict.fromkeys(note_ids or []))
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
    entry: dict[str, Any] = {"kind": "organize"}  # exactly what changes, so that undo takes back that and no more
    calls: list[tuple[str, dict[str, Any]]] = []
    done = []
    target, incoming = "", []  # the deck, and the notes that come into it from another numbered series
    if deck:
        decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
        target = canonical_deck(deck, decks)
        if not target:
            raise ToolError("The deck has no name.")
        before = await home_decks(a, cards)
        moved: dict[str, list[int]] = {}
        for card, old in before.items():
            if old != target:
                moved.setdefault(old, []).append(card)
        moving = [card for in_deck in moved.values() for card in in_deck]
        if moving:
            if target not in decks:
                calls.append(("createDeck", {"deck": target}))
            calls.append(("changeDeck", {"cards": moving, "deck": target}))
            used = {name: decks[name] for name in (*moved, target) if name in decks}
            entry |= {"moved": moved, "moved_to": target, "deck_ids": used}
        series = numbering.series_of(target)
        if a.numbering.get(decks.get(series, 0)) is not None:
            # A note that had a card there before keeps its number: it counts in that series already.
            incoming = [i for i in infos if all(numbering.series_of(before[card]) != series for card in i["cards"])]
        new = "" if target in decks else " (a new deck)"
        done.append(f"moved {count(len(moving), 'card')} to {target}{new}")
    # Which notes each tag changes. Anki ignores case in tags.
    has = {info["noteId"]: {tag.casefold() for tag in info["tags"]} for info in infos}
    added = {tag: notes for tag in adding if (notes := [nid for nid in has if tag.casefold() not in has[nid]])}
    removed = {tag: notes for tag in removing if (notes := [nid for nid in has if tag.casefold() in has[nid]])}
    calls += tag_calls(infos, off=removed, on=added)
    for tags, changed, key, verb in (
        (adding, added, "tags_added", "added"),
        (removing, removed, "tags_removed", "took off"),
    ):
        if changed:
            entry[key] = changed
        if tags:
            notes = {nid for ids in changed.values() for nid in ids}
            done.append(f"{verb} {' '.join(tags)} ({count(len(notes), 'note')})")
    if suspend is not None and cards:
        was = await a.anki.invoke("areSuspended", cards=cards)
        flipped = [card for card, state in zip(cards, was, strict=True) if state is not None and state != suspend]
        if flipped:
            calls.append(("suspend" if suspend else "unsuspend", {"cards": flipped}))
            entry |= {"suspended": flipped, "suspend": suspend}
        done.append(f"{'suspended' if suspend else 'brought back'} {count(len(flipped), 'card')}")

    summary = f"{count(len(note_ids), 'note')}: " + ", ".join(done) + "."
    if not calls:
        return summary + " They were like that already, so nothing changed."
    saved: list[int] = []
    problems: list[str] = []
    async with a.numbering.lock() if incoming else nullcontext():
        series_id, planned, numbers = await _numbers_in(a, target, incoming) if incoming else (0, [], {})
        if planned:
            entry["updated"] = updated(planned)
        with journaled(a, entry) as batch_id:
            results = await a.anki.multi(calls)
            failed = [str(result) for result in results if isinstance(result, AnkiError)]
            if planned and not failed:
                saved, problems = await write_fields(a, planned)
        numbers = {nid: numbers[nid] for nid in saved}
        if numbers:
            a.numbering.set(series_id, max(numbers.values()))
    if calls[0][0] == "createDeck" and isinstance(results[0], int):  # its id is known only now, undo needs it
        a.journal.append({"batch_id": batch_id, **entry, "deck_ids": {**entry["deck_ids"], target: results[0]}})
    if failed:
        raise ToolError(f'Not everything worked: {"; ".join(failed)}. undo("{batch_id}") takes back what did.')
    lines = [f'{summary} Batch id {batch_id}: undo("{batch_id}") reverts it.']
    if numbers:
        lines.append(f"New card numbers in '{numbering.series_of(target)}': {_given(numbers)}.")
    if problems:
        lines += ["No new card number, call number_cards for the deck:", *problems]
    return "\n".join(lines)


@tool("Delete notes", OVERWRITES)
async def delete_notes(
    ctx: Ctx,
    note_ids: Annotated[list[int], Field(min_length=1, max_length=100)],
    force: Annotated[
        bool, Field(description="Needed for notes the user wrote: only if the user asked to delete these notes")
    ] = False,
) -> str:
    """Delete notes. Their review history is lost for good.

    Only for cards that should not exist at all; fix wrong cards with update_notes instead. Notes not created by this
    plugin need force=true: only if the user asked to delete them. The user confirms in a dialog where their client
    can show one. Returns a batch id: undo adds the notes back with their fields, tags and
    deck, but without the review history.
    """
    a = app(ctx)
    note_ids = list(dict.fromkeys(note_ids))
    infos = await a.anki.invoke("notesInfo", notes=note_ids)
    missing = [nid for nid, info in zip(note_ids, infos, strict=True) if not info]
    foreign = [nid for nid, info in zip(note_ids, infos, strict=True) if info and CREATED_TAG not in info["tags"]]
    if missing or (foreign and not force):
        lines = ["Nothing was deleted."]
        if missing:
            lines.append(f"No such notes: {missing}")
        if foreign and not force:
            lines.append(
                f"Written by the user: {foreign}. If they asked to delete these, call again with force=true; "
                "otherwise ask them first. organize_notes suspends notes instead, which loses nothing."
            )
        raise ToolError("\n".join(lines))
    shown = [numbering.title(info) for info in infos[:MAX_SHOWN]]
    if len(infos) > MAX_SHOWN:
        shown.append(f"and {len(infos) - MAX_SHOWN} more")
    own = f", {len(foreign)} of them written by you" if foreign else ""
    await confirm(
        ctx,
        "delete own" if foreign else "delete",  # "don't ask again" for the plugin's notes does not cover the user's
        f"Delete {count(len(note_ids), 'note')} from Anki{own}? Their review history is lost for good; undo brings "
        "back only the content.\n" + "\n".join(f"- {line}" for line in shown),
        about=str(note_ids),
    )
    batch_id, left, reason, _ = await remove_notes(a, infos)
    if left:
        rest = f' The others are deleted: undo("{batch_id}") adds them back.' if len(left) < len(infos) else ""
        raise ToolError(f"Not deleted: {left} ({reason}).{rest}")
    return (
        f'Deleted {count(len(infos), "note")}. Batch id {batch_id}: undo("{batch_id}") adds '
        f"{'it' if len(infos) == 1 else 'them'} back, without the review history."
    )


async def _numbering_plan(a: App, series: str, deck_id: int, remove: bool) -> tuple[list[Planned], int, list[int]]:
    """The fields number_cards would write, the highest number there is and the notes that cannot hold one."""
    infos = await numbering.notes(a.anki, deck_query(series))
    highest, skipped = 0, []
    if remove:
        changes = {
            info["noteId"]: {found[0]: numbering.strip(info["fields"][found[0]]["value"])}
            for info in infos
            if (found := numbering.find(info))
        }
    else:
        deck_of = await home_decks(a, [card for info in infos for card in info["cards"]])
        infos.sort(key=lambda info: (min(deck_of[card] for card in info["cards"]), info["noteId"]))
        note_types = {info["modelName"]: await a.note_types.of(info) for info in infos}
        changes, highest, skipped = numbering.plan(infos, note_types, a.numbering.get(deck_id) or 0)
    by_id = {info["noteId"]: info for info in infos}
    planned = [
        (nid, fields, {name: by_id[nid]["fields"][name]["value"] for name in fields}) for nid, fields in changes.items()
    ]
    return planned, highest, skipped


def numbers_of(fields: dict[str, str]) -> list[int]:
    return [number for value in fields.values() if (number := numbering.number_in(value)) is not None]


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
    deck = canonical_deck(deck, ids)
    if deck not in ids:
        similar = similar_decks(deck, ids)
        raise ToolError(f"There is no deck '{deck}'." + (f" Did you mean '{similar[0]}'?" if similar else ""))
    if numbering.series_of(deck) != deck:
        raise ToolError(f"Numbers count per top-level deck. Call it with '{numbering.series_of(deck)}'.")
    deck_id = ids[deck]
    saved: list[int] = []
    problems: list[str] = []
    batch_id = ""
    async with a.numbering.lock():
        was = a.numbering.state(deck_id)
        was_on = was is not None and was >= 0
        switched = was != numbering.OFF if remove else not was_on
        planned, highest, skipped = await _numbering_plan(a, deck, deck_id, remove)
        if planned:
            what = "Take the card numbers off" if remove else "Write card numbers on"
            question = f"{what} {count(len(planned), 'note')} in '{deck}'? Review history stays, undo reverts it."
            await confirm(ctx, "number", question)  # ends the call and with it the lock, so nobody waits for the user
        given = {nid: max(numbers_of(fields), default=0) for nid, fields, _ in planned}
        if planned or switched:
            about = {"numbering": {"deck_id": deck_id, "highest": was, "on": not remove}} if switched else {}
            # OFF, not forgotten: the user said no to numbers here, so nothing suggests them for this deck again.
            # Set before the change: if Anki's answer gets lost, the numbers may be on the cards all the same.
            a.numbering.set(deck_id, numbering.OFF if remove else max([highest, *given.values()]))
            batch_id, saved, problems = await change_fields(a, planned, by="number_cards", **about)
        highest = max([highest, *(given[nid] for nid in saved)])  # only what is on a card: Anki may refuse some
        a.numbering.set(deck_id, numbering.OFF if remove else highest)

    if remove:
        lines = [f"Card numbers of '{deck}' are off: removed from {count(len(saved), 'note')}."]
    else:
        state = "stay on" if was_on else "are on"
        lines = [f"Card numbers of '{deck}' {state}: numbered {count(len(saved), 'note')}, highest is #{highest}."]
    if batch_id:
        lines.append(f'Batch id {batch_id}: undo("{batch_id}") reverts it.')
    if skipped:
        lines.append(f"No field to put a number in, left alone: {count(len(skipped), 'note')} {skipped[:10]}")
    if problems:
        lines += [f"Not updated ({len(problems)}), call number_cards again for them:", *problems[:20]]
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
# The same block in a note type, also under the plugin's old name.
MATH_CSS_BLOCK = re.compile(r"\n?/\* (anki-mcp|anki-for-claude): long formulas.*?/\* end \1 \*/\n?", re.DOTALL)


@tool("Let long formulas scroll on phones", STYLES)
async def math_css(
    ctx: Ctx,
    note_types: Annotated[list[str], Field(min_length=1, description="Note types to style, e.g. ['Basic', 'Cloze']")],
) -> str:
    """Add CSS to note types so that a display formula wider than the screen scrolls sideways on a phone instead
    of running off the card. Only their styling changes. Returns a batch id for undo."""
    a = app(ctx)
    names = list(dict.fromkeys(note_types))
    for name in names:
        await a.note_types.get(name)  # fails with the list of note types if one does not exist
    styled, already = [], []
    for name, styling in zip(
        names, await a.anki.multi([("modelStyling", {"modelName": name}) for name in names]), strict=True
    ):
        if isinstance(styling, AnkiError):
            raise styling
        before = styling["css"]
        if MATH_CSS_MARK in before or OLD_MATH_CSS_MARK in before:
            already.append(name)
        else:
            styled.append({"note_type": name, "before": before, "after": before.rstrip() + "\n" + MATH_CSS})
    lines = []
    if styled:
        with journaled(a, {"kind": "styling", "styled": styled}) as batch_id:
            results = await a.anki.multi(
                [("updateModelStyling", {"model": {"name": i["note_type"], "css": i["after"]}}) for i in styled]
            )
        if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
            raise ToolError(f'Not everything worked: {"; ".join(failed)}. undo("{batch_id}") takes back what did.')
        changed = ", ".join(item["note_type"] for item in styled)
        lines.append(f'Long formulas now scroll in {changed}. Batch id {batch_id}: undo("{batch_id}") removes it.')
    if already:
        lines.append(f"Already set up: {', '.join(already)}.")
    return " ".join(lines)


@tool("Sync with AnkiWeb", SYNC)
async def sync(ctx: Ctx) -> str:
    """Sync the collection with AnkiWeb, so new cards reach the user's phone and reviews from the phone count."""
    try:
        await app(ctx).anki.invoke("sync", timeout=50)
    except AnkiTimeout:
        return (
            "No answer yet: the sync is still running in Anki, or Anki asks in a window whether to keep what is on "
            "this computer or what is on AnkiWeb. Ask the user to look at Anki, that choice overwrites the other side."
        )
    return "Synced with AnkiWeb."
