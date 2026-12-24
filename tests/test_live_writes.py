"""The writing tools against the real AnkiConnect, in a deck of their own.

    ANKI_LIVE=write uv run pytest tests/test_live_writes.py -v

Anki must be open. Every test makes a top-level deck with a random name, works only in it and deletes it at the
end, with its notes and pictures. Then it compares the rest of the collection with what was there before: decks,
note types with their styling, every note and where every card is. Drafts, journal, counters and pictures go to a
temporary folder. Nothing is synced or styled.

What stays behind: the tags of the deleted notes in Anki's tag list, until "Check Database" clears unused tags.
"""

import hashlib
import json
import os
import re
import secrets
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp import types
from mcp.client import Client
from PIL import Image, ImageDraw

from anki_mcp import collection, drafts, images, numbering, stats, undo, youtube  # noqa: F401  importing registers the tools
from anki_mcp.server import mcp

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(os.environ.get("ANKI_LIVE") != "write", reason="set ANKI_LIVE=write with Anki open"),
]

URL = os.environ.get("ANKI_CONNECT_URL", "http://127.0.0.1:8765")
TAG = "anki-mcp-live-test"


class Flaky(httpx.AsyncBaseTransport):
    """Passes everything on to Anki. Armed, it lets the next request that adds notes through and then loses the
    answer, like an Anki that was too slow."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.lose_added_notes = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        if self.lose_added_notes and b'"addNote"' in request.content:
            self.lose_added_notes = False
            await response.aread()
            await response.aclose()
            raise httpx.ReadTimeout("no answer in time", request=request)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class Sandbox:
    """A deck of its own in the real collection, and a direct line to AnkiConnect to look at the result."""

    def __init__(self, http: httpx.AsyncClient, flaky: Flaky, folder: Path) -> None:
        self.token = "zq" + secrets.token_hex(5)  # in every first field and file name: nothing else matches it
        self.deck = f"ZZ anki-mcp live test {self.token}"
        self.flaky = flaky
        self.folder = folder
        self._http = http

    async def anki(self, action: str, **params: Any) -> Any:
        response = await self._http.post(URL, json={"action": action, "version": 6, "params": params})
        answer = response.json()
        assert answer["error"] is None, f"{action}: {answer['error']}"
        return answer["result"]

    async def notes(self, query: str = "") -> list[dict[str, Any]]:
        """The notes of the deck, oldest first."""
        ids = sorted(await self.anki("findNotes", query=f'"deck:{self.deck}" {query}'))
        return await self.anki("notesInfo", notes=ids) if ids else []

    async def decks_of(self, note: dict[str, Any]) -> list[str]:
        return sorted(await self.anki("getDecks", cards=note["cards"]))

    async def fingerprint(self) -> dict[str, Any]:
        """Everything outside the deck that a tool could have changed."""
        decks = await self.anki("deckNamesAndIds")
        models = sorted(await self.anki("modelNames"))
        styling = [await self.anki("modelStyling", modelName=name) for name in models]
        ids = sorted(await self.anki("findNotes", query="deck:*"))
        digest = hashlib.sha256()
        for start in range(0, len(ids), 500):
            for info in await self.anki("notesInfo", notes=ids[start : start + 500]):
                fields = {name: field["value"] for name, field in info["fields"].items()}
                note = [info["noteId"], info["modelName"], info["mod"], sorted(info["tags"]), fields]
                digest.update(json.dumps(note, sort_keys=True).encode())
        cards = sorted(await self.anki("findCards", query="deck:*"))
        where = await self.anki("getDecks", cards=cards) if cards else {}
        suspended = await self.anki("areSuspended", cards=cards) if cards else []
        return {
            "decks": decks,
            "note types": dict(zip(models, styling, strict=True)),
            "notes": (len(ids), digest.hexdigest()),
            "cards": {deck: sorted(of) for deck, of in where.items()},
            "suspended": [card for card, is_suspended in zip(cards, suspended, strict=True) if is_suspended],
        }

    async def clean_up(self) -> None:
        if self.deck in await self.anki("deckNames"):
            await self.anki("deleteDecks", decks=[self.deck], cardsToo=True)
        strays = await self.anki("findNotes", query=self.token)
        if strays:
            await self.anki("deleteNotes", notes=strays)
        for name in await self.anki("getMediaFilesNames", pattern=f"*{self.token}*"):
            await self.anki("deleteMediaFile", filename=name)

    def card(self, front: str, back: str = "b") -> dict[str, Any]:
        return {"fields": {"Front": f"{front} {self.token}", "Back": back}}

    def picture(self, name: str) -> Path:
        """A drawing on a see-through background."""
        image = Image.new("RGBA", (400, 240), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((40, 40, 180, 110), outline=(0, 0, 0, 255), width=4)
        draw.ellipse((230, 120, 360, 210), fill=(200, 30, 30, 255))
        path = self.folder / f"{name}.png"
        image.save(path)
        return path


class Dialog:
    """A client whose user says yes to every question."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    async def __call__(self, context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        self.messages.append(params.message)
        return types.ElicitResult(action="accept", content={"dont_ask_again": False})


@pytest.fixture
async def box(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncGenerator[Sandbox, None]:
    real_client, flaky = httpx.AsyncClient, Flaky()
    monkeypatch.setenv("HOME", str(tmp_path))  # drafts, journal, counters and pictures go to a temporary folder
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=flaky, **kwargs))
    async with real_client(timeout=60.0, trust_env=False, headers={"Connection": "close"}) as http:
        sandbox = Sandbox(http, flaky, tmp_path)
        before = await sandbox.fingerprint()
        tags = set(await sandbox.anki("getTags"))
        try:
            yield sandbox
        finally:
            await sandbox.clean_up()
        after = await sandbox.fingerprint()
        for part, was in before.items():
            assert after[part] == was, f"the test changed the {part} of the collection outside its deck"
        left = sorted(set(await sandbox.anki("getTags")) - tags)
        print(f"\nunused tags left in Anki's tag list: {left}")


@pytest.fixture
async def dialog() -> Dialog:
    return Dialog()


@pytest.fixture
async def client(box: Sandbox, dialog: Dialog) -> AsyncGenerator[Client, None]:
    async with Client(mcp, elicitation_callback=dialog) as c:
        yield c


async def call(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if c.type == "text")
    assert not result.is_error, text
    return text


async def fails(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if c.type == "text")
    assert result.is_error, text
    return text


def draft_id(text: str) -> str:
    match = re.search(r"d_[0-9a-f]{6}", text)
    assert match, text
    return match[0]


def batch_id(text: str) -> str:
    match = re.search(r'undo\("([0-9a-f]{8})"\)', text)
    assert match, text
    return match[1]


async def add(client: Client, box: Sandbox, *cards: dict[str, Any], **args: Any) -> str:
    text = await call(client, "draft_add", cards=list(cards), deck=box.deck, note_type="Basic", tags=[TAG], **args)
    return await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)


def value(note: dict[str, Any], field: str) -> str:
    return note["fields"][field]["value"]


async def test_cards_with_a_picture_reach_a_new_deck_and_undo_takes_them_out(
    client: Client, box: Sandbox, dialog: Dialog, tmp_path: Path
) -> None:
    staged = await call(client, "stage_image", source=str(box.picture("source")), name=f"live-{box.token}")
    name = re.search(r'<img src="([^"]+)"', staged)
    assert name, staged
    cards = [
        box.card("Zwei Zeilen?", "eins\nzwei"),
        box.card("Mit Bild und Formel \\(a < b\\)?", f"<img src='{name[1]}'>"),
        {"fields": {"Text": f"{box.token} ist {{{{c1::reflexiv}}}} und {{{{c2::symmetrisch}}}}"}, "note_type": "Cloze"},
    ]
    text = await call(client, "draft_add", cards=cards, deck=box.deck, note_type="Basic", tags=[TAG])
    assert f"New deck, created by draft_commit: {box.deck}" in text and "line breaks as <br>" in text, text
    assert box.deck not in await box.anki("deckNames")  # a draft changes nothing

    added = await call(client, "draft_commit", draft_id=draft_id(text))
    assert "Added 3 notes (4 cards) to Anki" in added and "is finished and was deleted" in added, added
    assert dialog.messages and dialog.messages[0].startswith("Add 3 cards from draft"), dialog.messages
    lines, picture, cloze = await box.notes()
    assert value(lines, "Back") == "eins<br>zwei"
    assert "\\(a &lt; b\\)" in value(picture, "Front")
    stored = re.search(r'src="([^"]+)"', value(picture, "Back"))
    assert stored and await box.anki("getMediaFilesNames", pattern=stored[1]) == [stored[1]], value(picture, "Back")
    assert cloze["modelName"] == "Cloze" and len(cloze["cards"]) == 2
    assert all({"mcp::created", TAG} <= set(note["tags"]) for note in (lines, picture, cloze))

    # Anki ignores case in deck names, so the deck that exists is meant, and a subdeck is new
    again = await call(client, "draft_add", cards=[box.card("Noch eine?")], deck=box.deck.upper(), note_type="Basic")
    assert f"deck {box.deck}" in again and "New deck" not in again, again
    await call(client, "draft_edit", draft_id=draft_id(again), edits=[{"card": 1, "remove": True}])

    found = await call(client, "search_notes", query=f'"deck:{box.deck}"')
    assert f"all in deck {box.deck}" in found and found.count("\n") == 3 and "| deck:" not in found, found
    assert "3 cards" not in await call(client, "overview", deck=box.deck)  # four: the cloze note has two
    assert f"{box.deck}: 4 cards" in await call(client, "overview", deck=box.deck)
    assert "Scope:" in await call(client, "stats", scope=f'"deck:{box.deck}"', days=30)

    target = tmp_path / "export.md"
    assert "Wrote 3 notes" in await call(client, "export_notes", query=f'"deck:{box.deck}"', path=str(target))
    exported = target.read_text(encoding="utf-8")
    assert "$a < b$" in exported and "**reflexiv**" in exported and "eins  \nzwei" in exported, exported

    assert "deleted 3 notes" in await call(client, "undo", batch_id=batch_id(added))
    assert await box.notes() == []


async def test_notes_are_changed_organized_and_deleted_and_undo_takes_it_back(
    client: Client, box: Sandbox, dialog: Dialog
) -> None:
    cloze = {"fields": {"Text": f"{box.token} ist {{{{c1::reflexiv}}}} und {{{{c2::symmetrisch}}}}"}}
    await add(client, box, box.card("Frage eins"), box.card("Frage zwei"), cloze | {"note_type": "Cloze"})
    first, second, third = (note["noteId"] for note in await box.notes())

    same = {"note_id": first, "fields": {"Back": "b"}}
    text = await call(client, "update_notes", updates=[same])
    assert f"Already had this content, left as they are: [{first}]" in text and "Batch id" not in text, text

    # "ä" as "a" and two dots: Anki stores it as one character, and that still counts as saved
    umlaut = await call(client, "update_notes", updates=[{"note_id": first, "fields": {"Back": "Jä\nnein"}}])
    assert "Updated 1 note" in umlaut and "Not updated" not in umlaut, umlaut
    assert value((await box.notes())[0], "Back") == "Jä<br>nein"
    shorter = {"note_id": third, "fields": {"Text": f"{box.token} ist {{{{c1::reflexiv}}}}"}}
    same = {"note_id": first, "fields": {"Back": "Ja\u0308\nnein"}}  # what is there now, spelled as it was sent
    text = await call(client, "update_notes", updates=[same, shorter])
    assert "Updated 1 note" in text and f"{third}: c2" in text and "Empty Cards" in text, text
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(umlaut))
    assert value((await box.notes())[0], "Back") == "b"

    organized = await call(
        client,
        "organize_notes",
        note_ids=[first, second],
        add_tags=[f"{TAG}::exam", f"{TAG}::very hard"],
        remove_tags=[TAG],
        deck=f"{box.deck.lower()}::Klausur",
        suspend=True,
    )
    assert f"moved 2 cards to {box.deck}::Klausur (a new deck)" in organized, organized
    assert "took off" in organized and "suspended 2 cards" in organized, organized
    one, two, three = await box.notes()
    for note in (one, two):
        assert await box.decks_of(note) == [f"{box.deck}::Klausur"]
        assert await box.anki("areSuspended", cards=note["cards"]) == [True]
        assert {tag for tag in note["tags"] if not tag.startswith("mcp::")} == {f"{TAG}::exam", f"{TAG}::very_hard"}
    assert await box.decks_of(three) == [box.deck] and TAG in three["tags"]
    assert "nothing changed" in await call(client, "organize_notes", note_ids=[first], add_tags=[f"{TAG}::very hard"])

    await call(client, "undo", batch_id=batch_id(organized))
    for note in (await box.notes())[:2]:
        assert await box.decks_of(note) == [box.deck]
        assert await box.anki("areSuspended", cards=note["cards"]) == [False]
        assert {tag for tag in note["tags"] if not tag.startswith("mcp::")} == {TAG}

    # A note the plugin did not make stands for one the user wrote
    own = await box.anki(
        "addNote",
        note={"deckName": box.deck, "modelName": "Basic", "fields": {"Front": f"Meine {box.token}", "Back": "alt"}},
    )
    assert "Written by the user" in await fails(client, "organize_notes", note_ids=[own], suspend=True)
    assert "Written by the user" in await fails(client, "delete_notes", note_ids=[own])
    change = [{"note_id": own, "fields": {"Back": "neu"}}]
    await fails(client, "update_notes", updates=change)
    asked = len(dialog.messages)
    forced = await call(client, "update_notes", updates=change, force=True)
    assert dialog.messages[asked].startswith("Change 1 note you wrote yourself?"), dialog.messages
    assert value((await box.notes())[-1], "Back") == "neu"
    assert "restored 1 note" in await call(client, "undo", batch_id=batch_id(forced))
    assert value((await box.notes())[-1], "Back") == "alt"

    # Each card of a deleted note comes back where it was
    [cloze_note] = await box.notes(f"nid:{third}")
    await box.anki("changeDeck", cards=cloze_note["cards"], deck=f"{box.deck}::Lücken")
    await box.anki("suspend", cards=cloze_note["cards"])
    deleted = await call(client, "delete_notes", note_ids=[second, third])
    assert "Deleted 2 notes" in deleted and dialog.messages[-1].startswith("Delete 2 notes from Anki?"), deleted
    assert len(await box.notes()) == 2
    undone = await call(client, "undo", batch_id=batch_id(deleted))
    assert "added 2 deleted notes back" in undone, undone
    [question] = await box.notes("zwei")
    assert value(question, "Front") == f"Frage zwei {box.token}" and {"mcp::created", TAG} <= set(question["tags"])
    assert await box.decks_of(question) == [box.deck]
    [cloze_note] = await box.notes("note:Cloze")
    assert await box.decks_of(cloze_note) == [f"{box.deck}::Lücken"]
    assert set(await box.anki("areSuspended", cards=cloze_note["cards"])) == {True}
    assert "already undone" in await fails(client, "undo", batch_id=batch_id(deleted))
    latest = await call(client, "undo")  # changes nothing
    assert f"{batch_id(deleted)} " in latest and "(undone)" in latest and len(await box.notes()) == 4, latest
    assert "is not a batch id" in await fails(client, "undo", batch_id="nid:1 or deck:*")


async def test_card_numbers_and_cards_added_while_anki_stops_answering(client: Client, box: Sandbox) -> None:
    await add(client, box, box.card("Frage eins"), box.card("Frage zwei"))
    numbered = await call(client, "number_cards", deck=box.deck.lower())
    assert f"Card numbers of '{box.deck}' are on: numbered 2 notes, highest is #2." in numbered, numbered
    first, second = await box.notes()
    assert value(first, "Front") == f"Frage eins {box.token}" + numbering.marker(1)
    assert value(second, "Front").endswith(numbering.marker(2))
    assert "#2" in await call(client, "search_notes", query=f'"deck:{box.deck}" ">#2<"')
    assert "card numbers up to #2" in await call(client, "overview", deck=box.deck)

    cloze = {"fields": {"Text": f"{box.token} ist {{{{c1::reflexiv}}}}"}, "note_type": "Cloze"}
    text = await call(client, "draft_add", cards=[box.card("Frage drei"), cloze], deck=box.deck, note_type="Basic")
    box.flaky.lose_added_notes = True  # the notes are added, but the answer does not arrive
    added = await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
    assert not box.flaky.lose_added_notes
    assert "Added 2 cards" in added and "is finished and was deleted" in added, added
    assert f"Card numbers: #1 is {box.deck} #3, #2 is {box.deck} #4" in added, added
    notes = await box.notes()
    assert [numbering.find(note) for note in notes] == [("Front", 1), ("Front", 2), ("Front", 3), ("Text", 4)]

    # A number stays through an edit, and what Claude reads does not show it as text
    changed = await call(client, "update_notes", updates=[{"note_id": first["noteId"], "fields": {"Front": "Neu?"}}])
    assert value((await box.notes())[0], "Front") == "Neu?" + numbering.marker(1)
    await call(client, "undo", batch_id=batch_id(changed))

    off = await call(client, "number_cards", deck=box.deck, remove=True)
    assert f"Card numbers of '{box.deck}' are off: removed from 4 notes." in off, off
    assert not any(numbering.find(note) for note in await box.notes())
    await call(client, "undo", batch_id=batch_id(off))
    assert [found[1] for note in await box.notes() if (found := numbering.find(note))] == [1, 2, 3, 4]

    assert "deleted 2 notes" in await call(client, "undo", batch_id=batch_id(added))
    after = await add(client, box, box.card("Frage fünf"))
    assert f"#1 is {box.deck} #5" in after, after  # the numbers of deleted notes do not come back


async def test_an_image_occlusion_note_hides_parts_of_a_picture(client: Client, box: Sandbox) -> None:
    if "Image Occlusion" not in await box.anki("modelNames"):
        pytest.skip("this collection has no Image Occlusion note type (Anki 23.10+)")
    staged = await call(client, "stage_image", source=str(box.picture("source")), name=f"masks-{box.token}")
    name = re.search(r'<img src="([^"]+)"', staged)
    assert name, staged
    masks = [{"region": [0.08, 0.14, 0.47, 0.48]}, {"region": [0.55, 0.48, 0.92, 0.9]}]
    result = await client.call_tool(
        "draft_add_occlusion",
        {"image": name[1], "masks": masks, "header": f"Was ist verdeckt? {box.token}", "deck": box.deck},
    )
    text = "\n".join(c.text for c in result.content if c.type == "text")
    assert not result.is_error, text
    assert any(c.type == "image" for c in result.content), "no picture of the masks"
    added = await call(client, "draft_commit", draft_id=draft_id(text), confirm=False)
    assert "Added 1 note (2 cards)" in added, added
    [note] = await box.notes()
    assert note["modelName"] == "Image Occlusion" and len(note["cards"]) == 2
    assert "{{c1::image-occlusion:rect" in value(note, "Occlusion") and "{{c2::" in value(note, "Occlusion")
    assert box.token in value(note, "Image")

    assert "numbered 1 note" in await call(client, "number_cards", deck=box.deck)
    [note] = await box.notes()
    assert value(note, "Header").endswith(numbering.marker(1))
    assert "deleted 1 note" in await call(client, "undo", batch_id=batch_id(added), force=True)
