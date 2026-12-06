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


class AnkiClient:
    def __init__(self, http: httpx.AsyncClient, url: str):
        self._http = http
        self._url = url
        self._launch_lock = asyncio.Lock()

    async def invoke(self, action: str, *, timeout: float = 30.0, **params: Any) -> Any:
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
        try:
            return await self._send(payload, timeout)
        except httpx.ConnectError:
            await self._ensure_running()
        try:
            return await self._send(payload, timeout)
        except httpx.ConnectError:
            raise AnkiError(f"AnkiConnect at {self._url} answered and then went away. Is Anki still open?") from None

    async def _send(self, payload: dict[str, Any], timeout: float) -> Any:
        try:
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
            if await self._is_up():
                return
            not_running = (
                f"AnkiConnect does not answer at {self._url}. Ask the user to start Anki and to check that the "
                "AnkiConnect add-on is installed."
            )
            if not is_local(self._url):
                raise AnkiError(not_running)  # Anki runs on another computer, which this one cannot start
            if sys.platform == "darwin":
                process = await asyncio.create_subprocess_exec("open", "-ga", "Anki")
                if await process.wait() != 0:
                    raise AnkiError("Anki is not installed, or macOS could not start it. Ask the user to start it.")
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
                raise AnkiError(not_running)
            for _ in range(LAUNCH_WAIT_SECONDS):
                await asyncio.sleep(1)
                if await self._is_up():
                    return
            raise AnkiError(
                "Anki was started, but AnkiConnect does not answer. Either a window is waiting in Anki "
                "(for example the profile chooser) or the AnkiConnect add-on is not installed."
            )

    async def _is_up(self) -> bool:
        try:
            await self._send({"action": "version", "version": API_VERSION}, timeout=2.0)
            return True
        except (httpx.HTTPError, AnkiError):
            return False


def similar_decks(name: str, decks: Iterable[str]) -> list[str]:
    """Existing decks a missing deck name probably means: the same last part ('3 Semester::GDB' -> 'GDB'),
    or a close spelling."""
    want = name.strip().strip(":").lower()
    leaf = want.rsplit("::", 1)[-1]
    by_lower = {d.lower(): d for d in decks}
    same_leaf = sorted((d for low, d in by_lower.items() if low.rsplit("::", 1)[-1] == leaf), key=len)
    if same_leaf:
        return same_leaf[:3]
    return [by_lower[d] for d in difflib.get_close_matches(want, list(by_lower), n=3, cutoff=0.75)]


def canonical_deck(name: str, decks: Iterable[str]) -> str:
    """The name as Anki will read it. Anki ignores case in deck names: 'math::New' goes into 'Math' if that
    exists. So the longest part of the path that exists is spelled the way the collection spells it."""
    by_lower = {d.lower(): d for d in decks}
    parts = name.strip().split("::")
    for end in range(len(parts), 0, -1):
        known = by_lower.get("::".join(parts[:end]).lower())
        if known:
            return "::".join([known, *parts[end:]])
    return name.strip()


def deck_query(name: str) -> str:
    """Anki search for a deck and its subdecks. Quoted and escaped, so spaces, '_' and '*' mean themselves."""
    for char in ("\\", '"', "*", "_"):
        name = name.replace(char, "\\" + char)
    return f'"deck:{name}"'


def _unwrap(action: str, body: Any) -> Any:
    if not isinstance(body, dict) or "result" not in body or "error" not in body:
        raise AnkiError(f"{action}: unexpected response from AnkiConnect")
    if body["error"] is not None:
        if "api key" in str(body["error"]).lower():
            raise AnkiError(
                f"{action}: AnkiConnect is set up to require an API key, which this plugin does not use. Ask the user "
                "to clear apiKey in Anki under Tools > Add-ons > AnkiConnect > Config and restart Anki."
            )
        raise AnkiError(f"{action}: {body['error']}")
    return body["result"]


Kind = Literal["basic", "cloze", "io"]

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
            return cls(model["name"], "io", names, io_fields, front)
        return cls(model["name"], "cloze" if model.get("type") == 1 else "basic", names, front=front)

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
    """The collection's note types, cached for five minutes."""

    def __init__(self, anki: AnkiClient):
        self._anki = anki
        self._cache: dict[str, NoteType] = {}
        # None until the first load. Not 0.0: time.monotonic() counts from boot, so in the first five minutes after
        # starting the computer a cache "loaded at 0.0" would look fresh and never load.
        self._loaded_at: float | None = None

    def _stale(self) -> bool:
        return self._loaded_at is None or time.monotonic() - self._loaded_at > 300

    async def all(self) -> list[NoteType]:
        if self._stale():
            await self._reload()
        return list(self._cache.values())

    async def get(self, name: str) -> NoteType:
        if name not in self._cache or self._stale():
            await self._reload()
        if name not in self._cache:
            raise AnkiError(f"Note type '{name}' does not exist. Available: {', '.join(sorted(self._cache))}")
        return self._cache[name]

    async def _reload(self) -> None:
        names = await self._anki.invoke("modelNames")
        models = await self._anki.invoke("findModelsByName", modelNames=names)
        self._cache = {m["name"]: NoteType.from_anki(m) for m in models}
        self._loaded_at = time.monotonic()
