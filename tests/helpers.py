"""What the tests of the tools share."""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fake_anki import FakeAnki
from mcp import types
from mcp.client import Client

from anki_mcp import numbering


async def call(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    text = "\n".join(c.text for c in result.content if c.type == "text")
    assert not result.is_error, text
    return text


async def fails(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    assert result.is_error
    return "\n".join(c.text for c in result.content if c.type == "text")


def draft_id(text: str) -> str:
    match = re.search(r"d_[0-9a-f]{6}", text)
    assert match, text
    return match[0]


def batch_id(text: str) -> str:
    match = re.search(r'undo\("([0-9a-f]{8})"\)', text)
    assert match, text
    return match[1]


BASIC = {"fields": {"Front": "Warum ist \\(Q\\) invertierbar?", "Back": "Aus \\(Q^TQ = I\\) folgt es"}}


CLOZE = {
    "fields": {"Text": "Eine Äquivalenzrelation ist {{c1::reflexiv}} und {{c2::symmetrisch}}"},
    "note_type": "Cloze",
}


def saved_draft(tmp_path: Path, draft: str, cards: list[dict[str, Any]], **values: Any) -> None:
    """A draft file as an earlier session left it."""
    stored = {"id": draft, "deck": "Math", "note_type": "Basic", "next_n": len(cards) + 1, "cards": cards, **values}
    stored["updated"] = datetime.now(UTC).isoformat()
    (tmp_path / ".anki-mcp" / "drafts" / f"{draft}.json").write_text(json.dumps(stored))


# 2026-07-28 answers with input_required and the client calls again; before it, the server asks the client directly.
BOTH_PROTOCOLS = pytest.mark.parametrize("mode", ["auto", "legacy"])


class Dialog:
    """A client's confirmation dialog: answers with the queued actions and records the messages."""

    def __init__(self, *answers: tuple[str, bool], meanwhile: Callable[[], Any] = lambda: None) -> None:
        self.answers = list(answers)
        self.messages: list[str] = []
        self.meanwhile = meanwhile  # what happens while the user reads the first question

    async def __call__(self, context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        if not self.messages:
            self.meanwhile()
        self.messages.append(params.message)
        action, dont_ask_again = self.answers.pop(0)
        content = {"dont_ask_again": dont_ask_again} if action == "accept" else None
        return types.ElicitResult(action=action, content=content)


def front(anki: FakeAnki, nid: int) -> str:
    return anki.notes[nid]["fields"]["Front"]["value"]


def number_of(anki: FakeAnki, nid: int) -> int | None:
    found = numbering.find(anki.notes[nid])
    return found[1] if found else None


async def add(client: Client, *fronts: str, deck: str = "Math::Analysis", confirm: bool = True, **args: Any) -> str:
    cards = [{"fields": {"Front": f, "Back": "b"}} for f in fronts]
    draft = draft_id(await call(client, "draft_add", cards=cards, deck=deck, note_type="Basic", **args))
    return await call(client, "draft_commit", draft_id=draft, confirm=confirm)


def newest(anki: FakeAnki) -> int:
    return max(anki.notes)


HEART = b"q 0 0 0 RG 2 w 150 200 100 80 re S Q BT /F1 14 Tf 160 230 Td (Herz Aorta) Tj ET "


def write(text: str, x: float, y: float, size: int = 10) -> bytes:
    return f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET ".encode()


def make_pdf(
    path: Path, mediabox: str = "0 0 400 500", pages: int = 1, content: bytes = HEART, entries: str = ""
) -> Path:
    """Pages with a box at (150, 200) that has "Herz Aorta" written in it, or with other content."""
    kids = " ".join(f"{5 + i} 0 R" for i in range(pages))
    page = (
        f"<< /Type /Page /Parent 2 0 R /MediaBox [{mediabox}] {entries} /Contents 4 0 R "
        "/Resources << /Font << /F1 3 0 R >> >> >>"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        *[page.encode()] * pages,
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
    path.write_bytes(out)
    return path
