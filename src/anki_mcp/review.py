"""The review view: the user goes through a draft card by card inside the chat (MCP Apps).

draft_review opens the view, review.html. The view fetches the cards and their images with tools only it can
call, so their content does not pass through Claude, and sends back what the user decided. The decisions are
kept on the draft: draft_commit adds the cards the user kept without asking them a second time.

The view can load no file, so everything it needs is in the one page it is served as: review_math.html, the
library that renders formulas, is put into review.html here.
"""

import base64
import io
import re
from pathlib import Path
from typing import Annotated, Any

from mcp.server.apps import APP_MIME_TYPE, client_supports_apps
from mcp.server.mcpserver import Image as McpImage
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import TextResource
from mcp.types import CallToolResult, TextContent
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from anki_mcp.anki import AnkiError, NoteType
from anki_mcp.drafts import NEXT_STEP, DraftCard, chosen, shown_text
from anki_mcp.images import ImageStore, downscale, flatten, jpeg_bytes, local_images, png_bytes
from anki_mcp.occlusion import draw_masks, parse_field
from anki_mcp.safe_html import sanitize
from anki_mcp.server import APP_ONLY, DRAFT, READ_ONLY, App, Ctx, app, mcp, shows_view, tool
from anki_mcp.text import strip_html

VIEW = "ui://anki-mcp/review.html"
VIEW_PX = 1000  # longest side of an image sent to the view
LOW_RES_PX = 300  # an image smaller than this is rarely sharp on a card
MAX_NOTE = 1000  # characters of a change the user asks for
MATH_SLOT = "<!-- review_math.html -->"  # where review.html gets the library that renders formulas


def _page() -> str:
    folder = Path(__file__).parent
    page, math = ((folder / name).read_text(encoding="utf-8") for name in ("review.html", "review_math.html"))
    return page.replace(MATH_SLOT, math, 1)


mcp.add_resource(
    TextResource(
        uri=VIEW,
        name="Draft review",
        description="Shows the cards of a draft one by one, to keep, discard or ask for a change.",
        mime_type=APP_MIME_TYPE,
        text=_page(),
        meta={"ui": {"prefersBorder": False}},  # the view draws its own
    )
)


# --- a card as the view shows it -----------------------------------------------------

_CLOZE_MARK = re.compile(r"\{\{c\d+::|\}\}")
_MATH = re.compile(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", re.DOTALL)


def _reveal_clozes(value: str) -> str:
    """Every cloze deletion as its answer in a <span class="cloze">, without its hint. As in Anki, a cloze
    ends at the next '}}' and its hint starts at the first '::'."""
    levels: list[list[str]] = [[]]
    opened: list[str] = []
    pos = 0
    for m in _CLOZE_MARK.finditer(value):
        levels[-1].append(value[pos : m.start()])
        pos = m.end()
        if m[0] != "}}":
            opened.append(m[0])
            levels.append([])
        elif opened:
            opened.pop()
            answer = "".join(levels.pop()).split("::", 1)[0]
            levels[-1].append(f'<span class="cloze">{answer}</span>')
        else:
            levels[-1].append(m[0])
    levels[-1].append(value[pos:])
    while opened:  # never closed: no cloze in Anki either, so it stays as it was written
        inner = "".join(levels.pop())
        levels[-1].append(opened.pop() + inner)
    return "".join(levels[0])


def _mark_math(value: str) -> str:
    """Formulas without their delimiters, in a <span class="tex">: the view renders their LaTeX."""

    def marked(m: re.Match[str]) -> str:
        return f'<span class="tex">{m[1]}</span>' if m[1] is not None else f'<span class="tex tex-block">{m[2]}</span>'

    return _MATH.sub(marked, value)


def field_html(value: str) -> str:
    """A field as HTML for the view: safe, cloze answers and formulas marked."""
    return _mark_math(_reveal_clozes(sanitize(value)))


def _size(images: ImageStore, name: str) -> tuple[int, int] | None:
    try:
        staged = images.get(name)
    except (ToolError, OSError, UnidentifiedImageError):  # only in Anki's media folder, or not readable
        return None
    return staged.width, staged.height


def card_view(card: DraftCard, nt: NoteType | None, images: ImageStore) -> dict[str, Any]:
    """What the view needs of one card. Front and back are lists of fields, each one safe HTML."""
    fields = dict(card.fields)
    on_front = nt.front if nt else ()
    if nt and nt.kind == "io" and nt.io_fields:
        fields.pop(nt.io_fields.get("occlusion", ""), None)  # the masks are drawn into the image instead
        on_front = (nt.io_fields.get("header", ""), nt.io_fields.get("image", ""))
    shown = [name for name, value in fields.items() if strip_html(value)]
    front = [name for name in on_front if name in shown] or shown[:1]
    sizes = (_size(images, name) for value in fields.values() for name in local_images(value))
    small = next((size for size in sizes if size and max(size) < LOW_RES_PX), None)
    return {
        "n": card.n,
        "front": [field_html(fields[name]) for name in front],
        "back": [field_html(fields[name]) for name in shown if name not in front],
        "low_res": {"width": small[0], "height": small[1]} if small else None,
        "note": card.note,
    }


# --- tools ---------------------------------------------------------------------------


def _cards(n: int) -> str:
    return "1 card" if n == 1 else f"{n} cards"


@tool("Review a draft in the chat", READ_ONLY, ui={"resourceUri": VIEW})
async def draft_review(
    ctx: Ctx,
    draft_id: str,
    cards: Annotated[
        list[int] | None,
        Field(min_length=1, description="Only these card numbers. Without it: every card the user has not kept yet"),
    ] = None,
) -> CallToolResult:
    """Show the cards of a draft to the user inside the chat, one at a time, to keep, discard or ask for a change.

    Call it when the draft is complete, instead of repeating the cards as text. What the user decided comes
    back as their next message. Skip it when they asked for the cards to be added without seeing them, or when
    nobody is there to look. A client that cannot show the view gets the cards as text.
    """
    a = app(ctx)
    draft = a.drafts.load(draft_id)
    # Without numbers: what is still open, which after a review are the cards the user wanted changed.
    shown = [card for card in chosen(draft, cards) if cards is not None or not card.approved]
    # A view asks for its cards as soon as it is there, so a draft asked for again without that has no view.
    unopened = draft.id in a.views_opened
    if unopened and not a.view_seen:
        a.view_missing = True  # and no view ever asked on this connection: it shows none
    if unopened or not shows_view(ctx):
        missing = unopened or a.view_missing
        why = "The review view did not open in this client" if missing else "This client cannot show the review view"
        text = f"{why}, so here are the cards as text.\n\n" + await shown_text(a, draft, shown) + "\n\n" + NEXT_STEP
        return CallToolResult(content=[TextContent(type="text", text=text)])
    if shown:
        a.views_opened.add(draft.id)
        text = (
            f"Draft {draft.name}: {_cards(len(shown))} open for review in the chat. The user decides there card "
            f"by card, and the result comes back as their next message ('Review of draft {draft.id} ...'). Do "
            "not repeat the cards and say at most one short sentence now. After that message: "
            f'draft_commit("{draft.id}") adds the cards they kept (no dialog), discarded cards are already '
            "removed, and each change they asked for is a draft_edit, followed by draft_review for the changed "
            "cards. If they say that nothing appeared, call draft_review again: it then returns the cards as text."
        )
    else:
        text = f'Draft {draft.name}: the user kept every card already. draft_commit("{draft.id}") adds them.'
    # Some clients hand Claude the data for the view instead of the text, so the text is in both.
    view = {"draft_id": draft.id, "title": draft.title, "deck": draft.deck, "cards": [card.n for card in shown]}
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content={**view, "message": text})


def _view_only(ctx: Ctx) -> None:
    """The view's tools decide for the user, so only a client that keeps them away from Claude may call them."""
    if not client_supports_apps(ctx):
        raise ToolError("Only the review view can call this tool.")
    app(ctx).view_seen = True  # a view is calling: this client does show it


@tool("Cards for the review view", READ_ONLY, ui=APP_ONLY)
async def review_cards(ctx: Ctx, draft_id: str, cards: list[int]) -> CallToolResult:
    """For the review view: these cards of a draft, as far as they still exist, as HTML that is safe to show."""
    _view_only(ctx)
    a = app(ctx)
    a.views_opened.discard(draft_id)
    try:
        draft = a.drafts.load(draft_id)
    except ToolError:  # committed or deleted since the view was opened
        return CallToolResult(content=[], structured_content={"cards": []})
    note_types = {nt.name: nt for nt in await a.note_types.all()}
    views = [card_view(card, note_types.get(card.note_type), a.images) for card in draft.cards if card.n in cards]
    return CallToolResult(content=[], structured_content={"cards": views})


async def _image(a: App, name: str) -> Image.Image:
    """An image of a card: from the folder, or from Anki's media if an existing note's image is used again."""
    if a.images.has(name):
        with Image.open(a.images.folder / name) as image:
            return flatten(image)
    data = await a.anki.invoke("retrieveMediaFile", filename=name)
    if not data:
        raise ToolError(f"There is no image '{name}' in {a.images.folder} or in Anki.")
    with Image.open(io.BytesIO(base64.b64decode(data))) as image:
        return flatten(image)


@tool("Image for the review view", READ_ONLY, ui=APP_ONLY)
async def review_image(ctx: Ctx, draft_id: str, card: int, name: str) -> McpImage:
    """For the review view: an image of a card. An image occlusion card gets its masks drawn in."""
    _view_only(ctx)
    a = app(ctx)
    found = next((c for c in a.drafts.load(draft_id).cards if c.n == card), None)
    if found is None or name not in {n for value in found.fields.values() for n in local_images(value)}:
        raise ToolError(f"Card #{card} of draft {draft_id} has no image '{name}'.")
    try:
        image = await _image(a, name)
    except (OSError, ValueError) as exc:  # no image file, or not base64
        raise ToolError(f"'{name}' cannot be read as an image.") from exc
    try:
        nt = await a.note_types.get(found.note_type)
    except AnkiError:
        nt = None
    if nt and nt.kind == "io" and nt.io_fields:
        masks, _ = parse_field(found.fields.get(nt.io_fields.get("occlusion", ""), ""))
        if name in local_images(found.fields.get(nt.io_fields.get("image", ""), "")):
            image = draw_masks(image, masks)
    image = downscale(image, VIEW_PX)
    if Path(name).suffix.lower() in (".jpg", ".jpeg"):  # a photo: as PNG it would be several megabytes
        return McpImage(data=jpeg_bytes(image), format="jpeg")
    return McpImage(data=png_bytes(image), format="png")


class ChangeIn(BaseModel):
    card: int
    note: str = Field(min_length=1, max_length=MAX_NOTE, description="What the user wants changed, in their words")


@tool("Result of the review view", DRAFT, ui=APP_ONLY)
async def review_submit(
    ctx: Ctx,
    draft_id: str,
    keep: list[int] | None = None,
    discard: list[int] | None = None,
    change: list[ChangeIn] | None = None,
) -> str:
    """For the review view: store what the user decided. Kept cards are approved for draft_commit, discarded
    ones leave the draft, the others get the change the user asked for. Returns the message that tells Claude."""
    _view_only(ctx)
    a = app(ctx)
    notes = {c.card: c.note.strip() for c in change or [] if c.note.strip()}
    kept, dropped = set(keep or []), set(discard or [])
    if kept & dropped or kept & set(notes) or dropped & set(notes):
        raise ToolError("A card can only be kept, discarded or changed.")
    if not kept and not dropped and not notes:
        raise ToolError("No decision was sent.")
    try:
        a.drafts.load(draft_id)
    except ToolError:  # the view shows this to the user
        raise ToolError("This draft is no longer open, so nothing was stored.") from None
    async with a.drafts.edit(draft_id) as draft:
        there = {card.n for card in draft.cards}  # a card that left the draft meanwhile is not counted
        kept, dropped, notes = kept & there, dropped & there, {n: note for n, note in notes.items() if n in there}
        for card in draft.cards:
            if card.n in kept:
                card.approved, card.note = True, None
            elif card.n in notes:
                card.approved, card.note = False, notes[card.n]
        draft.cards = [card for card in draft.cards if card.n not in dropped]
        left = len(draft.cards)

    if not left:
        return f"Review of draft {draft.name}: all {_cards(len(dropped))} discarded, the draft is deleted."
    parts = [f"{len(kept)} kept"]
    if dropped:
        parts.append(f"{len(dropped)} discarded")
    if notes:
        parts.append(f"{len(notes)} to change")
    head = f"Review of draft {draft.name}: {', '.join(parts)}"
    if not notes:
        return head + "."
    return "\n".join([head + ":", *(f"#{n}: {notes[n]}" for n in sorted(notes))])
