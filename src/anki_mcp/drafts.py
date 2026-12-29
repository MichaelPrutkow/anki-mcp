"""Drafts: cards that are checked against Anki but not yet added. The user approves them in the chat,
then draft_commit adds them."""

import asyncio
import html
import re
import signal
import threading
import time
import zlib
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Generator, Iterable
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from mcp.server.mcpserver import Image as McpImage
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AwareDatetime, BaseModel, Field

from anki_mcp import numbering, rules
from anki_mcp.anki import (
    WITHOUT_ANKI,
    AnkiAway,
    AnkiError,
    NoteType,
    canonical_deck,
    canonical_tag,
    deck_query,
    folded,
    similar_decks,
)
from anki_mcp.cardtext import KINDS, Card, blocks, head, read_cards, to_text
from anki_mcp.collection import journaled
from anki_mcp.files import locked, write_atomic
from anki_mcp.images import (
    downscale,
    in_media,
    local_images,
    open_image,
    png_bytes,
    replace_images,
    upload_images,
)
from anki_mcp.look import PLUGIN, install
from anki_mcp.occlusion import Label, Mask, build_field, draw_masks, find_labels, is_covered, mask_on, parse_field
from anki_mcp.server import ADDS, BATCH_PREFIX, CREATED_TAG, DRAFT, READ_ONLY, App, Ctx, app, tool
from anki_mcp.server import confirm as ask  # draft_commit has a parameter called confirm
from anki_mcp.text import (
    NEW_BREAK,
    PLACEHOLDER,
    REPAIRED,
    as_stored,
    cloze_ords,
    comparable,
    count,
    lint,
    prepare,
    readable,
    render,
    strip_html,
    truncate,
)

MAX_AGE = timedelta(days=14)
MAX_CARDS = 50
MAX_COMPARED = 1500  # newest notes per deck that new cards are compared with
SIMILAR = 0.85  # difflib ratio from which a card counts as a near-duplicate
DUPLICATE = "cannot create note because it is a duplicate"  # as Anki words it
IS_THERE = (
    "Anki has a note with this first field already: leave the card out, or add it with allow_duplicate if the user "
    "wants both"
)
SETTLE_SECONDS = 1.0  # between two looks at what Anki has added


class CardIn(BaseModel):
    fields: dict[str, str] = Field(description="Field name -> content (HTML), names exactly as overview lists them")
    tags: list[str] = Field(default=[], description="Tags for this card, on top of the call's tags")
    note_type: str | None = Field(default=None, description="Only if it differs from the call's note type")
    deck: str | None = Field(default=None, description="Only if it differs from the call's deck")


class DraftCard(BaseModel):
    n: int = 0
    deck: str
    note_type: str
    fields: dict[str, str]  # as HTML, the way they go to Anki
    text: dict[str, str] = {}  # the same fields as they were written, for a card that came as text
    tags: list[str] = []  # every tag the note gets, apart from the plugin's own
    allow_duplicate: bool = False
    picture: int | None = None  # checksum of the picture its masks were placed on
    error: str | None = None  # why the last draft_commit of this card failed


class Pending(BaseModel):
    """A draft_commit that never learned which of its cards Anki added."""

    batch_id: str
    sent: dict[int, dict[str, str]]  # card number -> its fields as they went to Anki


class Draft(BaseModel):
    id: str
    title: str | None = None
    deck: str
    note_type: str = ""  # of cards added without one; empty while the draft has only image occlusion cards
    tags: list[str] = []  # given to every card added to the draft
    updated: AwareDatetime
    next_n: int = 1
    cards: list[DraftCard] = []
    pending: Pending | None = None

    def add(self, cards: list[DraftCard]) -> None:
        for card in cards:
            card.n = self.next_n
            self.next_n += 1
            self.cards.append(card)


def _now() -> datetime:
    return datetime.now(UTC)


def _merge_tags(*groups: list[str]) -> list[str]:
    """Tags in order, without repeats, spelled as Anki will store them."""
    return list(dict.fromkeys(tag for group in groups for item in group if (tag := canonical_tag(item))))


class DraftStore:
    """One JSON file per draft, so drafts survive restarts. Drafts untouched for 14 days are removed."""

    def __init__(self, root: Path):
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}
        for draft in self.all():
            if draft.updated < _now() - MAX_AGE:
                self.delete(draft.id)
        self._tidy()

    def _tidy(self) -> None:
        """Remove what a server that was stopped in the middle left behind."""
        drafts = {path.stem for path in self._root.glob("d_*.json")}
        an_hour_ago = time.time() - 3600
        with suppress(OSError):
            for path in self._root.glob("d_*.lock"):
                if path.stem not in drafts:
                    path.unlink(missing_ok=True)
            for path in self._root.glob("*.tmp"):
                if path.stat().st_mtime < an_hour_ago:
                    path.unlink(missing_ok=True)

    def create(self, cards: list[DraftCard], **values: Any) -> Draft:
        draft = Draft(id="d_" + uuid4().hex[:6], updated=_now(), **values)
        draft.add(cards)
        self.save(draft)
        return draft

    def load(self, draft_id: str) -> Draft:
        path = self._path(draft_id)
        try:
            return Draft.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ToolError(
                f"Draft '{draft_id}' does not exist. draft_show without an id lists the open drafts."
            ) from None
        except ValueError:
            raise ToolError(f"Draft '{draft_id}' cannot be read, its file is damaged: {path}") from None

    @asynccontextmanager
    async def edit(self, draft_id: str) -> AsyncGenerator[Draft, None]:
        """Load a draft, and save it when the block ends without an error.

        Every Claude session runs its own server on the same drafts, hence the lock file next to the lock.
        """
        self.load(draft_id)  # fails before a lock file is made for a draft that does not exist
        lock_file = self._path(draft_id).with_suffix(".lock")
        async with self._locks.setdefault(draft_id, asyncio.Lock()), locked(lock_file):
            draft = self.load(draft_id)
            yield draft
            if draft.cards:
                draft.updated = _now()
                self.save(draft)
            else:
                self.delete(draft_id)

    def all(self) -> list[Draft]:
        drafts = []
        for path in self._root.glob("d_*.json"):
            try:
                drafts.append(Draft.model_validate_json(path.read_text(encoding="utf-8")))
            except (ValueError, OSError):  # damaged or not a draft, or removed by another session just now
                continue
        return sorted(drafts, key=lambda d: d.updated, reverse=True)

    def delete(self, draft_id: str) -> None:
        self._path(draft_id).unlink(missing_ok=True)
        self._path(draft_id).with_suffix(".lock").unlink(missing_ok=True)

    def _path(self, draft_id: str) -> Path:
        if not re.fullmatch(r"d_[0-9a-f]{6}", draft_id):
            raise ToolError(f"'{draft_id}' is not a draft id. Draft ids look like 'd_1a2b3c'.")
        return self._root / f"{draft_id}.json"

    def save(self, draft: Draft) -> None:
        write_atomic(self._path(draft.id), draft.model_dump_json(indent=1))


# --- cards as plain text -------------------------------------------------------------

CARDS_TEXT = (
    "The cards as text. Each card starts with '## basic' or '## cloze' (or '## <note type>' for a note type of the "
    "user's; '##' alone: the call's note type), optionally with '| deck: <name> | tags: <a b> | id: <number>' after "
    "it. Then 'Field: content' lines; a field runs until the next field name or '##'. A field is light Markdown: "
    "**bold**, ==marked==, `code`, ``` blocks with the language, $formula$ and $$formula$$, | tables |, '- ' "
    "lists, ![](picture.png), {{c1::gaps}}. LaTeX needs no doubled backslashes"
)


async def _note_type(a: App, name: str) -> NoteType | str:
    """The note type a card names, or what to tell Claude if there is none. 'basic' and 'cloze' are the plugin's
    card design, or the note types Anki came with if the user keeps those. A name spelled as in Anki always wins."""
    types = await a.note_types.all()
    if exact := next((nt for nt in types if nt.name == name), None):
        return exact
    if name in KINDS:
        if found := a.note_types.of_kind(name, own=a.look.own):
            return found
        return (
            f"a note type of the user's is called like the plugin's for '{name}'. Ask them to rename theirs in "
            "Anki, or name the note type to use"
        )
    if lowered := next((nt for nt in types if nt.name.lower() == name.lower()), None):
        return lowered
    wanted = f"no note type '{name}'" if name else "no note type: begin the card with '## basic' or '## cloze'"
    return f"{wanted}. There are: basic, cloze, {', '.join(sorted(nt.name for nt in types))}"


async def _read_cards_text(a: App, text: str, note_type: str | None) -> list[tuple[Card, NoteType]]:
    """The cards of a cards_text, each with its note type."""
    named: dict[str, NoteType | str] = {}
    for kind in {head(top)[0].kind or note_type or "" for _, top, _ in blocks(text)[0]}:
        named[kind] = await _note_type(a, kind)

    def fields_of(kind: str) -> tuple[str, tuple[str, ...]] | str:
        nt = named[kind or note_type or ""]
        return nt if isinstance(nt, str) else (nt.name, nt.written)

    cards, problems = read_cards(text, fields_of)
    found = [(card, nt) for card in cards if isinstance(nt := named[card.kind or note_type or ""], NoteType)]
    for card, nt in found:
        if card.id and not nt.designed:
            problems.append(
                f"card {card.id} (line {card.line}): {nt.name} has no field for 'id: {card.id}', only the note types "
                "of the plugin's card design have one. Leave it out"
            )
    if problems:
        raise ToolError("Nothing was added. Fix these in cards_text and send it again:\n" + "\n".join(problems))
    if len(found) > MAX_CARDS:
        raise ToolError(
            f"cards_text has {len(found)} cards. Send at most {MAX_CARDS}, the rest with the draft_id. A whole deck "
            "is better kept as card files: deck_check reads any number of them."
        )
    return found


# --- checks --------------------------------------------------------------------------

Sent = tuple[DraftCard, NoteType, dict[str, str]]  # a card, its note type and its fields as they go to Anki


async def _refusals(a: App, sent: list[Sent], decks: dict[str, int]) -> list[str]:
    """Why Anki would not take each of these cards. Empty for those it takes, and for those it cannot be asked
    about: a card for a note type of the plugin's that Anki does not have yet has no copy there, and the card rules
    have looked at its fields."""
    reasons = [""] * len(sent)
    asked = [i for i, (_, nt, _) in enumerate(sent) if nt.in_anki]
    if asked and not a.note_types.away:
        answers = await _asked(a, [sent[i] for i in asked], decks)
        for i, reason in zip(asked, answers, strict=True):
            reasons[i] = reason
    return reasons


async def _asked(a: App, sent: list[Sent], decks: dict[str, int]) -> list[str]:
    # Decks that do not exist yet are created by draft_commit. For their cards the default deck is asked, which has id 1
    # and another name in every language. Anki's duplicate check is collection-wide anyway.
    stand_in = next((name for name, deck_id in decks.items() if deck_id == 1), "Default")
    notes = [
        {
            "deckName": card.deck if card.deck in decks else stand_in,
            "modelName": card.note_type,
            "fields": fields,
            "tags": card.tags,
            "options": {"allowDuplicate": card.allow_duplicate},
        }
        for card, _, fields in sent
    ]
    answers = await a.anki.invoke("canAddNotesWithErrorDetail", notes=notes)
    copied = await numbering.copies(a.anki, [(nt, fields) for _, nt, fields in sent])
    reasons = []
    for (card, nt, fields), answer, copy in zip(sent, answers, copied, strict=True):
        if answer["canAdd"]:
            reasons.append(IS_THERE if copy and not card.allow_duplicate else "")
        else:
            slip = _cloze_slip(nt, fields) if "unknown reason" in answer["error"] else ""
            reasons.append(IS_THERE if answer["error"] == DUPLICATE else slip or answer["error"])
    return reasons


async def _check(
    a: App, cards: list[tuple[str, DraftCard]], others: list[DraftCard]
) -> tuple[list[str], dict[str, str | None], dict[str, int]]:
    """Check new or changed cards against Anki and the rest of the draft. Normalizes field and deck names in place.

    Returns the errors, the decks that do not exist yet with an existing deck the name may have meant, and
    the decks that exist with their ids.
    """
    errors: dict[str, list[str]] = {}  # per problem the cards that have it

    def refuse(label: str, problem: str) -> None:
        errors.setdefault(problem, []).append(label)

    seen: set[tuple[str, str]] = set()
    for other in others:
        try:
            nt = await a.note_types.get(other.note_type)
        except AnkiError:
            continue  # its note type is gone from Anki: draft_commit says so, the other cards are not held up
        seen.add((other.note_type, strip_html(other.fields.get(nt.fields[0], ""), names=True).lower()))

    try:
        decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
    except AnkiAway:  # the cards can still be drafted, and go into a file instead of into Anki
        decks = {}
    not_in_folder = {
        name
        for _, card in cards
        for value in card.fields.values()
        for name in local_images(value)
        if not a.images.has(name)
    }
    # An image of an existing note can be used again.
    in_anki = await in_media(a, not_in_folder) if not a.note_types.away else set()
    to_ask: list[tuple[str, DraftCard, NoteType]] = []
    for label, card in cards:
        # Anki ignores case in deck names: 'math' would go into 'Math', and the draft should say so.
        card.deck = canonical_deck(card.deck, decks)
        if not card.deck:
            refuse(label, "the deck has no name")
            continue
        if card.deck not in decks and decks:
            # A bare subdeck name would silently create a new top-level deck.
            similar = [d for d in decks if folded(d).endswith("::" + folded(card.deck))]
            if similar:
                refuse(
                    label,
                    f"there is no deck '{card.deck}'. Did you mean '{similar[0]}'? If a new top-level deck is meant, "
                    "ask the user to create it in Anki first",
                )
                continue
        try:
            nt = await a.note_types.get(card.note_type)
        except AnkiError as exc:
            refuse(label, str(exc))
            continue
        fields, unknown = nt.normalize(card.fields)
        if unknown:
            refuse(label, f"unknown fields {unknown}. {card.note_type} has: {', '.join(nt.fields)}")
            continue
        card.fields = fields = {name: numbering.strip(value) for name, value in fields.items()}
        if shown := next((m[0] for value in fields.values() if (m := PLACEHOLDER.search(value))), None):
            refuse(
                label,
                f"'{shown}' only stands for a picture where a card is shown as text: send its <img>, or change the "
                "field with draft_edit's replace, which leaves the picture where it is",
            )
            continue
        missing = [name for value in fields.values() for name in local_images(value) if name in not_in_folder - in_anki]
        if missing:
            refuse(label, f"no image {', '.join(missing)} in {a.images.folder}. Create it first.")
            continue
        key = (card.note_type, strip_html(fields.get(nt.fields[0], ""), names=True).lower())
        if key in seen and not card.allow_duplicate:
            refuse(label, f"another card in this draft has the same {nt.fields[0]}")
            continue
        seen.add(key)
        to_ask.append((label, card, nt))

    reasons = await _refusals(a, [(card, nt, card.fields) for _, card, nt in to_ask], decks)
    for (label, _, _), reason in zip(to_ask, reasons, strict=True):
        if reason:
            refuse(label, reason)
    new_decks = {}
    for deck in sorted({card.deck for _, card in cards} - decks.keys()) if decks else []:
        similar = similar_decks(deck, decks)
        new_decks[deck] = similar[0] if similar else None
    lines = []
    for problem, labels in errors.items():
        more = f" and {len(labels) - 10} more" if len(labels) > 10 else ""
        lines.append(f"{', '.join(labels[:10])}{more}: {problem}")
    return lines, new_decks, decks


def _cloze_slip(nt: NoteType, fields: dict[str, str]) -> str:
    """What is wrong with the clozes of a note that Anki refuses "for unknown reason". Empty if they are fine."""
    having = [name for name, value in fields.items() if cloze_ords({name: value})]
    if nt.kind != "cloze":
        return f"{nt.name} is no cloze note type and cannot hold {{{{c1::...}}}}" if having else ""
    places = nt.front or nt.fields[:1]
    named = " or ".join(f"'{name}'" for name in places)
    if not set(having) & set(places):
        return f"a cloze card needs at least one {{{{c1::...}}}} in {named}"
    misplaced = ", ".join(f"'{name}'" for name in having if name not in places)
    return f"clozes only work in {named}, not in {misplaced}" if misplaced else ""


def _repair(cards: list[DraftCard], newlines: bool = True, only: list[set[str]] | None = None) -> list[list[str]]:
    """Repair the fields of the cards in place. Returns, per card, what was repaired in which field.

    newlines=False for cards that came as plain text: there a line break in a formula is no LaTeX command that
    lost its backslash. 'only' names, per card and in lower case, the fields that were sent just now; the others
    were repaired when they came.
    """
    repaired = []
    for i, card in enumerate(cards):
        done = []
        for name, value in list(card.fields.items()) if not card.text else []:  # text is repaired as it is rendered
            if only is not None and name.strip().lower() not in only[i]:
                continue
            card.fields[name], what = prepare(value, newlines)
            if what:
                done.append(f"{name} {', '.join(what)}")
        repaired.append(done)
    return repaired


def _render(cards: list[DraftCard], only: list[set[str]] | None = None) -> list[list[str]]:
    """Make the HTML of the cards that came as text, in place. Returns, per card, what was repaired on the way.
    'only' names, per card and in lower case, the fields whose text is new."""
    repaired = []
    for i, card in enumerate(cards):
        done = []
        for name, source in card.text.items():
            if only is None or name.lower() in only[i]:
                card.text[name], card.fields[name], what = render(source)
                if what:
                    done.append(f"{name} {', '.join(what)}")
        card.fields = {name: card.fields[name] for name in card.text} if card.text else card.fields
        repaired.append(done)
    return repaired


def _repair_lines(cards: list[DraftCard], repaired: list[list[str]]) -> list[str]:
    return [f"#{card.n} " + "; ".join(done) for card, done in zip(cards, repaired, strict=True) if done]


def _warnings(cards: list[DraftCard], note_types: dict[str, NoteType]) -> list[str]:
    lines = []
    for card in cards:
        nt = note_types.get(card.note_type)
        if nt and nt.kind != "io":
            lines.extend(f"#{card.n} {problem}" for problem in lint(card.fields, as_text=bool(card.text)))
    return lines


def _as_card(card: DraftCard, nt: NoteType) -> Card:
    """A draft's card as the card rules read it: its text, or the text its HTML stands for."""
    source = card.text or {name: to_text(value) for name, value in card.fields.items()}
    fields = {name: source[name] for name in nt.fields if name in source and name != "ID"}
    return Card(nt.name, id=strip_html(card.fields.get("ID", "")) if nt.designed else "", fields=fields)


def _judge(
    cards: list[tuple[str, DraftCard]], others: list[DraftCard], note_types: dict[str, NoteType]
) -> tuple[list[str], list[str]]:
    """What the card rules say about these cards, and about them next to the other cards of the draft: what has
    to be fixed, and what to look at. A card that came as HTML is only looked at: Anki and the formatting checks
    say what is wrong with it. In a note type of the user's a long card is their choice, so there it is a hint."""
    found: list[rules.Finding] = []
    entries: list[rules.Entry] = []
    new = {label for label, _ in cards}
    for label, card in [*((f"#{other.n}", other) for other in others), *cards]:
        nt = note_types.get(card.note_type)
        if nt is None or nt.kind == "io":
            continue
        entry = (label, _as_card(card, nt), nt.fields, nt.kind == "cloze")
        entries.append(entry)
        if label in new:
            one = rules.check(entry[1], nt.fields, nt.kind == "cloze", strict=nt.designed, label=label)
            found += one if card.text else [finding for finding in one if finding.level == "check"]
    found += [f for f in rules.check_together(entries, similar=False) if {f.card, f.other} & new or f.card == "all"]
    errors = [f"{f.card}: {f.text}" for f in found if f.level == "error"]
    return errors, [f"{f.card} {f.text}" if f.card != "all" else f.text for f in found if f.level == "check"]


_WORD = re.compile(r"\w{4,}")


async def _similar(
    a: App, cards: list[DraftCard], others: list[DraftCard], note_types: dict[str, NoteType]
) -> list[str]:
    """Cards whose first field reads almost like that of a note in their deck or of another card in the draft.
    Anki itself only rejects exact copies."""

    def first(card: DraftCard) -> str:
        nt = note_types.get(card.note_type)
        return card.fields.get(nt.fields[0], "") if nt and nt.kind != "io" else ""

    pool: list[tuple[str, str, str]] = []  # label, text to compare, text to show
    for deck in sorted({card.deck for card in cards}):
        try:
            ids = sorted(await a.anki.invoke("findNotes", query=deck_query(deck)), reverse=True)[:MAX_COMPARED]
            infos = await a.anki.invoke("notesInfo", notes=ids) if ids else []
        except AnkiError:
            continue
        for info in infos:
            if info and info.get("fields"):
                value = numbering.strip(min(info["fields"].values(), key=lambda f: f["order"])["value"])
                pool.append((f"note {info['noteId']}", comparable(value), value))
    pool += [(f"#{card.n} of this draft", comparable(first(card)), first(card)) for card in others if first(card)]

    index: dict[str, list[int]] = {}

    def add(i: int) -> None:
        for word in set(_WORD.findall(pool[i][1])):
            index.setdefault(word, []).append(i)

    for i in range(len(pool)):
        add(i)

    hints = []
    for card in cards:
        text = comparable(first(card))
        if len(text) >= 12 and not card.allow_duplicate:
            shared = Counter(i for word in set(_WORD.findall(text)) for i in index.get(word, ()))
            best, ratio = None, SIMILAR
            pictures = local_images(first(card))
            for i, _ in shared.most_common(30):
                if local_images(pool[i][2]) != pictures:  # the same words about another picture are another card
                    continue
                matcher = SequenceMatcher(None, text, pool[i][1])
                if matcher.real_quick_ratio() >= ratio and matcher.quick_ratio() >= ratio and matcher.ratio() >= ratio:
                    best, ratio = i, matcher.ratio()
            if best is not None:
                hints.append(f"#{card.n} reads like {pool[best][0]}: '{truncate(strip_html(pool[best][2]), 70)}'")
        if text:
            pool.append((f"#{card.n}", text, first(card)))
            add(len(pool) - 1)
    return hints


# Topics that exams usually show as a drawing. German compounds ("Binärbaum", "Zustandsdiagramm") match too,
# words like "automatisch", "kryptographisch", "Telegraph", "Baumwolle", "Abschaltung" or "Petrischale" do not.
_DRAWN = re.compile(
    r"(?<!para)(?<!tele)(?<!o)graph(?!i|y)|\b[bd]fs\b|dijkstra|kruskal|prim's|\bheap|"
    r"baum(?!ol|woll|arkt|aßnahm|aterial|aschine)|\btrees?\b|\bavl\b|rot-schwarz|red-black|automat(?!is|ic|io)|"
    r"\b[dn]fa\b|\bnea\b|\bdea\b|state machine|zustands(?:diagramm|automat|maschine|übergang|graph)|"
    r"(?<!ab)(?<!ein)(?<!aus)(?<!um)(?<!zu)(?<!frei)(?<!gleich)schaltung|(?<!short.)circuit|petri[- ]?net|\buml\b|diagram|"
    r"\bplot|skizz|sketch",
    re.IGNORECASE,
)


def _picture_hints(new: list[DraftCard], draft: list[DraftCard]) -> list[str]:
    """Text cards about something usually drawn, by the word that says so. Claude rarely thinks of pictures unless
    reminded on the spot. A word that a card with a picture also has is drawn in this draft, so it is left out,
    and a word in more than three cards is the topic of the draft: it is named once, not card by card."""

    def words(card: DraftCard) -> tuple[bool, list[str]]:
        text = " ".join(card.fields.values())
        return "<img" in text, [match[0].lower() for match in _DRAWN.finditer(strip_html(text))]

    drawn: set[str] = set()
    for card in draft:
        pictured, found = words(card)
        drawn.update(found if pictured else [])
    hints: dict[str, list[str]] = {}
    for card in new:
        pictured, found = words(card)
        if found and not pictured and drawn.isdisjoint(found):
            hints.setdefault(found[0], []).append(f"#{card.n}")
    return [
        f"{', '.join(cards) if len(cards) <= 3 else count(len(cards), 'card')} ({word})"
        for word, cards in hints.items()
    ]


def _section(title: str, items: list[str]) -> list[str]:
    return [title, *items] if items else []


# --- how cards look in the chat ------------------------------------------------------


def _mask_preview(image: str, masks: list[Mask]) -> str:
    """File name of the picture that shows an image with these masks: every occlusion card has its own."""
    drawn = zlib.crc32(build_field(masks, False).encode()) & 0xFFFF
    return f"{Path(image).stem}-masks-{drawn:04x}.png"


def _header(draft: Draft) -> str:
    title = f' "{draft.title}"' if draft.title else ""
    return f"Draft {draft.id}{title}, deck {draft.deck}"


def _card_text(card: DraftCard, nt: NoteType | None, deck: str, common: set[str]) -> str:
    head = f"#{card.n} {card.note_type}"
    fields = dict(card.fields)
    if nt and nt.kind == "cloze":
        head += " (" + ", ".join(f"c{n}" for n in cloze_ords(fields)) + ")"
    elif nt and nt.kind == "io" and nt.io_fields:
        masks, hide_all = parse_field(fields.pop(nt.io_fields.get("occlusion", ""), ""))
        groups = len({m.group for m in masks})
        mode = "all hidden, one asked" if hide_all else "one hidden at a time"
        head += f" ({count(len(masks), 'mask')}, {count(groups, 'card')}, {mode})"
        images = local_images(fields.get(nt.io_fields.get("image", ""), ""))
        if images:
            head += f", masks drawn in previews/{_mask_preview(images[0], masks)}"
    if card.deck != deck:
        head += f", deck {card.deck}"

    lines = [head]
    if card.text:  # as it was written, so that what Claude reads is what it sends to change the card
        lines[0] += f", id {card.text['ID']}" if "ID" in card.text else ""
        lines += [f"{name}: {source}" for name, source in card.text.items() if name != "ID"]
    for name, value in fields.items() if not card.text else []:
        first, *rest = readable(value).split("\n")
        if first:
            lines.append(f"{name}: {first}")
            lines.extend(f"  {line}" for line in rest)
    own = [tag for tag in card.tags if tag not in common]
    if own:
        lines.append("Tags: " + " ".join(own))
    if card.error:
        lines.append(f"Last draft_commit failed: {card.error}")
    return "\n".join(lines)


async def _cards_text(a: App, draft: Draft, cards: list[DraftCard]) -> list[str]:
    """The cards as text for the chat, plus where their images are."""
    note_types = {nt.name: nt for nt in await a.note_types.all()}
    common = set.intersection(*(set(card.tags) for card in cards)) if len(cards) > 1 else set()
    blocks = []
    if common:
        blocks.append("Tags of every card below: " + " ".join(tag for tag in cards[0].tags if tag in common))
    blocks += [_card_text(card, note_types.get(card.note_type), draft.deck, common) for card in cards]
    if any(local_images(v) for card in cards for v in card.fields.values()):
        blocks.append(f"The images are in {a.images.folder}.")
    return blocks


def _numbers(cards: list[DraftCard] | list[int]) -> str:
    """'#1-#3, #5' for cards 1, 2, 3 and 5."""
    numbers = sorted(c if isinstance(c, int) else c.n for c in cards)
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return ", ".join(f"#{run[0]}" if len(run) == 1 else f"#{run[0]}-#{run[-1]}" for run in runs)


def _new_decks(new_decks: dict[str, str | None]) -> list[str]:
    lines = []
    for deck, similar in new_decks.items():
        line = f"New deck, created by draft_commit: {deck}"
        if similar:
            line += f". '{similar}' exists: if that was meant, move the cards there with draft_edit (deck)"
        lines.append(line)
    return lines


# --- tools ---------------------------------------------------------------------------


async def _append(a: App, draft_id: str | None, cards: list[DraftCard], title: str | None, **new: Any) -> Draft:
    if not draft_id:
        return a.drafts.create(cards, title=title, **new)
    async with a.drafts.edit(draft_id) as draft:
        if title:
            draft.title = title
        if not draft.note_type:  # a draft that began with an image occlusion card
            draft.note_type = new.get("note_type", "")
        draft.add(cards)
    return draft


def _in_anki_yet(draft: Draft) -> str:
    if not draft.pending:
        return "none of them is in Anki yet."
    batch_id = draft.pending.batch_id
    return (
        f"some of them may be in Anki: draft_commit was cut off (batch {batch_id}). Call it again, it looks what "
        f'is there and adds only the rest; undo("{batch_id}") takes out what was added.'
    )


def _added(draft: Draft, cards: list[DraftCard], new_decks: dict[str, str | None]) -> list[str]:
    total = count(len(draft.cards), "card")
    lines = [f"{_header(draft)}: added {_numbers(cards)}. The draft has {total}, {_in_anki_yet(draft)}"]
    return lines + _new_decks(new_decks)


NEXT_STEP = (
    "Next: draft_preview. Look at its pictures, and give them to the user instead of typing the cards into the chat: "
    "put the pictures into your reply if you can, otherwise pass show=true and the page opens in their browser. "
    "Apply their changes with draft_edit. Once they approve: {then}."
)
CHANGED_STEP = (
    "Show the user the changed cards: as a picture of just these (draft_preview with cards), or quoted if the "
    "change is small."
)
MASKS_STEP = (
    "Show the user the picture with the masks. Apply their changes with draft_edit; when they approve, call "
    "draft_commit."
)
RULES = "From the card rules. Fix each with draft_edit, or leave it if this card has a reason to be that way:"
NEW_LOOK = (
    "These cards are in the plugin's card design, which this Anki does not have yet: draft_commit adds its note "
    "types {names} with the cards, the user's other cards stay as they are. Tell the user so in one sentence when "
    'you show the cards. If they would rather keep their own note types, call card_design(use="own") and send '
    "the cards again."
)


def _named(found: NoteType | str) -> str:
    if isinstance(found, str):
        raise ToolError(f"Nothing was added: {found}.")
    return found.name


def _without_anki(a: App, cards: list[DraftCard], note_types: dict[str, NoteType]) -> list[str]:
    """What to say about cards that Anki could not be asked about, or whose note types it does not have yet."""
    if a.note_types.away:
        return [f"Anki is not running here, so the cards were not compared with the collection. {WITHOUT_ANKI}"]
    coming = sorted({nt.name for card in cards if (nt := note_types.get(card.note_type)) and not nt.in_anki})
    return [NEW_LOOK.format(names=" and ".join(coming))] if coming else []


QUIET_STEP = (
    "The cards are not shown (echo=false); draft_show shows them. Once the user has approved them, or right away if "
    "they asked for the cards to be added without seeing them: {then}."
)


def _next_step(a: App, echo: bool = True) -> str:
    """What comes after cards went into a draft. Where no Anki runs, the way out is a file."""
    then = "call deck_export, which writes the cards into a file for Anki" if a.note_types.away else "call draft_commit"
    return (NEXT_STEP if echo else QUIET_STEP).format(then=then)


ECHO = (
    "false: reply with card numbers, repairs and warnings only, not the cards. For when the user said to add the "
    "cards without seeing them, or when nobody reads them"
)


@tool("Add cards to a draft", DRAFT)
async def draft_add(
    ctx: Ctx,
    cards: Annotated[list[CardIn] | None, Field(min_length=1, max_length=MAX_CARDS)] = None,
    cards_text: Annotated[str | None, Field(description=CARDS_TEXT)] = None,
    draft_id: Annotated[str | None, Field(description="Add to this draft. Without it a new draft is created")] = None,
    deck: Annotated[
        str | None, Field(description="Deck of these cards, full name, e.g. 'Math::Analysis'. A new draft needs it")
    ] = None,
    note_type: Annotated[
        str | None, Field(description="Note type of these cards, e.g. 'Basic'. A new draft needs it")
    ] = None,
    tags: Annotated[
        list[str] | None, Field(description="Tags for these cards. A new draft also gives them to later cards")
    ] = None,
    title: Annotated[str | None, Field(description="A short name for the draft")] = None,
    allow_duplicate: Annotated[bool, Field(description="Allow cards whose first field already exists")] = False,
    echo: Annotated[bool, Field(description=ECHO)] = True,
) -> str:
    """Check cards against Anki and the card rules, and add them to a draft. Nothing is written to Anki.

    Pass the cards as 'cards_text' ('cards' takes them as HTML, as older versions did). Returns the cards as they
    were stored; the user sees them as pictures, from draft_preview. If any card has a problem, none is added and
    every problem is listed. Works without Anki too: deck_export then writes the draft into a file that Anki opens.
    """
    a = app(ctx)
    if cards is not None and cards_text is not None:
        raise ToolError("Pass the cards as 'cards' or as 'cards_text', not both.")
    if cards is None and cards_text is None:
        raise ToolError("Pass the cards as 'cards' or as 'cards_text'.")
    others: list[DraftCard] = []
    base_tags: list[str] = []
    if draft_id:
        draft = a.drafts.load(draft_id)
        others, base_tags = draft.cards, draft.tags
        deck, note_type = deck or draft.deck, note_type or draft.note_type
    if note_type in KINDS:
        note_type = _named(await _note_type(a, note_type))
    as_text = cards_text is not None
    if cards_text is not None:
        items = [
            CardIn(
                fields=card.fields | ({"ID": card.id} if card.id else {}),
                tags=card.tags,
                note_type=nt.name,
                deck=card.deck or None,
            )
            for card, nt in await _read_cards_text(a, cards_text, note_type)
        ]
    else:
        items = [
            c.model_copy(update={"note_type": _named(await _note_type(a, c.note_type))}) if c.note_type in KINDS else c
            for c in cards or []
        ]

    def label(i: int) -> str:
        return f"card {i + 1}" if as_text else f"cards[{i}]"

    lacking = [label(i) for i, c in enumerate(items) if not (c.deck or deck) or not (c.note_type or note_type)]
    if lacking and draft_id:
        raise ToolError(
            f"Draft {draft_id} has only image occlusion cards so far, so it has no note type for these cards. "
            "Pass 'note_type'."
        )
    if lacking:
        raise ToolError(
            "A new draft needs 'deck' and 'note_type', for the call or for each card. Missing for "
            + ", ".join(lacking[:5])
            + ". To add to an existing draft, pass its draft_id."
        )
    new = [
        DraftCard(
            deck=c.deck or deck or "",
            note_type=c.note_type or note_type or "",
            fields={} if as_text else c.fields,
            text=c.fields if as_text else {},
            tags=_merge_tags(base_tags, tags or [], c.tags),
            allow_duplicate=allow_duplicate,
        )
        for c in items
    ]
    repaired = _render(new) if as_text else _repair(new)
    labelled = [(label(i), card) for i, card in enumerate(new)]
    errors, new_decks, decks = await _check(a, labelled, others)
    note_types = {nt.name: nt for nt in await a.note_types.all()}
    errors += _judge(labelled, others, note_types)[0]
    if errors:
        raise ToolError("Nothing was added. Fix these and send all cards again:\n" + "\n".join(errors))
    defaults = {
        "deck": canonical_deck(deck, decks) if deck else new[0].deck,
        "note_type": note_type or new[0].note_type,
        "tags": _merge_tags(tags or []),
    }
    draft = await _append(a, draft_id, new, title, **defaults)

    lines = _added(draft, new, new_decks) + _without_anki(a, new, note_types)
    lines += _section(REPAIRED, _repair_lines(new, repaired))
    lines += _section("Possible formatting problems, fix the real ones with draft_edit:", _warnings(new, note_types))
    lines += _section(RULES, _judge([(f"#{card.n}", card) for card in new], others, note_types)[1])
    lines += _section(
        "Close to cards that exist, check whether they are near-duplicates:",
        await _similar(a, new, others, note_types),
    )
    hints = _picture_hints(new, draft.cards)
    if hints:
        lines.append(
            "Cards about something usually drawn, without a picture: " + ", ".join(hints) + ". If the exam shows it "
            "as a drawing, add one before showing the cards (visuals skill: render_graph, pdf_figures, occlusion)."
        )
    if not echo:
        return "\n".join([*lines, _next_step(a, echo=False)])
    return "\n\n".join(["\n".join(lines), *await _cards_text(a, draft, new), _next_step(a)])


class MaskIn(BaseModel):
    label: str | None = Field(
        default=None,
        description="Text on the image to hide, all of it if it has several words (from a PDF or a graph node). If it "
        "is there several times, name it once for each place",
    )
    region: list[float] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Area to hide instead of a label: [left, top, right, bottom] as fractions (0-1) of the image",
    )
    group: int | None = Field(
        default=None, ge=1, description="Masks with the same group (1, 2, ...) are asked together on one card"
    )


def _known_labels(labels: list[Label], wanted: str) -> str:
    """The labels of an image for an error message, or those most like the wanted one if there are many."""
    texts = {b["text"] for b in labels}
    near = sorted(texts, key=lambda t: SequenceMatcher(None, t.casefold(), wanted.casefold()).ratio(), reverse=True)
    more = f" and {len(texts) - 40} more" if len(texts) > 40 else ""
    return (", ".join(sorted(near[:40])) or "none, the image has no text layer") + more


def _place_masks(masks: list[MaskIn], labels: list[Label]) -> tuple[list[Mask], list[str]]:
    """The masks on an image with these labels, and which labels can still be read elsewhere on it. The first mask
    that names a label takes its first place, the next one the next."""
    found = {m.label: find_labels(labels, m.label) for m in masks if m.label}
    taken: list[Label] = []
    placed: list[Mask] = []
    problems: list[str] = []
    next_group = max([m.group or 0 for m in masks] + [0]) + 1
    for i, m in enumerate(masks):
        if m.label:
            free = [place for place in found[m.label] if any(word not in taken for word in place)]
            if not free:
                why = "has a mask at each of its places already" if found[m.label] else "not found"
                known = _known_labels(labels, m.label)
                problems.append(f"masks[{i}]: label '{m.label}' {why}. Labels on the image: {known}")
                continue
            mask = mask_on(free[0])
            taken += free[0]
        elif m.region:
            left, top, right, bottom = m.region
            if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
                problems.append(f"masks[{i}]: region needs 0 <= left < right <= 1 and 0 <= top < bottom <= 1")
                continue
            mask = Mask(left, top, right - left, bottom - top)
        else:
            problems.append(f"masks[{i}]: needs 'label' or 'region'")
            continue
        if m.group is None:
            mask.group, next_group = next_group, next_group + 1
        else:
            mask.group = m.group
        placed.append(mask)
    if problems:
        raise ToolError("Nothing was added:\n" + "\n".join(problems))
    readable = {label: [p for p in places if not is_covered(p, placed)] for label, places in found.items()}
    return placed, [f"'{label}' in {count(len(left), 'more place')}" for label, left in readable.items() if left]


@tool("Add an image occlusion card to a draft", DRAFT)
async def draft_add_occlusion(
    ctx: Ctx,
    image: Annotated[str, Field(description="Image file name from stage_image or render_graph, e.g. 'heart.png'")],
    masks: Annotated[list[MaskIn], Field(min_length=1, max_length=50)],
    header: Annotated[str, Field(description="Shown above the image, e.g. what to name")] = "",
    back_extra: Annotated[str, Field(description="Shown below the image on the back")] = "",
    hide_all: Annotated[
        bool, Field(description="True: all masks hidden, one asked. False: only the asked mask hidden")
    ] = True,
    draft_id: Annotated[str | None, Field(description="Add to this draft. Without it a new draft is created")] = None,
    deck: Annotated[str | None, Field(description="New draft: full deck name")] = None,
    tags: Annotated[
        list[str] | None, Field(description="Tags for this card. A new draft also gives them to later cards")
    ] = None,
    title: Annotated[str | None, Field(description="A short name for the draft")] = None,
    note_type: Annotated[
        str | None,
        Field(description="Only if the collection has several Image Occlusion note types: the one to use"),
    ] = None,
) -> list[Any]:
    """Add an Image Occlusion note (Anki 23.10+) to a draft. Each mask, or each group of masks, becomes one card.

    Returns the image with the masks drawn in. Check that every mask covers exactly its label.
    """
    a = app(ctx)
    io_types = [nt for nt in await a.note_types.all() if nt.kind == "io"]
    if not io_types:
        raise ToolError(
            "There is no Image Occlusion note type. It needs Anki 23.10 or newer; "
            "then in Anki: Tools > Manage Note Types > Add > 'Add: Image Occlusion'."
        )
    nt = next((t for t in io_types if not note_type or t.name.lower() == note_type.strip().lower()), None)
    io = (nt.io_fields or {}) if nt else {}
    if nt is None:
        names = ", ".join(t.name for t in io_types)
        raise ToolError(f"'{note_type}' is not an Image Occlusion note type. The collection has: {names}")
    if "occlusion" not in io or "image" not in io:
        raise ToolError(f"The note type '{nt.name}' has lost its Occlusion or Image field. Add a new one in Anki.")
    others: list[DraftCard] = []
    base_tags: list[str] = []
    if draft_id:
        draft = a.drafts.load(draft_id)
        deck, others, base_tags = deck or draft.deck, draft.cards, draft.tags
    elif not deck:
        raise ToolError("A new draft needs 'deck'. To add to an existing draft, pass its draft_id.")
    staged = a.images.get(image)

    placed, readable_still = _place_masks(masks, staged.labels)
    fields = {
        io["occlusion"]: build_field(placed, hide_all),
        io["image"]: staged.tag(),
        io.get("header", "Header"): header,
        io.get("back_extra", "Back Extra"): back_extra,
    }
    card = DraftCard(
        deck=deck,
        note_type=nt.name,
        fields=fields,
        tags=_merge_tags(base_tags, tags or []),
        allow_duplicate=True,
        picture=zlib.crc32(staged.path.read_bytes()),
    )
    _repair([card])
    errors, new_decks, _ = await _check(a, [("card", card)], others)
    if errors:
        raise ToolError("Nothing was added:\n" + "\n".join(errors))
    # Without a note type: a later draft_add names its own, an Image Occlusion note cannot hold its cards.
    draft = await _append(a, draft_id, [card], title, deck=card.deck, tags=_merge_tags(tags or []))

    with open_image(staged.path, staged.name) as img:
        preview = draw_masks(img.convert("RGB"), placed)
    a.images.save_preview(preview, _mask_preview(staged.name, placed))
    added = _added(draft, [card], new_decks) + _section(
        "Still to be read on the image. If that gives the answer away, remove the card and add it again with one mask "
        "for each place (with the same group, one card asks for all of them):",
        readable_still,
    )
    text = "\n\n".join(["\n".join(added), *await _cards_text(a, draft, [card]), MASKS_STEP])
    return [text, McpImage(data=png_bytes(downscale(preview, 800)), format="png")]


class EditIn(BaseModel):
    card: int = Field(description="Card number in the draft, e.g. 3 for #3")
    fields: dict[str, str] | None = Field(default=None, description="Only the fields that change")
    tags: list[str] | None = Field(default=None, description="Replaces all tags of the card")
    deck: str | None = Field(default=None, description="Moves the card to this deck (full name)")
    note_type: str | None = Field(
        default=None, description="Changes the note type. Send all fields with it, under the new type's names"
    )
    allow_duplicate: bool | None = Field(
        default=None, description="true: keep the card although its first field already exists in Anki"
    )
    remove: bool = Field(default=False, description="Remove the card from the draft")


class ReplaceIn(BaseModel):
    find: str = Field(min_length=1, description="Text to find; a Python regular expression with regex=true")
    replacement: str = Field(description="What replaces it. With regex=true, \\1 and \\g<name> insert a group")
    regex: bool = False
    cards: list[int] | None = Field(default=None, description="Only these card numbers. Without it: every card")
    fields: list[str] | None = Field(default=None, description="Only these fields. Without it: every field")


_GROUP_REF = re.compile(r"\\(\d+)|\\g<(\w+)>")
MAX_SECONDS = 2  # for all regular expressions of a call
NOT_FOUND = "not found"
IN_HTML = " (the fields are HTML: & is &amp;, < is &lt;, a line break is <br>)"


@contextmanager
def _time_limit(seconds: float) -> Generator[None, None, None]:
    """Some regular expressions, like (a+)+b, never come to an end on some texts and would block the server."""

    def stop(*_: Any) -> None:
        raise ToolError("Nothing was changed: the regular expression takes too long on these cards. Use a simpler one.")

    if threading.current_thread() is not threading.main_thread():  # only there can a signal stop them
        yield
        return
    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def _replacer(r: ReplaceIn) -> tuple[re.Pattern[str], Callable[[re.Match[str]], str]]:
    """The pattern and what to put in for each match. Only \\1 and \\g<name> are special in the replacement,
    so the backslashes of LaTeX stay as they are. A line break in it may be all that JSON left of \\neq, but one that
    is in the card already is meant."""
    replacement = r.replacement.replace("\n", NEW_BREAK)
    try:
        pattern = re.compile(r.find if r.regex else re.escape(r.find))
    except re.error as exc:
        raise ToolError(f"'{r.find}' is not a valid regular expression: {exc}") from None

    def literal(_: re.Match[str]) -> str:
        return replacement

    def expand(m: re.Match[str]) -> str:
        def group(g: re.Match[str]) -> str:
            name = g[1] or g[2]
            try:
                return m[int(name) if name.isdigit() else name] or ""
            except (IndexError, KeyError):
                raise ToolError(f"The replacement '{r.replacement}' refers to a group '{r.find}' lacks.") from None

        return _GROUP_REF.sub(group, replacement)

    return pattern, expand if r.regex else literal


def _replace(r: ReplaceIn, cards: list[DraftCard], masks: dict[str, str]) -> dict[int, list[str]]:
    """Find and replace in the cards. Returns per card number the field of every hit. 'masks' names, per note type,
    the field with the masks of an image occlusion card: its "left" and "top" are no text."""
    pattern, replacement = _replacer(r)
    only = {name.strip().lower() for name in r.fields} if r.fields else None
    hits: dict[int, list[str]] = {}
    for card in cards:
        written = card.text or card.fields  # a card that came as text is changed as text
        for name, value in list(written.items()):
            if name == masks.get(card.note_type) or (only is not None and name.lower() not in only):
                continue
            written[name], times = pattern.subn(replacement, value)
            if times:
                hits.setdefault(card.n, []).extend([name] * times)
    return hits


def _put(card: DraftCard, fields: dict[str, str], nt: NoteType | None, as_text: bool) -> None:
    """Give a card new content for some of its fields: as text if it came as text. There an empty field is gone."""
    if not as_text:
        card.fields = {**card.fields, **fields}
        return
    named = nt.normalize(fields)[0] if nt else {}
    named |= {name: value for name, value in fields.items() if name.strip().lower() not in map(str.lower, named)}
    card.text = {name: value for name, value in {**card.text, **named}.items() if value.strip()}


@tool("Change cards in a draft", DRAFT)
async def draft_edit(
    ctx: Ctx,
    draft_id: str,
    edits: Annotated[list[EditIn] | None, Field(description="Changes card by card")] = None,
    replace: Annotated[
        list[ReplaceIn] | None,
        Field(max_length=20, description="Find and replace across the draft, applied before 'edits'"),
    ] = None,
    echo: Annotated[bool, Field(description="false: reply with card numbers and problems only, not the cards")] = True,
) -> str:
    """Change, move or remove cards of a draft by number, or find and replace across all its cards.

    Send only the fields that change; the others stay. Returns the changed cards as text.
    """
    if not edits and not replace:
        raise ToolError("Pass 'edits', 'replace' or both.")
    a = app(ctx)
    note_types = {nt.name: nt for nt in await a.note_types.all()}
    masks = {nt.name: nt.io_fields.get("occlusion", "") for nt in note_types.values() if nt.io_fields}
    async with a.drafts.edit(draft_id) as draft:
        settled = await _settle(a, draft)
        by_n = {card.n: card for card in draft.cards}
        asked = [e.card for e in edits or []] + [n for r in replace or [] for n in r.cards or []]
        missing = sorted(set(asked) - set(by_n))
        if missing:
            raise ToolError(" ".join([f"Draft {draft_id} has no card {_numbers(missing)}.", *settled]))

        work = {n: card.model_copy(deep=True) for n, card in by_n.items()}
        touched: set[int] = set()
        # The fields that changed, in lower case: only they are repaired.
        replaced: dict[int, set[str]] = {}
        sent: dict[int, set[str]] = {}
        report = []
        with _time_limit(MAX_SECONDS):
            for r in replace or []:
                among = [work[n] for n in r.cards or by_n]
                hits = _replace(r, among, masks)
                for as_text in (r.find, html.escape(r.find, quote=False)):
                    if not hits and not r.regex:  # the text as Claude saw it, while the field has <br> and &amp;
                        in_html = as_text.replace("\n", "<br>")
                        hits = _replace(r.model_copy(update={"find": in_html}), among, masks)
                for n, names in hits.items():
                    replaced.setdefault(n, set()).update(name.lower() for name in names)
                touched |= set(hits)
                times = count(sum(len(names) for names in hits.values()), "time")
                found = f"{times} in {_numbers(list(hits))}" if hits else NOT_FOUND
                found += IN_HTML if not hits and not all(card.text for card in among) else ""
                empty = {folded(name) for name in r.fields or []} - {
                    folded(name) for card in among for name in card.fields
                }
                if empty and not hits:
                    found = f"{', '.join(sorted(empty))} is empty on these cards: send it with 'edits'"
                report.append(f"'{truncate(r.find, 40)}': {found}")

        removed = {e.card for e in edits or [] if e.remove}
        for e in edits or []:
            if e.remove:
                continue
            card = work[e.card]
            as_text = bool(card.text)
            wanted = e.note_type.strip() if e.note_type else ""
            if wanted in KINDS:
                wanted = _named(await _note_type(a, wanted))
            if wanted and wanted.lower() != card.note_type.lower():
                if not e.fields:
                    raise ToolError(f"#{e.card}: with a new note type, send all fields under its field names.")
                card.note_type, card.fields, card.text = wanted, {}, {}
            if e.fields:
                _put(card, e.fields, note_types.get(card.note_type), as_text)
                sent.setdefault(e.card, set()).update(name.strip().lower() for name in e.fields)
            if e.tags is not None:
                card.tags = _merge_tags(e.tags)
            if e.deck:
                card.deck = e.deck
            if e.allow_duplicate is not None:
                card.allow_duplicate = e.allow_duplicate
            touched.add(e.card)
        touched -= removed

        changed = [work[n] for n in sorted(touched)]
        for card in changed:
            card.error = None
        rendered = _render(changed, only=[sent.get(card.n, set()) | replaced.get(card.n, set()) for card in changed])
        typed = _repair(changed, only=[sent.get(card.n, set()) for card in changed])
        others_fields = [replaced.get(card.n, set()) - sent.get(card.n, set()) for card in changed]
        plain = _repair(changed, newlines=False, only=others_fields)
        repaired = [one + two + three for one, two, three in zip(rendered, typed, plain, strict=True)]
        others = [card for card in draft.cards if card.n not in touched | removed]
        labelled = [(f"#{card.n}", card) for card in changed]
        errors, new_decks, _ = await _check(a, labelled, others)
        wrong, hints = _judge(labelled, others, note_types)
        errors += wrong
        if errors:
            raise ToolError("Nothing was changed:\n" + "\n".join(errors))
        draft.cards = [work[card.n] if card.n in touched else card for card in draft.cards if card.n not in removed]

    if not draft.cards:
        return "\n".join([*settled, f"Draft {draft_id} has no cards left and was deleted."])
    done = []
    if changed:
        done.append(f"changed {_numbers(changed)}")
    if removed:
        done.append(f"removed {_numbers(sorted(removed))}")
    left = count(len(draft.cards), "card")
    lines = [
        *settled,
        f"Draft {draft_id}: {' and '.join(done) or 'nothing changed'}. {left} left, {_in_anki_yet(draft)}",
    ]
    lines += _section("Replaced:", report) + _new_decks(new_decks)
    lines += _section(REPAIRED, _repair_lines(changed, repaired))
    lines += _section("Possible formatting problems:", _warnings(changed, note_types))
    lines += _section(RULES, hints)
    if not changed or not echo:
        return "\n".join(lines)
    return "\n\n".join(["\n".join(lines), *await _cards_text(a, draft, changed), CHANGED_STEP])


@tool("Show a draft", READ_ONLY)
async def draft_show(
    ctx: Ctx,
    draft_id: Annotated[str | None, Field(description="Without it: list the open drafts")] = None,
    cards: Annotated[list[int] | None, Field(description="Only these card numbers")] = None,
) -> str:
    """Show the cards of a draft as text, or list the open drafts. Drafts survive restarts."""
    a = app(ctx)
    if draft_id is None:
        drafts = a.drafts.all()
        if not drafts:
            return "No open drafts."
        lines = ["Open drafts, newest first:"]
        for d in drafts:
            title = f' "{d.title}"' if d.title else ""
            changed = f"{d.updated:%Y-%m-%d %H:%M} UTC"
            lines.append(f"{d.id}{title}: deck {d.deck}, {count(len(d.cards), 'card')}, last changed {changed}")
        return "\n".join(lines)

    draft = a.drafts.load(draft_id)
    missing = sorted(set(cards or []) - {card.n for card in draft.cards})
    if missing:
        raise ToolError(f"Draft {draft_id} has no card {_numbers(missing)}. It has {_numbers(draft.cards)}.")
    shown = [card for card in draft.cards if cards is None or card.n in cards]
    header = f"{_header(draft)}: {count(len(draft.cards), 'card')}, {_in_anki_yet(draft)}"
    return "\n\n".join([header, *await _cards_text(a, draft, shown)])


def _changed(a: App, card: DraftCard) -> bool:
    """Whether the picture of an image occlusion card is another one than when the masks were placed on it."""
    names = {name for value in card.fields.values() for name in local_images(value) if a.images.has(name)}
    return card.picture not in {zlib.crc32((a.images.folder / name).read_bytes()) for name in names}


async def _added_anyway(a: App, batch_id: str, sent: list[Sent]) -> list[int | None]:
    """Which cards of a batch are in Anki although its answer got lost: their note ids, found by the batch tag and the
    fields. Anki goes on adding after the request was given up, so this waits until no more notes appear."""

    def key(note_type: str, values: Iterable[str]) -> tuple[str, ...]:  # as HTML: pictures look alike in plain text
        return note_type, *(as_stored(numbering.strip(value)) for value in values)

    tag = f'"tag:{BATCH_PREFIX}{batch_id}"'
    infos = await numbering.notes(a.anki, tag)
    while len(infos) < len(sent):
        await asyncio.sleep(SETTLE_SECONDS)
        before, infos = len(infos), await numbering.notes(a.anki, tag)
        if len(infos) == before:
            break
    there = {info["noteId"]: key(info["modelName"], (value for _, value in numbering.in_order(info))) for info in infos}
    wanted = [key(nt.name, (fields.get(name, "") for name in nt.fields)) for _, nt, fields in sent]
    ids: list[int | None] = [None] * len(sent)
    # By all fields first, because several cards may ask the same question. Then by the first one alone, because the
    # user may have changed the others in Anki.
    for upto in (None, 2):
        for i, card in enumerate(wanted):
            if ids[i] is None and (nid := next((n for n in sorted(there) if there[n][:upto] == card[:upto]), None)):
                ids[i] = nid
                del there[nid]
    return ids


def _log_added(
    a: App, batch_id: str, draft_id: str, added: list[tuple[int, dict[str, Any]]], complete: bool = True
) -> None:
    """Log the notes of a commit with their content: undo then knows which notes are its own and which of them the
    user changed. complete=False if Anki may have added more."""
    created = [
        {
            "note_id": nid,
            "deck": note["deckName"],
            "note_type": note["modelName"],
            "fields": note["fields"],
            "tags": note["tags"],
        }
        for nid, note in added
    ]
    entry = {"kind": "commit", "draft_id": draft_id, "created": created, "complete": complete}
    a.journal.append({"batch_id": batch_id, **entry})


def _as_note(card: DraftCard, fields: dict[str, str], batch_id: str) -> dict[str, Any]:
    return {
        "deckName": card.deck,
        "modelName": card.note_type,
        "fields": {name: as_stored(value) for name, value in fields.items()},
        "tags": [*card.tags, CREATED_TAG, BATCH_PREFIX + batch_id],
        "options": {"allowDuplicate": card.allow_duplicate},
    }


async def _settle(a: App, draft: Draft) -> list[str]:
    """After a draft_commit that was cut off: take the cards out of the draft that Anki has added, or they would be
    added twice. Returns what to say about it."""
    if not draft.pending:
        return []
    batch_id, fields = draft.pending.batch_id, draft.pending.sent
    types = {nt.name: nt for nt in await a.note_types.all()}
    cards = [card for card in draft.cards if card.n in fields and card.note_type in types]
    sent = [(card, types[card.note_type], fields[card.n]) for card in cards]
    ids = {card.n: nid for card, nid in zip(cards, await _added_anyway(a, batch_id, sent), strict=True) if nid}
    draft.pending = None
    if not ids:
        return []
    added = [(ids[card.n], _as_note(card, fields[card.n], batch_id)) for card in cards if card.n in ids]
    _log_added(a, batch_id, draft.id, added)
    draft.cards = [card for card in draft.cards if card.n not in ids]
    were = _numbers(list(ids))
    undo = f'Batch id {batch_id}: undo("{batch_id}") removes them again.'
    return [f"{were} had been added to Anki by the draft_commit that was cut off. {undo}"]


async def _bring_design(a: App) -> list[str]:
    """Put the note types of the plugin's card design into Anki, for the first cards that use them."""
    lacking = [nt.name for nt in await a.note_types.all() if nt.designed and not nt.in_anki]
    entry = {"kind": "styling", "by": "card_design", "styled": [], "installed": lacking, "look": a.look.choice}
    with journaled(a, entry) as batch_id:
        names = await install(a)
    if not names:
        return []
    a.look.choose(PLUGIN)
    note = (
        f"New in Anki: the note types {' and '.join(names)} of the plugin's card design. The user's other note types "
        "and cards are as they were. card_design changes the word on the button, or goes back to the user's own "
        f"note types (batch {batch_id})."
    )
    return [note]


@tool("Add draft cards to Anki", ADDS)
async def draft_commit(
    ctx: Ctx,
    draft_id: str,
    cards: Annotated[
        list[int] | None, Field(min_length=1, description="Only these card numbers. Without it: all cards")
    ] = None,
    confirm: Annotated[
        bool,
        Field(
            description="false only when the user said to add the cards without asking, e.g. 'commit them "
            "directly'. Otherwise their client asks them once more in a dialog"
        ),
    ] = True,
) -> str:
    """Add the cards the user approved to Anki. Missing decks are created. Returns a batch id for undo.

    Cards that fail stay in the draft with the reason. The draft is deleted when no cards are left.
    """
    a = app(ctx)
    batch_id = uuid4().hex[:8]
    async with a.drafts.edit(draft_id) as draft:
        numbers_before = {card.n for card in draft.cards}
        missing = sorted(set(cards or []) - numbers_before)
        if missing:
            raise ToolError(f"Draft {draft_id} has no card {_numbers(missing)}.")
        settled = await _settle(a, draft)
        wanted = set(cards or numbers_before)
        selected = [card for card in draft.cards if card.n in wanted]
        # The user may have changed the note types in Anki since the cards were checked.
        types = {nt.name: nt for nt in await a.note_types.all(fresh=True)}
        if a.note_types.away:
            raise ToolError(
                "Anki is not running here, so nothing can be added to it. deck_export writes the draft into an .apkg "
                "file instead, which the user opens with Anki on their phone or computer. The draft stays as it is."
            )
        coming = sorted({nt.name for card in selected if (nt := types.get(card.note_type)) and not nt.in_anki})
        if confirm and selected:
            into = ", ".join(sorted({card.deck for card in selected}))
            design = f"This also adds the note types {' and '.join(coming)} for the new card design. " if coming else ""
            await ask(
                ctx,
                "commit",
                f"Add {count(len(selected), 'card')} from draft {draft_id} to Anki (deck {into})? {design}"
                "undo removes them again.",
                about="".join(card.model_dump_json(exclude={"error"}) for card in selected),
            )
        design_note = await _bring_design(a) if coming else []
        decks: dict[str, int] = await a.anki.invoke("deckNamesAndIds")
        images = {name for card in selected for value in card.fields.values() for name in local_images(value)}
        in_folder = sorted(name for name in images if a.images.has(name))
        stored = await upload_images(a, in_folder)
        in_anki = await in_media(a, images - set(in_folder))

        ready: list[Sent] = []
        for card in selected:
            card.error = None
            card.deck = canonical_deck(card.deck, decks)  # a deck made since the card was checked
            used = [name for value in card.fields.values() for name in local_images(value)]
            gone = [name for name in used if name not in in_folder and name not in in_anki]
            failed = [name for name in used if name in in_folder and name not in stored]
            if gone:
                card.error = f"the image {', '.join(gone)} is no longer in {a.images.folder}"
            elif failed:
                card.error = f"could not copy {', '.join(failed)} to Anki"
            elif card.picture is not None and _changed(a, card):
                card.error = f"{', '.join(used)} was changed since the masks were placed. Remove the card, add it again"
            else:
                try:
                    nt = await a.note_types.get(card.note_type)
                except AnkiError as exc:  # the note type was renamed or deleted in Anki since
                    card.error = str(exc)
                    continue
                if unknown := nt.normalize(card.fields)[1]:  # Anki would drop their content without a word
                    card.error = f"{nt.name} has no field {', '.join(unknown)} any more, only {', '.join(nt.fields)}"
                    continue
                ready.append((card, nt, {name: replace_images(value, stored) for name, value in card.fields.items()}))

        added: list[DraftCard] = []
        numbers: list[str] = []
        highest: dict[int, int] = {}
        async with a.numbering.lock():
            # Asked once more, before anything changes: a card Anki will not take must not leave an empty deck.
            for (card, _, _), reason in zip(ready, await _refusals(a, ready, decks), strict=True):
                card.error = reason or None
            fresh = [item for item in ready if not item[0].error]
            given = await numbering.allocate(a.anki, a.numbering, [(card.deck, nt, f) for card, nt, f in fresh])
            notes = [_as_note(card, fields, batch_id) for card, _, fields in fresh]
            results: list[Any] = []
            n_cards = len(notes)
            if notes:
                # Both before anything changes: if Anki's answer gets lost, they are what the batch can be found by.
                a.journal.append({"batch_id": batch_id, "kind": "commit", "draft_id": draft_id, "cards": len(notes)})
                draft.pending = Pending(batch_id=batch_id, sent={card.n: fields for card, _, fields in fresh})
                a.drafts.save(draft)
                new_decks = sorted({card.deck for card, _, _ in fresh} - decks.keys())
                calls: list[tuple[str, dict[str, Any]]] = [("createDeck", {"deck": deck}) for deck in new_decks]
                calls += [("addNote", {"note": note}) for note in notes]
                calls.append(("findCards", {"query": f'"tag:{BATCH_PREFIX}{batch_id}"'}))
                try:
                    *results, made = (await a.anki.multi(calls))[len(new_decks) :]
                    n_cards = len(made) if isinstance(made, list) else 0
                    draft.pending = None
                except AnkiError as failure:  # Anki timed out or went away, possibly with some of the notes added
                    try:
                        ids = await _added_anyway(a, batch_id, fresh)
                    except AnkiError:
                        raise ToolError(f"{failure} In {_header(draft)}, {_in_anki_yet(draft)}") from None
                    results, n_cards = [nid or failure for nid in ids], 0
                    if all(ids):
                        draft.pending = None
            sent = [card for card, _, _ in fresh]
            created: list[tuple[int, dict[str, Any]]] = []
            for card, note, result, number in zip(sent, notes, results, given, strict=True):
                if not isinstance(result, int):
                    card.error = str(result).removeprefix("addNote: ")
                    continue
                added.append(card)
                created.append((result, note))
                if number:
                    highest[number[0]] = number[1]  # they are given out in order
                    numbers.append(f"#{card.n} is {numbering.series_of(card.deck)} #{number[1]}")
            for deck_id, number in highest.items():
                a.numbering.set(deck_id, number)
            if created:
                _log_added(a, batch_id, draft_id, created, complete=not draft.pending)
        done = {card.n for card in added}
        draft.cards = [card for card in draft.cards if card.n not in done]
        failed_cards = [card for card in selected if card.n not in done]

    lines = settled + design_note
    if added:
        decks_used = ", ".join(sorted({card.deck for card in added}))
        # A draft's card is a note to Anki, and a note with several clozes or masks makes several cards.
        what = count(len(added), "card")
        if n_cards > len(added):
            what = f"{count(len(added), 'note')} ({n_cards} cards)"
        lines.append(
            f"Added {what} to Anki ({_numbers(added)}, deck {decks_used}). "
            f'Batch id {batch_id}: undo("{batch_id}") removes {"it" if len(added) == 1 else "them"} again.'
        )
    elif failed_cards or not settled:
        lines.append("Nothing was added to Anki.")
    if numbers:
        lines.append("Card numbers: " + ", ".join(numbers))
    if added:
        with suppress(AnkiError):  # the cards are in; a failing hint must not hide the batch id
            lines += await numbering.hints(a.anki, a.numbering, [card.deck for card in added])
    if failed_cards:
        lines.append("Not added:")
        lines.extend(f"#{card.n}: {card.error}" for card in failed_cards)
        if draft.pending:
            lines.append("Anki may still be adding them. Call draft_commit again: it looks first what is there.")
        else:
            lines.append(
                "They stay in the draft. Fix them with draft_edit and call draft_commit again, or remove them."
            )
    waiting = [card for card in draft.cards if card.n not in wanted]
    if waiting:
        lines.append(f"Not committed yet, still in draft {draft_id}: {_numbers(waiting)}.")
    if not draft.cards:
        lines.append(f"Draft {draft_id} is finished and was deleted.")
    return "\n".join(lines)
