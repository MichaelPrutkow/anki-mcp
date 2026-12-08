"""An in-memory AnkiConnect with just enough of the API for the plugin's tools."""

import base64
import json
import re
import unicodedata
from typing import Any

import httpx

MODELS = [
    {"name": "Basic", "type": 0, "flds": [{"name": "Front", "ord": 0}, {"name": "Back", "ord": 1}]},
    {"name": "Cloze", "type": 1, "flds": [{"name": "Text", "ord": 0}, {"name": "Back Extra", "ord": 1}]},
    {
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
        self.decks = {"Default": 1, "Math": 2, "Math::Analysis": 3}
        self.notes: dict[int, dict[str, Any]] = {}
        self.media: dict[str, bytes] = {}
        self.css = {m["name"]: ".card { font-size: 20px; }" for m in MODELS}
        self.weak_cards: list[int] = []  # what findCards returns for the weak-card search of stats
        self.clearest_cards: list[int] = []  # ... and for the search of cards failed lately, leeches and red flags
        self.cards: dict[int, dict[str, Any]] = {}  # what cardsInfo says about a card, on top of its defaults
        self.reviews: dict[str, list[dict[str, Any]]] = {}  # card id -> review log
        self.open_in_editor: set[int] = set()  # notes whose fields Anki does not save: open in its editor
        self.times_out_once: str | None = None  # this action is carried out, but its answer never arrives
        self.clock = 1_760_000_000  # seconds; note ids are the time a note was added, in milliseconds
        self._added = 0

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            answer = self.call(body)
            if body["action"] == self.times_out_once:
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
        except (ValueError, KeyError, OSError) as exc:  # AnkiConnect reports failures as an error string
            return {"result": None, "error": str(exc)}

    def add_user_note(self, front: str, back: str) -> int:
        """A note the user wrote, without the plugin's tag."""
        return self.addNote({"deckName": "Math", "modelName": "Basic", "fields": {"Front": front, "Back": back}})

    # --- actions ---

    def version(self) -> int:
        return 6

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
        """Anki ignores case in deck names: 'math::New' is 'Math::New' if 'Math' exists."""
        by_lower = {name.lower(): name for name in self.decks}
        parts = deck.split("::")
        for end in range(len(parts), 0, -1):
            if known := by_lower.get("::".join(parts[:end]).lower()):
                return "::".join([known, *parts[end:]])
        return deck

    def getDeckStats(self, decks: list[str]) -> dict[str, Any]:
        out = {}
        for name in decks:
            total = sum(1 for n in self.notes.values() if n["deck"] == name)
            out[str(self.decks[name])] = {
                "total_in_deck": total,
                "new_count": total,
                "learn_count": 0,
                "review_count": 0,
            }
        return out

    def modelNames(self) -> list[str]:
        return [m["name"] for m in MODELS]

    def findModelsByName(self, modelNames: list[str]) -> list[dict[str, Any]]:
        return [m for m in MODELS if m["name"] in modelNames]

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
        model = next(m for m in MODELS if m["name"] == note["modelName"])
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
        return nid

    def notesInfo(self, notes: list[int]) -> list[dict[str, Any]]:
        # Every note has one card, with the note's id as card id.
        return [json.loads(json.dumps({**self.notes[n], "cards": [n]})) if n in self.notes else {} for n in notes]

    def updateNoteFields(self, note: dict[str, Any]) -> None:
        stored = self.notes[note["id"]]
        if note["id"] in self.open_in_editor:
            return
        for name, value in note["fields"].items():
            stored["fields"][name]["value"] = _nfc(value)
        stored["mod"] = self.clock

    def deleteNotes(self, notes: list[int]) -> None:
        for n in notes:
            self.notes.pop(n, None)

    def findNotes(self, query: str) -> list[int]:
        """Terms are ANDed: deck:, note:, tag:, nid:, -is:new, and anything else is text in a field."""
        terms = [quoted or bare for quoted, bare in re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', query)]
        return [nid for nid, note in self.notes.items() if all(self._matches(nid, note, term) for term in terms)]

    def addTags(self, notes: list[int], tags: str) -> None:
        for nid in notes:
            have = {tag.lower() for tag in self.notes[nid]["tags"]}
            self.notes[nid]["tags"] += [tag for tag in tags.split() if tag.lower() not in have]

    def removeTags(self, notes: list[int], tags: str) -> None:
        gone = {tag.lower() for tag in tags.split()}
        for nid in notes:
            self.notes[nid]["tags"] = [tag for tag in self.notes[nid]["tags"] if tag.lower() not in gone]

    def changeDeck(self, cards: list[int], deck: str) -> None:
        self.createDeck(deck)
        for card in cards:
            self.notes[card]["deck"] = self._spelled(deck)

    def areSuspended(self, cards: list[int]) -> list[bool | None]:
        return [self.notes[card].get("suspended", False) if card in self.notes else None for card in cards]

    def suspend(self, cards: list[int]) -> bool:
        for card in cards:
            self.notes[card]["suspended"] = True
        return True

    def unsuspend(self, cards: list[int]) -> bool:
        for card in cards:
            self.notes[card]["suspended"] = False
        return True

    def getDecks(self, cards: list[int]) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for card in cards:
            out.setdefault(self.notes[card]["deck"], []).append(card)
        return out

    def _matches(self, nid: int, note: dict[str, Any], term: str) -> bool:
        key, colon, value = re.sub(r"\\(.)", r"\1", term).partition(":")
        if key == "deck" and colon:
            return value == "*" or note["deck"] == value or note["deck"].startswith(value + "::")
        if key == "note" and colon:
            return note["modelName"] == value
        if key == "tag" and colon:
            return value in note["tags"]
        if key == "nid" and colon:
            return str(nid) in value.split(",")
        if term == "-is:new":
            return note["studied"]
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

    def getMediaFilesNames(self, pattern: str = "*") -> list[str]:
        return list(self.media)

    def retrieveMediaFile(self, filename: str) -> str | bool:
        return base64.b64encode(self.media[filename]).decode() if filename in self.media else False

    def findCards(self, query: str) -> list[int]:
        if "prop:lapses>=3" in query:
            return list(self.weak_cards)
        if "-is:new -is:suspended (rated:" in query:
            return list(self.clearest_cards)
        return []

    def cardsInfo(self, cards: list[int]) -> list[dict[str, Any]]:
        fields = {"Front": {"value": "Frage", "order": 0}, "Back": {"value": "Antwort", "order": 1}}
        return [
            {
                "cardId": c,
                "note": c,
                "deckName": self.notes[c]["deck"] if c in self.notes else "Default",
                "ord": 0,
                "lapses": 1,
                "flags": 0,
                "modelName": self.notes[c]["modelName"] if c in self.notes else "Basic",
                "fields": self.notes[c]["fields"] if c in self.notes else fields,
                **self.cards.get(c, {}),
            }
            for c in cards
        ]

    def getReviewsOfCards(self, cards: list[int]) -> dict[str, list[dict[str, Any]]]:
        return {str(c): self.reviews[str(c)] for c in cards if str(c) in self.reviews}

    def sync(self) -> None:
        return None

    def _validate(self, note: dict[str, Any]) -> None:
        model = next((m for m in MODELS if m["name"] == note["modelName"]), None)
        if model is None:
            raise ValueError("model was not found")
        if self._spelled(note["deckName"]) not in self.decks:
            raise ValueError(f"deck was not found: {note['deckName']}")
        first = model["flds"][0]["name"]
        value = note["fields"].get(first, "")
        if not value.strip():
            raise ValueError("cannot create note because it is empty")
        if model["type"] == 1 and "{{c" not in value:
            raise ValueError("cannot create note for unknown reason")
        if not note.get("options", {}).get("allowDuplicate"):
            for other in self.notes.values():
                if other["modelName"] == note["modelName"] and other["fields"][first]["value"] == value:
                    raise ValueError("cannot create note because it is a duplicate")


def _nfc(value: str) -> str:
    """Anki stores fields in this form of Unicode."""
    return unicodedata.normalize("NFC", value)
