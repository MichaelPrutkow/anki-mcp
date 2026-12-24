import re
import time
from dataclasses import dataclass, field
from statistics import median
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from anki_mcp import numbering
from anki_mcp.anki import AnkiError, no_match
from anki_mcp.server import CREATED_TAG, READ_ONLY, App, Ctx, app, tool
from anki_mcp.text import cloze_ords, count, prose, truncate

# prop:d is FSRS difficulty; without FSRS it matches nothing. Retrievability (prop:r) is left out on purpose:
# it is low for every card that is overdue, however well the user knows it.
WEAK = "-is:new -is:suspended (tag:leech OR prop:lapses>=3 OR rated:{days}:1 OR prop:d>0.7 OR flag:1)"
CLEAREST = "-is:new -is:suspended (rated:{days}:1 OR tag:leech OR flag:1)"
MAX_CANDIDATES = 300
MAX_REVIEWED = 10_000
REVIEW, FILTERED = 1, 3  # revlog types; 0 is learning, 2 relearning
DAY = 86400
RED = 1  # the flag users set on a card that is wrong or unclear
CARD = ["cardId", "note", "ord", "lapses", "flags", "modelName", "deckName", "fields"]  # what is read of a card


@dataclass
class CardStats:
    card_id: int
    note_id: int
    ord: int
    lapses: int
    reviews: int
    again: int
    median_seconds: float | None
    difficulty: float | None
    flags: list[str] = field(default_factory=list)
    score: float = 0.0

    @property
    def again_rate(self) -> float:
        return self.again / self.reviews if self.reviews else 0.0


def _is_review(entry: dict[str, Any]) -> bool:
    """Whether a line of the review log counts for the true retention, by Anki's own rule: an answer after a day or
    more. Ease 0 is no answer: the card was moved to another day. In a filtered deck, factor 0 is a preview that
    leaves the schedule alone."""
    waited = entry["lastIvl"]  # in days, or as a negative number in seconds
    preview = entry["type"] == FILTERED and entry["factor"] == 0
    return entry["ease"] > 0 and not preview and (entry["type"] == REVIEW or waited >= 1 or waited <= -DAY)


def card_stats(info: dict[str, Any], log: list[dict[str, Any]], since_ms: int) -> CardStats:
    log = sorted(log, key=lambda r: r["id"])
    window = [r for r in log if r["id"] >= since_ms]
    answers = [r for r in window if _is_review(r)]
    times = [r["time"] / 1000 for r in window if r["time"] > 0]
    fsrs = [r["factor"] for r in log if 100 <= r["factor"] <= 1100]  # FSRS stores difficulty here
    return CardStats(
        card_id=info["cardId"],
        note_id=info["note"],
        ord=info["ord"],
        lapses=info["lapses"],
        reviews=len(answers),
        again=sum(1 for r in answers if r["ease"] == 1),
        median_seconds=median(times) if times else None,
        difficulty=round(fsrs[-1] / 1000 - 0.1, 2) if fsrs else None,
    )


def score(s: CardStats) -> float:
    """0 to 1. The again rate is pulled towards 10% while a card has few answers: one wrong answer out of one
    says less than five out of twelve."""
    again_rate = (s.again + 0.5) / (s.reviews + 5)
    return round(0.5 * again_rate + 0.3 * min(s.lapses / 8, 1) + 0.2 * (s.difficulty or 0), 3)


_COMMA = re.compile(r",(?!\d)")  # not the one of "1,5"


def _reads_like_a_list(answer: str) -> bool:
    """Whether this is "Rom, Paris, Wien": a sentence has longer parts between its commas."""
    parts = _COMMA.split(answer)
    return len(parts) > 2 and all(len(part.split()) <= 4 for part in parts[1:-1])


def content_flags(fields: dict[str, str], is_cloze: bool) -> list[str]:
    """Signs that a card asks for several things. A formula or a piece of code counts as one word, and its commas do
    not count."""
    values = [prose(v) for v in fields.values()]
    flags = []
    answer = values[1] if len(values) > 1 and not is_cloze else ""
    if len(answer.split()) > 15:
        flags.append("LONG_ANSWER")
    if _reads_like_a_list(answer):
        flags.append("LIST_LIKE")
    if is_cloze and len(cloze_ords(fields)) > 5:
        flags.append("MANY_CLOZES")
    return flags


def _query(scope: str, rest: str) -> str:
    return f"({scope}) {rest}" if scope else rest


async def _review_logs(a: App, cards: list[int]) -> dict[str, list[dict[str, Any]]]:
    """Card id -> its review log. In blocks, because AnkiConnect takes four times as long for twice the cards."""
    blocks = [("getReviewsOfCards", {"cards": cards[i : i + 100]}) for i in range(0, len(cards), 100)]
    logs: dict[str, list[dict[str, Any]]] = {}
    for start in range(0, len(blocks), 20):
        for block in await a.anki.multi(blocks[start : start + 20]):
            if isinstance(block, AnkiError):
                raise block
            logs |= block
    return logs


async def _cards(a: App, ids: list[int]) -> list[dict[str, Any]]:
    try:
        infos = await a.anki.invoke("cardsInfo", cards=ids, fields=CARD)
    except AnkiError:  # an older AnkiConnect, which cannot leave out the rendered question and answer
        infos = await a.anki.invoke("cardsInfo", cards=ids)
    return [info for info in infos if info]


async def _weak_cards(a: App, scope: str, window_days: int, limit: int) -> str:
    """Rank the notes the user struggles with most."""
    ids = await a.anki.invoke("findCards", query=_query(scope, WEAK.format(days=window_days)))
    if not ids:
        return (
            "No weak cards among those not suspended: nothing was answered wrong, lapsed often, flagged red or marked "
            "as a leech."
        )
    candidates = len(ids)
    leeches = set(await a.anki.invoke("findCards", query=_query(scope, "tag:leech")))
    if candidates > MAX_CANDIDATES:
        # What the user flagged first, then what has another clear signal (failed lately, leech), then the newest.
        red = set(await a.anki.invoke("findCards", query=_query(scope, "flag:1")))
        clearest = set(await a.anki.invoke("findCards", query=_query(scope, CLEAREST.format(days=window_days))))
        ids = sorted(ids, key=lambda i: (i not in red, i not in clearest, -i))[:MAX_CANDIDATES]
    infos, logs = await _cards(a, ids), await _review_logs(a, ids)

    since = int((time.time() - window_days * DAY) * 1000)
    rows = [(card_stats(info, logs.get(str(info["cardId"]), []), since), info) for info in infos]
    times = [s.median_seconds for s, _ in rows if s.median_seconds]
    typical = median(times) if times else None

    def rank(s: CardStats) -> tuple[bool, float]:
        return "FLAGGED" in s.flags, s.score

    worst: dict[int, tuple[CardStats, dict[str, Any], bool]] = {}  # one card stands for its note
    for s, info in rows:
        nt = await a.note_types.of(info)
        s.flags = content_flags(dict(numbering.in_order(info)), nt.kind == "cloze")
        if typical and s.median_seconds and s.median_seconds > 2 * typical:
            s.flags.append("SLOW")
        if s.card_id in leeches:
            s.flags.append("LEECH")
        if info.get("flags") == RED:
            s.flags.append("FLAGGED")
        s.score = score(s)
        if s.note_id not in worst or rank(s) > rank(worst[s.note_id][0]):
            worst[s.note_id] = (s, info, nt.kind == "cloze")

    ranked = sorted(worst.values(), key=lambda t: rank(t[0]), reverse=True)[:limit]
    basis = [count(candidates, "candidate card"), f"last {count(window_days, 'day')}"]
    if candidates > len(ids):
        basis.insert(1, f"only the {len(ids)} with the clearest signal were ranked")
    lines = [
        f"Weak notes: {len(ranked)} of {len(worst)}, first those flagged red, then the worst ({', '.join(basis)}).",
        "Per note: its card number if it has one, deck, score (0-1), share of 'again' answers, lapses,",
        "FSRS difficulty D (0-1), median answer time, flags.",
    ]
    for i, (s, info, is_cloze) in enumerate(ranked, start=1):
        number = f" #{found[1]}" if (found := numbering.find(info)) else ""
        parts = [
            f"{i}. note {s.note_id}{number}" + (f" (c{s.ord + 1})" if is_cloze else ""),
            info["deckName"],
            f"score {s.score:.2f}",
            f"again {s.again_rate:.0%} of {s.reviews}",
            f"lapses {s.lapses}",
        ]
        if s.difficulty is not None:
            parts.append(f"D {s.difficulty:.2f}")
        if s.median_seconds:
            parts.append(f"{s.median_seconds:.0f}s")
        if s.flags:
            parts.append(",".join(s.flags))
        content = " | ".join(f"{name}: {truncate(text, 80)}" for name, text in numbering.shown(info)[:2])
        lines.append(" · ".join(parts) + " | " + content)
    return "\n".join(lines)


async def _health(a: App, scope: str, days: int) -> str:
    """Card counts, leeches, plugin cards never studied, reviews per day and true retention."""
    base = f"({scope})" if scope else "deck:*"
    queries = {
        "total": base,
        "new": f"{base} is:new",
        "suspended": f"{base} is:suspended",
        "leeches": f"{base} tag:leech",
        "unstudied": f"{base} tag:{CREATED_TAG} is:new",
        # One day more: Anki counts days from four in the morning, 'since' below counts hours.
        "reviewed": f"{base} rated:{days + 1}",
    }
    results = await a.anki.multi([("findCards", {"query": q}) for q in queries.values()])
    found: dict[str, list[int]] = {}
    for key, result in zip(queries, results, strict=True):
        if isinstance(result, AnkiError):
            raise ToolError(f"Search failed ({queries[key]}): {result}")
        found[key] = result
    if not found["total"]:
        return ""

    reviewed = found["reviewed"][:MAX_REVIEWED]
    logs = await _review_logs(a, reviewed)
    since = int((time.time() - days * DAY) * 1000)
    entries = [r for log in logs.values() for r in log if r["id"] >= since and r["ease"] > 0]
    answers = [r for r in entries if _is_review(r)]
    again = sum(1 for r in answers if r["ease"] == 1)
    minutes = sum(r["time"] for r in entries) / 60000

    total, new, suspended, leeches = (len(found[k]) for k in ("total", "new", "suspended", "leeches"))
    pace = f"{len(entries) / days:.0f} a day, {minutes / days:.0f} min a day"
    lines = [
        f"Scope: {scope or 'whole collection'}",
        f"Cards: {total}, of them new {new}, suspended {suspended}, leeches {leeches}",
        f"Added by this plugin but never studied: {len(found['unstudied'])}",
        f"Last {count(days, 'day')}: {count(len(entries), 'review')}, {pace}",
    ]
    if answers:
        lines.append(f"True retention: {1 - again / len(answers):.0%} on {count(len(answers), 'review answer')}")
    if len(found["reviewed"]) > len(reviewed):
        lines.append(
            f"The last two lines count {len(reviewed)} of the {len(found['reviewed'])} cards reviewed: narrow the "
            "scope or the days for exact numbers."
        )
    return "\n".join(lines)


@tool("Study statistics", READ_ONLY)
async def stats(
    ctx: Ctx,
    scope: Annotated[
        str, Field(description="Anki search that limits the cards, e.g. 'deck:GAD' or '\"deck:Biology 1\"'")
    ] = "",
    days: Annotated[int, Field(ge=1, le=365)] = 60,
    weak_limit: Annotated[int, Field(ge=0, le=100, description="How many weak notes to list; 0 for none")] = 25,
) -> str:
    """How the collection is doing, and the notes the user struggles with most.

    Health: card counts, reviews per day, true retention.
    Weak notes: those the user flagged red, then by again rate, lapses and FSRS difficulty, with flags that hint
    at the cause.
    """
    a = app(ctx)
    parts = [await _health(a, scope, days)]
    if not parts[0]:
        return await no_match(a.anki, "cards", scope) if scope else "There are no cards in Anki yet."
    if weak_limit:
        parts.append(await _weak_cards(a, scope, days, weak_limit))
    return "\n\n".join(parts)
