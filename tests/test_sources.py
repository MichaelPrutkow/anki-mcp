"""PDFs and YouTube links, as the tools that read them meet them."""

from pathlib import Path
from typing import Any

import pytest
from fake_anki import FakeAnki
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError
from youtube_transcript_api import VideoUnavailable, YouTubeTranscriptApi

from anki_mcp import pdf
from anki_mcp.youtube import video_id

pytestmark = pytest.mark.anyio


def make_pdf(path: Path, mediabox: str = "0 0 400 500", pages: int = 1) -> Path:
    """Pages with a box at (150, 200) that has "Herz Aorta" written in it."""
    content = b"q 0 0 0 RG 2 w 150 200 100 80 re S Q BT /F1 14 Tf 160 230 Td (Herz Aorta) Tj ET"
    kids = " ".join(f"{5 + i} 0 R" for i in range(pages))
    page = (
        f"<< /Type /Page /Parent 2 0 R /MediaBox [{mediabox}] /Contents 4 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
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


async def text_of(client: Client, tool: str, **args: Any) -> tuple[bool, str]:
    result = await client.call_tool(tool, args)
    return result.is_error, "\n".join(c.text for c in result.content if c.type == "text")


@pytest.mark.parametrize("mediabox", ["0 0 400 500", "100 100 500 600"])
def test_figures_are_found_and_cut_out_wherever_the_page_has_its_corner(tmp_path: Path, mediabox: str) -> None:
    # Pages cut out of a larger sheet keep their place on it: their corner is not (0, 0).
    path = make_pdf(tmp_path / "slides.pdf", mediabox)
    pages, [figure], left_out = pdf.find_figures(path, "1")
    assert pages == [1] and left_out == 0
    assert all(0 <= value <= 1 for value in figure.box)
    image, labels = pdf.crop(path, 1, figure.box)
    assert [label["text"] for label in labels] == ["Herz", "Aorta"]
    assert all(0 <= label["left"] <= 1 and 0 <= label["top"] <= 1 for label in labels)
    assert image.width > image.height  # the box is wider than tall
    pdf.overview(path, 1, [figure])


async def test_pdf_figures_says_which_pages_it_left_out(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "long.pdf", pages=23)
    failed, text = await text_of(client, "pdf_figures", path=str(path), pages="1-40")
    assert not failed and "20 figures on pages 1-20." in text
    assert "Only the first 20 of the 23 pages asked for were searched. Call again for the pages after 20." in text
    failed, text = await text_of(client, "pdf_figures", path=str(path), pages="21-23")
    assert not failed and "3 figures on pages 21-23." in text and "Only the first" not in text


async def test_a_file_that_is_no_pdf_gets_a_clear_error(client: Client, anki: FakeAnki, tmp_path: Path) -> None:
    (tmp_path / "broken.pdf").write_bytes(b"this is not a PDF")
    failed, text = await text_of(client, "pdf_figures", path=str(tmp_path / "broken.pdf"))
    assert failed and "broken.pdf could not be opened as a PDF" in text


VIDEO = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "link",
    [
        VIDEO,
        f"https://www.youtube.com/watch?v={VIDEO}&t=10s",
        f"https://www.youtube.com/watch?feature=shared&v={VIDEO}",
        f"https://youtu.be/{VIDEO}?si=abcdefghijklmnop",
        f"youtube.com/shorts/{VIDEO}",
        f"https://www.youtube-nocookie.com/embed/{VIDEO}",
        f"https://m.youtube.com/live/{VIDEO}?feature=share",
    ],
)
def test_the_video_id_is_read_from_every_kind_of_link(link: str) -> None:
    assert video_id(link) == VIDEO


@pytest.mark.parametrize(
    "link",
    [f"https://example.com/watch?v={VIDEO}", "https://www.youtube.com/playlist?list=PL0123456789a", "kein Link", ""],
)
def test_other_links_are_refused(link: str) -> None:
    with pytest.raises(ToolError, match="not a link to a YouTube video"):
        video_id(link)


async def test_a_video_youtube_does_not_give_out_is_explained(
    client: Client, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(self: YouTubeTranscriptApi, video: str) -> None:
        raise VideoUnavailable(video)

    monkeypatch.setattr(YouTubeTranscriptApi, "list", unavailable)
    failed, text = await text_of(client, "youtube_transcript", url=f"https://youtu.be/{VIDEO}")
    assert failed and "YouTube gave no transcript for this video: The video is no longer available" in text
