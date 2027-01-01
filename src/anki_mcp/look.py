"""The look of new cards: the plugin's card design or the user's own note types, and the tool that sets it up."""

import asyncio
import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Image as McpImage
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from anki_mcp import apkg, design, numbering, preview
from anki_mcp.anki import AnkiAway, AnkiError, NoteType, is_local
from anki_mcp.cardtext import to_html
from anki_mcp.collection import journaled
from anki_mcp.files import write_atomic
from anki_mcp.images import downscale, open_image, png_bytes
from anki_mcp.safe_html import sanitize
from anki_mcp.server import DRAFT, STYLES, App, Ctx, app, confirm, tool
from anki_mcp.text import count

PLUGIN, OWN = "plugin", "own"
# What the note that carries a note type into Anki says, in case one is ever left behind.
CARRIER = "This note only brought the note type along. Anki MCP deletes it right away; if it is still here, delete it."


class Look:
    """What the user chose, in a small file next to the drafts. Anki itself says which note types are there and how
    they are styled, so that a second computer with the same collection sees the same."""

    def __init__(self, path: Path):
        self._path = path

    def _read(self) -> dict[str, Any]:
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return stored if isinstance(stored, dict) else {}

    @property
    def choice(self) -> str:
        """PLUGIN, OWN, or empty while the user has not said."""
        choice = self._read().get("choice")
        return choice if choice in (PLUGIN, OWN) else ""

    @property
    def own(self) -> bool:
        return self.choice == OWN

    def choose(self, choice: str) -> None:
        write_atomic(self._path, json.dumps({**self._read(), "choice": choice}))


def not_as_made(nt: NoteType) -> str:
    """What was changed in Anki about the fields of one of the plugin's note types. Empty if nothing was.

    Anki updates the notes of a package only if their note type has the fields the package was made for. With other
    fields it either puts a second note type next to the first or asks for a full sync, depending on the version.
    """
    made = next(d for d in design.NOTE_TYPES.values() if d.id == nt.id)
    if nt.fields == made.fields:
        return ""
    return (
        f"the fields of '{nt.name}' were changed in Anki ({', '.join(nt.fields)}). The plugin made it with "
        f"{', '.join(made.fields)}, and only with those can cards be brought in without a second note type or a "
        "full sync. Ask the user to rename them back under Tools > Manage Note Types > Fields"
    )


async def install(a: App, button: str = design.BUTTON) -> list[str]:
    """Put the plugin's note types into Anki and return the names of those that were missing.

    They come in a package with one note each, which is deleted again: only a package gives a note type the id that
    later packages find it by. No deck is made, and Anki needs no full sync for it.
    """
    there = {nt.id: nt for nt in await a.note_types.all(fresh=True) if nt.in_anki}
    lacking = [made for made in design.NOTE_TYPES.values() if made.id not in there]
    if taken := sorted({made.name for made in lacking} & {nt.name for nt in there.values()}):
        raise ToolError(
            f"Anki has a note type called '{taken[0]}' that is not the plugin's. Ask the user to rename it under "
            "Tools > Manage Note Types, then call this again."
        )
    if not lacking:
        return []
    notes = [
        apkg.Packed(apkg.guid("anki-mcp card design", made.name), made, {made.fields[0]: _carrier(made)})
        for made in lacking
    ]
    path = a.data / "card-design.apkg"
    apkg.build(path, notes, {}, css=design.styling(button))
    try:
        await a.anki.invoke("importPackage", path=str(path.resolve()), timeout=120)
        names = " OR ".join(f'"note:{made.name}"' for made in lacking)
        infos = await a.anki.invoke("notesInfo", notes=await a.anki.invoke("findNotes", query=names))
        carriers = [info["noteId"] for info in infos if CARRIER in "".join(f["value"] for f in info["fields"].values())]
        if carriers:
            await a.anki.invoke("deleteNotes", notes=carriers)
    finally:
        path.unlink(missing_ok=True)
    there = {nt.id for nt in await a.note_types.all(fresh=True) if nt.in_anki}
    if still := [made.name for made in lacking if made.id not in there]:
        raise AnkiError(f"Anki imported the package, but has no note type {' and '.join(still)} afterwards.")
    return [made.name for made in lacking]


def _carrier(made: design.Design) -> str:
    return f"{{{{c1::{CARRIER}}}}}" if made.cloze else CARRIER


# --- styling ---------------------------------------------------------------------------------------------------------

_BUTTON_WORD = re.compile(r'\.more a\.hint::before \{ content: "([^"]*)"')


def as_released(css: str) -> str:
    """Which version of the plugin's styling this is: "now", "earlier", or "" if somebody changed it by hand.
    The word on the button is the user's choice and does not count."""
    word = button_of(css)
    if _same(css, design.styling(word)):
        return "now"
    return "earlier" if design.fingerprint(design.without_button(css)) in design.EARLIER else ""


def _same(one: str, other: str) -> bool:
    return design.fingerprint(one) == design.fingerprint(other)


def button_of(css: str) -> str:
    """The word on the button of a note type with this styling."""
    found = _BUTTON_WORD.search(css)
    return found[1] if found else design.BUTTON


RESTYLED = "/* anki-mcp: card design */"
RESTYLED_END = "/* end anki-mcp: card design */"
RESTYLE_BLOCK = re.compile(rf"\n?{re.escape(RESTYLED)}.*?{re.escape(RESTYLED_END)}\n?", re.DOTALL)
# A note type of the user's keeps its templates, which do not say where the answer begins. Below the line it is.
_WITHOUT_WRAPPERS = """
hr#answer ~ b, hr#answer ~ * b { font-weight: 700; color: #0a58ca; }
.nightMode hr#answer ~ b, .nightMode hr#answer ~ * b, .night_mode hr#answer ~ b, .night_mode hr#answer ~ * b { color: #6cb0ff; }
"""


def restyled(css: str) -> str:
    """The styling of a note type of the user's with the plugin's look after it. What was there stays, so that
    classes of their own templates still work; where both say something, the later one counts."""
    block = f"{RESTYLED}\n{design.CSS}{_WITHOUT_WRAPPERS}{RESTYLED_END}\n"
    return RESTYLE_BLOCK.sub("\n", css).rstrip() + "\n\n" + block


# --- pictures of cards -----------------------------------------------------------------------------------------------

_SAMPLE = {
    "Front": "Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?",
    "Back": "**Both read 0 before either of them writes.** `n += 1` is three steps: read, add, write.",
    "Explain": "This is a race condition. With a lock around the line, the second thread waits until the first has "
    "written, and then reads 1.",
}


async def _models(a: App, names: set[str]) -> dict[str, dict[str, Any]]:
    """The note types of these names as Anki has them."""
    try:
        there = {nt.name for nt in await a.note_types.all() if nt.in_anki}
        return {m["name"]: m for m in await a.anki.invoke("findModelsByName", modelNames=sorted(names & there))}
    except AnkiAway:
        return {}


async def _locator(a: App):
    """Where the picture of a card is: in the plugin's folder, or in Anki's own if Anki runs on this computer."""
    media = None
    if not a.note_types.away and is_local(a.anki.url):
        try:
            media = Path(await a.anki.invoke("getMediaDirPath"))
        except AnkiError:
            media = None

    def locate(name: str) -> Path | None:
        for folder in (a.images.folder, media):
            if folder and name == Path(name).name and (folder / name).is_file():
                return folder / name
        return None

    return locate


MAX_FROM_ANKI = 60  # notes of a search on one preview
SHOW = (
    "true: also open the page with all cards in the user's browser. For cards that are ready for the user to "
    "look at, where you cannot put the pictures into your reply"
)


async def page_line(page: Path, show: bool) -> str:
    """Where the page for the user is, opened in their browser if asked for."""
    if not show:
        return f"For the user, all cards on one page: {page}"
    if await asyncio.to_thread(preview.show, page):
        return f"The page with all cards is now open in the user's browser: {page}"
    return f"No browser can be opened on this computer. Give the user the page as a file: {page}"


def _answer(made: preview.Sheets, intro: list[str], page: str) -> list[str | McpImage]:
    lines = [*intro]
    if made.problems:
        lines += ["Does not fit or does not render, fix these before the user sees the cards:", *made.problems]
    elif made.pictures:
        lines.append("Everything renders and fits. Look at the pictures all the same: they show what no text does.")
    if made.note:
        lines.append(made.note.strip())
    lines.append(page)
    out: list[str | McpImage] = ["\n".join(lines)]
    for picture, names in made.pictures:
        with open_image(picture, picture.name) as image:
            out += [
                f"{picture.name}: {', '.join(names)}",
                McpImage(data=png_bytes(downscale(image, 2000)), format="png"),
            ]
    return out


@tool("Show cards as pictures", DRAFT)
async def draft_preview(
    ctx: Ctx,
    draft_id: Annotated[str | None, Field(description="The cards of this draft")] = None,
    cards: Annotated[list[int] | None, Field(description="Only these card numbers of the draft")] = None,
    query: Annotated[
        str | None,
        Field(description="Instead of a draft: notes that are in Anki, as an Anki search like 'deck:Biology'"),
    ] = None,
    night: Annotated[bool, Field(description="In dark mode")] = False,
    show: Annotated[bool, Field(description=SHOW)] = False,
) -> list[str | McpImage]:
    """Show cards the way a phone shows them, before they are in Anki: pictures with twelve card sides each, with
    the back of every card and its explanation open, a page with all of them for the user, and a list of what does
    not fit or does not render (a formula that runs off, code that is too wide, a picture that is missing).

    Look at the pictures, at most five come back at once. They are also what the user approves: give them the
    pictures or the page instead of typing the cards into the chat. The page is one file that opens on any device.
    """
    a = app(ctx)
    if (draft_id is None) == (query is None):
        raise ToolError("Pass a draft_id, or a query for notes that are in Anki.")
    left_out = 0
    shown: list[tuple[str, str, dict[str, str]]] = []  # what the card is called, its note type, its fields
    if draft_id is not None:
        draft = a.drafts.load(draft_id)
        if missing := sorted(set(cards or []) - {card.n for card in draft.cards}):
            raise ToolError(f"Draft {draft_id} has no card {', '.join(f'#{n}' for n in missing)}.")
        shown = [(f"#{c.n}", c.note_type, c.fields) for c in draft.cards if cards is None or c.n in cards]
        name = f"cards-{draft_id}"
    else:
        matches = sorted(await a.anki.invoke("findNotes", query=query))
        ids = matches[:MAX_FROM_ANKI]
        infos = [info for info in await a.anki.invoke("notesInfo", notes=ids) if info] if ids else []
        if not infos:
            raise ToolError(f"No notes match '{query}'.")
        for info in infos:
            number = numbering.find(info)
            fields = {field: value["value"] for field, value in info["fields"].items()}
            shown.append((f"#{number[1]}" if number else f"note {info['noteId']}", info["modelName"], fields))
        left_out = len(matches) - len(ids)
        name = "cards-in-anki"
    await a.note_types.all()
    models = await _models(a, {note_type for _, note_type, _ in shown})
    groups: dict[str, list[tuple[str, str]]] = {}
    skipped = []
    for label, note_type, fields in shown:
        model, made = models.get(note_type), design.BY_NAME.get(note_type)
        if model and model.get("originalStockKind") == 6 or not (model or made):
            skipped.append(label)  # image occlusion is drawn by Anki's own script
            continue
        shape = preview.Shape.of_model(model) if model else preview.Shape.of_design(made) if made else None
        assert shape
        clean = {field: sanitize(fields.get(field, "")) for field in shape.fields}
        groups.setdefault(shape.css, []).extend(preview.sides(label, shape, clean))
    if not groups:
        raise ToolError("None of these cards can be shown as a picture: image occlusion cards have draft_show.")
    made_sheets = await preview.sheets(list(groups.items()), await _locator(a), a.images.previews, name, a.data, night)
    intro = [f"{count(len(shown) - len(skipped), 'card')} as on a phone, 375 px wide{', dark mode' if night else ''}."]
    if left_out:
        intro.append(
            f"Only the first {MAX_FROM_ANKI} of {MAX_FROM_ANKI + left_out} notes that match: narrow the query for the others."
        )
    if skipped:
        intro.append(f"Not shown, image occlusion or a note type that is gone: {', '.join(skipped)}.")
    return _answer(made_sheets, intro, await page_line(made_sheets.page, show))


# --- the tool that sets the look up ------------------------------------------------------------------------------------


def _own_sample(shape: preview.Shape) -> dict[str, str]:
    """The sample card in a note type without Explain: the reason goes on the back, below the answer."""
    values = [to_html(_SAMPLE["Front"]), to_html(_SAMPLE["Back"] + "\n" + _SAMPLE["Explain"])]
    return dict(zip(shape.fields, values, strict=False))


async def _show(a: App) -> list[str | McpImage]:
    """What is set up, and the same card in the plugin's design and in the user's own note type."""
    types = await a.note_types.all(fresh=True)
    ours = {kind: a.note_types.of_kind(kind) for kind in design.NOTE_TYPES}
    theirs = {kind: a.note_types.of_kind(kind, own=True) for kind in design.NOTE_TYPES} if not a.note_types.away else {}
    names = " and ".join(made.name for made in design.NOTE_TYPES.values())
    chosen = {
        PLUGIN: "the plugin's, chosen by the user",
        OWN: "the user keeps their own note types",
        "": "the plugin's, which is the default. The user has not been asked yet: show them the picture once",
    }[a.look.choice]
    lines = [f"Card design: {chosen}."]
    models = await _models(a, {nt.name for nt in types})
    there = [nt for nt in ours.values() if nt and nt.in_anki]
    if a.note_types.away:
        lines.append("Anki is not running here. Cards are drafted in the plugin's design and go into a file.")
    elif not there:
        lines.append(f"{names} are not in Anki yet: draft_commit adds them with the first cards, or use='plugin' now.")
    for nt in there:
        css = models[nt.name].get("css") or ""
        state = {
            "now": "as this version makes it",
            "earlier": "from an earlier version, use='plugin' brings it up to date",
            "": "changed by hand in Anki, so the plugin leaves it alone",
        }[as_released(css)]
        lines.append(f'{nt.name}: in Anki, button "{button_of(css)}", styling {state}.')
        if changed := not_as_made(nt):
            lines.append(f"But {changed}.")
    means = ours if not a.look.own else theirs
    if all(means.get(kind) for kind in design.NOTE_TYPES):
        lines.append(
            "In cards_text " + " and ".join(f"'## {kind}' means {nt.name}" for kind, nt in means.items() if nt)
        )

    made = design.NOTE_TYPES["basic"]
    model = models.get(ours["basic"].name) if ours["basic"] and ours["basic"].in_anki else None
    shape = preview.Shape.of_model(model) if model else preview.Shape.of_design(made)
    sample = {name: to_html(_SAMPLE.get(name, "")) for name in shape.fields}
    front, back = preview.render(shape, sample)
    new = [("question", front), ("answer", back), ("explanation open", preview.opened(back))]
    groups = [(shape.css, new)]
    basic = theirs.get("basic")
    if basic and basic.name in models:
        old_shape = preview.Shape.of_model(models[basic.name])
        groups.append(
            (old_shape.css, [(f"the same card in {basic.name}", preview.render(old_shape, _own_sample(old_shape))[1])])
        )
    sheets = await preview.sheets(groups, lambda _: None, a.images.previews, "card-design", a.data, scale=2)
    out: list[str | McpImage] = ["\n".join(lines)]
    for (picture, _), what in zip(
        sheets.pictures, ("The plugin's card design:", "The user's own note type:"), strict=False
    ):
        with open_image(picture, picture.name) as image:
            out += [f"{what} {picture}", McpImage(data=png_bytes(downscale(image, 1600)), format="png")]
    if sheets.note:
        out.append(sheets.note.strip())
    return out


async def _use_design(ctx: Ctx, button: str | None) -> list[str]:
    """Make the plugin's design the look of new cards: add its note types, bring their styling up to this version."""
    a = app(ctx)
    types = await a.note_types.all(fresh=True)
    there = [nt for nt in types if nt.designed and nt.in_anki]
    lacking = [made.name for made in design.NOTE_TYPES.values() if made.id not in {nt.id for nt in there}]
    models = await _models(a, {nt.name for nt in there})
    word = button or next((button_of(models[nt.name].get("css") or "") for nt in there), design.BUTTON)
    styled, left = [], []
    for nt in there:
        before = models[nt.name].get("css") or ""
        released = as_released(before)
        # A styling the user changed keeps their changes, only the word on the button is the plugin's to set.
        after = design.styling(word) if released else design.with_button(before, word) if button else before
        if not released:
            left.append(nt.name)
        if after != before:
            styled.append({"note_type": nt.name, "before": before, "after": after})
    lines = []
    if lacking or styled:
        parts = [f"add the note types {' and '.join(lacking)} to Anki"] if lacking else []
        parts += [f"update the styling of {', '.join(item['note_type'] for item in styled)}"] if styled else []
        asked = " and ".join(parts)
        question = f"{asked[0].upper()}{asked[1:]}? The cards you have stay as they are, undo takes this back."
        await confirm(ctx, "design", question)
        entry = {"kind": "styling", "by": "card_design", "styled": styled, "installed": lacking, "look": a.look.choice}
        with journaled(a, entry) as batch_id:
            if lacking:
                await install(a, word)
            results = await a.anki.multi(
                [("updateModelStyling", {"model": {"name": i["note_type"], "css": i["after"]}}) for i in styled]
            )
        if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
            raise ToolError(f'Not everything worked: {"; ".join(failed)}. undo("{batch_id}") takes back what did.')
        if lacking:
            lines.append(f"Added to Anki: the note types {' and '.join(lacking)}.")
        if styled:
            lines.append(f"Styling updated: {', '.join(item['note_type'] for item in styled)}.")
        lines.append(f'Batch id {batch_id}: undo("{batch_id}") takes it back.')
    a.look.choose(PLUGIN)
    lines.insert(0, f'New cards get the plugin\'s design, the button says "{word}".')
    if left:
        lines.append(f"The styling of {', '.join(left)} was changed by hand in Anki and stays as the user made it.")
    return lines


async def _restyle(ctx: Ctx, names: list[str]) -> list[str]:
    """Give note types of the user's the plugin's look. Only their styling changes."""
    a = app(ctx)
    for name in names:
        nt = await a.note_types.get(name)  # fails with the list of note types if one does not exist
        if nt.designed or nt.kind == "io" or not nt.in_anki:
            raise ToolError(
                f"'{name}' cannot be restyled: it is the plugin's own note type, or draws masks on pictures."
            )
    styled, already = [], []
    now = await a.anki.multi([("modelStyling", {"modelName": name}) for name in names])
    for name, styling in zip(names, now, strict=True):
        if isinstance(styling, AnkiError):
            raise styling
        after = restyled(styling["css"])
        if " ".join(after.split()) == " ".join(styling["css"].split()):
            already.append(name)
        else:
            styled.append({"note_type": name, "before": styling["css"], "after": after})
    lines = []
    if styled:
        changed = ", ".join(item["note_type"] for item in styled)
        await confirm(ctx, "design", f"Give the note types {changed} the new look? Only their styling changes.")
        with journaled(a, {"kind": "styling", "by": "card_design", "styled": styled}) as batch_id:
            results = await a.anki.multi(
                [("updateModelStyling", {"model": {"name": i["note_type"], "css": i["after"]}}) for i in styled]
            )
        if failed := [str(result) for result in results if isinstance(result, AnkiError)]:
            raise ToolError(f'Not everything worked: {"; ".join(failed)}. undo("{batch_id}") takes back what did.')
        lines.append(
            f"{changed} now {'has' if len(styled) == 1 else 'have'} the plugin's look: font, left-aligned text, blue "
            f"for the answer. The cards and templates are as they were, and Anki needs no full sync for it. Batch id "
            f'{batch_id}: undo("{batch_id}") puts the old styling back.'
        )
    if already:
        lines.append(f"Already in this look: {', '.join(already)}.")
    return lines


USE = (
    "'plugin': new cards get the plugin's card design. Its note types Basic (Explain) and Cloze (Explain) are added "
    "to Anki if they are missing, and their styling is brought up to this version unless the user changed it. "
    "'own': new cards go into the note types the user has, '## basic' then means the Basic that Anki came with"
)


@tool("Set up the look of the cards", STYLES)
async def card_design(
    ctx: Ctx,
    use: Annotated[Literal["plugin", "own"] | None, Field(description=USE)] = None,
    button: Annotated[
        str | None,
        Field(max_length=24, description="The word on the button that opens the explanation, such as 'Erklärung'"),
    ] = None,
    restyle: Annotated[
        list[str] | None,
        Field(
            description="Note types of the user's that get the plugin's look, e.g. ['Basic', 'Cloze']. Only their "
            "styling changes, their cards and templates stay as they are"
        ),
    ] = None,
) -> list[str | McpImage]:
    """The look of the user's cards. Without arguments nothing changes: it says what is set up and returns
    pictures of one card in the plugin's design and in the user's own note type, to show them once.

    The plugin's design: left-aligned text in the system font, the short answer bold and blue, and a button that
    opens the explanation. Existing cards are never touched by this tool.
    """
    a = app(ctx)
    if use is None and button is None and not restyle:
        return await _show(a)
    lines: list[str] = []
    if use == OWN:
        await a.note_types.all(fresh=True)
        a.look.choose(OWN)
        means = {kind: a.note_types.of_kind(kind, own=True) for kind in design.NOTE_TYPES}
        named = " and ".join(f"'## {kind}' means {nt.name}" for kind, nt in means.items() if nt)
        lines.append(
            f"New cards go into the user's own note types: {named}. Without a field Explain the reason goes on the "
            "back, below the answer. use='plugin' goes back to the plugin's design."
        )
    if use == PLUGIN or (button and use != OWN):
        lines += await _use_design(ctx, button)
    if restyle:
        lines += await _restyle(ctx, list(dict.fromkeys(restyle)))
    return ["\n".join(lines)]
