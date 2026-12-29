"""Build an Anki package from notes, without Anki and with the standard library only.

It runs where no Anki is: in a cloud session, or on a computer whose Anki is closed. The user opens the file on a
phone or a computer. A later package from the same cards updates them and keeps the review history, because the ids
of the note types and the guid of every note are always the same.
"""

import hashlib
import json
import re
import sqlite3
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from anki_mcp.design import CHANGED, Design, styling

_TABLES = """
CREATE TABLE col (id integer PRIMARY KEY, crt integer NOT NULL, mod integer NOT NULL, scm integer NOT NULL,
  ver integer NOT NULL, dty integer NOT NULL, usn integer NOT NULL, ls integer NOT NULL, conf text NOT NULL,
  models text NOT NULL, decks text NOT NULL, dconf text NOT NULL, tags text NOT NULL);
CREATE TABLE notes (id integer PRIMARY KEY, guid text NOT NULL, mid integer NOT NULL, mod integer NOT NULL,
  usn integer NOT NULL, tags text NOT NULL, flds text NOT NULL, sfld integer NOT NULL, csum integer NOT NULL,
  flags integer NOT NULL, data text NOT NULL);
CREATE TABLE cards (id integer PRIMARY KEY, nid integer NOT NULL, did integer NOT NULL, ord integer NOT NULL,
  mod integer NOT NULL, usn integer NOT NULL, type integer NOT NULL, queue integer NOT NULL, due integer NOT NULL,
  ivl integer NOT NULL, factor integer NOT NULL, reps integer NOT NULL, lapses integer NOT NULL,
  left integer NOT NULL, odue integer NOT NULL, odid integer NOT NULL, flags integer NOT NULL, data text NOT NULL);
CREATE TABLE revlog (id integer PRIMARY KEY, cid integer NOT NULL, usn integer NOT NULL, ease integer NOT NULL,
  ivl integer NOT NULL, lastIvl integer NOT NULL, factor integer NOT NULL, time integer NOT NULL,
  type integer NOT NULL);
CREATE TABLE graves (usn integer NOT NULL, oid integer NOT NULL, type integer NOT NULL);
"""
DEFAULT_DECK = 1  # the id of the deck every collection has, whatever it is called there
_IMAGE = re.compile(r'<img\b[^>]*?\bsrc="([^"]+)"')
_GAP = re.compile(r"\{\{c(\d+)::")


@dataclass
class Packed:
    """A note as it goes into a package."""

    guid: str
    design: Design
    fields: dict[str, str]  # as HTML; a field that is missing stays empty
    tags: list[str] = field(default_factory=list)
    deck: str = ""  # empty: the deck every collection has
    changed: int = 0  # when its text last changed, in seconds; 0 is now. Anki takes a note it has only if this is later
    position: int = 0  # where its first card stands among the new cards; 0: in the order of the package


def guid(key: str, card_id: str) -> str:
    """What Anki recognises a note by. The key keeps two decks apart that both have a card 01-01."""
    return "am-" + hashlib.sha1(f"{key}|{card_id}".encode()).hexdigest()[:16]


def _model(nt: Design, css: str, styled: int) -> dict:
    return {
        "id": nt.id, "name": nt.name, "type": int(nt.cloze), "mod": styled, "usn": -1, "sortf": 0, "did": None,
        "css": css, "latexPre": "", "latexPost": "", "latexsvg": False, "tags": [], "vers": [],
        "req": [[0, "any", [0]]],
        "tmpls": [{"name": nt.template, "ord": 0, "qfmt": nt.front, "afmt": nt.back, "bqfmt": "", "bafmt": "",
                   "did": None, "bfont": "", "bsize": 0}],
        "flds": [{"name": name, "ord": i, "sticky": False, "rtl": False, "font": "Arial", "size": 20,
                  "description": "", "media": []} for i, name in enumerate(nt.fields)],
    }  # fmt: skip


def _deck(deck_id: int, name: str, now: int) -> dict:
    today = {"lrnToday": [0, 0], "revToday": [0, 0], "newToday": [0, 0], "timeToday": [0, 0]}
    return {"id": deck_id, "mod": now, "name": name, "usn": -1, "collapsed": False, "browserCollapsed": False,
            "desc": "", "dyn": 0, "conf": 1, "extendNew": 0, "extendRev": 0, **today}  # fmt: skip


_CONF = {"activeDecks": [1], "curDeck": 1, "newSpread": 0, "collapseTime": 1200, "timeLim": 0, "estTimes": True,
         "dueCounts": True, "curModel": None, "nextPos": 1, "sortType": "noteFld", "sortBackwards": False,
         "addToCur": True, "dayLearnFirst": False, "schedVer": 2}  # fmt: skip
_DCONF = {"1": {"id": 1, "mod": 0, "name": "Default", "usn": 0, "maxTaken": 60, "autoplay": True, "timer": 0,
                "replayq": True, "dyn": False,
                "new": {"bury": False, "delays": [1.0, 10.0], "initialFactor": 2500, "ints": [1, 4, 0], "order": 1,
                        "perDay": 20},
                "rev": {"bury": False, "ease4": 1.3, "ivlFct": 1.0, "maxIvl": 36500, "perDay": 200,
                        "hardFactor": 1.2},
                "lapse": {"delays": [10.0], "leechAction": 1, "leechFails": 8, "minInt": 1, "mult": 0.0}}}  # fmt: skip


def pictures_in(notes: list[Packed]) -> list[str]:
    """The file names of the pictures these notes show, each once."""
    names = (name for note in notes for value in note.fields.values() for name in _IMAGE.findall(value))
    return sorted({name for name in names if not name.startswith(("http://", "https://", "data:"))})


def build(
    path: Path, notes: list[Packed], pictures: dict[str, Path], css: str = "", styled: int = CHANGED
) -> tuple[int, int]:
    """Write the package. New cards are shown in the order of 'notes'. 'pictures' says where each picture of the
    notes is. 'styled' is the age of the note types: Anki takes their styling from the package only if it is later
    than its own, so 0 never changes what is there. Returns how many notes and how many cards the package holds."""
    ms = int(time.time() * 1000)
    now = ms // 1000
    used = {note.design.id: note.design for note in notes}  # a note type without a note is not imported
    models = {str(nt.id): _model(nt, css or styling(), styled) for nt in used.values()}
    deck_ids = {name: ms + i for i, name in enumerate(dict.fromkeys(note.deck for note in notes if note.deck))}
    decks = {"1": _deck(DEFAULT_DECK, "Default", 0)} | {str(i): _deck(i, name, now) for name, i in deck_ids.items()}
    total = 0
    with tempfile.TemporaryDirectory() as folder:
        db = sqlite3.connect(Path(folder) / "collection.anki2")
        db.executescript(_TABLES)
        texts = [json.dumps(part, ensure_ascii=False) for part in (_CONF, models, decks, _DCONF)]
        db.execute("INSERT INTO col VALUES (1,?,?,?,11,0,0,0,?,?,?,?,'{}')", (now - now % 86400, ms, ms, *texts))
        for i, note in enumerate(notes):
            nt = note.design
            values, note_id = [note.fields.get(name, "") for name in nt.fields], ms + i
            checksum = int(hashlib.sha1(re.sub(r"<[^>]*>", "", values[0]).encode()).hexdigest()[:8], 16)
            tags = f" {' '.join(note.tags)} " if note.tags else ""
            db.execute(
                "INSERT INTO notes VALUES (?,?,?,?,-1,?,?,?,?,0,'')",
                (note_id, note.guid, nt.id, note.changed or now, tags, "\x1f".join(values), values[0], checksum),
            )
            gaps = sorted({int(n) - 1 for n in _GAP.findall(values[0])}) if nt.cloze else [0]
            for ord in gaps or [0]:
                total += 1
                db.execute(
                    "INSERT INTO cards VALUES (?,?,?,?,?,-1,0,0,?,0,0,0,0,0,0,0,0,'')",
                    (ms + 100_000 + total, note_id, deck_ids.get(note.deck, DEFAULT_DECK), ord, now,
                     note.position or total),
                )  # fmt: skip
        db.commit()
        db.close()
        names = [name for name in pictures_in(notes) if name in pictures]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
            package.write(Path(folder) / "collection.anki2", "collection.anki2")
            package.writestr("media", json.dumps({str(i): name for i, name in enumerate(names)}))
            for i, name in enumerate(names):
                package.write(pictures[name], str(i), zipfile.ZIP_STORED)
    return len(notes), total
