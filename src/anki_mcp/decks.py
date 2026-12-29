"""A deck kept in card files, and packages: the tools deck_check, deck_apply and deck_export.

deckfiles.py reads the files and compares, this module talks to Anki. New notes go in as a package, because only a
package gives a note the guid that a later package from the same files finds it by. Notes that are there get their
fields and tags through AnkiConnect, which leaves everything else about them alone and can be undone field by field.
"""

import asyncio
import base64
import json
import random
import re
import statistics
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Image as McpImage
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from anki_mcp import apkg, deckfiles, design, numbering, preview, rules
from anki_mcp.anki import DESIGN_IDS, AnkiError, NoteType, canonical_deck, deck_query, search_term
from anki_mcp.cardtext import KINDS, Card, cloze_spans, faithful, to_text, words, write_card
from anki_mcp.collection import Planned, change_fields, home_decks, journaled, remove_notes, tag_calls
from anki_mcp.deckfiles import BOTH, BY_HAND, CHANGED, GONE, NEW, SAME, FileCard, Known, Place, Row, State
from anki_mcp.drafts import _bring_design
from anki_mcp.files import locked
from anki_mcp.images import local_images
from anki_mcp.look import SHOW, _answer, _locator, _models, not_as_made, page_line
from anki_mcp.safe_html import sanitize
from anki_mcp.server import BATCH_PREFIX, CREATED_TAG, DRAFT, EXPORTS, OVERWRITES, App, Ctx, app, tool
from anki_mcp.server import confirm as ask  # deck_apply has a parameter called confirm
from anki_mcp.text import as_stored, count, lint, strip_html, truncate
from anki_mcp.undo import History

MAX_LISTED = 15  # cards shown with their text under one heading
MAX_HINTS = 40
BACKUPS = 3  # per deck
STORED_AT_ONCE = 20  # pictures per request
MAX_NOTES = 5000  # that a deck can have to be written as card files
PATH = "The folder with the card files (one .md file per chapter) or a single card file, as an absolute path"
DECK = "The deck the cards go into, by its full name. Needed the first time, remembered next to the files afterwards"
NO_ANKI = (
    "Anki is not running here, so nothing was compared or brought in. deck_export packs the card files into an .apkg "
    "file instead, which the user opens with Anki on their phone or computer."
)


def _label(card: FileCard) -> str:
    return card.card.id or f"note {card.card.nid}"


def _notes_and_cards(notes: int, cards: int) -> str:
    return count(notes, "note") + (f" ({cards} cards)" if cards != notes else "")


def _slug(name: str) -> str:
    return re.sub(r"[^\w-]+", "-", name).strip("-")[:40] or "deck"


@dataclass
class Checked:
    """What the card files say, and how that stands to Anki."""

    where: Place
    state: State
    deck: str
    cards: list[FileCard]
    errors: list[str] = field(default_factory=list)  # nothing goes anywhere before these are fixed
    found: list[rules.Finding] = field(default_factory=list)  # what the card rules say
    rows: list[Row] | None = None  # None: Anki is not there to compare with
    left: list[tuple[str, Known, dict[str, Any]]] = field(default_factory=list)  # gone from the files, still in Anki
    forgotten: list[str] = field(default_factory=list)  # gone from the files and from Anki
    pictures: dict[str, tuple[Path, str]] = field(default_factory=dict)  # name -> its file and digest
    store: list[str] = field(default_factory=list)  # the pictures Anki lacks or has an older version of


def _judge(cards: list[FileCard], has_picture: Callable[[str], bool]) -> list[rules.Finding]:
    found: list[rules.Finding] = []
    entries: list[rules.Entry] = []
    for card in cards:
        label, cloze = _label(card), card.nt.kind == "cloze"
        found += rules.check(card.card, card.nt.fields, cloze, card.nt.designed, has_picture, label)
        found += [rules.Finding(label, "check", problem) for problem in lint(card.html, as_text=True)]
        found += [rules.Finding(label, "check", f"repaired {what}: write it that way") for what in card.repaired]
        entries.append((label, card.card, card.nt.fields, cloze))
    return found + rules.check_together(entries)


def _whole(checked: Checked, card: FileCard) -> str:
    """The digest of all that a package carries of a card."""
    shown = {name for value in card.html.values() for name in local_images(value)}
    known = checked.state.pictures
    digests = {name: checked.pictures[name][1] if name in checked.pictures else known.get(name, "") for name in shown}
    return deckfiles.whole_digest(card, digests)


async def _read(a: App, path: str, deck: str | None) -> Checked:
    """Read the card files and check them against the card rules. Anki is asked for its note types and decks, if
    it is there."""
    given = Path(path).expanduser()
    if not given.is_absolute():
        raise ToolError(f"'{path}': pass the absolute path of the card files.")
    where = deckfiles.place(given)
    if isinstance(where, str):
        raise ToolError(where)
    try:
        state = State.load(where.state)
    except ValueError as e:
        raise ToolError(f"{e}. Move it away to start from what is in Anki: cards are found by their numbers.") from None
    types = await a.note_types.all(fresh=True)
    away = a.note_types.away
    decks: dict[str, int] = {} if away else await a.anki.invoke("deckNamesAndIds")
    name = canonical_deck(deck or state.deck, decks)
    if not name:
        raise ToolError("Pass deck: the name of the deck these cards go into. It is remembered next to the files.")

    def kind(named: str) -> NoteType | str:
        if named in KINDS:  # always the plugin's own: only their ids are the same in every collection
            return a.note_types.of_kind(named) or (
                f"a note type of the user's is called like the plugin's for '{named}'. Ask them to rename theirs"
            )
        same = [nt for nt in types if nt.name == named] or [nt for nt in types if nt.name.lower() == named.lower()]
        if same and named:
            return same[0]
        there = "" if away else f" Anki has: {', '.join(sorted(nt.name for nt in types if nt.in_anki))}"
        return f"no note type '{named}'. A new card begins with '## basic' or '## cloze'.{there}"

    cards, errors = deckfiles.read(where, kind, name)
    for card in cards:
        card.deck = canonical_deck(card.deck, decks) or name
    checked = Checked(where, state, name, cards, errors)
    seen: set[int] = set()
    for card in cards:
        if card.card.nid and not card.card.id:
            if card.card.nid in seen:
                errors.append(f"note {card.card.nid} stands in the files twice")
            seen.add(card.card.nid)

    media = set() if away else set(await a.anki.invoke("getMediaFilesNames", pattern="*"))
    used = sorted({name for card in cards for value in card.html.values() for name in local_images(value)})
    for picture in used:
        file = where.picture(picture) or (a.images.folder / picture if a.images.has(picture) else None)
        if file:
            checked.pictures[picture] = (file, deckfiles.picture_digest(file))
            if picture not in media or state.pictures.get(picture) != checked.pictures[picture][1]:
                checked.store.append(picture)

    def has_picture(picture: str) -> bool:
        return picture in checked.pictures or picture in media or picture in state.pictures

    for card in cards:
        card.whole = _whole(checked, card)
    checked.found = await asyncio.to_thread(_judge, cards, has_picture)
    places = {_label(card): f"{card.file.name}, card {_label(card)} (line {card.card.line})" for card in cards}
    errors += [f"{places.get(f.card, f.card)}: {f.text}" for f in checked.found if f.level == "error"]
    return checked


async def _compare(a: App, checked: Checked) -> None:
    """Find the note of every card and say where each card stands. Fills rows, left and forgotten."""
    state, cards = checked.state, checked.cards
    history = History(a.journal.entries())
    in_files = {card.key for card in cards}
    wanted: dict[int, str] = {}  # note id -> the card it should be
    for card in cards:
        known = state.cards.get(card.key)
        if nid := card.card.nid or (known.nid if known else 0):
            wanted[history.note(nid)] = card.key  # undo may have brought a deleted note back under a new id
    old = {key: known for key, known in state.cards.items() if key not in in_files and known.nid}
    ids = [*wanted, *(history.note(known.nid) for known in old.values())]
    infos = {info["noteId"]: info for info in await a.anki.invoke("notesInfo", notes=ids) if info} if ids else {}
    found = {key: infos[nid] for nid, key in wanted.items() if nid in infos}

    # A numbered card without its note: look for the number in its deck. The state file may be new or lost.
    lost = [card for card in cards if card.card.id and card.key not in found]
    types = {nt.name: nt for nt in await a.note_types.all()}
    own = [nt.name for nt in types.values() if nt.designed and nt.in_anki]
    by_number: dict[str, dict[str, Any]] = {}
    taken = {info["noteId"] for info in found.values()}
    for deck in sorted({card.deck for card in lost}) if own else []:
        query = " OR ".join(f"({deck_query(deck)} {search_term('note', name)})" for name in own)
        for info in await numbering.notes(a.anki, query):
            number = strip_html(info["fields"].get("ID", {}).get("value", "")).strip()
            if number and info["noteId"] not in taken:
                by_number.setdefault(number, info)
    for card in lost:
        if info := by_number.get(card.card.id):
            found[card.key] = info

    def undone(known: Known | None) -> bool:
        if not known or not known.batch or known.batch not in history.batches:
            return False
        return history.note(known.nid) not in history.left(known.batch)

    rows: list[Row] = []
    for card in cards:
        info, label = found.get(card.key), _label(card)
        if info and (nt := types.get(info["modelName"])) and nt.id != card.nt.id:
            checked.errors.append(
                f"{label}: the file says '## {card.card.kind}', and in Anki it is a note of the type {nt.name}. A note "
                "keeps its type: give the card a new number, and decide with the user what happens to the old note"
            )
        elif info and (missing := [name for name in card.html if name not in info["fields"]]):
            checked.errors.append(f"{label}: its note in Anki has no field {', '.join(missing)} any more")
        elif not info and not card.card.id:
            rows.append(Row(card, GONE))
        else:
            rows.append(deckfiles.compare(card, info, state.cards.get(card.key), undone(state.cards.get(card.key))))
    checked.rows = rows
    for key, known in old.items():
        if info := infos.get(history.note(known.nid)):
            checked.left.append((key, known, info))
        else:
            checked.forgotten.append(key)

    # A picture Anki has under the same name, with other content: it may belong to other cards.
    ours = {row.nid for row in rows if row.info} | {info["noteId"] for _, _, info in checked.left}
    for name in [name for name in checked.store if name not in state.pictures]:
        has = await a.anki.invoke("retrieveMediaFile", filename=name)
        if not has:
            continue
        if base64.b64decode(has) == checked.pictures[name][0].read_bytes():
            checked.store.remove(name)
            continue
        users = set(await a.anki.invoke("findNotes", query=search_term("", name)))
        if users - ours:
            checked.errors.append(
                f"picture {name}: Anki has another picture under this name, on {count(len(users - ours), 'note')} "
                "outside this deck. Give the file another name, here and in the cards that show it"
            )


async def _check(a: App, path: str, deck: str | None) -> Checked:
    checked = await _read(a, path, deck)
    if not a.note_types.away and not checked.errors:
        await _compare(a, checked)
    return checked


# --- what to tell --------------------------------------------------------------------------------------------------


def _listed(labels: list[str], most: int = 30) -> str:
    more = f" and {len(labels) - most} more" if len(labels) > most else ""
    return ", ".join(labels[:most]) + more


def _text_of(card: FileCard, name: str) -> str:
    return truncate(card.card.fields.get(name, "").replace("\n", " / "), 300) or "(empty)"


def _in_anki_text(row: Row, name: str) -> str:
    assert row.info
    value = deckfiles.in_anki(row.card, row.info).get(name, "")
    return truncate(to_text(value).replace("\n", " / "), 300) or "(empty)"


def _both_sides(rows: list[Row], new_last: bool = False) -> list[str]:
    """The fields that differ, as the file and as Anki has them. new_last: what Anki has is the old text."""
    lines = []
    for row in rows[:MAX_LISTED]:
        for name in row.differs:
            sides = [f"  file: {_text_of(row.card, name)}", f"  Anki: {_in_anki_text(row, name)}"]
            why = f" ({row.why})" if row.why else ""
            lines += [f"{_label(row.card)} {name}{why}", *(reversed(sides) if new_last else sides)]
        if row.add or row.drop:
            tags = [*(f"+{tag}" for tag in row.add), *(f"-{tag}" for tag in row.drop)]
            lines.append(f"{_label(row.card)} tags {' '.join(tags)}")
    if len(rows) > MAX_LISTED:
        lines.append(f"and {len(rows) - MAX_LISTED} more: {_listed([_label(row.card) for row in rows[MAX_LISTED:]])}")
    return lines


def _measured(cards: list[FileCard]) -> str:
    """How long the cards are, in a line."""
    asked = [card for card in cards if card.nt.kind != "cloze"]
    if len(asked) < 5:
        return ""
    fronts = [words(card.card.fields.get(card.nt.fields[0], "")) for card in asked]
    backs = [words(card.card.fields.get("Back", "")) for card in asked if "Back" in card.card.fields]
    gaps = len(cards) - len(asked)
    back = f", back {statistics.median(backs):g}" if backs else ""
    return f"Words, median: front {statistics.median(fronts):g}{back}. {count(gaps, 'note')} with gaps."


def _by_status(checked: Checked) -> dict[str, list[Row]]:
    by: dict[str, list[Row]] = {status: [] for status in (NEW, CHANGED, BY_HAND, BOTH, GONE, SAME)}
    for row in checked.rows or []:
        by[row.status].append(row)
    return by


def _hints(checked: Checked, fresh: set[str] | None = None) -> list[str]:
    """What the card rules say about the cards that are new or changed. The others were looked at before."""
    if fresh is None and checked.rows is not None:
        fresh = {_label(row.card) for row in checked.rows if row.status in (NEW, CHANGED, BY_HAND, BOTH)}
    hints = [f for f in checked.found if f.level == "check" and (fresh is None or f.card in fresh or f.other in fresh)]
    lines = [f"{f.card} {f.text}" if f.card != "all" else f.text for f in hints[:MAX_HINTS]]
    if len(hints) > MAX_HINTS:
        lines.append(
            f"and {len(hints) - MAX_HINTS} more hints, on {_listed(sorted({f.card for f in hints[MAX_HINTS:]}))}"
        )
    return lines


def _report(checked: Checked) -> list[str]:
    cards = checked.cards
    files = count(len(checked.where.files), "file")
    lines = [f"Deck '{checked.deck}', {files} in {checked.where.files[0].parent}: {count(len(cards), 'card')}."]
    if measured := _measured(cards):
        lines.append(measured)
    if checked.errors:
        shown = checked.errors[:60]
        more = [f"and {len(checked.errors) - 60} more"] if len(checked.errors) > 60 else []
        return [
            *lines,
            "Errors. Fix these in the files, then call this again. Nothing was compared yet:",
            *shown,
            *more,
        ]
    if checked.rows is None:
        hints = _hints(checked)
        lines += ["From the card rules, fix each or leave it for a reason:", *hints] if hints else []
        return [*lines, "No errors. " + NO_ANKI.replace(" or brought in", "")]
    by = _by_status(checked)
    numbers = [
        f"{len(by[NEW])} new",
        f"{len(by[CHANGED])} changed in the files",
        f"{len(by[BY_HAND])} changed by the user in Anki",
        f"{len(by[BOTH])} changed on both sides",
        f"{len(by[GONE])} deleted in Anki",
        f"{len(checked.left)} no longer in the files",
        f"{len(by[SAME])} the same",
    ]
    lines.append("Against Anki: " + ", ".join(numbers) + ".")
    if by[NEW]:
        lines.append(f"New: {_listed([_label(row.card) for row in by[NEW]])}")
        if undone := [_label(row.card) for row in by[NEW] if row.why]:
            lines.append(f"Their import was undone, so deck_apply adds them again: {_listed(undone)}")
    if by[CHANGED]:
        lines += ["Changed in the files, deck_apply updates Anki:", *_both_sides(by[CHANGED], new_last=True)]
    if by[BY_HAND]:
        lines += [
            "Changed by the user in Anki. Their version wins: deck_apply writes it into the file.",
            *_both_sides(by[BY_HAND]),
        ]
    if by[BOTH]:
        lines.append(
            "Changed on both sides. Show the user both versions and ask; deck_apply leaves these cards alone until "
            "use_file or use_anki names them:"
        )
        lines += _both_sides(by[BOTH])
    if by[GONE]:
        lines.append(
            f"Deleted in Anki: {_listed([_label(row.card) for row in by[GONE]])}. They stay deleted. Take them out "
            "of the files, or name them in use_file if the user wants them back."
        )
    if checked.left:
        titles = [f"{key} ({numbering.title(info)})" for key, _, info in checked.left[:MAX_LISTED]]
        more = f" and {len(checked.left) - MAX_LISTED} more" if len(checked.left) > MAX_LISTED else ""
        lines.append(
            f"No longer in the files, still in Anki: {'; '.join(titles)}{more}. Ask the user whether to suspend or "
            "delete them, and pass that to deck_apply as removed."
        )
    if checked.store:
        lines.append(f"Pictures that go to Anki: {_listed(checked.store)}")
    if hints := _hints(checked):
        lines += ["From the card rules, about the new and changed cards. Fix each or leave it for a reason:", *hints]
    return lines


# --- deck_check ------------------------------------------------------------------------------------------------------


async def _sides(a: App, cards: list[FileCard]) -> list[tuple[str, list[tuple[str, str]]]]:
    """The card sides to show, grouped by the styling of their note types."""
    models = await _models(a, {card.nt.name for card in cards})
    groups: dict[str, list[tuple[str, str]]] = {}
    for card in cards:
        model, made = models.get(card.nt.name), design.NOTE_TYPES.get(DESIGN_IDS.get(card.nt.id, ""))
        shape = preview.Shape.of_model(model) if model else preview.Shape.of_design(made) if made else None
        if shape is None:
            continue
        fields = card.html | ({"ID": card.card.id} if card.nt.designed else {})
        clean = {name: sanitize(fields.get(name, "")) for name in shape.fields}
        groups.setdefault(shape.css, []).extend(preview.sides(_label(card), shape, clean))
    return list(groups.items())


def _chosen(checked: Checked, wanted: list[str]) -> list[FileCard]:
    """The cards a preview names: numbers, ranges like 01-01:01-30, 'changed' and 'all'."""
    labels = [_label(card) for card in checked.cards]
    at = {label: i for i, label in enumerate(labels)}
    picked: set[int] = set()
    for item in wanted:
        first, colon, last = item.partition(":")
        if item == "all":
            picked |= set(at.values())
        elif item == "changed":
            fresh = {_label(row.card) for row in checked.rows or [] if row.status in (NEW, CHANGED, BY_HAND, BOTH)}
            picked |= {i for label, i in at.items() if checked.rows is None or label in fresh}
        elif first in at and (not colon or last in at):
            picked |= set(range(at[first], at[last if colon else first] + 1))
        else:
            raise ToolError(f"preview: the files have no card '{item}'. Numbers look like {_listed(labels[:3])}.")
    return [checked.cards[i] for i in sorted(picked)]


def _gap_hidden(text: str, number: int) -> str:
    """A cloze text as the card of one gap asks it: that gap as [...] or [its hint], the others filled in."""
    out, at = "", 0
    for start, end, n, hidden in cloze_spans(text):
        answer, _, hint = hidden.partition("::")
        out += text[at:start] + (f"[{hint or '...'}]" if n == number else answer)
        at = end
    return out + text[at:]


def _fronts(checked: Checked) -> str:
    """Only the questions, in an order that mixes the chapters and is the same on every call."""
    asked: list[str] = []
    for card in checked.cards:
        fields = card.card.fields
        first = fields.get(card.nt.fields[0], "")
        above = f"({fields['Context']})\n" if fields.get("Context") and card.nt.designed else ""
        if card.nt.kind != "cloze":
            asked.append(f"{_label(card)}\n{above}{first}")
            continue
        for number in sorted({n for _, _, n, _ in cloze_spans(first)}):
            asked.append(f"{_label(card)}, gap {number}\n{above}{_gap_hidden(first, number)}")
    random.Random(len(asked)).shuffle(asked)
    head = (
        f"{count(len(asked), 'question')} of '{checked.deck}' in mixed order, without the answers. Write down your "
        "answer to each one before you read any card file."
    )
    return "\n\n".join([head, *asked])


@tool("Check a deck kept in card files", DRAFT)
async def deck_check(
    ctx: Ctx,
    path: Annotated[str, Field(description=PATH)],
    deck: Annotated[str | None, Field(description=DECK)] = None,
    preview_cards: Annotated[
        list[str] | None,
        Field(
            description="Cards to show as pictures: numbers like '01-07', ranges like '01-01:01-30', 'changed' for "
            "the new and changed ones, 'all'. Thirty cards fit into one call"
        ),
    ] = None,
    night: Annotated[bool, Field(description="The pictures in dark mode")] = False,
    show: Annotated[bool, Field(description=SHOW)] = False,
    fronts: Annotated[
        bool,
        Field(
            description="Return only the questions, in mixed order and without the answers, for answering them blind"
        ),
    ] = False,
) -> list[str | McpImage]:
    """Read a deck that is kept in card files, check every card against the card rules and the cards against each
    other, and compare them with Anki: which cards are new, changed in a file, changed by the user in Anki, deleted
    there or gone from the files. Changes nothing, neither in Anki nor in the files.

    Also writes a page with all cards for the user, one file that opens on any device. Errors have to be fixed in
    the files first; deck_apply brings the rest into Anki once the user has seen the numbers. Without Anki it still
    checks the cards, and deck_export packs them into a file.
    """
    a = app(ctx)
    checked = await _check(a, path, deck)
    lines = _report(checked)
    if checked.errors:
        return ["\n".join(lines)]
    if fronts:
        return [_fronts(checked)]
    base = await _locator(a)

    def locate(name: str) -> Path | None:
        return checked.where.picture(name) or base(name)

    name = f"deck-{_slug(checked.deck)}"
    folder = a.images.previews
    whole = await preview.sheets(await _sides(a, checked.cards), locate, folder, name, a.data, night, most=0)
    page = await page_line(whole.page, show)
    by = _by_status(checked)
    if checked.rows is not None and (
        by[NEW] or by[CHANGED] or by[BY_HAND] or by[BOTH] or checked.left or checked.store
    ):
        lines.append("Tell the user these numbers and what changes. When they agree, call deck_apply.")
    elif checked.rows is not None:
        lines.append("Anki has what the files say: there is nothing to bring in.")
    if not preview_cards:
        return ["\n".join([*lines, page])]
    shown = _chosen(checked, preview_cards)
    made = await preview.sheets(
        await _sides(a, shown), locate, folder, f"{name}-shown", a.data, night, written=whole.page
    )
    on_pictures = {label.split(" ")[0] for _, labels in made.pictures for label in labels}
    rest = [_label(card) for card in shown if _label(card) not in on_pictures]
    made.note = re.sub(r" ?Not on a picture yet.*$", "", made.note)
    if rest and made.pictures:
        made.note += f" Not on a picture yet: preview_cards=['{rest[0]}:{rest[-1]}'] shows the next ones."
    cards = f"{count(len(shown) - len(rest), 'card')} as on a phone, 375 px wide."
    return _answer(made, ["\n".join(lines), cards], page)


# --- deck_apply ------------------------------------------------------------------------------------------------------


async def _backup(a: App, deck: str) -> Path:
    """Have Anki write the deck with its review history into the plugin's folder. Keeps the newest few per deck."""
    folder = a.data / "backups"
    folder.mkdir(exist_ok=True)
    path = folder / f"{_slug(deck)}-{time.strftime('%Y%m%d-%H%M%S')}.apkg"
    done = await a.anki.invoke("exportPackage", deck=deck, path=str(path), includeSched=True, timeout=300)
    if not done or not path.is_file():
        raise ToolError(f"Anki could not write a backup of '{deck}' to {path}, so nothing was changed.")
    for old in sorted(folder.glob(f"{_slug(deck)}-*.apkg"))[:-BACKUPS]:
        old.unlink(missing_ok=True)
    return path


async def _store_pictures(a: App, checked: Checked) -> None:
    """Put new and changed pictures into Anki's media folder under their own names, before any card shows them."""
    names = checked.store
    for start in range(0, len(names), STORED_AT_ONCE):
        calls = []
        for name in names[start : start + STORED_AT_ONCE]:
            data = base64.b64encode(checked.pictures[name][0].read_bytes()).decode()
            calls.append(("storeMediaFile", {"filename": name, "data": data, "deleteExisting": True}))
        results = await a.anki.multi(calls)
        for name, result in zip(names[start : start + STORED_AT_ONCE], results, strict=True):
            if result != name:
                raise ToolError(f"Anki did not store the picture {name} ({result}). No card was changed.")
            checked.state.pictures[name] = checked.pictures[name][1]


def _packed(row: Row, key: str, position: int, tags: list[str], changed: int = 0) -> apkg.Packed:
    card = row.card
    made = design.NOTE_TYPES[DESIGN_IDS[card.nt.id]]
    fields = card.html | {"ID": card.card.id}
    return apkg.Packed(apkg.guid(key, card.card.id), made, fields, tags, card.deck, changed, position)


def _extra(row: Row, info: dict[str, Any]) -> list[str]:
    """The tags a note has beyond those its file gives it or takes off it: the user's own and the plugin's."""
    from_file = {tag.casefold() for tag in [*row.card.tags, *row.drop]}
    return [tag for tag in info["tags"] if tag.casefold() not in from_file]


def _known(row: Row, info: dict[str, Any], old: Known | None, **more: Any) -> Known:
    """What to remember of a card whose file and note were just made alike, or found alike. 'info' is its note
    as it is now, but for the tags of the file, which may be set a moment later."""
    there = deckfiles.digest(deckfiles.in_anki(row.card, info))
    known = Known(
        nid=info["noteId"],
        file=deckfiles.digest(row.card.html),
        anki=there,
        before=old.before if old and old.anki == there else "",  # still what deck_apply wrote: undo is told by it
        tags=row.card.tags,
        extra=_extra(row, info),
        batch=old.batch if old else "",
        packed=row.card.whole,
        changed=info["mod"],
    )
    return replace(known, **more)


async def _add(a: App, checked: Checked, rows: list[Row], positions: dict[str, int]) -> tuple[str, list[str], int]:
    """Bring new cards into Anki as a package. Returns the batch, what is not as in the files, and the cards made."""
    state = checked.state
    entry = {"kind": "commit", "by": "deck_apply", "deck_files": str(checked.where.state), "cards": len(rows)}
    with journaled(a, entry) as batch_id:
        tags = [CREATED_TAG, BATCH_PREFIX + batch_id]
        notes = [_packed(row, state.key, positions[row.card.key], [*row.card.tags, *tags]) for row in rows]
        path = a.data / f"deck-{batch_id}.apkg"
        # Without pictures and with note types as old as can be: both are in Anki already, and stay as they are.
        apkg.build(path, notes, {}, styled=0)
        try:
            await a.anki.invoke("importPackage", path=str(path.resolve()), timeout=300)
        finally:
            path.unlink(missing_ok=True)
        infos = await numbering.notes(a.anki, f'"tag:{BATCH_PREFIX}{batch_id}"')
    by_number = {strip_html(info["fields"].get("ID", {}).get("value", "")).strip(): info for info in infos}
    created, problems, made = [], [], 0
    for row, note in zip(rows, notes, strict=True):
        card, label = row.card, _label(row.card)
        info = by_number.get(card.card.id)
        if not info:
            problems.append(f"{label}: not in Anki after the import")
            continue
        there = deckfiles.in_anki(card, info)
        if wrong := [
            name for name in card.names if as_stored(card.html.get(name, "")) != as_stored(there.get(name, ""))
        ]:
            problems.append(f"{label}: {', '.join(wrong)} reads differently in Anki than in the file")
        gaps = len({n for n in re.findall(r"\{\{c(\d+)::", card.html.get(card.nt.fields[0], ""))}) or 1
        if len(info["cards"]) != (gaps if card.nt.kind == "cloze" else 1):
            problems.append(f"{label}: Anki made {count(len(info['cards']), 'card')} of it")
        if info["modelName"] != card.nt.name:
            problems.append(f"{label}: came into the note type {info['modelName']}, not {card.nt.name}")
        made += len(info["cards"])
        fields = {name: as_stored(value) for name, value in note.fields.items()}
        created.append(
            {
                "note_id": info["noteId"],
                "deck": card.deck,
                "note_type": info["modelName"],
                "fields": fields,
                "tags": note.tags,
            }
        )
        state.cards[card.key] = _known(row, info, None, batch=batch_id)
    a.journal.append({"batch_id": batch_id, **entry, "created": created, "complete": True})
    return batch_id, problems, made


def _planned(rows: list[Row]) -> list[Planned]:
    planned: list[Planned] = []
    for row in rows:
        assert row.info
        current = {name: value["value"] for name, value in row.info["fields"].items()}
        numbered = numbering.find(row.info)
        fields = {}
        for name in row.differs:
            fields[name] = row.card.html.get(name, "")
            if numbered and numbered[0] == name:  # the card number the plugin put there stays
                fields[name] += numbering.marker(numbered[1])
        planned.append((row.nid, fields, {name: current[name] for name in fields}))
    return planned


async def _tag_and_suspend(a: App, rows: list[Row], suspend: list[dict[str, Any]]) -> str:
    """Give notes the tags of their files and suspend the cards of notes that left the files, as one batch."""
    added: dict[str, list[int]] = {}
    dropped: dict[str, list[int]] = {}
    for row in rows:
        for tag in row.add:
            added.setdefault(tag, []).append(row.nid)
        for tag in row.drop:
            dropped.setdefault(tag, []).append(row.nid)
    calls = tag_calls([row.info for row in rows if row.info], off=dropped, on=added)
    entry: dict[str, Any] = {"kind": "organize", "by": "deck_apply"}
    entry |= {"tags_added": added} if added else {}
    entry |= {"tags_removed": dropped} if dropped else {}
    cards = [card for info in suspend for card in info["cards"]]
    if cards:
        states = await a.anki.invoke("areSuspended", cards=cards)
        awake = [card for card, state in zip(cards, states, strict=True) if state is False]
        if awake:
            calls.append(("suspend", {"cards": awake}))
            entry |= {"suspended": awake, "suspend": True}
    if not calls:
        return ""
    with journaled(a, entry) as batch_id:
        results = await a.anki.multi(calls)
    if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
        raise ToolError(f'Not every tag was set: {"; ".join(failed)}. undo("{batch_id}") takes back what was.')
    return batch_id


USE_FILE = (
    "Numbers of cards whose text in the file wins over what Anki has: cards changed on both sides, and cards "
    "deleted in Anki that the user wants back. Only after the user decided"
)
USE_ANKI = "Numbers of cards changed on both sides whose version in Anki wins and goes into the file"
REMOVED = (
    "What happens to cards that left the files and are still in Anki, once the user decided: 'suspend' them, "
    "'delete' them, or 'keep' them in Anki for good. 'ask' leaves them and lists them again"
)


@tool("Bring a deck's card files into Anki", OVERWRITES)
async def deck_apply(
    ctx: Ctx,
    path: Annotated[str, Field(description=PATH)],
    deck: Annotated[str | None, Field(description=DECK)] = None,
    use_file: Annotated[list[str] | None, Field(description=USE_FILE)] = None,
    use_anki: Annotated[list[str] | None, Field(description=USE_ANKI)] = None,
    removed: Annotated[Literal["ask", "keep", "suspend", "delete"], Field(description=REMOVED)] = "ask",
    confirm: Annotated[
        bool,
        Field(
            description="false only when the user said to bring the cards in without asking. Otherwise their client "
            "asks them once more in a dialog"
        ),
    ] = True,
) -> str:
    """Bring what deck_check found into Anki, after the user has seen its numbers and agreed: new cards are added in
    the order of the files, cards changed in a file are updated, and every card keeps its review history. What the
    user changed in Anki is never overwritten: it goes into the file, and a card changed on both sides waits until
    use_file or use_anki names it.

    Makes a backup of the deck with its review history first and reads every note back afterwards. Returns batch ids
    for undo.
    """
    a = app(ctx)
    async with locked(a.data / "deck-apply.lock"):  # two calls at once would add the new cards twice
        return await _apply(ctx, path, deck, set(use_file or []), set(use_anki or []), removed, confirm)


async def _apply(
    ctx: Ctx, path: str, deck: str | None, use_file: set[str], use_anki: set[str], removed: str, confirm: bool
) -> str:
    a = app(ctx)
    checked = await _check(a, path, deck)
    if checked.errors:
        raise ToolError("\n".join(["Nothing was changed.", *_report(checked)[1:]]))
    if checked.rows is None:
        raise ToolError(NO_ANKI)
    state, by = checked.state, _by_status(checked)
    rows = {_label(row.card): row for row in checked.rows}
    wrong = [f"{name}: named in use_file and in use_anki" for name in sorted(use_file & use_anki)]
    for name in sorted(use_file ^ use_anki):
        row = rows.get(name)
        if not row or row.status not in (BOTH, GONE) or (row.status == GONE and name in use_anki):
            wrong.append(
                f"{name}: not a card that was changed on both sides"
                + ("" if name in use_anki else " or deleted in Anki")
            )
        elif row.status == GONE and not row.card.card.id:
            wrong.append(
                f"{name}: only a card with a number can be added again. Give it '## basic' or '## cloze' and an id"
            )
    if wrong:
        raise ToolError("\n".join(["Nothing was changed.", *wrong]))

    add = [*by[NEW], *(row for row in by[GONE] if _label(row.card) in use_file)]
    forced = [row for row in by[BOTH] if _label(row.card) in use_file]
    update = [*(row for row in by[CHANGED] if row.differs), *forced]
    to_file = [*by[BY_HAND], *(row for row in by[BOTH] if _label(row.card) in use_anki)]
    waiting = [row for row in by[BOTH] if _label(row.card) not in use_file | use_anki]
    held = {row.card.key for row in waiting}
    tagged = [row for row in checked.rows if row.info and row.card.key not in held and (row.add or row.drop)]
    leaving = [info for _, _, info in checked.left] if removed in ("suspend", "delete") else []

    coming = sorted({row.card.nt.name for row in add if not row.card.nt.in_anki})
    for nt in {row.card.nt.name: row.card.nt for row in add if row.card.nt.in_anki}.values():
        if problem := not_as_made(nt):
            raise ToolError(f"Nothing was changed: {problem}.")
    if confirm and (add or update or tagged or leaving):
        theirs = sum(CREATED_TAG not in row.info["tags"] for row in update if row.info)
        parts = [count(len(add), "new card") if add else "", count(len(update), "changed card") if update else ""]
        parts += [f"new tags on {count(len(tagged), 'note')}"] if tagged else []
        what = ", ".join(part for part in parts if part) or "nothing new"
        more = f" {theirs} of the changed notes you wrote yourself." if theirs else ""
        more += f" On {count(len(forced), 'card')} this overwrites what was changed in Anki." if forced else ""
        if leaving:
            verb = "deleted, with their review history" if removed == "delete" else "suspended"
            more += f" {count(len(leaving), 'note')} that left the files {'is' if len(leaving) == 1 else 'are'} {verb}."
        more += f" This adds the note types {' and '.join(coming)} for the card design." if coming else ""
        plan = [(row.card.key, row.card.whole) for row in [*add, *update, *tagged]]
        await ask(
            ctx,
            "deck-apply",
            f"Bring the card files into Anki, deck {checked.deck}: {what}?{more} A backup is made first, and undo "
            "takes the changes back.",
            about=json.dumps([plan, sorted(info["noteId"] for info in leaving), removed]),
        )

    lines: list[str] = []
    done: list[str] = []
    undo: list[str] = []
    problems: list[str] = []
    changes_anki = bool(add or update or tagged or leaving or checked.store)
    decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    if changes_anki and checked.deck in decks:
        lines.append(f"Backup with the review history: {await _backup(a, checked.deck)}")
    state.deck, state.key = checked.deck, state.key or checked.deck
    await _store_pictures(a, checked)
    for name, (_, digest) in checked.pictures.items():
        state.pictures.setdefault(name, digest)
    lines += await _bring_design(a) if coming else []

    # Tags first: what is remembered of a note below takes them as set.
    if batch_id := await _tag_and_suspend(a, tagged, leaving if removed == "suspend" else []):
        done += [f"set the tags of {count(len(tagged), 'note')}"] if tagged else []
        if removed == "suspend" and leaving:
            done.append(f"suspended {count(len(leaving), 'note')} that left the files")
        undo.append(f'undo("{batch_id}") takes back tags and suspension')
    later = {row.card.key for row in [*update, *to_file, *waiting]}
    for row in checked.rows:  # what is alike: remembered, so that the next change can be told
        if row.info and row.card.key not in later:
            state.cards[row.card.key] = _known(row, row.info, state.cards.get(row.card.key))
    state.save()
    if add:
        positions = {card.key: i for i, card in enumerate(checked.cards, start=1)}
        batch_id, wrong, cards = await _add(a, checked, add, positions)
        state.save()
        added = len(add) - sum("not in Anki" in problem for problem in wrong)
        done.append(f"added {_notes_and_cards(added, cards)}")
        undo.append(f'undo("{batch_id}") removes the new notes')
        problems += wrong
    if update:
        batch_id, saved, wrong = await change_fields(a, _planned(update), by="deck_apply")
        after = await a.anki.invoke("notesInfo", notes=saved) if saved else []
        now = {info["noteId"]: info for info in after if info}
        typed_over = {row.card.key for row in forced}
        for row in update:
            if row.info and (info := now.get(row.nid)):
                # If undo brings back what the file changed, the file is newer again. Not what the user had typed.
                before = "" if row.card.key in typed_over else deckfiles.digest(deckfiles.in_anki(row.card, row.info))
                state.cards[row.card.key] = _known(row, info, state.cards.get(row.card.key), before=before)
        state.save()
        done.append(f"updated {count(len(saved), 'note')}")
        undo += [f'undo("{batch_id}") gives the changed notes their old text'] if saved else []
        problems += wrong
    if removed == "delete" and leaving:
        gone = await remove_notes(a, leaving, by="deck_apply")
        done.append(f"deleted {count(len(leaving) - len(gone.left), 'note')} that left the files")
        undo.append(f'undo("{gone.batch_id}") adds the deleted notes back, without their review history')
        problems += [f"{nid}: not deleted ({gone.reason})" for nid in gone.left]
    for key in [*(key for key, _, _ in checked.left if removed != "ask"), *checked.forgotten]:
        state.cards.pop(key, None)

    lossy: list[str] = []
    for row in to_file:
        if fields := deckfiles.take_over(row):
            lossy.append(f"{_label(row.card)} {', '.join(fields)}")
    try:
        deckfiles.write_back([row.card for row in to_file])
    except (OSError, ValueError) as e:
        problems.append(f"What the user changed in Anki did not get into the files: {e}")
    else:
        for row in to_file:
            assert row.info
            row.card.whole = _whole(checked, row.card)
            state.cards[row.card.key] = _known(row, row.info, state.cards.get(row.card.key))
        if to_file:
            done.append(
                f"wrote what the user changed in Anki into the files ({_listed([_label(row.card) for row in to_file])})"
            )
    state.save()

    said = ", ".join(done) if done else "Anki has what the files say, nothing was changed"
    lines.insert(0, f"Deck '{checked.deck}': {said}.")
    if undo:
        lines.append("To take it back, the newest first: " + "; ".join(reversed(undo)) + ".")
    if problems:
        lines += ["Not as in the files, look at these:", *problems]
    if lossy:
        lines.append(
            "Changed in Anki with formatting that a card file cannot hold. The file has the words, Anki keeps the "
            "user's version until the card is changed in the file:"
        )
        lines += lossy
    if waiting:
        lines.append(
            f"Left alone, changed on both sides: {_listed([_label(row.card) for row in waiting])}. Ask the user, then "
            "name each in use_file or use_anki."
        )
    if deleted := [_label(row.card) for row in by[GONE] if _label(row.card) not in use_file]:
        lines.append(f"Deleted in Anki and not added again: {_listed(deleted)}.")
    if checked.left and removed == "ask":
        lines.append(
            f"{count(len(checked.left), 'card')} left the files and are still in Anki: ask the user whether to suspend "
            "or delete them, then call this again with removed."
        )
    if changes_anki:
        lines.append("sync brings this to AnkiWeb and the user's phone: offer it.")
    return "\n".join(lines)


# --- deck_export -----------------------------------------------------------------------------------------------------


def _package_path(given: str) -> Path:
    path = Path(given).expanduser()
    if not path.is_absolute() or path.suffix.lower() != ".apkg":
        raise ToolError(f"'{given}': the package needs an absolute path that ends in .apkg.")
    if not path.parent.is_dir():
        raise ToolError(f"The folder {path.parent} does not exist.")
    if path.exists() and not zipfile.is_zipfile(path):
        raise ToolError(f"{path} exists and is no Anki package. Pick another file name.")
    return path


HOW_TO_OPEN = (
    "Tell the user in two sentences: send the file to the phone or open it on the computer, and open it with Anki. "
    "Anki then adds the cards, and a later file from the same cards updates them and keeps the review history."
)


async def _from_files(a: App, target: Path, path: str, deck: str | None) -> str:
    checked = await _read(a, path, deck)
    if checked.errors:
        raise ToolError("\n".join(["No file was written.", *_report(checked)[1:]]))
    state, now = checked.state, int(time.time())
    state.deck, state.key = checked.deck, state.key or checked.deck
    notes, pictures, skipped, changed = [], {}, [], set()
    for position, card in enumerate(checked.cards, start=1):
        if not card.card.id:
            skipped.append(_label(card))
            continue
        known = state.cards.setdefault(card.key, Known())
        if not known.changed or known.packed != card.whole:  # new, or not as Anki got it last
            written = deckfiles.digest(card.html)
            known.sent += [written] if written not in known.sent[-1:] else []
            known.packed, known.changed = card.whole, now
            changed.add(_label(card))
        tags = [*card.tags, *known.extra, *([] if known.nid else [CREATED_TAG])]
        notes.append(_packed(Row(card, NEW), state.key, position, tags, known.changed))
        shown = {name for value in card.html.values() for name in local_images(value)}
        pictures |= {name: checked.pictures[name][0] for name in shown if name in checked.pictures}
    if not notes:
        raise ToolError("No file was written: none of the cards has a number, and a package needs one for each.")
    made, cards = await asyncio.to_thread(apkg.build, target, notes, pictures)
    state.pictures |= {name: checked.pictures[name][1] for name in pictures}
    state.save()
    with_pictures = f" with {count(len(pictures), 'picture')}" if pictures else ""
    lines = [f"Wrote {_notes_and_cards(made, cards)} of deck '{checked.deck}'{with_pictures} to {target}."]
    if not changed:
        lines.append(
            "None of them changed since Anki got them last. Where Anki has these cards it takes nothing from the "
            "file; a collection that lacks them gets them all."
        )
    elif len(changed) < made:
        lines.append(
            f"{len(changed)} of them are new or changed since the last time. Anki takes only those from the file, so "
            "what the user changed on the others stays."
        )
    if changed and any(known.nid or len(known.sent) > 1 for known in state.cards.values()):
        lines.append(
            "A file cannot see what the user changed in Anki: on a card that changed in the files too, their change "
            "and their own tags are overwritten. With Anki running, deck_apply asks instead."
        )
    if skipped:
        lines.append(f"Not in the file, they have no number and need Anki: {_listed(skipped)}.")
    if hints := _hints(checked, changed):
        lines += ["From the card rules, about the new and changed cards. Fix each or leave it for a reason:", *hints]
    return "\n".join([*lines, HOW_TO_OPEN])


async def _from_draft(a: App, target: Path, draft_id: str) -> str:
    draft = a.drafts.load(draft_id)
    notes, pictures, skipped = [], {}, []
    for card in draft.cards:
        made = design.BY_NAME.get(card.note_type)
        if made is None:
            skipped.append(f"#{card.n}")
            continue
        fields = {name: as_stored(value) for name, value in card.fields.items()}
        notes.append(
            apkg.Packed(apkg.guid(f"draft {draft.id}", str(card.n)), made, fields, [*card.tags, CREATED_TAG], card.deck)
        )
        names = {name for value in fields.values() for name in local_images(value)}
        pictures |= {name: a.images.folder / name for name in names if a.images.has(name)}
    if not notes:
        raise ToolError(
            "No file was written: a package can only hold cards of the plugin's card design ('## basic' and "
            "'## cloze'). The cards of this draft are of other note types, which need Anki."
        )
    made_notes, cards = await asyncio.to_thread(apkg.build, target, notes, pictures)
    lines = [f"Wrote {_notes_and_cards(made_notes, cards)} of draft {draft_id} to {target}. The draft stays."]
    if skipped:
        lines.append(
            f"Not in the file: {_listed(skipped)}. Image occlusion and cards of the user's own note types need Anki; "
            "draft_commit adds them once it runs."
        )
    return "\n".join([*lines, HOW_TO_OPEN])


async def _from_anki(a: App, target: Path, deck: str, review_history: bool) -> str:
    decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    name = canonical_deck(deck, decks)
    if name not in decks:
        raise ToolError(f"There is no deck '{deck}'. There are: {', '.join(sorted(decks))}")
    done = await a.anki.invoke("exportPackage", deck=name, path=str(target), includeSched=review_history, timeout=300)
    if not done or not target.is_file():
        raise ToolError(f"Anki could not write '{name}' to {target}.")
    size = target.stat().st_size / 1e6
    with_history = "with its review history" if review_history else "without the review history"
    return f"Anki wrote the deck '{name}' {with_history} to {target} ({size:.1f} MB)."


async def _as_files(a: App, folder: Path, deck: str) -> str:
    """Write a deck that is in Anki as card files, with the state that says: this is what Anki has."""
    decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    name = canonical_deck(deck, decks)
    if name not in decks:
        raise ToolError(f"There is no deck '{deck}'. There are: {', '.join(sorted(decks))}")
    infos = await numbering.notes(a.anki, deck_query(name))
    if not infos:
        raise ToolError(f"The deck '{name}' has no notes.")
    if len(infos) > MAX_NOTES:
        raise ToolError(f"'{name}' has {len(infos)} notes, more than {MAX_NOTES}: write its subdecks one by one.")
    homes = await home_decks(a, [info["cards"][0] for info in infos if info["cards"]])
    in_deck: dict[str, list[dict[str, Any]]] = {}
    for info in sorted(infos, key=lambda info: info["noteId"]):
        in_deck.setdefault(homes.get(info["cards"][0], name) if info["cards"] else name, []).append(info)
    state = State(folder / deckfiles.STATE, name, name)
    numbers: set[str] = set()
    skipped = lossy = total = 0
    texts: list[tuple[str, str]] = []
    for index, (home, notes) in enumerate(sorted(in_deck.items()), start=1):
        file = folder / f"{index:02d}-{_slug(home.rsplit('::', 1)[-1]).lower()}.md"
        parts = [f"# {home}\n\ndeck: {home}"]
        for info in notes:
            nt = await a.note_types.of(info)
            if nt.kind == "io":
                skipped += 1
                continue
            values = {field: numbering.strip(info["fields"][field]["value"]) for field in nt.written}
            number = strip_html(info["fields"]["ID"]["value"]).strip() if nt.designed and "ID" in info["fields"] else ""
            if not deckfiles.NUMBER.fullmatch(number) or number in numbers:
                number = ""
            numbers.add(number)
            card = Card(DESIGN_IDS.get(nt.id, nt.name), id=number, nid=0 if number else info["noteId"])
            card.tags = deckfiles.own_tags(info["tags"])
            card.fields = {field: to_text(value) for field, value in values.items() if value.strip()}
            lossy += any(not faithful(value) for value in values.values())
            entry = FileCard(card, file, home, nt)
            entry.render()
            shown = {picture for value in entry.html.values() for picture in local_images(value)}
            entry.whole = deckfiles.whole_digest(entry, dict.fromkeys(shown, ""))
            state.cards[entry.key] = _known(Row(entry, SAME), info, None)
            parts.append(write_card(card, nt.written))
            total += 1
        texts.append((str(file), "\n\n".join(parts) + "\n"))
    if not total:
        raise ToolError(f"'{name}' has only image occlusion notes, which cannot be kept in card files.")
    folder.mkdir(exist_ok=True)
    for file, text in texts:
        Path(file).write_text(text, encoding="utf-8")
    state.save()
    lines = [
        f"Wrote {count(total, 'note')} of '{name}' as card files to {folder}, one file per deck.",
        "From now on change the cards there: deck_check compares the files with Anki, deck_apply brings the changes "
        + "in, and the review history stays. Notes without a number of their own are named by 'nid:'.",
    ]
    if lossy:
        lines.append(
            f"{count(lossy, 'note')} have formatting that a card file cannot hold, colours or fonts for example. The "
            "files have their words. Such a note keeps its formatting in Anki until its card is changed in a file."
        )
    if skipped:
        lines.append(f"{count(skipped, 'image occlusion note')} stay in Anki only.")
    return "\n".join(lines)


@tool("Write a deck to a file", EXPORTS)
async def deck_export(
    ctx: Ctx,
    to: Annotated[
        str,
        Field(description="What to write: an absolute path that ends in .apkg, or with format='text' a new folder"),
    ],
    cards: Annotated[
        str | None, Field(description="Pack these card files: the folder or file that deck_check reads")
    ] = None,
    draft_id: Annotated[str | None, Field(description="Or pack the cards of this draft")] = None,
    deck: Annotated[
        str | None,
        Field(
            description="Or write this deck from Anki, by its full name. With cards: the deck they go into, as in deck_check"
        ),
    ] = None,
    format: Annotated[
        Literal["apkg", "text"],
        Field(description="text: write a deck from Anki as card files, to keep it in files from now on"),
    ] = "apkg",
    review_history: Annotated[bool, Field(description="A deck from Anki with its review history, as a backup")] = False,
) -> str:
    """Write cards into an .apkg file that Anki opens on a phone or a computer, also where no Anki is running: from
    card files, from a draft, or a deck that is in Anki. Opening the file adds the cards; a later file from the same
    card files updates them and keeps their review history.

    With format='text' a deck from Anki is written as card files instead, so that an old deck can be kept in files
    and changed with deck_check and deck_apply.
    """
    a = app(ctx)
    sources = [source for source in (cards, draft_id, deck if not cards else None) if source]
    if len(sources) != 1:
        raise ToolError("Pass one of cards (card files), draft_id or deck (a deck that is in Anki).")
    if format == "text":
        if not deck or cards:
            raise ToolError("format='text' writes a deck from Anki as card files: pass deck, and a new folder as to.")
        folder = Path(to).expanduser()
        if not folder.is_absolute() or not folder.parent.is_dir():
            raise ToolError(f"'{to}': pass an absolute path for a new folder in a folder that exists.")
        if folder.is_file() or folder.is_dir() and any(folder.iterdir()):
            raise ToolError(f"{folder} is not empty. Pick a new folder, so that nothing is overwritten.")
        return await _as_files(a, folder, deck)
    target = _package_path(to)
    if cards:
        return await _from_files(a, target, cards, deck)
    if draft_id:
        return await _from_draft(a, target, draft_id)
    assert deck
    return await _from_anki(a, target, deck, review_history)
