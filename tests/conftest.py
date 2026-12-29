from collections.abc import AsyncGenerator, Callable
from pathlib import Path

import httpx
import pytest
from fake_anki import FakeAnki
from mcp.client import Client
from PIL import Image

from anki_mcp import (  # noqa: F401  importing registers the tools
    collection,
    decks,
    drafts,
    images,
    look,
    preview,
    server,
    stats,
    undo,
    youtube,
)
from anki_mcp.server import mcp


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def anki(monkeypatch: pytest.MonkeyPatch, tmp_path) -> FakeAnki:
    fake = FakeAnki()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=fake.transport(), **kwargs))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(server, "BY_ITSELF", 0)  # the dialogs of the tests are answered at once
    return fake


@pytest.fixture
async def client(anki: FakeAnki) -> AsyncGenerator[Client, None]:
    async with Client(mcp) as c:
        yield c


@pytest.fixture
def no_anki(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nobody there", request=request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(refuse), **kwargs)
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANKI_CONNECT_URL", "http://anki.example:8765")  # not this computer: nothing to start


@pytest.fixture(autouse=True)
def formulas_as_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts a browser to set the formulas of the page, unless it puts preview.typeset back."""
    monkeypatch.setattr(preview, "typeset", lambda document, web: None)


_show = preview.show


@pytest.fixture(autouse=True)
def shown_pages(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """No test opens a page in a browser. Holds the pages the tools wanted to open for the user."""
    pages: list[Path] = []
    monkeypatch.setattr(preview, "show", lambda page: pages.append(page) or True)
    return pages


@pytest.fixture
def show_for_real() -> Callable[[Path], bool]:
    """What opens a page for the user, for the test that starts nothing with it."""
    return _show


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Takes the pictures of the preview without a browser. Holds the pages it was shown."""
    pages: list[str] = []

    def photograph(document: str, target: Path, columns: int = 3, scale: int = 1) -> list[str]:
        pages.append(document)
        Image.new("RGB", (60, 40), "white").save(target)
        return ["#1: code is too wide"] if "far too wide" in document else []

    monkeypatch.setattr(preview, "photograph", photograph)
    monkeypatch.setattr(preview, "engine", lambda: "a browser")
    return pages
