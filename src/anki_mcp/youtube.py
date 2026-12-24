import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import ParseError

import requests
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field
from youtube_transcript_api import (
    CouldNotRetrieveTranscript,
    RequestBlocked,
    TranscriptsDisabled,
    YouTubeDataUnparsable,
    YouTubeTranscriptApi,
)

from anki_mcp.server import WEB_READ, tool

MAX_TRANSCRIPT_CHARS = 8000  # a longer one comes as an outline
MAX_INTERVAL_CHARS = 30_000
MAX_CACHED_VIDEOS = 8
OUTLINE_STEP_SECONDS = 90
MAX_OUTLINE_LINES = 150
TIMEOUT_SECONDS = 15
CONNECT_SECONDS = 4  # for each address of the name, and YouTube has many


@dataclass
class Video:
    segments: list[tuple[float, float, str]]  # (start, end, text)
    language: str
    translated: bool


class TimeInterval(BaseModel):
    start_sec: int = Field(description="Start time in seconds")
    end_sec: int = Field(description="End time in seconds")


_videos: dict[tuple[str, str], Video] = {}


class _Session(requests.Session):
    """The library sets no time limits, so a connection that stops answering would keep the tool waiting forever."""

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", (CONNECT_SECONDS, TIMEOUT_SECONDS))
        return super().request(*args, **kwargs)


def _timestamp(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _in_language(items: Iterable[Any], language: str) -> Any:
    """The first one in this language: for "en" also "en-US", and for "en-US" an "en" one if there is no better."""
    wanted = language.lower()
    for code in (wanted, wanted.partition("-")[0]):
        for item in items:
            if f"{item.language_code}-".lower().startswith(f"{code}-"):
                return item
    return None


def choose(transcripts: Iterable[Any], language: str | None) -> tuple[Any, bool]:
    """The transcript to read and whether it is machine-translated.

    Without a language: the video's own. That is the language YouTube generated a transcript in, and a manual one in
    it is better. With a language: a transcript in it, otherwise the video's own translated into it.
    """
    available = list(transcripts)  # the manual ones come first
    if not available:
        raise ToolError("This video has no transcripts.")
    own = _in_language(available, next((t for t in available if t.is_generated), available[0]).language_code)
    if not language:
        return own, False
    if transcript := _in_language(available, language):
        return transcript, False
    if target := _in_language(own.translation_languages, language):
        return own.translate(target.language_code), True
    raise ToolError(
        f"This video has no transcript in '{language}', and YouTube does not translate it into that. "
        f"Call again without 'language' for the one in '{own.language_code}'."
    )


_VIDEO_ID = re.compile(r"[0-9A-Za-z_-]{11}")


def video_id(url: str) -> str:
    """The id from a watch, youtu.be, embed, shorts or live link, or the id itself."""
    url = url.strip()
    if _VIDEO_ID.fullmatch(url):
        return url
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
    except ValueError:
        raise ToolError(f"'{url}' is not a link to a YouTube video.") from None
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("music.")
    path = [part for part in parts.path.split("/") if part]
    candidate = ""
    if host == "youtu.be" and path:
        candidate = path[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if "v" in (query := parse_qs(parts.query)):
            candidate = query["v"][0]
        elif len(path) >= 2 and path[0] in ("embed", "shorts", "live", "v"):
            candidate = path[1]
    if not _VIDEO_ID.fullmatch(candidate):
        raise ToolError(f"'{url}' is not a link to a YouTube video.")
    return candidate


def _fetch(video: str, language: str | None) -> Video:
    try:
        transcripts = YouTubeTranscriptApi(http_client=_Session()).list(video)
        transcript, translated = choose(transcripts, language)
        snippets = transcript.fetch().snippets
    except TranscriptsDisabled:
        raise ToolError("This video has no transcripts.") from None
    except RequestBlocked:
        raise ToolError(
            "YouTube refuses requests from this internet connection for a while. Do not try again right away. Ask the "
            "user to open 'Show transcript' below the video and paste the text here."
        ) from None
    except (YouTubeDataUnparsable, ParseError, KeyError, AttributeError):  # a login page, or nothing at all
        raise ToolError("YouTube sent something else than a transcript. Try again in a few minutes.") from None
    except CouldNotRetrieveTranscript as exc:  # unavailable, age-restricted, or YouTube blocks this address
        reason = getattr(exc, "cause", None) or type(exc).__name__
        raise ToolError(f"YouTube gave no transcript for this video: {str(reason).strip()[:300]}") from None
    except OSError as exc:  # every network error of the library underneath
        raise ToolError(f"YouTube could not be reached ({type(exc).__name__}). Is the computer online?") from None
    if not snippets:
        raise ToolError("YouTube sent an empty transcript. Try again in a few minutes.")
    segments = [(s.start, s.start + s.duration, s.text.strip()) for s in snippets]
    return Video(segments, transcript.language_code, translated)


def _outline(video: Video) -> str:
    step = max(OUTLINE_STEP_SECONDS, video.segments[-1][0] / MAX_OUTLINE_LINES)
    lines, bucket = [], -1
    for i, (start, _, _) in enumerate(video.segments):
        if int(start // step) == bucket:
            continue
        bucket = int(start // step)
        words = " ".join(t for _, _, t in video.segments[i : i + 15]).split()[:25]
        lines.append(f"[{_timestamp(start)}] {' '.join(words)}")
    return "\n".join(lines)


def _excerpt(video: Video, intervals: list[TimeInterval]) -> str:
    """The text of the intervals, up to MAX_INTERVAL_CHARS, and where to read on after that."""
    blocks, room = [], MAX_INTERVAL_CHARS
    for iv in intervals:
        inside = [s for s in video.segments if s[0] <= iv.end_sec and s[1] >= iv.start_sec]
        read = 0
        while read < len(inside) and room > 0:
            room -= len(inside[read][2]) + 1
            read += 1
        cut_off = read < len(inside)
        if read:
            end = inside[read][0] if cut_off else iv.end_sec
            text = " ".join(text for _, _, text in inside[:read])
            blocks.append(f"[{_timestamp(iv.start_sec)}-{_timestamp(end)}]\n{text}")
        if cut_off:
            second = int(inside[read][0])
            after = "" if iv is intervals[-1] else " and the intervals after this one"
            blocks.append(
                f"Cut off at second {second}: one answer has at most {MAX_INTERVAL_CHARS:,} characters. "
                f"Call again for the rest, with start_sec={second}{after}."
            )
            break
    end = int(video.segments[-1][1])
    return "\n\n".join(blocks) or f"No text in these intervals. The transcript ends at second {end}."


@tool("YouTube transcript", WEB_READ)
async def youtube_transcript(
    url: str,
    intervals: Annotated[list[TimeInterval] | None, Field(max_length=30)] = None,
    language: Annotated[
        str | None,
        Field(
            min_length=2,
            description="Language code, e.g. 'de'. YouTube translates by machine if the video has no transcript in it. "
            "Without it: the video's own language",
        ),
    ] = None,
) -> str:
    """Read the transcript of a YouTube video, in the video's own language unless another is asked for.

    A long video returns a timestamped outline instead; call again with 'intervals' to read the parts that matter.
    """
    key = (video_id(url), language or "")
    if key not in _videos:
        video = await asyncio.to_thread(_fetch, key[0], language)
        if len(_videos) >= MAX_CACHED_VIDEOS:
            _videos.pop(next(iter(_videos)))
        _videos[key] = video
    video = _videos[key]
    note = f"\n\n(transcript in '{video.language}'{', machine-translated' if video.translated else ''})"

    if intervals:
        return _excerpt(video, intervals) + note

    full = " ".join(t for _, _, t in video.segments)
    if len(full) <= MAX_TRANSCRIPT_CHARS:
        return full + note
    return "Transcript too long. Call again with 'intervals' picked from this outline:\n\n" + _outline(video) + note
