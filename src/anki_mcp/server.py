from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
import tomllib
import zlib
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from mcp.server import MCPServer
from mcp.server.elicitation import render_elicitation_schema
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INTERNAL_ERROR,
    CallToolResult,
    ElicitRequest,
    ElicitRequestFormParams,
    InputRequiredResult,
    Tool,
    ToolAnnotations,
)
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from anki_mcp.anki import AnkiClient, NoteTypes
    from anki_mcp.collection import Journal
    from anki_mcp.drafts import DraftStore
    from anki_mcp.images import ImageStore
    from anki_mcp.look import Look
    from anki_mcp.numbering import Counters

INSTRUCTIONS = """\
Tools for the user's own Anki collection. They run on the user's computer and can only open files there.
New cards (follow the 'create-cards' skill): overview -> draft_add with cards_text (light Markdown, the server
builds the HTML) -> draft_preview draws them as on a phone -> the user gets these pictures, or with show=true the
page in their browser, and the cards are not typed into the chat again -> draft_edit until they approve ->
draft_commit. Nothing reaches Anki before draft_commit.
More than about 50 cards: card files with deck_check and deck_apply. Without Anki: deck_export writes an .apkg file.
Existing cards: search_notes (text=true shows a note in full, the way update_notes takes it as notes_text),
update_notes (keeps the review history), organize_notes (tags, decks, suspending), stats for the cards the user
struggles with. Every change to the collection returns a batch id that undo reverts.
Card numbers: if the user says "Biology 37", search_notes '"deck:Biology" ">#37<"'; a number from card files such
as "08-22" is found with 'ID:08-22'. The server adds and keeps these numbers itself, never write them into a field.
number_cards switches them on, only when the user asks.
"""

CREATED_TAG = "mcp::created"
BATCH_PREFIX = "mcp::batch::"

logging.getLogger("httpx").setLevel(logging.WARNING)


def _annotations(read_only: bool, destructive: bool, idempotent: bool, web: bool = False) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=web,
    )


READ_ONLY = _annotations(True, False, True)
# Drafts and images are files on the user's computer, so these tools are not read-only. The collection stays as it is.
DRAFT = _annotations(False, False, False)
DRAFT_WEB = _annotations(False, False, False, web=True)  # can also download an image
EXPORTS = _annotations(False, False, True)  # writes a file where the user says
ORGANIZES = _annotations(False, False, True)  # tags, decks and suspension: nothing is lost, undo reverts it
ADDS = _annotations(False, False, False)
OVERWRITES = _annotations(False, True, True)
STYLES = _annotations(False, False, True)  # adds CSS to note types, undo removes it
WEB_READ = _annotations(True, False, True, web=True)
SYNC = _annotations(False, False, True, web=True)


DEFAULT_ANKI_CONNECT_URL = "http://127.0.0.1:8765"
AnyFunction = Callable[..., Any]


@dataclass
class App:
    anki: AnkiClient
    note_types: NoteTypes
    drafts: DraftStore
    journal: Journal
    images: ImageStore
    numbering: Counters
    look: Look
    data: Path  # the plugin's own folder: drafts, the undo log, backups
    no_dialog: set[str] = field(default_factory=set)  # kinds of change the user said not to be asked about again
    asked: dict[str, float] = field(default_factory=dict)  # question -> when it went to the client
    undoing: asyncio.Lock = field(default_factory=asyncio.Lock)


Ctx = Context[App]


def app(ctx: Ctx) -> App:
    return ctx.request_context.lifespan_context


class Confirmation(BaseModel):
    dont_ask_again: bool = Field(default=False, title="Don't ask again in this session")


def _can_ask(ctx: Ctx) -> bool:
    caps = ctx.request_context.session.client_capabilities
    elicitation = caps.elicitation if caps else None
    # A bare "elicitation: {}" from clients before 2025-11-25 means form mode.
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


class _AskFirst(MCPError):
    """Ends the tool call: the user is asked in a dialog, and the call is made again with their answer."""

    def __init__(self, question: str, message: str):
        super().__init__(INTERNAL_ERROR, "confirmation dialog")
        self.question = question
        self.form = ElicitRequestFormParams(message=message, requested_schema=render_elicitation_schema(Confirmation))


BY_ITSELF = 1.0  # seconds: no person reads a dialog and answers it faster
# question -> the answer of a client before protocol 2026-07-28, during one tool call
_answers: ContextVar[dict[str, Any]] = ContextVar("answers")


async def confirm(ctx: Ctx, kind: str, message: str, about: str = "") -> None:
    """Ask the user in a dialog of their client before a change; raise ToolError unless they accept.

    The server cannot see the chat, so this is the one approval that does not depend on the model. Clients
    without form elicitation show no dialog, and neither does a kind the user ticked "don't ask again" for.
    Call it before the first change of a tool call: the call ends here and is made again with the user's answer, so
    everything before it runs twice and sees what changed while the dialog was open. The answer counts only for the
    same question: 'about' is what the user agrees to beyond the message, and if either has changed in the
    meantime they are asked again.
    """
    a = app(ctx)
    if kind in a.no_dialog or not _can_ask(ctx):
        return
    question = f"{kind}-{zlib.crc32((message + about).encode()):08x}"
    answer = {**(ctx.input_responses or {}), **_answers.get({})}.get(question)
    if answer is None:
        a.asked[question] = time.monotonic()
        raise _AskFirst(question, message)
    seconds = time.monotonic() - a.asked.pop(question, 0)
    if isinstance(answer, Exception):  # better nothing changes than a change nobody saw
        raise ToolError(f"The confirmation dialog could not be shown ({answer}). Nothing was changed.") from answer
    if getattr(answer, "action", None) != "accept":
        if seconds < BY_ITSELF:
            raise ToolError(
                "Nothing was changed: the user's app turned the confirmation dialog down by itself, without showing "
                "it. The Claude app does so in threads of a project, for example. Tell the user this, and that it "
                "works in a normal chat on their computer."
                + (" Or they tell you to add the cards directly." if kind == "commit" else "")
            )
        raise ToolError(
            "The user did not confirm in the dialog, so nothing was changed. Do not call this again unless the "
            "user asks for it."
        )
    if Confirmation.model_validate(getattr(answer, "content", None) or {}).dont_ask_again:
        a.no_dialog.add(kind)


@asynccontextmanager
async def lifespan(server: MCPServer) -> AsyncGenerator[App, None]:
    from anki_mcp.anki import AnkiClient, NoteTypes, is_local
    from anki_mcp.collection import Journal
    from anki_mcp.drafts import DraftStore
    from anki_mcp.files import data_folder
    from anki_mcp.images import ImageStore, pictures_folder
    from anki_mcp.look import Look
    from anki_mcp.numbering import Counters

    data_dir = data_folder()
    images = ImageStore(pictures_folder())
    images.tidy()
    url = os.environ.get("ANKI_CONNECT_URL") or DEFAULT_ANKI_CONNECT_URL
    if "://" not in url:
        url = f"http://{url}"
    # AnkiConnect closes a connection after its answer. Older versions do not say so, and a second request gets lost.
    headers = {"Connection": "close"}
    # A proxy from the environment must not get the requests to Anki on this computer: it could not reach it.
    async with httpx.AsyncClient(timeout=30.0, trust_env=not is_local(url), headers=headers) as http:
        anki = AnkiClient(http, url)
        yield App(
            anki=anki,
            note_types=NoteTypes(anki),
            drafts=DraftStore(data_dir / "drafts"),
            journal=Journal(data_dir / "journal.jsonl"),
            images=images,
            numbering=Counters(data_dir / "numbering.json"),
            look=Look(data_dir / "design.json"),
            data=data_dir,
        )


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace every $ref with the definition it points to and drop $defs, and the titles that only repeat names."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, list):
            return [resolve(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = resolve(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {**target, **{k: resolve(v) for k, v in node.items() if k != "$ref"}}
        # A parameter can be called "title" too: then the value is its schema, not a text.
        return {k: resolve(v) for k, v in node.items() if k != "$defs" and not (k == "title" and isinstance(v, str))}

    return resolve(schema)


class AnkiServer(MCPServer):
    async def list_tools(self) -> list[Tool]:
        # The Claude desktop app passes only "properties" and "required" of a tool schema on to chats,
        # so a $ref into "$defs" would point nowhere there.
        return [t.model_copy(update={"input_schema": inline_refs(t.input_schema)}) for t in await super().list_tools()]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[App, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        _answers.set({})
        while True:
            try:
                return await super().call_tool(name, arguments, context)
            except _AskFirst as ask:
                session = context.request_context.session if context else None
                if context is None or session is None or not session.can_send_request:
                    return InputRequiredResult(input_requests={ask.question: ElicitRequest(params=ask.form)})
                try:  # before protocol 2026-07-28 the server asks the client itself, then makes the call again
                    asked = session.elicit_form(ask.form.message, ask.form.requested_schema, context.request_id)
                    _answers.get()[ask.question] = await asked
                except Exception as e:  # noqa: BLE001  confirm() reports it
                    _answers.get()[ask.question] = e


def _version() -> str:
    try:
        return version("anki-mcp")
    except PackageNotFoundError:
        # Started from the source folder by server.py with Anki's Python, not installed by uv.
        with (Path(__file__).parents[2] / "pyproject.toml").open("rb") as f:
            return tomllib.load(f)["project"]["version"]


mcp = AnkiServer("anki", version=_version(), instructions=INSTRUCTIONS, lifespan=lifespan)


def tool(title: str, annotations: ToolAnnotations) -> Callable[[AnyFunction], AnyFunction]:
    """Register a tool that returns plain text (or text and images). Its docstring is its description."""

    def register(function: AnyFunction) -> AnyFunction:
        # Python 3.13 takes the indentation out of docstrings, older ones leave it in: Claude gets the same either way.
        description = inspect.cleandoc(function.__doc__ or "")
        return mcp.tool(title=title, description=description, annotations=annotations, structured_output=False)(
            function
        )

    return register
