"""A deck kept in text files: its cards, what was brought into Anki last time, and what differs now.

The files are the source, and Anki holds the copy that is studied. A small file next to the cards remembers for every
card what its file said and what Anki had when the two were last made alike. A later run can then tell a card that
changed in its file from one the user changed in Anki, and overwrites neither without being told to.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from anki_mcp import numbering
from anki_mcp.anki import NoteType, canonical_tag
from anki_mcp.cardtext import Card, alike, blocks, faithful, head, read_cards, to_text, write_card
from anki_mcp.files import write_atomic
from anki_mcp.text import as_stored, render

STATE = "anki-state.json"
ABOUT = "Written by Anki MCP: what its cards were when they last went into Anki. It belongs to the card files."
NUMBER = re.compile(r"[\w.-]{1,40}")
_DECK_LINE = re.compile(r"^deck:[ \t]*(\S.*?)[ \t]*$", re.IGNORECASE | re.MULTILINE)

NEW, CHANGED, BY_HAND, BOTH, GONE, SAME = (
    "new",
    "changed",
    "changed in Anki",
    "changed in both",
    "deleted in Anki",
    "same",
)


@dataclass
class Place:
    """Where a deck's files are."""

    files: list[Path]  # the card files, in the order in which their cards are learned
    state: Path
    pictures: list[Path]  # the folders its pictures are looked for in, the first one first

    def picture(self, name: str) -> Path | None:
        found = (folder / name for folder in self.pictures if name == Path(name).name)
        return next((file for file in found if file.is_file()), None)


def place(path: Path) -> Place | str:
    """The card files a path stands for, or what is wrong with it. A folder holds one file per chapter, read in the
    order of their names. If it has none but a subfolder 'cards', that one is meant."""
    if path.is_file():
        if path.suffix.lower() != ".md":
            return f"{path} is no card file: card files end in .md."
        return Place([path], path.with_name(f"{path.stem}.{STATE}"), [path.parent / "img", path.parent])
    if not path.is_dir():
        return f"There is no file or folder {path}."
    home = path / "cards" if not any(path.glob("*.md")) and (path / "cards").is_dir() else path
    files = sorted(file for file in home.glob("*.md") if file.is_file())
    if not files:
        return f"{home} has no card files. They end in .md, one per chapter."
    return Place(files, home / STATE, [home / "img", home.parent / "img", home])


@dataclass
class FileCard:
    card: Card  # as it stands in its file
    file: Path
    deck: str  # the deck it goes into
    nt: NoteType
    html: dict[str, str] = field(default_factory=dict)  # its fields as Anki stores them
    repaired: list[str] = field(default_factory=list)  # what had to be repaired on the way
    whole: str = ""  # digest of all that a package carries of it: fields, tags and pictures

    @property
    def key(self) -> str:
        """What the state knows the card by: its number, or the note it is in Anki."""
        return self.card.id or f"nid:{self.card.nid}"

    @property
    def names(self) -> tuple[str, ...]:
        return self.nt.written

    @property
    def tags(self) -> list[str]:
        return list(dict.fromkeys(tag for item in self.card.tags if (tag := canonical_tag(item))))

    def render(self) -> None:
        self.html, self.repaired = {}, []
        for name, source in self.card.fields.items():
            _, made, what = render(source)
            self.html[name] = as_stored(made)
            self.repaired += [f"{name} {done}" for done in what]


def read(where: Place, kind: Callable[[str], NoteType | str], deck: str) -> tuple[list[FileCard], list[str]]:
    """The cards of all files in their order, and what is wrong with them, each with its file and line.

    kind() says which note type stands after a "##", or why none does. A file may name its deck in a line
    'deck: <name>' above its first card, and a card in its "##" line; the others go into 'deck'.
    """
    cards: list[FileCard] = []
    problems: list[str] = []
    types: dict[str, NoteType | str] = {}

    def fields_of(name: str) -> tuple[str, tuple[str, ...]] | str:
        nt = types[name] if name in types else types.setdefault(name, kind(name))
        return nt if isinstance(nt, str) else (nt.name, nt.written)

    for file in where.files:
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            problems.append(f"{file.name}: cannot be read ({e})")
            continue
        found, _ = blocks(text, preamble=True)
        above = "\n".join(text.replace("\r\n", "\n").split("\n")[: found[0][0] - 1]) if found else ""
        named = _DECK_LINE.search(above)
        in_file, wrong = read_cards(text, fields_of, preamble=True)
        if found and not in_file and all("no note type" in problem for problem in wrong):
            wrong = [
                "holds no cards: its '##' lines name no note type. Notes belong into another folder than the card files"
            ]
        problems += [f"{file.name}, {problem}" for problem in wrong]
        for card in in_file:
            nt = types[card.kind]
            assert isinstance(nt, NoteType)
            entry = FileCard(card, file, card.deck or (named[1] if named else "") or deck, nt)
            if problem := _number_problem(entry):
                problems.append(f"{file.name}, card {card.label} (line {card.line}): {problem}")
            entry.render()
            cards.append(entry)
    return cards, problems


def _number_problem(entry: FileCard) -> str:
    card, nt = entry.card, entry.nt
    if nt.kind == "io":
        return "an image occlusion note cannot be kept in a card file"
    if not card.id and not card.nid:
        return (
            "has no number. A card in a file needs 'id: <number>' in its '##' line, like 01-07: Anki knows the card "
            "by it, and its review history hangs on it"
        )
    if card.id and not NUMBER.fullmatch(card.id):
        return f"'{card.id}' cannot be a number: letters, digits, '-', '.' and '_' only, like 01-07"
    if card.id and not nt.designed:
        return (
            f"{nt.name} has no field for 'id: {card.id}'. A new card begins with '## basic' or '## cloze'; a note "
            "that is in Anki in another note type is named by 'nid: <its note id>'"
        )
    return ""


# --- what was brought into Anki last time ----------------------------------------------------------------------------


@dataclass
class Known:
    """What the state remembers of one card."""

    nid: int = 0  # its note in Anki. 0 for a card that only ever went into a package
    file: str = ""  # digest of the card's fields in its file, when file and Anki were last made alike
    anki: str = ""  # digest of what Anki had then
    before: str = ""  # digest of what Anki had before deck_apply last changed the note: undo brings that back
    tags: list[str] = field(default_factory=list)  # the file's tags then
    extra: list[str] = field(default_factory=list)  # the tags the note had beyond those: the user's and the plugin's
    batch: str = ""  # the batch that added the note
    # For packages, which are written without a look at Anki. A card that is as it went out last carries its old
    # time, and Anki leaves its note alone. 'sent' are the fields of every package since Anki was last looked at:
    # a note that has one of them was not changed by hand.
    packed: str = ""  # digest of fields, tags and pictures, as Anki got them last
    changed: int = 0  # when, in seconds
    sent: list[str] = field(default_factory=list)


@dataclass
class State:
    path: Path
    deck: str = ""
    key: str = ""  # what the notes' guids are made from: the name of the deck at its first import, for good
    cards: dict[str, Known] = field(default_factory=dict)
    pictures: dict[str, str] = field(default_factory=dict)  # file name -> digest of the picture Anki got

    @classmethod
    def load(cls, path: Path) -> "State":
        """The state in a file, or an empty one. Raises ValueError for a file that is none."""
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls(path)
        except (OSError, ValueError) as e:
            raise ValueError(f"{path} cannot be read ({e})") from e
        try:
            cards = {key: Known(**known) for key, known in stored["cards"].items()}
            return cls(path, stored["deck"], stored["key"], cards, dict(stored.get("pictures", {})))
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"{path} is not a state file of this plugin ({e})") from e

    def save(self) -> None:
        cards = {key: {k: v for k, v in asdict(known).items() if v} for key, known in sorted(self.cards.items())}
        stored = {"about": ABOUT, "deck": self.deck, "key": self.key, "cards": cards, "pictures": self.pictures}
        write_atomic(self.path, json.dumps(stored, ensure_ascii=False, indent=1) + "\n")


def digest(fields: dict[str, str]) -> str:
    """A short name for what the fields of a card say. Empty fields do not count."""
    kept = sorted((name, as_stored(value)) for name, value in fields.items() if value.strip())
    return hashlib.sha1(json.dumps(kept, ensure_ascii=False).encode()).hexdigest()[:16]


def whole_digest(card: FileCard, pictures: dict[str, str]) -> str:
    """A short name for all that a package carries of a card. 'pictures' are the digests of the pictures it shows."""
    tags = " ".join(sorted(tag.casefold() for tag in card.tags))
    shown = " ".join(f"{name}={picture}" for name, picture in sorted(pictures.items()))
    return digest(card.html | {" tags": tags, " pictures": shown})


def picture_digest(file: Path) -> str:
    return hashlib.sha1(file.read_bytes()).hexdigest()[:16]


# --- file, last time and Anki ------------------------------------------------------------------------------------------


@dataclass
class Row:
    """A card of the files next to its note in Anki."""

    card: FileCard
    status: str
    info: dict[str, Any] | None = None  # its note, as notesInfo returns it
    differs: list[str] = field(default_factory=list)  # the fields that are not the same in Anki
    add: list[str] = field(default_factory=list)  # tags the file has and the note lacks
    drop: list[str] = field(default_factory=list)  # tags that left the file since the last time
    why: str = ""  # more about the status, for the user

    @property
    def nid(self) -> int:
        return self.info["noteId"] if self.info else 0


def in_anki(card: FileCard, info: dict[str, Any]) -> dict[str, str]:
    """What Anki has in the fields that a card's text fills, without the card number the plugin may have put there."""
    return {name: numbering.strip(info["fields"][name]["value"]) for name in card.names if name in info["fields"]}


def own_tags(tags: list[str]) -> list[str]:
    """The tags of a note without those the plugin keeps its books with."""
    return [tag for tag in tags if not tag.lower().startswith("mcp::")]


def compare(card: FileCard, info: dict[str, Any] | None, known: Known | None, undone: bool = False) -> Row:
    """Where a card stands: in its file, at the last import and in Anki now.

    'undone' says that the batch that added its note was undone. Without a record of an import, a card and a note
    that show the same count as the same, and nothing else can be told.
    """
    if not info:
        if known and known.nid and not undone:
            return Row(card, GONE)
        return Row(card, NEW, why="its import was undone" if known and known.nid else "")
    there = in_anki(card, info)
    exact = [name for name in card.names if as_stored(card.html.get(name, "")) != as_stored(there.get(name, ""))]
    seen = [name for name in exact if not alike(card.html.get(name, ""), there.get(name, ""))]
    has = {tag.casefold() for tag in info["tags"]}
    wanted = {tag.casefold() for tag in card.tags}
    row = Row(card, SAME, info, add=[tag for tag in card.tags if tag.casefold() not in has])
    row.drop = [tag for tag in (known.tags if known else []) if tag.casefold() in has - wanted]
    was, now = digest(there), digest(card.html)
    looked = bool(known and known.file and known.anki)  # Anki was looked at before, with this card in it
    sent = known.sent if known else []
    if known and looked and was == known.before != known.anki:
        newer = True  # what deck_apply changed last was undone, and the file still has it
    elif known and looked and was == known.anki:
        newer = now != known.file  # Anki has what it had, the file may have moved on
    elif was in sent:
        newer = True  # Anki has what a package brought, and the file was changed after it
    else:
        newer = None  # Anki has what no file gave it
    if newer and exact:
        row.status, row.differs = CHANGED, exact
    elif newer is None and seen:
        by_hand = known and looked and now in (known.file, *sent)
        row.status, row.differs = (BY_HAND if by_hand else BOTH), seen
        row.why = "" if looked else "nothing says which of the two is newer"
    if row.status == SAME and (row.add or row.drop):
        row.status = CHANGED
    return row


def take_over(row: Row) -> list[str]:
    """Put what Anki has into the card's text, for the fields that show something else there. Returns the fields
    whose formatting a card's text cannot hold: there the file gets the words, and Anki keeps the user's version."""
    assert row.info
    card, there = row.card.card, in_anki(row.card, row.info)
    for name in row.differs:
        if there.get(name, "").strip():
            card.fields[name] = to_text(there[name])
        else:
            card.fields.pop(name, None)
    card.fields = {name: card.fields[name] for name in row.card.names if name in card.fields}
    row.card.render()
    return [name for name in row.differs if not faithful(there.get(name, ""))]


def write_back(cards: list[FileCard]) -> None:
    """Write these cards into their files again, each in the place of its old text. Everything else stays."""
    by_file: dict[Path, dict[int, FileCard]] = {}
    for card in cards:
        by_file.setdefault(card.file, {})[card.card.line] = card
    for file, changed in by_file.items():
        text = file.read_text(encoding="utf-8")
        lines = text.replace("\r\n", "\n").split("\n")
        found, _ = blocks(text, preamble=True)
        starts = [number for number, _, _ in found] + [len(lines) + 1]
        tops = {number: head(top)[0] for number, top, _ in found}
        out = lines[: starts[0] - 1]
        for start, end in pairwise(starts):
            old = lines[start - 1 : end - 1]
            card = changed.get(start)
            if card is None:
                out += old
                continue
            if (tops[start].id, tops[start].nid) != (card.card.id, card.card.nid):
                raise ValueError(f"{file} changed while it was read. Nothing was written to it, call this again.")
            empty = len(old) - len("\n".join(old).rstrip("\n").split("\n"))  # the lines that part it from the next
            out += [*write_card(card.card, card.names).split("\n"), *[""] * empty]
        write_atomic(file, "\n".join(out))
