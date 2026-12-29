"""An in-memory AnkiConnect with just enough of the API for the plugin's tools. Where one card or note of a call does
not exist it does what the real one does: some actions skip it, others refuse the whole call."""

import asyncio
import base64
import copy
import json
import re
import sqlite3
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

import httpx

STOCK_CSS = ".card { font-family: arial; font-size: 20px; text-align: center; color: black; background-color: white; }"
MODELS = [
    {
        "id": 1700000000001,
        "name": "Basic",
        "type": 0,
        "originalStockKind": 1,
        "flds": [{"name": "Front", "ord": 0}, {"name": "Back", "ord": 1}],
        "tmpls": [
            {"name": "Card 1", "ord": 0, "qfmt": "{{Front}}", "afmt": "{{FrontSide}}\n\n<hr id=answer>\n\n{{Back}}"}
        ],
    },
    {
        "id": 1700000000002,
        "name": "Cloze",
        "type": 1,
        "originalStockKind": 5,
        "flds": [{"name": "Text", "ord": 0}, {"name": "Back Extra", "ord": 1}],
        "tmpls": [{"name": "Cloze", "ord": 0, "qfmt": "{{cloze:Text}}", "afmt": "{{cloze:Text}}<br>\n{{Back Extra}}"}],
    },
    {
        "id": 1700000000003,
        "name": "Image Occlusion",
        "type": 1,
        "originalStockKind": 6,
        "flds": [
            {"name": "Occlusion", "ord": 0, "tag": 0},
            {"name": "Image", "ord": 1, "tag": 1},
            {"name": "Header", "ord": 2, "tag": 2},
            {"name": "Back Extra", "ord": 3, "tag": 3},
            {"name": "Comments", "ord": 4, "tag": 4},
        ],
    },
]


class FakeAnki:
    def __init__(self) -> None:
        self.profiles = ["User 1", "User 2"]  # the first is open
        self.decks = {"Default": 1, "Math": 2, "Math::Analysis": 3}
        self.filtered: set[str] = set()  # decks that borrow cards, like those of Custom Study
        self.notes: dict[int, dict[str, Any]] = {}
        # Every note has a card with the note's own id, whose deck and state stand in the note. Further cards, one per
        # cloze number after the first, are here.
        self.more_cards: dict[int, dict[str, Any]] = {}
        self.media: dict[str, bytes] = {}
        self.models = copy.deepcopy(MODELS)  # a package brings its own note types along
        self.css = {m["name"]: STOCK_CSS for m in MODELS}
        self.imported: list[str] = []  # the packages that were imported, by path
        self.exported: list[tuple[str, str, bool]] = []  # deck, path, with the review history
        self.weak_cards: list[int] = []  # what findCards returns for the weak-card search of stats
        self.clearest_cards: list[int] = []  # ... and for the search of cards failed lately, leeches and red flags
        self.cards: dict[int, dict[str, Any]] = {}  # what cardsInfo says about a card, on top of its defaults
        self.reviews: dict[str, list[dict[str, Any]]] = {}  # card id -> review log
        self.open_in_editor: set[int] = set()  # notes whose fields Anki does not save: open in its editor
        self.times_out_once: str | None = None  # this action is carried out (alone or in a multi), its answer gets lost
        self.clock = 1_760_000_000  # seconds; note ids are the time a note was added, in milliseconds
        self._added = 0

    def transport(self) -> httpx.MockTransport:
        async def handle(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0)  # what else the plugin does goes on while Anki works
            body = json.loads(request.content)
            answer = self.call(body)
            if self.times_out_once in {a["action"] for a in [body, *body.get("params", {}).get("actions", [])]}:
                self.times_out_once = None
                raise httpx.ReadTimeout("no answer in time", request=request)
            return httpx.Response(200, json=answer)

        return httpx.MockTransport(handle)

    def call(self, body: dict[str, Any]) -> dict[str, Any]:
        action = getattr(self, body["action"], None)
        if action is None:
            return {"result": None, "error": f"unsupported action: {body['action']}"}
        try:
            return {"result": action(**body.get("params", {})), "error": None}
        except (ValueError, KeyError, OSError, TypeError) as exc:  # AnkiConnect reports failures as an error string
            return {"result": None, "error": str(exc)}

    def add_user_note(self, front: str, back: str) -> int:
        """A note the user wrote, without the plugin's tag."""
        return self.addNote({"deckName": "Math", "modelName": "Basic", "fields": {"Front": front, "Back": back}})

    # --- actions ---

    def version(self) -> int:
        return 6

    def getProfiles(self) -> list[str]:
        return self.profiles

    def getActiveProfile(self) -> str:
        return self.profiles[0]

    def multi(self, actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.call(action) for action in actions]

    def deckNames(self) -> list[str]:
        return list(self.decks)

    def deckNamesAndIds(self) -> dict[str, int]:
        return dict(self.decks)

    def createDeck(self, deck: str) -> int:
        deck = self._spelled(deck)
        self.decks.setdefault(deck, max(self.decks.values()) + 1)
        return self.decks[deck]

    def _spelled(self, deck: str) -> str:
        """Anki ignores case in deck names: 'math::New' is 'Math::New' if 'Math' exists. It trims every part."""
        by_lower = {name.lower(): name for name in self.decks}
        parts = [_nfc(part).strip() or "blank" for part in deck.split("::")]
        for end in range(len(parts), 0, -1):
            if known := by_lower.get("::".join(parts[:end]).lower()):
                return "::".join([known, *parts[end:]])
        return "::".join(parts)

    def getDeckStats(self, decks: list[str]) -> dict[str, Any]:
        out = {}
        for name in decks:
            total = sum(1 for n in self.notes.values() if n["deck"] == name)
            out[str(self.decks[name])] = {
                "total_in_deck": total,
                "new_count": total,
                "learn_count": min(total, 1),
                "review_count": min(total, 2),
            }
        return out

    def modelNames(self) -> list[str]:
        return [m["name"] for m in self.models]

    def modelNamesAndIds(self) -> dict[str, int]:
        return {m["name"]: m["id"] for m in self.models}

    def findModelsByName(self, modelNames: list[str]) -> list[dict[str, Any]]:
        return [{**m, "css": self.css[m["name"]]} for m in self.models if m["name"] in modelNames]

    def modelTemplates(self, modelName: str) -> dict[str, dict[str, str]]:
        model = next(m for m in self.models if m["name"] == modelName)
        return {t["name"]: {"Front": t["qfmt"], "Back": t["afmt"]} for t in model.get("tmpls", [])}

    def updateModelTemplates(self, model: dict[str, Any]) -> None:
        stored = next(m for m in self.models if m["name"] == model["name"])
        for template in stored.get("tmpls", []):
            sides = model["templates"].get(template["name"], {})
            template["qfmt"] = sides.get("Front", template["qfmt"])
            template["afmt"] = sides.get("Back", template["afmt"])

    def canAddNotesWithErrorDetail(self, notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for note in notes:
            try:
                self._validate(note)
                out.append({"canAdd": True})
            except ValueError as exc:
                out.append({"canAdd": False, "error": str(exc)})
        return out

    def addNote(self, note: dict[str, Any]) -> int:
        self._validate(note)
        self._added += 1
        nid = self.clock * 1000 + self._added
        model = next(m for m in self.models if m["name"] == note["modelName"])
        self.notes[nid] = {
            "noteId": nid,
            "modelName": note["modelName"],
            "deck": self._spelled(note["deckName"]),
            "tags": list(note.get("tags", [])),
            "fields": {
                f["name"]: {"value": _nfc(note["fields"].get(f["name"], "")), "order": f["ord"]} for f in model["flds"]
            },
            "mod": self.clock,
            "studied": False,  # not AnkiConnect's: whether a card of the note has left the new queue
        }
        clozes = {n for value in note["fields"].values() for n in re.findall(r"\{\{c(\d+)::", value)}
        for ord_ in range(1, len(clozes)):
            self.more_cards[nid * 100 + ord_] = {"note": nid, "deck": self.notes[nid]["deck"], "studied": False}
        return nid

    def cards_of(self, nid: int) -> list[int]:
        return [nid, *(card for card, state in self.more_cards.items() if state["note"] == nid)]

    def _card(self, card: int) -> dict[str, Any] | None:
        state = self.more_cards.get(card)
        return self.notes.get(card) if state is None else state if state["note"] in self.notes else None

    def _required(self, card: int) -> dict[str, Any]:
        if (state := self._card(card)) is None:
            raise ValueError(f"Card was not found: {card}")
        return state

    def borrow(self, card: int, deck: str) -> None:
        """Put a card into a filtered deck, as Custom Study does. Anki remembers the deck it came from."""
        self.filtered.add(deck)
        self.decks.setdefault(deck, max(self.decks.values()) + 1)
        state = self._required(card)
        state["home"], state["deck"] = state["deck"], deck

    def notesInfo(self, notes: list[int]) -> list[dict[str, Any]]:
        there = ({**self.notes[n], "cards": self.cards_of(n)} if n in self.notes else {} for n in notes)
        return [json.loads(json.dumps(note)) for note in there]

    def updateNoteFields(self, note: dict[str, Any]) -> None:
        stored = self.notes[note["id"]]
        if note["id"] in self.open_in_editor:
            return
        for name, value in note["fields"].items():
            if name in stored["fields"]:  # AnkiConnect says nothing about other names
                stored["fields"][name]["value"] = _nfc(value)
        stored["mod"] = self.clock

    def deleteNotes(self, notes: list[int]) -> None:
        for n in notes:
            self.notes.pop(n, None)

    def findNotes(self, query: str) -> list[int]:
        return [nid for nid in self.notes if any(self._matches(card, query) for card in self.cards_of(nid))]

    def _matches(self, card: int, query: str) -> bool:
        """Terms are ANDed, OR separates groups, - is not: deck:, note:, tag:, nid:, cid:, is:new, anything else is
        text in a field."""
        groups: list[list[str]] = [[]]
        query = re.sub(r'[()](?=(?:[^"]*"[^"]*")*[^"]*$)', " ", query)  # brackets around terms, not those in a name
        for quoted, bare in re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', query):
            if bare == "OR":
                groups.append([])
            else:
                groups[-1].append(quoted or bare.strip("()"))
        return any(all(self._has(card, t.removeprefix("-")) != t.startswith("-") for t in terms) for terms in groups)

    def addTags(self, notes: list[int], tags: str) -> None:
        for nid in self._existing(notes):
            have = {tag.lower() for tag in self.notes[nid]["tags"]}
            self.notes[nid]["tags"] += [tag for tag in tags.split() if tag.lower() not in have]

    def removeTags(self, notes: list[int], tags: str) -> None:
        """With their subtags, as AnkiConnect did until its rewrite in December 2026."""
        gone = tuple(f"{tag.lower()}::" for tag in tags.split())
        for nid in self._existing(notes):
            have = self.notes[nid]["tags"]
            self.notes[nid]["tags"] = [tag for tag in have if not f"{tag.lower()}::".startswith(gone)]

    def changeDeck(self, cards: list[int], deck: str) -> None:
        if deck in self.filtered:
            raise ValueError("Filtered decks cannot be move destinations")
        self.createDeck(deck)
        for card in cards:
            if state := self._card(card):
                state["deck"] = self._spelled(deck)
                state.pop("home", None)

    def areSuspended(self, cards: list[int]) -> list[bool | None]:
        return [None if (state := self._card(card)) is None else state.get("suspended", False) for card in cards]

    def suspend(self, cards: list[int]) -> bool:
        for state in [self._required(card) for card in cards]:
            state["suspended"] = True
        return True

    def unsuspend(self, cards: list[int]) -> bool:
        for state in [self._required(card) for card in cards]:
            state["suspended"] = False
        return True

    def _existing(self, ids: list[int]) -> list[int]:
        return [i for i in ids if i in self.notes]

    def getDecks(self, cards: list[int]) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for card in cards:
            out.setdefault(self._required(card)["deck"], []).append(card)
        return out

    def _has(self, card: int, term: str) -> bool:
        state = self._required(card)
        note = self.notes[state.get("note", card)]
        key, colon, value = re.sub(r"\\(.)", r"\1", term).partition(":")
        if key == "deck" and value == "filtered":
            return state["deck"] in self.filtered
        if key == "deck" and colon:
            # Anki also finds a card in a filtered deck by the deck it came from.
            decks = (state["deck"], state.get("home", ""))
            return value == "*" or any(deck == value or deck.startswith(value + "::") for deck in decks)
        if key == "did" and colon:
            return value in {str(self.decks.get(state[at])) for at in ("deck", "home") if at in state}
        if key == "note" and colon:
            return note["modelName"] == value
        if key == "tag" and colon:
            return value in note["tags"]
        if key in ("nid", "cid") and colon:
            return str(note["noteId"] if key == "nid" else card) in value.split(",")
        if key == "is":
            return {"new": not state["studied"], "suspended": state.get("suspended", False)}[value]
        return any(term.lower() in field["value"].lower() for field in note["fields"].values())

    def modelStyling(self, modelName: str) -> dict[str, str]:
        return {"css": self.css[modelName]}

    def updateModelStyling(self, model: dict[str, str]) -> None:
        self.css[model["name"]] = model["css"]

    def storeMediaFile(self, filename: str, data: str, deleteExisting: bool = True) -> str:
        content = base64.b64decode(data)
        if filename in self.media and self.media[filename] != content and not deleteExisting:
            stem, dot, suffix = filename.rpartition(".")
            filename = f"{stem}-1{dot}{suffix}"
        self.media[filename] = content
        return filename

    def retrieveMediaFile(self, filename: str) -> str | bool:
        return base64.b64encode(self.media[filename]).decode() if filename in self.media else False

    def getMediaDirPath(self) -> str:
        return "/Anki 2/User 1/collection.media"

    def getMediaFilesNames(self, pattern: str = "*") -> list[str]:
        return list(self.media)

    def findCards(self, query: str) -> list[int]:
        if "prop:" in query:
            awake = "-is:suspended" in query
            return [c for c in self.weak_cards if not awake or not (self._card(c) or {}).get("suspended")]
        if "(rated:" in query:
            return list(self.clearest_cards)
        if "flag:1" in query:
            return [card for card, about in self.cards.items() if about.get("flags") == 1]
        if rated := re.search(r" rated:(\d+)$", query):  # today and the days before, and today has only just begun
            since = (time.time() - (int(rated[1]) - 1) * 86400) * 1000
            return [int(card) for card, log in self.reviews.items() if any(r["id"] >= since for r in log)]
        return [card for nid in self.notes for card in self.cards_of(nid) if self._matches(card, query)]

    def cardsInfo(self, cards: list[int]) -> list[dict[str, Any]]:  # an older version, without "fields"
        fields = {"Front": {"value": "Frage", "order": 0}, "Back": {"value": "Antwort", "order": 1}}
        infos = []
        for card in cards:
            state = self._card(card) or {}
            note = self.notes.get(state.get("note", card), {"modelName": "Basic", "fields": fields})
            nid = note.get("noteId", card)
            info = {"cardId": card, "note": nid, "ord": self.cards_of(nid).index(card), "lapses": 1, "flags": 0}
            info |= {"modelName": note["modelName"], "fields": note["fields"], "deckName": state.get("deck", "Default")}
            infos.append(info | self.cards.get(card, {}))
        return infos

    def getReviewsOfCards(self, cards: list[int]) -> dict[str, list[dict[str, Any]]]:
        return {str(c): self.reviews[str(c)] for c in cards if str(c) in self.reviews}

    def sync(self) -> None:
        return None

    def exportPackage(self, deck: str, path: str, includeSched: bool = False) -> bool:
        if self._spelled(deck) not in self.decks:
            return False
        Path(path).write_bytes(b"a package of " + deck.encode())
        self.exported.append((deck, path, includeSched))
        return True

    def importPackage(self, path: str) -> bool:
        """What Anki 26.11 does with a package, as far as the plugin relies on it: a note type comes along if none
        has its id, a note with a known guid gets the package's fields and tags if the package's note is newer, and
        keeps its deck and its reviews, a new one goes into the deck the package names. A note whose note type has
        other fields here is left out."""
        self.imported.append(path)
        with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(path) as package:
            package.extract("collection.anki2", folder)
            names = json.loads(package.read("media"))
            for number, name in names.items():
                self.media[name] = package.read(number)
            db = sqlite3.connect(Path(folder) / "collection.anki2")
            models, decks = (json.loads(text) for text in db.execute("SELECT models, decks FROM col").fetchone())
            notes = db.execute("SELECT id, guid, mid, tags, flds, mod FROM notes ORDER BY id").fetchall()
            cards = db.execute("SELECT nid, did, ord FROM cards ORDER BY due").fetchall()
            db.close()
        here = {m["id"]: m for m in self.models}
        for model in models.values():
            if model["id"] not in here:
                taken = {m["name"] for m in self.models}
                model = {**model, "name": model["name"] + "+" * (model["name"] in taken)}
                self.models.append(model)
                self.css[model["name"]] = model["css"]
                here[model["id"]] = model
        by_guid = {note["guid"]: note for note in self.notes.values() if "guid" in note}
        for nid, guid, mid, tags, flds, mod in notes:
            model = here[mid]
            names = [f["name"] for f in sorted(model["flds"], key=lambda f: f["ord"])]
            if names != [f["name"] for f in sorted(models[str(mid)]["flds"], key=lambda f: f["ord"])]:
                continue  # Anki 26.11 imports it into a second note type, or asks for a full sync
            values = dict(zip(names, flds.split("\x1f"), strict=True))
            if known := by_guid.get(guid):
                if mod > known["mod"]:
                    for name, value in values.items():
                        known["fields"][name]["value"] = _nfc(value)
                    known["tags"], known["mod"] = tags.split(), mod
                continue
            self._added += 1
            new = self.clock * 1000 + self._added
            did = next(did for note, did, _ in cards if note == nid)
            deck = "Default" if did == 1 else decks[str(did)]["name"]
            self.decks.setdefault(deck, max(self.decks.values()) + 1)
            self.notes[new] = {
                "noteId": new,
                "guid": guid,
                "modelName": model["name"],
                "deck": deck,
                "tags": tags.split(),
                "fields": {name: {"value": _nfc(value), "order": i} for i, (name, value) in enumerate(values.items())},
                "mod": mod,
                "studied": False,
            }
            for ord_ in sorted(ord_ for note, _, ord_ in cards if note == nid)[1:]:
                self.more_cards[new * 100 + ord_] = {"note": new, "deck": deck, "studied": False}
        return True

    def _validate(self, note: dict[str, Any]) -> None:
        model = next((m for m in self.models if m["name"] == note["modelName"]), None)
        if model is None:
            raise ValueError(f"model was not found: {note['modelName']}")
        if self._spelled(note["deckName"]) not in self.decks:
            raise ValueError(f"deck was not found: {note['deckName']}")
        if self._spelled(note["deckName"]) in self.filtered:
            raise ValueError("Cannot add a note to a filtered deck.")
        first = model["flds"][0]["name"]
        value = note["fields"].get(first, "")
        if not _bare(value):
            raise ValueError("cannot create note because it is empty")
        if model["type"] == 1 and "{{c" not in value:
            raise ValueError("cannot create note for unknown reason")
        if not note.get("options", {}).get("allowDuplicate"):
            for other in self.notes.values():
                same_type = other["modelName"] == note["modelName"]
                if same_type and _bare(other["fields"][first]["value"]) == _bare(value):
                    raise ValueError("cannot create note because it is a duplicate")


def _bare(value: str) -> str:
    """What Anki compares to find duplicates: the text without its markup, but with the names of the pictures."""
    return re.sub(r"<[^>]*>", "", re.sub(r'<img[^>]*src="([^"]*)"[^>]*>', r" \1 ", _nfc(value))).strip()


def _nfc(value: str) -> str:
    """Anki stores fields in this form of Unicode and without control characters."""
    return unicodedata.normalize("NFC", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value))
