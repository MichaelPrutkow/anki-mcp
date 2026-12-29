import asyncio
import json
from typing import Any

import httpx
import pytest

from anki_mcp import anki as anki_module
from anki_mcp import numbering
from anki_mcp.anki import (
    AnkiClient,
    AnkiError,
    NoteType,
    canonical_deck,
    deck_query,
    is_local,
    search_term,
    similar_decks,
)

pytestmark = pytest.mark.anyio


def answering(seen: list[dict[str, Any]], error: str | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json={"result": 6, "error": error})

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(
    ("error", "told"),
    [
        ("valid api key must be provided", "clear apiKey"),
        ("collection is not available", "choose their profile"),
        ("Collection lifecycle operation is active.", "probably still syncing"),
        ("A collection operation is active.", "probably still syncing"),
        ("Anki has an active collection operation.", "probably still syncing"),
        ("An open editor did not save its note.", "close it"),
        ("Close the affected editor before this API write, even if its content is saved.", "close it"),
        ("Close editors before changing collection lifecycle.", "close it"),
        ("sync: auth not configured", "log in"),
    ],
)
async def test_what_ankiconnect_refuses_comes_with_the_way_out(error: str, told: str) -> None:
    async with httpx.AsyncClient(transport=answering([], error=error)) as http:
        with pytest.raises(AnkiError, match=told):
            await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames")


async def test_anki_on_another_computer_is_not_started(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("must not start a program")

    monkeypatch.setattr(anki_module.asyncio, "create_subprocess_exec", never)
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        with pytest.raises(AnkiError, match="does not answer at http://192.168.1.5:8765"):
            await AnkiClient(http, "http://192.168.1.5:8765").invoke("deckNames")


async def test_anki_is_started_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if not started:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"result": ["Default"], "error": None})

    async def start(program: str, **kwargs: Any) -> None:
        assert kwargs["stdout"] == anki_module.asyncio.subprocess.DEVNULL
        started.append(program)

    monkeypatch.setattr(anki_module.sys, "platform", "linux")
    monkeypatch.setattr(anki_module.shutil, "which", lambda name: "/usr/bin/anki")
    monkeypatch.setattr(anki_module.asyncio, "create_subprocess_exec", start)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        assert await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames") == ["Default"]
    assert started == ["/usr/bin/anki"]


async def test_anki_counts_as_started_only_with_a_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the profile chooser AnkiConnect answers, but nothing the tools need."""
    answers = iter([*[None] * 3, *["no collection"] * 2, *["ready"] * 2])
    waited: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        answer = next(answers)
        if answer is None:
            raise httpx.ConnectError("refused")
        if answer == "no collection" and json.loads(request.content)["action"] != "version":
            return httpx.Response(200, json={"result": None, "error": "collection is not available"})
        return httpx.Response(200, json={"result": ["Default"], "error": None})

    async def start(program: str, **kwargs: Any) -> None:
        pass

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(anki_module.sys, "platform", "linux")
    monkeypatch.setattr(anki_module.shutil, "which", lambda name: "/usr/bin/anki")
    monkeypatch.setattr(anki_module.asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(anki_module.asyncio, "sleep", sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        assert await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames") == ["Default"]
    assert waited == [0.2, 0.2, 0.2, 1, 1]


async def test_a_busy_anki_is_not_started_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """AnkiConnect refuses connections while more than five requests wait, those of other Claude sessions too."""
    waiting, most, refused = 0, 0, 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal waiting, most, refused
        if refused < 2:
            refused += 1
            raise httpx.ConnectError("refused")
        waiting += 1
        most = max(most, waiting)
        await asyncio.sleep(0.01)
        waiting -= 1
        return httpx.Response(200, json={"result": ["Default"], "error": None})

    async def start(*_: Any, **kwargs: Any) -> None:
        raise AssertionError("Anki is running")

    monkeypatch.setattr(anki_module.asyncio, "create_subprocess_exec", start)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = AnkiClient(http, "http://127.0.0.1:8765")
        assert await asyncio.gather(*(client.invoke("deckNames") for _ in range(10))) == [["Default"]] * 10
    assert (refused, most) == (2, 3)


async def test_a_closed_collection_explains_the_fix() -> None:
    async with httpx.AsyncClient(transport=answering([], error="collection is not available")) as http:
        with pytest.raises(AnkiError, match="choose their profile"):
            await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames")


async def test_note_types_load_right_after_the_computer_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        models = [{"name": "Basic", "type": 0, "flds": [{"name": "Front", "ord": 0}, {"name": "Back", "ord": 1}]}]
        result = ["Basic"] if body["action"] == "modelNames" else models
        return httpx.Response(200, json={"result": result, "error": None})

    monkeypatch.setattr(anki_module.time, "monotonic", lambda: 12.0)  # twelve seconds since boot, like a CI runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        note_types = anki_module.NoteTypes(AnkiClient(http, "http://127.0.0.1:8765"))
        # next to them the plugin's own note types, which draft_commit brings along
        assert [nt.name for nt in await note_types.all() if nt.in_anki] == ["Basic"]


async def test_a_new_note_type_is_found_and_a_slip_loads_them_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    names, loaded, now = ["Basic"], [], [100.0]

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["action"] == "modelNames":
            loaded.append(now[0])
            return httpx.Response(200, json={"result": names, "error": None})
        models = [{"name": name, "type": 0, "flds": [{"name": "Front", "ord": 0}]} for name in names]
        return httpx.Response(200, json={"result": models, "error": None})

    monkeypatch.setattr(anki_module.time, "monotonic", lambda: now[0])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        note_types = anki_module.NoteTypes(AnkiClient(http, "http://127.0.0.1:8765"))
        for _ in range(3):  # the same slip on several cards
            with pytest.raises(AnkiError, match="'Vokabel' does not exist. Available: Basic"):
                await note_types.get("Vokabel")
        assert loaded == [100]
        names.append("Vokabel")
        now[0] += 3
        assert (await note_types.get("Vokabel")).name == "Vokabel" and loaded == [100, 103]


async def test_anki_has_time_to_say_what_it_waits_for() -> None:
    waits: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        waits.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={"result": [], "error": None})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = AnkiClient(http, "http://127.0.0.1:8765")
        await client.invoke("deckNames")
        await client.multi([])
    assert min(waits) > 30  # seconds until AnkiConnect gives up on a busy collection


async def test_another_program_at_that_address_is_explained() -> None:
    page = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>It works!</html>"))
    async with httpx.AsyncClient(transport=page) as http:
        with pytest.raises(AnkiError, match="is not JSON. Is AnkiConnect running there"):
            await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames")


async def test_a_connection_that_breaks_off_is_explained() -> None:
    def hang_up(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(hang_up)) as http:
        with pytest.raises(AnkiError, match="connection to Anki broke off"):
            await AnkiClient(http, "http://127.0.0.1:8765").invoke("deckNames")


def test_deck_names_as_anki_reads_them() -> None:
    decks = ["Math", "Math::Analysis", "TUM::GDB"]
    assert canonical_deck("math::analysis", decks) == "Math::Analysis"
    assert canonical_deck(" MATH::Neu::Unter ", decks) == "Math::Neu::Unter"
    assert canonical_deck("Physik", decks) == "Physik"
    assert canonical_deck("Math :: Neu\t", decks) == "Math::Neu"  # Anki trims every part
    assert canonical_deck("math::", decks) == "Math"
    assert canonical_deck("A\u0308pfel", decks) == "\u00c4pfel"  # "Ä" as "A" and two dots
    assert canonical_deck(" :: ", decks) == ""
    assert similar_decks("math", decks) == ["Math"]
    assert similar_decks("3 Semester::gdb", decks) == ["TUM::GDB"]
    # Anki takes "STRASSE" for "Straße". A no-break space, as a copied name may have it, looks like any other.
    odd = ["Straße", "Teil\u00a01", "Teil 2", "Teil\u00a02"]
    names = ("STRASSE::x", "teil 1", "Teil 2", "Teil\u00a02")
    assert [canonical_deck(name, odd) for name in names] == ["Straße::x", "Teil\u00a01", "Teil 2", "Teil\u00a02"]
    assert deck_query("Teil\u00a01") == '"deck:Teil_1"'  # no search finds the space itself


def test_names_in_a_search_mean_themselves() -> None:
    assert search_term("note", 'Basic_1 "neu"*') == '"note:Basic\\_1 \\"neu\\"\\*"'


def test_which_urls_are_this_computer() -> None:
    here = ("http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", "http://anki.localhost:8765")
    elsewhere = ("http://192.168.1.5:8765", "https://example.com", "http://localhost.example.com:8765", "nonsense")
    assert all(is_local(url) for url in here)
    assert not any(is_local(url) for url in elsewhere)


def test_the_number_goes_into_a_field_the_front_shows() -> None:
    # Image Occlusion Enhanced: the first field is an id the card never shows.
    fields = [{"name": name, "ord": i} for i, name in enumerate(["ID (hidden)", "Header", "Image", "Remarks"])]
    front = "{{#Header}}<div>{{Header}}</div>{{/Header}}{{Image}}"
    back = "{{FrontSide}}{{Remarks}}"
    enhanced = NoteType.from_anki(
        {"name": "IOE", "type": 0, "flds": fields, "tmpls": [{"ord": 0, "qfmt": front, "afmt": back}]}
    )
    assert enhanced.front == ("Header", "Image")
    assert numbering._field_for(enhanced, {}) == "Header"
    without_templates = NoteType.from_anki({"name": "Basic", "type": 0, "flds": fields[1:]})
    assert numbering._field_for(without_templates, {}) == "Header"
    only_ids = NoteType.from_anki({"name": "IOE", "type": 0, "flds": fields})
    assert numbering._field_for(only_ids, {}) is None


def test_the_fields_of_image_occlusion_are_known_by_their_role() -> None:
    names = [("Header", 2), ("Occlusion", 0), ("Image", 1)]  # put into another order by the user
    fields = [{"name": name, "ord": i, "tag": role} for i, (name, role) in enumerate(names)]
    nt = NoteType.from_anki({"name": "IO", "type": 1, "originalStockKind": 6, "flds": fields})
    assert nt.io_fields == {"header": "Header", "occlusion": "Occlusion", "image": "Image"}
