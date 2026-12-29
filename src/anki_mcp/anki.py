import asyncio
import difflib
import re
import shutil
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from anki_mcp import design
from anki_mcp.text import nfc

API_VERSION = 6
LAUNCH_WAIT_SECONDS = 30


def is_local(url: str) -> bool:
    """Whether a URL points to this computer."""
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class AnkiError(ToolError):
    """Anything that went wrong talking to Anki. The message is shown to Claude."""


class AnkiTimeout(AnkiError):
    pass


class AnkiAway(AnkiError):
    """Anki does not run and cannot be started from here: a cloud session, or a computer without Anki."""


AWAY_SECONDS = 20  # how long the next calls give up at once, instead of each trying to start Anki again
WITHOUT_ANKI = (
    "Where there is no Anki (a cloud session, or only a phone at hand), cards can still be drafted and previewed, "
    "and deck_export writes them into an .apkg file."
)


class AnkiClient:
    def __init__(self, http: httpx.AsyncClient, url: str):
        self._http = http
        self._url = url
        self._launch_lock = asyncio.Lock()
        self._away: tuple[float, str] | None = None  # until when Anki counts as away, and why
        # AnkiConnect works on one request at a time and refuses a connection when more than five are waiting.
        self._turn = asyncio.Semaphore(3)

    @property
    def url(self) -> str:
        return self._url

    # AnkiConnect waits up to 30 seconds for a busy collection and then says what it waited for: listen longer than that.
    async def invoke(self, action: str, *, timeout: float = 40.0, **params: Any) -> Any:
        body = await self._request({"action": action, "version": API_VERSION, "params": params}, timeout)
        return _unwrap(action, body)

    async def multi(self, calls: list[tuple[str, dict[str, Any]]], *, timeout: float = 50.0) -> list[Any]:
        """Several actions in one request. Failed actions come back as AnkiError instead of raising."""
        actions = [{"action": a, "version": API_VERSION, "params": p} for a, p in calls]
        results = await self.invoke("multi", timeout=timeout, actions=actions)
        out: list[Any] = []
        for (action, _), item in zip(calls, results, strict=True):
            try:
                out.append(_unwrap(action, item))
            except AnkiError as exc:
                out.append(exc)
        return out

    async def _request(self, payload: dict[str, Any], timeout: float) -> Any:
        if self._away and time.monotonic() < self._away[0]:
            raise AnkiAway(self._away[1])
        for _ in range(3):  # refused: Anki is not running, or other Claude sessions keep it busy
            try:
                answer = await self._send(payload, timeout)
                self._away = None
                return answer
            except httpx.ConnectError:
                await asyncio.sleep(0.2)
        try:
            await self._ensure_running()
        except AnkiAway as away:
            self._away = (time.monotonic() + AWAY_SECONDS, str(away))
            raise
        try:
            return await self._send(payload, timeout)
        except httpx.ConnectError:
            raise AnkiError(f"AnkiConnect at {self._url} answered and then went away. Is Anki still open?") from None

    async def _send(self, payload: dict[str, Any], timeout: float) -> Any:
        try:
            async with self._turn:
                response = await self._http.post(self._url, json=payload, timeout=timeout)
        except httpx.TimeoutException:
            raise AnkiTimeout(
                "Anki did not answer in time. Usually a dialog window is open in Anki: ask the user to close it."
            ) from None
        except httpx.ConnectError:
            raise  # Anki is not running: _request starts it
        except httpx.HTTPError as exc:
            raise AnkiError(f"The connection to Anki broke off ({type(exc).__name__}). Is Anki still open?") from None
        try:
            return response.json()
        except ValueError:
            raise AnkiError(f"The answer from {self._url} is not JSON. Is AnkiConnect running there?") from None

    async def _ensure_running(self) -> None:
        async with self._launch_lock:
            if await self._is_ready():
                return
            not_running = (
                f"AnkiConnect does not answer at {self._url}. Ask the user to start Anki and to check that the "
                f"AnkiConnect add-on is installed. {WITHOUT_ANKI}"
            )
            if not is_local(self._url):
                raise AnkiAway(not_running)  # Anki runs on another computer, which this one cannot start
            if sys.platform == "darwin":
                process = await asyncio.create_subprocess_exec("open", "-ga", "Anki")
                if await process.wait() != 0:
                    raise AnkiAway(
                        f"Anki is not installed, or macOS could not start it. Ask the user to start it. {WITHOUT_ANKI}"
                    )
            elif sys.platform.startswith("linux") and (anki := shutil.which("anki")):
                # Anki keeps running after this server stops, and its output must not reach stdout (MCP's channel).
                await asyncio.create_subprocess_exec(
                    anki,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=True,
                )
            else:
                raise AnkiAway(not_running)
            deadline = time.monotonic() + LAUNCH_WAIT_SECONDS
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                if await self._is_ready():
                    return
            raise AnkiError(
                "Anki was started, but AnkiConnect does not reach a collection. Either a window is waiting in Anki "
                "(for example the profile chooser) or the AnkiConnect add-on is not installed."
            )

    async def _is_ready(self) -> bool:
        """Whether the collection is open. AnkiConnect answers "version" before that, at the profile chooser too."""
        try:
            _unwrap("", await self._send({"action": "deckNames", "version": API_VERSION}, timeout=2.0))
            return True
        except (httpx.HTTPError, AnkiError):
            return False


def folded(name: str) -> str:
    """A deck name for comparing. Anki ignores case ("STRASSE" is "Straße"), and nobody sees which kind of space a
    name has."""
    return " ".join(name.casefold().split())


def similar_decks(name: str, decks: Iterable[str]) -> list[str]:
    """Existing decks a missing deck name probably means: the same last part ('3 Semester::GDB' -> 'GDB'),
    or a close spelling."""
    want = folded(name).strip(": ")
    leaf = want.rsplit("::", 1)[-1]
    known = {folded(d): d for d in decks}
    same_leaf = sorted((d for key, d in known.items() if key.rsplit("::", 1)[-1] == leaf), key=len)
    if same_leaf:
        return same_leaf[:3]
    return [known[key] for key in difflib.get_close_matches(want, list(known), n=3, cutoff=0.75)]


_DECK_EDGE = re.compile(r"^[\s:]+|[\s:]+$")
_DECK_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def canonical_deck(name: str, decks: Iterable[str]) -> str:
    """The name as Anki will store it. Empty if it names no deck.

    Anki drops spaces around '::' and control characters. It ignores case: 'math::New' goes into 'Math' if that
    exists, so the longest part of the path that exists is spelled the way the collection spells it. An empty part
    ('Math::') is left out here; Anki would call it 'blank'.
    """
    known = {folded(d): d for d in decks} | {d: d for d in decks}
    cleaned = (_DECK_EDGE.sub("", _DECK_CONTROL.sub("", part)) for part in nfc(name).split("::"))
    parts = [part for part in cleaned if part]
    for end in range(len(parts), 0, -1):
        path = "::".join(parts[:end])
        if there := known.get(path) or known.get(folded(path)):
            return "::".join([there, *parts[end:]])
    return "::".join(parts)


def canonical_tag(tag: str) -> str:
    """The tag as Anki will store it. It cannot contain spaces, so "Kapitel 3" becomes "Kapitel_3". Empty parts
    ("Kapitel::") are left out; Anki would call them "blank"."""
    return "::".join(part for part in "_".join(nfc(tag).split()).split("::") if part.strip("_"))


_ODD_SPACE = re.compile(r"[^\S ]")


def search_term(key: str, value: str) -> str:
    """An Anki search like "deck:Math". Quoted and escaped, so spaces, '_' and '*' in the value mean themselves. A
    no-break space or its like, which no search finds, becomes "_", which stands for any character. Without a key
    it finds the value as text in any field."""
    for char in ("\\", '"', "*", "_"):
        value = value.replace(char, "\\" + char)
    return f'"{key + ":" if key else ""}{_ODD_SPACE.sub("_", value)}"'


def deck_query(name: str) -> str:
    """Anki search for a deck and its subdecks."""
    return search_term("deck", name)


_DECK_TERM = re.compile(r'(?<!-)"deck:((?:[^"\\]|\\.)*)"|(?<![-\w])deck:"((?:[^"\\]|\\.)*)"|(?<![-\w])deck:([^\s"()]+)')


async def no_match(anki: AnkiClient, what: str, query: str) -> str:
    """What to say when a search finds nothing. Anki refuses a search it cannot read, so mostly a name is not right."""
    answer = f"No {what} match '{query}'."
    decks = {folded(name): name for name in await anki.invoke("deckNames")}
    for quoted, half_quoted, bare in _DECK_TERM.findall(query):
        name = re.sub(r"\\(.)", r"\1", quoted or half_quoted or bare)
        known = decks.get(folded(name))
        if known and _ODD_SPACE.search(known) and deck_query(known) not in query:
            return f"{answer} The space in that deck's name is not a usual one: search for {deck_query(known)}."
        if known or name.lower() in ("current", "filtered") or "*" in name:
            continue
        similar = similar_decks(name, decks.values())
        similar += [deck for key, deck in decks.items() if folded(name) in key and deck not in similar]
        meant = f" Did you mean {' or '.join(deck_query(deck) for deck in similar[:3])}?" if similar else ""
        return f"{answer} There is no deck '{name}'.{meant}"
    return answer


_BUSY = "Anki is busy, probably still syncing. Wait a moment and call this again."
_IN_EDITOR = (
    "Anki refuses this while a window with an editor is open. Ask the user to close it (Browse, Add or Edit), then "
    "call this again."
)
# What AnkiConnect answers when the user or time has to help, and what to tell Claude.
_TELLING = {
    "api key": "AnkiConnect is set up to require an API key, which this plugin does not use. Ask the user to clear "
    "apiKey in Anki under Tools > Add-ons > AnkiConnect > Config and restart Anki.",
    "collection is not available": "Anki is running, but no collection is open. Ask the user to choose their profile "
    "in Anki's window, or to wait until Anki has finished starting, and then call this again.",
    "operation is active": _BUSY,
    "active collection operation": _BUSY,
    "editor did not save": _IN_EDITOR,
    "close the affected editor": _IN_EDITOR,
    "close editors": _IN_EDITOR,
    "auth not configured": "Anki is not logged in to AnkiWeb. Ask the user to click Sync in Anki's main window and to "
    "log in there.",
}


def _unwrap(action: str, body: Any) -> Any:
    if not isinstance(body, dict) or "result" not in body or "error" not in body:
        raise AnkiError(f"{action}: unexpected response from AnkiConnect")
    if body["error"] is None:
        return body["result"]
    error = str(body["error"])
    raise AnkiError(next((told for sign, told in _TELLING.items() if sign in error.lower()), f"{action}: {error}"))


Kind = Literal["basic", "cloze", "io"]
DESIGN_IDS = {nt.id: kind for kind, nt in design.NOTE_TYPES.items()}
STOCK_KINDS = {"basic": 1, "cloze": 5}  # originalStockKind of the note types Anki comes with

IO_STOCK_KIND = 6
IO_ROLES = {0: "occlusion", 1: "image", 2: "header", 3: "back_extra", 4: "comments"}


_SHOWN = re.compile(r"\{\{(?![#^/!])(?:[^{}:]+:)*([^{}:]+)\}\}")  # {{Front}}, {{cloze:Text}}, {{type:Back}}


def _front_fields(model: dict[str, Any], names: tuple[str, ...]) -> tuple[str, ...]:
    """The fields the front of the note type's first card shows, in field order."""
    templates = sorted(model.get("tmpls") or [], key=lambda t: t.get("ord") or 0)
    if not templates:
        return ()
    shown = {name.strip() for name in _SHOWN.findall(templates[0].get("qfmt") or "")}
    return tuple(name for name in names if name in shown)


@dataclass(frozen=True)
class NoteType:
    name: str
    kind: Kind
    fields: tuple[str, ...]
    io_fields: dict[str, str] | None = None  # role -> field name, only for Image Occlusion
    front: tuple[str, ...] = ()  # fields on the front of the first card; empty if the templates are unknown
    id: int = 0
    stock: int = 0  # which of Anki's own note types it began as: 1 Basic, 5 Cloze, 6 Image Occlusion
    in_anki: bool = True  # False for a note type of the plugin's card design that Anki does not have yet

    @classmethod
    def from_anki(cls, model: dict[str, Any]) -> "NoteType":
        flds = sorted(model["flds"], key=lambda f: f["ord"])
        names = tuple(f["name"] for f in flds)
        front = _front_fields(model, names)
        if model.get("originalStockKind") == IO_STOCK_KIND:
            io_fields = {}
            for f in flds:
                role = IO_ROLES.get(f["tag"] if f.get("tag") is not None else f["ord"])
                if role:
                    io_fields[role] = f["name"]
            return cls(model["name"], "io", names, io_fields, front, model.get("id") or 0, IO_STOCK_KIND)
        kind: Kind = "cloze" if model.get("type") == 1 else "basic"
        return cls(model["name"], kind, names, None, front, model.get("id") or 0, model.get("originalStockKind") or 0)

    @classmethod
    def of_design(cls, nt: design.Design) -> "NoteType":
        """A note type of the plugin's card design that Anki does not have yet, as it will be there."""
        front = (nt.fields[0], "Context", "ID")
        return cls(nt.name, "cloze" if nt.cloze else "basic", nt.fields, None, front, nt.id, in_anki=False)

    @property
    def designed(self) -> bool:
        """Whether it is one of the plugin's own, whatever the user called it since."""
        return self.id in DESIGN_IDS

    @property
    def written(self) -> tuple[str, ...]:
        """The fields a card's text fills. In the plugin's note types the number comes from 'id:' in the '##' line."""
        return tuple(name for name in self.fields if name != "ID") if self.designed else self.fields

    @property
    def label(self) -> str:
        return {"basic": "basic", "cloze": "cloze", "io": "image occlusion"}[self.kind]

    def normalize(self, fields: dict[str, str]) -> tuple[dict[str, str], list[str]]:
        """Map field names case-insensitively to the real ones. Returns (fields, unknown names)."""
        lookup = {name.lower(): name for name in self.fields}
        lookup.update(self.io_fields or {})
        normalized, unknown = {}, []
        for key, value in fields.items():
            real = lookup.get(key.strip().lower())
            if real is None:
                unknown.append(key)
            else:
                normalized[real] = value
        return normalized, unknown


class NoteTypes:
    """The collection's note types, cached for a moment: a tool call asks for them many times."""

    def __init__(self, anki: AnkiClient):
        self._anki = anki
        self.away = False  # Anki cannot be reached, so only the plugin's own note types are known
        self._cache: dict[str, NoteType] = {}
        # None until the first load. Not 0.0: time.monotonic() counts from boot, so right after the computer started
        # a cache "loaded at 0.0" would look fresh and never load.
        self._loaded_at: float | None = None

    def _older_than(self, seconds: float) -> bool:
        return self._loaded_at is None or time.monotonic() - self._loaded_at > seconds

    async def all(self, *, fresh: bool = False) -> list[NoteType]:
        if fresh or self._older_than(30):
            await self._reload()
        return list(self._cache.values())

    async def get(self, name: str) -> NoteType:
        # A name that is missing may be new in Anki, but fifty cards with the same slip must not load it fifty times.
        if self._older_than(30 if name in self._cache else 2):
            await self._reload()
        if name not in self._cache:
            raise AnkiError(f"Note type '{name}' does not exist. Available: {', '.join(sorted(self._cache))}")
        return self._cache[name]

    async def of(self, info: dict[str, Any]) -> NoteType:
        """The note type of a note (as notesInfo returns it), up to date even if its fields were just renamed."""
        nt = await self.get(info["modelName"])
        if set(nt.fields) != set(info["fields"]):
            await self._reload()
            nt = await self.get(info["modelName"])
        return nt

    async def _reload(self) -> None:
        try:
            names = await self._anki.invoke("modelNames")
            models = await self._anki.invoke("findModelsByName", modelNames=names)
            found, self.away = [NoteType.from_anki(m) for m in models], False
        except AnkiAway:  # cards can still be written for the plugin's own note types, and packed into a file
            found, self.away = [], True
        # Cards can be drafted for the plugin's note types before Anki has them: draft_commit puts them there.
        there = {nt.id for nt in found}
        coming = [NoteType.of_design(nt) for nt in design.NOTE_TYPES.values() if nt.id not in there]
        self._cache = {nt.name: nt for nt in [*coming, *found]}  # a note type of the user's with that name wins
        self._loaded_at = time.monotonic()

    def of_kind(self, kind: str, own: bool = False) -> NoteType | None:
        """The note type that '## basic' or '## cloze' stands for: the plugin's, or with own=True the one Anki came
        with. Reads what all() loaded. None if a note type of the user's has taken the plugin's name."""
        types = self._cache.values()
        if own and not self.away:
            theirs = [nt for nt in types if nt.in_anki and not nt.designed and nt.kind == kind]
            stock = [nt for nt in theirs if nt.stock == STOCK_KINDS[kind]]
            if stock or theirs:  # copies of Basic began as Basic too: the oldest is the original
                return min(stock or theirs, key=lambda nt: nt.id)
        return next((nt for nt in types if DESIGN_IDS.get(nt.id) == kind), None)
