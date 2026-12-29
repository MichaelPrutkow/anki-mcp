"""The card rules a program can check. They read a card's text, so drafts, card files and notes from Anki are judged
alike. An error has to be fixed before the card goes anywhere, a hint is fixed or left for a reason.

The limits come from a thousand cards that were written by hand and studied: none of them breaks an error rule, and
one in six gets a hint. The language-specific parts are the small tables marked LANGUAGE.
"""

import difflib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from anki_mcp.cardtext import Card, bold, cloze_spans, code_blocks, formulas, pictures, plain, to_html, words

LINE, LINES = 40, 14  # characters and lines of code that fit on a phone
# Words that are fine, and words from which it is an error. Aim for about 20 on each side.
LIMITS = {"Explain": (75, 90)}
SIDE = (32, 45)
ANSWER = 12  # words of the bold short answer. In 1,000 good cards the median is 5, nine in ten have at most 11
GAPS, GAP = 3, 8  # gaps on a note, and words in one
SIMILAR = 0.84  # difflib ratio from which two questions count as the same
NOT_SHOWN = ("Source", "ID")  # fields of the plugin's note types that no card shows

# LANGUAGE of the cards. Each pattern names what it stands for, the message is built from it.
_YES_NO = re.compile(  # "Was" alone would also hit the German "Was ...?", which asks for a thing
    r"^(is|are|were|does|do|did|can|could|has|have|should|will|would|must|was (the|a|an|it|this|that|there|he|she)|"
    r"ist|sind|war|hat|haben|kann|können|darf|muss|müssen|gilt|gibt|wird|werden|stimmt|braucht)\b(?!.*\b(why|warum)\b)",
    re.IGNORECASE,
)
_ASKS_FOR_A_LIST = re.compile(
    r"\b(name|list|give|what are|which are|nenne|zähle|welche)\b[^.?]{0,25}\b(all|the (two|three|four|five|six)|"
    r"two|three|four|five|six|alle|zwei|drei|vier|fünf|sechs)\b",
    re.IGNORECASE,
)
_WORDING = [
    (
        r"(?i)\b(slide|lecture|professor|exam|textbook|folie|vorlesung|klausur|skript|übungsblatt)\b",
        "talks about its source: that goes into Source, or away",
    ),
    (r"—|\s–\s", "is a dash used as a pause: write a comma, a colon or two sentences"),
    (r"→|⇒|➜", "is an arrow in running text: write what happens"),
    (
        r"(?i)\b(crucial|plays a (key|vital|central) role|it is important to|spielt eine (zentrale|wichtige) rolle)\b",
        "is filler: leave it out",
    ),
    (r"(?i)\bnot (just|only)\b[^.]*\bbut\b|\bnicht nur\b[^.]*\bsondern\b", "is 'not only X but Y': say what it is"),
]
_LOOSE_LATEX = re.compile(r"\\[a-zA-Z]{2,}|\w_\{|\^\{")
_HTML = re.compile(
    r"</?(?:div|span|p|ul|ol|li|pre|code|table|tr|td|th|font|strong|em|h[1-6]|a|hr)\b[^>]*>", re.IGNORECASE
)
_COMMA = re.compile(r",(?!\d)")  # not the one of "1,5"


@dataclass
class Finding:
    card: str  # its number, or the line it starts in
    level: str  # "error": fix it, "check": fix it or have a reason
    text: str
    code: str = ""  # a short name for the kinds that statistics list
    other: str = ""  # the card this one was compared with


def _content_words(text: str) -> set[str]:
    return set(re.findall(r"\w{4,}", text.lower()))


def _reads_like_a_list(answer: str) -> bool:
    """Whether this is "Rom, Paris, Wien": a sentence has longer parts between its commas."""
    parts = _COMMA.split(answer)
    return len(parts) > 2 and all(len(part.split()) <= 4 for part in parts[1:-1])


def check(
    card: Card,
    names: Sequence[str],
    cloze: bool,
    strict: bool = True,
    has_picture: Callable[[str], bool] | None = None,
    label: str = "",
) -> list[Finding]:
    """What is wrong with one card. 'names' are the fields of its note type, the question first.

    strict: the card is in the plugin's design, which is made for short cards. There a side that is too long or a
    line of code that is too wide is an error. In a note type of the user's it is a hint: they may want it that way.
    """
    found: list[Finding] = []
    label = label or card.label

    def error(text: str) -> None:
        found.append(Finding(label, "error", text))

    def look(text: str, code: str = "") -> None:
        found.append(Finding(label, "check", text, code))

    def over(text: str, code: str = "") -> None:
        error(text) if strict else look(text, code)

    first = names[0]
    second = "Back" if "Back" in names else names[1] if len(names) > 1 else ""
    question, back = card.fields.get(first, ""), card.fields.get(second, "")
    if not question.strip() or (not cloze and second and not back.strip()):
        error(f"{first if not question.strip() else second} is empty")
        return found

    shown = {name: text for name, text in card.fields.items() if name not in NOT_SHOWN}
    for name, text in shown.items():
        n = words(text)
        fine, most = LIMITS.get(name, SIDE)
        if name in (first, second, "Explain"):
            where = "split the card or move the rest into Explain" if strict and name != "Explain" else "split the card"
            code = {first: "LONG_QUESTION", second: "LONG_ANSWER"}.get(name, "")
            if n > most:
                over(f"{name} has {n} words, at most {most}: {where}", code)
            elif n > fine:
                look(f"{name} has {n} words: aim for 20, {where}" if code else f"Explain has {n} words", code)
        if text.count("```") % 2:
            error(f"{name}: a code block is never closed, it needs a line with ``` at its end")
        for language, source in code_blocks(text):
            lines = re.sub(r"\{\{c\d+::|\}\}|\*\*|==", "", source).split("\n")
            if (longest := max(map(len, lines))) > LINE:
                over(
                    f"{name}: a line of {language or 'code'} has {longest} characters, a phone shows {LINE}: break "
                    "it after an operator or shorten the names"
                )
            if len(lines) > LINES:
                look(f"{name}: {len(lines)} lines of code, a phone shows {LINES}: write ... for what does not matter")
        prose = plain(text)
        if m := _LOOSE_LATEX.search(prose):
            error(
                f"{name}: LaTeX outside a formula, it shows as typed: put '{m[0]}' into $...$, or into `...` if it is code"
            )
        if m := _HTML.search(prose):
            error(
                f"{name}: '{m[0]}' shows as typed. A card's text is Markdown: **bold**, `code`, a ``` block, '- ' "
                "for a list, | a | b | for a table"
            )
        if any(re.search(r"[äöüßÄÖÜ]", formula) for formula in formulas(text)):
            look(f"{name}: MathJax has no ä, ö, ü, ß and shows another font: put the word next to the formula")
        for pattern, why in _WORDING:
            if (m := re.search(pattern, prose)) and name != "Source":
                look(f"{name}: '{m[0].strip()}' {why}")
        for picture in pictures(text):
            if has_picture and not has_picture(picture):
                error(f"{name}: there is no picture {picture}")

    asked = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", "".join(re.split(r"```.*?```", question, flags=re.DOTALL))).strip()
    sentences = [s for s in re.split(r"(?<=[.!?:])\s+|\n+", asked) if s]
    if not cloze:
        if sentences and _YES_NO.match(sentences[-1]):
            look(f"a yes/no question is a coin flip: ask for the reason or the consequence: {sentences[-1]}", "YES_NO")
        if sentences and _ASKS_FOR_A_LIST.search(sentences[-1]):
            look(
                "asks for a list: give every item a card of its own, each with a situation that only it fits",
                "LIST_LIKE",
            )
        answers = bold(back)
        if not answers and not re.search(r"\$\$|\\\[|```|!\[", back):
            if strict:
                look("no bold short answer on the back: begin it with the few words that earn the point, in **bold**")
            elif _reads_like_a_list(plain(back)):
                look("the answer reads like a list: give every item a card of its own", "LIST_LIKE")
        if len(answers) > 2:
            look("more than two bold parts on the back: is this one fact?")
        if answers and words(answers[0]) > ANSWER:
            look(
                f"the short answer has {words(answers[0])} words: is there a shorter one, or are these two facts?",
                "LONG_ANSWER",
            )
        for answer in answers:
            said = _content_words(answer)
            if len(said) >= 3 and said <= _content_words(question):
                look(f"the question already says the answer: {answer}")
    else:
        try:
            gaps = cloze_spans(question)
        except ValueError as problem:
            error(str(problem))
            return found
        numbers = sorted({n for _, _, n, _ in gaps})
        if not numbers:
            error(f"{first} has no gap: write {{{{c1::hidden}}}}")
        elif numbers != list(range(1, len(numbers) + 1)):
            error(f"the gaps are numbered {numbers}, not 1, 2, 3: number them in order")
        if len(numbers) > GAPS:
            look(
                f"{len(numbers)} gaps on one note: the learner reads the same sentence {len(numbers)} times",
                "MANY_CLOZES",
            )
        for _, _, n, hidden in gaps:
            if words(hidden.partition("::")[0]) > GAP:
                look(f"c{n} hides {words(hidden.partition('::')[0])} words: ask for the part worth recalling")
        _hints(to_html(question), look)
    if (gloss := card.fields.get("Gloss")) and strict and not re.fullmatch(r"\(.+ = .+\)", gloss):
        look("Gloss reads like (TTL = time to live)")
    return found


def _hints(made: str, look: Callable[..., None]) -> None:
    """A gap whose '::' is rather code than the start of its hint. In code and in formulas the card's HTML has the
    colons apart already, so what is left stands in a sentence."""
    for _, _, n, hidden in cloze_spans(made):
        own = hidden
        for start, end, _, _ in reversed(cloze_spans(hidden)):
            own = own[:start] + own[end:]
        if own.count("::") > 1 or re.search(r"\b(?:std|boost|crate|self|super)::", own):
            look(f"c{n}: Anki shows what follows '::' as the hint of the gap. Is it code? Then put it in backticks")
        _hints(hidden, look)


def _bare(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


Entry = tuple[str, Card, Sequence[str], bool]  # what a card is called, the card, its fields, whether it has gaps


def check_together(cards: Sequence[Entry], similar: bool = True) -> list[Finding]:
    """The cards against each other: a number used twice, two that ask the same (similar=False leaves that to the
    caller), one that gives away the answer of another, too many gaps."""
    found: list[Finding] = []
    seen: set[str] = set()
    for label, card, _, _ in cards:
        if card.id and card.id in seen:
            found.append(Finding(label, "error", f"the number {card.id} is taken: the learner's progress hangs on it"))
        seen.add(card.id)
    asked = [
        (label, card, card.fields.get(names[0], ""), _bare(card.fields.get(names[0], "")))
        for label, card, names, _ in cards
    ]
    shown = [pictures(question) for _, _, question, _ in asked]
    said = [_content_words(text) for _, _, _, text in asked]
    # Each question against those before it: difflib prepares the second text of a pair, so that one stays while
    # the first ones change. 500 cards take about a second.
    same: dict[int, list[int]] = {}
    matcher = difflib.SequenceMatcher(None)
    for j, (_, _, _, text2) in enumerate(asked if similar else []):
        matcher.set_seq2(text2)
        for i in range(j):
            if len(asked[i][3]) < 12 or shown[i] != shown[j]:
                continue
            matcher.set_seq1(asked[i][3])
            if matcher.real_quick_ratio() > SIMILAR and matcher.quick_ratio() > SIMILAR and matcher.ratio() > SIMILAR:
                same.setdefault(i, []).append(j)
    for i, (label, card, _, text) in enumerate(asked):
        for j in same.get(i, []):
            other = asked[j][0]
            found.append(Finding(label, "check", f"asks almost the same as {other}: which one goes?", other=other))
        for answer in bold(card.fields.get("Back", "")):
            told = _bare(answer)
            if len(told) <= 11:
                continue
            for j, (other, other_card, _, text2) in enumerate(asked):
                # The same term elsewhere is fine, the same subject with it is not.
                if other_card is not card and f" {told} " in f" {text2} " and len(said[i] & said[j]) >= 4:
                    gives = f"the question of {other} gives this answer away: {answer}"
                    found.append(Finding(label, "check", gives, other=other))
    clozes = sum(cloze for _, _, _, cloze in cards)
    if len(cards) >= 20 and clozes > len(cards) / 4:
        found.append(
            Finding("all", "check", f"{clozes} of {len(cards)} notes are gaps: most of them ask better as a question")
        )
    return found


def flags(found: Sequence[Finding]) -> list[str]:
    """The short names of what was found, for a line of statistics."""
    return list(dict.fromkeys(finding.code for finding in found if finding.code))
