"""Cards as plain text: the format Claude writes and reads, and the HTML that Anki stores.

    ## basic | id: 01-03 | tags: trap prio-A
    Front: Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?
    Back: **Both read 0 before either writes.** `n += 1` is three steps: read, add, write.
    Explain: ...
    Why: what the learner loses without this card (for the author, never sent to Anki)

A field is light Markdown. to_html() turns it into what Anki renders, to_text() reads it back from a note. Standard
library only, so a package can be built where neither Anki nor the server's other dependencies are.
"""

import html
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from anki_mcp.mathjax_names import MACROS

FOR_THE_AUTHOR = ("Why", "Exam", "Replaces")  # notes in a card file that never reach Anki
KINDS = ("basic", "cloze")  # after "##": the default note type of that kind. Anything else names a note type


@dataclass
class Card:
    kind: str  # "basic", "cloze" or the name of a note type, as written after "##"
    id: str = ""  # the number its review history hangs on, like 01-07
    deck: str = ""
    tags: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)  # field name -> text, in the order of the file
    notes: dict[str, str] = field(default_factory=dict)  # Why, Exam, Replaces
    line: int = 0
    nid: int = 0  # the note in Anki, for a card that was exported from there and has no number of its own

    @property
    def label(self) -> str:
        return self.id or f"line {self.line}"


# --- reading ---------------------------------------------------------------------------------------------------------

_CARD_START = re.compile(r"^##(?!#)(.*)$")
_NAME = re.compile(r"^([^:\n]{1,80}?)[ \t]*:[ \t]?(.*)$")
_FENCE_MARK = re.compile(r"^[ \t]*```")
_IN_THE_HEAD = {"tag", "tags", "deck", "note type", "id"}  # what belongs into the "##" line, typed as a field
_FENCE_AFTER_NAME = re.compile(r"^[^:\n`]{1,80}?:[ \t]?```[\w+#-]*[ \t]*$")  # "Front: ```python"
# What stands after "##" -> the name of the note type and its fields, or what is wrong.
Fields = Callable[[str], tuple[str, Sequence[str]] | str]


Block = tuple[int, str, list[tuple[int, str]]]  # the line of a card's "##", what follows it, the lines below


def _turns(line: str, fenced: bool) -> bool:
    """Whether a code block begins or ends in this line. One may begin right after the name of a field."""
    return bool(_FENCE_MARK.match(line) or not fenced and _FENCE_AFTER_NAME.match(line))


def blocks(text: str, preamble: bool = False) -> tuple[list[Block], list[str]]:
    """The cards of a text, and what is no card.

    A "##" inside a code block is code. A file may begin with a title or a note (preamble=True), a tool call may
    not: there it is mostly a card whose "##" got lost. Not splitlines(): it also breaks at a form feed or "\\r",
    all that is left of a \\frac or \\rho that lost its backslash in JSON and can still be repaired.
    """
    found: list[Block] = []
    problems: list[str] = []
    fenced = False
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        if not fenced and (m := _CARD_START.match(line)):
            found.append((number, m[1], []))
        elif found:
            found[-1][2].append((number, line))
        elif line.strip() and not preamble:
            problems.append(
                f"line {number}: text before the first card. Each card starts with '## basic' or '## cloze'"
            )
        if _turns(line, fenced):
            fenced = not fenced
    if not found and not problems:
        problems.append("no card. Each card starts with a line '## basic' or '## cloze'")
    return found, problems


def head(text: str) -> tuple[Card, list[str]]:
    """'basic | id: 01-03 | deck: Biology | tags: trap prio-A' as a card without fields, and what is wrong in it."""
    card, problems = Card(""), []
    for part in text.split("|"):
        key, colon, value = part.partition(":")
        key, value = key.strip().lower(), value.strip()
        if not colon:
            card.kind = part.strip() or card.kind
        elif key == "id":
            card.id = value
        elif key == "deck":
            card.deck = value
        elif key == "tags":
            card.tags = value.split()
        elif key == "nid" and value.isdigit():
            card.nid = int(value)
        else:
            problems.append(f"'{part.strip()}' is not 'id: <number>', 'deck: <name>' or 'tags: <a b>'")
    return card, problems


def _misnamed(word: str, names: Sequence[str]) -> bool:
    """Whether a line begins like a field of the card and is none: "Extra:" for "Back Extra:", or the other way."""
    typed = set(word.split())
    return len(typed) <= 3 and any(typed & set(name.lower().split()) for name in names)


def body(
    card: Card, lines: list[tuple[int, str]], names: Sequence[str], known: Sequence[str] = (), called: str = ""
) -> list[str]:
    """Fill the fields of a card from the lines below its "##". Returns what is wrong.

    'names' are the fields of its note type, 'called' is its name. A field runs until the next field name or the
    next card, and a line in it that begins with a space is content, whatever it looks like. 'known' are names that
    look like fields and are none here, such as Explain for a note type without it: Claude gets to hear of them
    instead of finding the line inside the field before.
    """
    has = f"{called or 'The card'} has: {', '.join(names)}"
    lookup = {name.lower(): name for name in names}
    author = {name.lower(): name for name in FOR_THE_AUTHOR if name.lower() not in lookup}
    elsewhere = {name.lower() for name in known} - set(lookup)
    other = elsewhere | _IN_THE_HEAD
    problems: list[str] = []
    current: tuple[dict[str, str], str] | None = None
    fenced = False
    for number, line in lines:
        content = fenced or (current is not None and line[:1].isspace())
        m = None if content else _NAME.match(line)
        word = m[1].strip().lower() if m else ""
        if m and (word in lookup or word in author):
            target = card.fields if word in lookup else card.notes
            name = lookup.get(word) or author[word]
            if name in target:
                problems.append(
                    f"{name} appears twice, again in line {number}. If that line is content, begin it with a space"
                )
            target[name] = m[2]
            current = (target, name)
        elif m and not line[0].isspace() and (word in other or _misnamed(word, names)):
            only = " Only the note types of the plugin's card design have it." if word in elsewhere else ""
            problems.append(
                f"line {number}, '{m[1].strip()}:' is no field. {has}.{only} Tags, deck and id go into the '##' "
                "line. If the line is content, begin it with a space"
            )
        elif current:
            current[0][current[1]] += "\n" + line
        elif line.strip():
            problems.append(f"line {number} is not 'Field: content'. {has}")
            break
        if _turns(line, fenced):
            fenced = not fenced
    card.fields = {name: text.strip("\n").rstrip() for name, text in card.fields.items() if text.strip()}
    card.notes = {name: text.strip() for name, text in card.notes.items() if text.strip()}
    if not card.fields and not problems:
        problems.append(f"no fields. {has}")
    return problems


def read_cards(text: str, fields_of: Fields, preamble: bool = False) -> tuple[list[Card], list[str]]:
    """The cards of a text, and every problem with the line it is in. fields_of() says which fields a card has."""
    found, problems = blocks(text, preamble)
    cards = []
    for index, (number, top, lines) in enumerate(found, start=1):
        card, wrong = head(top)
        card.line = number
        label = f"card {index} (line {number})" if not card.id else f"card {card.id} (line {number})"
        found_type = fields_of(card.kind)
        if isinstance(found_type, str):
            problems.append(f"{label}: {found_type}")
            continue
        wrong += body(card, lines, found_type[1], known=PLUGIN_FIELDS, called=found_type[0])
        problems += [f"{label}: {problem}" for problem in wrong]
        cards.append(card)
    return cards, problems


PLUGIN_FIELDS = ("Front", "Text", "Back", "Explain", "Context", "Gloss", "Source")


def _as_content(text: str, names: Sequence[str]) -> str:
    """The text of a field for a file: a line that would be read as a new card or as a field gets a space in
    front, which no card shows."""
    taken = {name.lower() for name in (*names, *PLUGIN_FIELDS, *FOR_THE_AUTHOR)} | _IN_THE_HEAD
    lines, fenced = text.split("\n"), False
    for i, line in enumerate(lines):
        m = None if fenced or not i or line[:1].isspace() else _NAME.match(line)
        word = m[1].strip().lower() if m else ""
        if i and not fenced and (_CARD_START.match(line) or m and (word in taken or _misnamed(word, names))):
            lines[i] = " " + line
        if _FENCE_MARK.match(line):  # in the first line too: there it stands right after the field's name
            fenced = not fenced
    return "\n".join(lines)


def write_card(card: Card, names: Sequence[str] = ()) -> str:
    """A card as the text that read_cards() reads. 'names' are the fields of its note type, also the empty ones."""
    top = [card.kind]
    top += [f"nid: {card.nid}"] if card.nid else []
    top += [f"id: {card.id}"] if card.id else []
    top += [f"deck: {card.deck}"] if card.deck else []
    top += [f"tags: {' '.join(card.tags)}"] if card.tags else []
    lines = ["## " + " | ".join(top)]
    names = (*names, *card.fields)
    lines += [f"{name}: {_as_content(text, names)}" for name, text in (card.fields | card.notes).items()]
    return "\n".join(lines)


# --- Markdown to HTML ------------------------------------------------------------------------------------------------

_FENCE = re.compile(r"[ \t]*```([\w+#-]*)\n(.*?)\n?[ \t]*```", re.DOTALL)
_TICKS = re.compile(r"`([^`\n]+)`")
_MATH = re.compile(
    r"(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<!\\)\$(?!\s)(.+?)(?<![\\\s])\$(?!\d)|\\\[(.+?)\\\]|\\\((.+?)\\\)", re.DOTALL
)
_IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
_SRC = r"""\s+src=(?:"([^"<>]+)"|'([^'<>]+)'|([^\s"'<>]+))\s*/?"""
_IMG_TAG = re.compile(rf"&lt;img{_SRC}&gt;", re.IGNORECASE)  # the tag as it reads once the text is escaped
_IMG_TYPED = re.compile(rf"<img{_SRC}>", re.IGNORECASE)
_SIMPLE_TAG = re.compile(r"&lt;(/?(?:b|i|u|sub|sup)|br\s*/?)&gt;", re.IGNORECASE)  # typed as HTML, and meant as it
_CLOZE = re.compile(r"\{\{c(\d+)::")

# Keywords per language, and how a comment starts. Three colours are all a card needs, and the same text gives the
# same HTML on every computer, which a package that updates cards depends on.
_C_LIKE = "break case char const continue default do double else enum float for if int long return short signed "
_C_LIKE += "sizeof static struct switch typedef union unsigned void while"
_KEYWORDS = {
    "python": "and as assert async await break class continue def del elif else except finally for from global if import "
    "in is lambda None nonlocal not or pass raise return True False try while with yield",
    "java": "abstract boolean break case catch char class continue default do double else enum extends final finally "
    "float for if implements import int interface long new null package private protected public return short static "
    "super switch this throw throws true false try void while",
    "sql": "select from where and or not exists in group by having order as with recursive union all intersect except "
    "insert into values update set delete create table view index primary key foreign references on null left right "
    "full outer inner natural join is like between distinct case when then else end count sum avg min max over "
    "partition within integer varchar",
    "c": _C_LIKE + " extern goto inline register restrict volatile NULL",
    "cpp": _C_LIKE + " auto bool catch class constexpr delete explicit false friend inline namespace new noexcept "
    "nullptr operator override private protected public template this throw true try using virtual",
    "csharp": _C_LIKE + " abstract async await bool catch class false finally foreach in interface is namespace new "
    "null out override private protected public readonly ref string this throw true try using var virtual",
    "javascript": "async await break case catch class const continue default delete do else export extends false "
    "finally for from function if import in instanceof let new null of return static super switch this throw true "
    "try typeof undefined var void while yield",
    "typescript": "any as async await boolean break case catch class const continue default delete do else enum "
    "export extends false finally for from function if implements import in instanceof interface let new null "
    "number of private protected public readonly return static string super switch this throw true try type typeof "
    "undefined var void while yield",
    "go": "break case chan const continue default defer else fallthrough false for func go goto if import interface "
    "map nil package range return select struct switch true type var",
    "rust": "as async await break const continue crate dyn else enum extern false fn for if impl in let loop match "
    "mod move mut pub ref return self Self static struct super trait true type unsafe use where while",
    "kotlin": "as break by class companion continue data do else false finally for fun if import in interface is "
    "null object override package private protected public return super this throw true try val var when while",
    "swift": "as break case catch class continue default defer do else enum extension false for func guard if "
    "import in init let nil private protocol public return self static struct super switch throw true try var "
    "where while",
    "bash": "case do done elif else esac fi for function if in local return then until while export",
    "haskell": "case class data deriving do else if import in infix instance let module newtype of then type where",
    "r": "break else FALSE for function if in Inf NA NaN next NULL repeat return TRUE while",
    "matlab": "break case catch continue else elseif end for function if otherwise return switch try while",
}
_SLASHES = ("c", "cpp", "csharp", "java", "javascript", "typescript", "go", "rust", "kotlin", "swift")
_COMMENT: dict[str, str] = {name: "//" for name in _SLASHES}
_COMMENT |= {"python": "#", "bash": "#", "r": "#", "sql": "--", "haskell": "--", "matlab": "%"}
_ALIASES = {"py": "python", "js": "javascript", "ts": "typescript", "c++": "cpp", "c#": "csharp", "cs": "csharp"}
_ALIASES |= {
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "golang": "go",
    "rs": "rust",
    "kt": "kotlin",
    "hs": "haskell",
}
_ALIASES |= {"octave": "matlab", "postgresql": "sql", "mysql": "sql", "sqlite": "sql"}


def language(name: str) -> str:
    """The name the keywords of a language are kept under: "py" is "python"."""
    name = name.lower()
    return _ALIASES.get(name, name)


def _emphasis(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)
    return re.sub(r"==(\S(?:.*?\S)?)==", r"<mark>\1</mark>", text, flags=re.DOTALL)


def _emphasis_in_code(line: str) -> str:
    """**x** and ==x== in a line of code. There the signs are operators too: x**2 + y**2, a == b == c and **kwargs
    stay as they are, because an operator follows a name or has a space after it."""
    line = re.sub(r"(?<![\w)\]])\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", line)
    return re.sub(r"(?<![\w)\]])==(\S(?:.*?\S)?)==", r"<mark>\1</mark>", line)


def _code(name: str, source: str) -> str:
    """A block with keywords, strings and comments in their colours. **x** and ==x== still work in it."""
    name = language(name)
    words = set(_KEYWORDS.get(name, "").split())
    comment = re.escape(_COMMENT[name]) + ".*$" if name in _COMMENT else "(?!)"
    token = re.compile(rf"(?P<k>{comment})|(?P<s>\"[^\"\n]*\"|'[^'\n]*')|(?P<w>[^\W\d]\w*)")
    if not words:  # a protocol, a schema or an unknown language: an apostrophe there opens no string
        token = re.compile("(?!)")

    def coloured(m: re.Match[str]) -> str:
        text = html.escape(m[0], quote=False)
        if m.lastgroup == "w" and (m[0].lower() if name == "sql" else m[0]) not in words:
            return text
        return f'<span class="{m.lastgroup}">{text}</span>'

    lines = []
    for line in source.split("\n"):
        done, out = 0, ""
        for m in token.finditer(line):
            out += html.escape(line[done : m.start()], quote=False) + coloured(m)
            done = m.end()
        lines.append(_emphasis_in_code(out + html.escape(line[done:], quote=False)))
    named = f" lang-{name}" if re.fullmatch(r"[a-z0-9]+", name) else ""
    return f'<pre class="code{named}">{"<br>".join(lines)}</pre>'


def _table(rows: list[str], cell: Callable[[str], str]) -> str:
    cells = [[c.strip() for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))] for row in rows]
    top = len(cells) > 1 and all(re.fullmatch(r":?-+:?", c) for c in cells[1])
    out = "".join(f"<th>{cell(c)}</th>" for c in cells[0]) if top and any(cells[0]) else ""
    out = f"<tr>{out}</tr>" if out else ""
    for row in cells[2:] if top else cells:
        out += "<tr>" + "".join(f"<td>{cell(c)}</td>" for c in row) + "</tr>"
    return f'<table class="t">{out}</table>'


def cloze_spans(text: str) -> list[tuple[int, int, int, str]]:
    """(start, end, number, hidden text) of every deletion. Braces are counted: \\frac{1}{2} may stand in one."""
    found, at = [], 0
    while m := _CLOZE.search(text, at):
        depth, i = 0, m.end()
        while i < len(text) and not (depth == 0 and text.startswith("}}", i)):
            i += text[i] == "\\"
            depth += {"{": 1, "}": -1}.get(text[i : i + 1], 0)
            i += 1
        if i >= len(text):
            raise ValueError(f"c{m[1]} is never closed: }}}} is missing")
        found.append((m.start(), i + 2, int(m[1]), text[m.end() : i]))
        at = i + 2
    return found


def to_html(text: str) -> str:
    """What the learner sees of a field, as the HTML that Anki stores.

    Formulas, code and the marks of gaps are put aside as single private-use characters while the rest is escaped
    and formatted, so no rule ever sees the inside of another one.
    """
    kept: list[str] = []
    opens: set[str] = set()  # the "{{c1::" of every gap, as the character that stands in for it
    closes: set[str] = set()

    def keep(piece: str) -> str:
        kept.append(piece)
        return chr(0xE000 + len(kept) - 1)

    def gaps(text: str) -> str:
        """Put the marks of every gap aside, also of a gap inside another one."""
        for start, end, number, hidden in reversed(cloze_spans(text)):
            first, last = keep(f"{{{{c{number}::"), keep("}}")
            opens.add(first)
            closes.add(last)
            text = text[:start] + first + gaps(hidden) + last + text[end:]
        return text

    text = re.sub(r"[\ue000-\uf8ff]", "", text.replace("\r\n", "\n"))
    try:
        text = gaps(text)
    except ValueError:  # the check says so; the card shows the gap as it was typed
        kept, opens, closes = [], set(), set()

    def code(m: re.Match[str]) -> str:
        short = ' class="n"' if len(m[1]) < 25 else ""  # a short one never breaks across lines
        return keep(f"<code{short}>{html.escape(m[1], quote=False)}</code>")

    def formula(m: re.Match[str]) -> str:
        display, inner = m[1] or m[3], (m[1] or m[2] or m[3] or m[4]).strip()
        inner = html.escape(re.sub(r"\s*\n\s*", " ", inner).replace("<", r"\lt ").replace(">", r"\gt "), quote=False)
        while opens and re.search(r"\{\{|\}\}", inner):  # Anki would take them for the ends of a cloze
            inner = inner.replace("}}", "} }").replace("{{", "{ {")
        return keep(rf"\[{inner}\]" if display else rf"\({inner}\)")

    blocks: set[str] = set()

    def block(piece: str) -> str:
        blocks.add(mark := keep(piece))
        return mark

    text = _FENCE.sub(lambda m: block(_code(m[1], m[2])), text)
    text = _MATH.sub(formula, _TICKS.sub(code, text))
    text = html.escape(text, quote=False)
    text = _IMAGE.sub(lambda m: block(f'<img src="{m[1]}">'), text).replace("\\$", "$")
    text = _IMG_TAG.sub(lambda m: block(f'<img src="{m[1] or m[2] or m[3]}">'), text)
    text = _SIMPLE_TAG.sub(lambda m: "<br>" if m[1].lower().startswith("br") else f"<{m[1].lower()}>", text)

    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        start = i
        while i < len(lines) and lines[i].lstrip().startswith("|"):
            i += 1
        if i > start:
            out.append(block(_table(lines[start:i], _emphasis)))
            continue
        while i < len(lines) and re.match(r"\s*- ", lines[i]):
            i += 1
        if i > start:
            items = "".join(f"<li>{_emphasis(line.strip()[2:])}</li>" for line in lines[start:i])
            out.append(block(f"<ul>{items}</ul>"))
            continue
        out.append(lines[i])
        i += 1
    text = _emphasis("\n".join(out))
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", text)

    # "k = 2", "5 ms" and a formula with its question mark stay on one line: a lone "?" below looks like a mistake.
    text = re.sub(r"(?<!\w)(\w) = (\w+)", "\\1\u00a0=\u00a0\\2", text)
    text = re.sub(r"(\d) (%|[a-zA-Zµ]{1,3}\b)", "\\1\u00a0\\2", text)
    inline = {chr(0xE000 + n) for n, piece in enumerate(kept) if piece.startswith("\\(")}
    if inline:
        text = re.sub(rf"(\(?)([{''.join(inline)}])([.,;:?!)]+| [?])", r'<span class="nb">\1\2\3</span>', text)

    display = {chr(0xE000 + n) for n, piece in enumerate(kept) if piece.startswith("\\[")}
    if alone := "".join(blocks | display):  # they bring their own space, no line break around them
        text = re.sub(rf"\n*([{alone}])\n*", r"\1", text)
    text = text.replace("\n", "<br>")
    marks = opens | closes
    for _ in range(2):  # twice: a table holds formulas that were kept before it
        for n in range(len(kept) - 1, -1, -1):
            if chr(0xE000 + n) not in marks:
                text = text.replace(chr(0xE000 + n), kept[n])
    text = text.replace(f":{html.escape(_NO_HINT)}:", f":{_NO_HINT}:")  # typed the way Anki's manual says
    if marks:
        text = _fit_for_anki(text, opens, closes)
    for mark in marks:
        text = text.replace(mark, kept[ord(mark) - 0xE000])
    return text


_NO_HINT = "<!-- -->"  # between two colons: Anki then does not take what follows for the hint of a gap
_CODE_OR_MATH = re.compile(r"<code\b[^>]*>.*?</code>|\\\(.*?\\\)|\\\[.*?\\\]", re.DOTALL)
_OPENED = (("<pre", "</pre>"), ("<code", "</code>"), ("\\(", "\\)"), ("\\[", "\\]"))


def _fit_for_anki(made: str, opens: set[str], closes: set[str]) -> str:
    """Make the hidden text of every gap safe for the way Anki reads it: the next "}}" ends the gap, and "::"
    begins its hint. A brace of a formula or of code gets a space, so that two never meet. In code and in formulas
    "::" is an operator (std::move, xs[::2]): there an empty comment goes between the colons, which nobody sees.
    """
    parts = re.split(f"([{''.join(opens | closes)}])", made)
    out: list[str] = []
    depth = 0
    for i, part in enumerate(parts):
        if i % 2:
            depth += 1 if part in opens else -1
        elif depth > 0:
            while "}}" in part or "{{" in part:
                part = part.replace("}}", "} }").replace("{{", "{ {")
            if part.startswith("{") and parts[i - 1] in opens:
                part = " " + part
            if part.endswith("}") and parts[i + 1] in closes:
                part += " "
            before = "".join(out)
            if any(before.rfind(opened) > before.rfind(closed) for opened, closed in _OPENED):
                part = part.replace("::", f":{_NO_HINT}:")
            else:
                part = _CODE_OR_MATH.sub(lambda m: m[0].replace("::", f":{_NO_HINT}:"), part)
        out.append(part)
    return "".join(out)


# --- a formula that lost its backslashes on the way --------------------------------------------------------------------

# A LaTeX command written with one backslash in a JSON string loses it if it starts with b, f, r or t: "\text" arrives
# as a tab and "ext", "\frac" as a form feed and "rac". In a card's text a line break is a line break, so "\n" stays.
NEW_BREAK = "\x02"  # a line break that find and replace put into a field: it may be all that is left of a \\neq
_LOST = {"\x08": "b", "\x0c": "f", "\r": "r", "\t": "t", NEW_BREAK: "n"}
_CONTROL = re.compile(r"[\x02\x08\x0c\r\t]([a-zA-Z]+)")
_ANY_MATH = re.compile(r"\$\$.+?\$\$|\$[^$\n]+\$|\\\[.+?\\\]|\\\(.+?\\\)", re.DOTALL)
_SKIPPED = re.compile(rf"{_FENCE.pattern}|{_TICKS.pattern}", re.DOTALL)


def restore_backslashes(text: str) -> tuple[str, list[str]]:
    """Give the formulas of a field back the backslashes that JSON took. Returns the text and what was restored."""
    restored: list[str] = []

    def command(m: re.Match[str]) -> str:
        name = _LOST[m[0][0]] + m[1]
        if name not in MACROS:
            return m[0]
        restored.append("\\" + name)
        return "\\" + name

    parts, done = [], 0
    for code in _SKIPPED.finditer(text):  # a tab in code is a tab
        parts += [_ANY_MATH.sub(lambda m: _CONTROL.sub(command, m[0]), text[done : code.start()]), code[0]]
        done = code.end()
    parts.append(_ANY_MATH.sub(lambda m: _CONTROL.sub(command, m[0]), text[done:]))
    return "".join(parts).replace(NEW_BREAK, "\n"), list(dict.fromkeys(restored))


# --- HTML to Markdown ------------------------------------------------------------------------------------------------

_PRE = re.compile(r"<pre\b([^>]*)>(?:\s*<code\b([^>]*)>)?(.*?)(?:</code>\s*)?</pre>", re.DOTALL | re.IGNORECASE)
_LANGUAGE = re.compile(r"\blang(?:uage)?-([a-zA-Z0-9+#]+)")
_CODE = re.compile(r"<code\b[^>]*>(.*?)</code>", re.DOTALL | re.IGNORECASE)
_FORMULA = re.compile(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", re.DOTALL)
_EDITOR_MATH = re.compile(r"<anki-mathjax\b([^>]*)>(.*?)</anki-mathjax>", re.DOTALL | re.IGNORECASE)
_TABLE_TAG = re.compile(r"<table\b[^>]*>(.*?)</table>", re.DOTALL | re.IGNORECASE)
_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
_CELL = re.compile(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", re.DOTALL | re.IGNORECASE)
_LIST = re.compile(r"<(ul|ol)\b[^>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE)
_ITEM = re.compile(r"<li\b[^>]*>(.*?)(?:</li>|(?=<li\b)|$)", re.DOTALL | re.IGNORECASE)
_PICTURE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))[^>]*>""", re.IGNORECASE)
_NO_BREAK = re.compile(r'<span class="nb">(.*?)</span>', re.DOTALL)
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLOCK = re.compile(r"(<br\s*/?>|</?(?:div|p|h[1-6]|blockquote)\b[^>]*>)", re.IGNORECASE)
_LEFT = re.compile(r"</?[a-zA-Z][^>]*>|<!--.*?-->", re.DOTALL)


def _lines(text: str, line_break: str = "\n") -> str:
    """<br>, <div> and <p> as line breaks, the way a browser lays them out: a block starts and ends a line, and
    the <br> at the end of a block adds none."""
    done, current = [], ""
    for i, part in enumerate(_BLOCK.split(text)):
        if not i % 2:
            current += part
        elif part[:3].lower() == "<br" or current.strip():
            done.append(current)
            current = ""
    return line_break.join([*done, current])


def _marks(text: str) -> str:
    """<b>, <mark> and <i> as their signs, whoever wrote them: Anki's editor says <strong> and <em> on some systems."""
    text = re.sub(r"<(b|strong|mark|i|em)\b[^>]*>\s*</\1>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:b|strong)\b[^>]*>", "**", text, flags=re.IGNORECASE)
    text = re.sub(r"</?mark\b[^>]*>", "==", text, flags=re.IGNORECASE)
    return re.sub(r"<(i|em)\b[^>]*>(.*?)</\1>", r"*\2*", text, flags=re.DOTALL | re.IGNORECASE)


def to_text(value: str) -> str:
    """The text of a field as Claude would have written it. The opposite of to_html() for everything that makes;
    of other HTML, what a card's text cannot hold is left out. faithful() says whether anything was."""
    kept: list[str] = []
    edge = "\uf8ff"  # where a block begins or ends

    def keep(piece: str) -> str:
        kept.append(piece)
        return chr(0xE000 + len(kept) - 1)

    def alone(piece: str) -> str:  # on lines of its own
        return edge + keep(piece) + edge

    def source(inner: str) -> str:
        return html.unescape(_LEFT.sub("", _marks(_BREAK.sub("\n", inner))))

    def pre(m: re.Match[str]) -> str:
        named = _LANGUAGE.search(m[1] + " " + (m[2] or ""))
        return alone(f"```{named[1].lower() if named else ''}\n{source(m[3]).strip(chr(10))}\n```")

    def code(m: re.Match[str]) -> str:
        inner = html.unescape(_LEFT.sub("", _BREAK.sub("\n", m[1])))
        if "\n" in inner.strip("\n"):  # several lines: a block, whatever tag it stood in
            return alone(f"```\n{inner.strip(chr(10))}\n```")
        if not inner.strip() or "`" in inner:  # nothing that backticks could hold: its text stays
            return _LEFT.sub("", m[1])
        return keep(f"`{inner.strip(chr(10))}`")

    def formula(m: re.Match[str]) -> str:
        inner = html.unescape(m[1] if m[1] is not None else m[2]).replace("\\lt ", "<").replace("\\gt ", ">")
        inner = inner.replace(f":{_NO_HINT}:", "::")
        return alone(f"$${inner}$$") if m[1] is None else keep(f"${inner}$")

    def editor_math(m: re.Match[str]) -> str:  # what Anki's own editor stores a formula as
        inner = html.unescape(m[2]).strip()
        return alone(f"$${inner}$$") if "block" in m[1] else keep(f"${inner}$")

    def table(m: re.Match[str]) -> str:
        rows = []
        for row in _ROW.findall(m[1]):
            cells = [_BREAK.sub(" ", cell).replace("\n", " ").strip() for cell in _CELL.findall(row)]
            rows.append("| " + " | ".join(_marks(cell) for cell in cells) + " |")
            if re.match(r"\s*<th\b", row, re.IGNORECASE) and len(rows) == 1:
                rows.append("|" + "---|" * len(cells))
        return edge + "\n".join(rows) + edge

    def items(m: re.Match[str]) -> str:
        found = [_marks(item).strip() for item in _ITEM.findall(m[2]) if item.strip()]
        numbered = m[1].lower() == "ol"  # a card's text has no numbered list: the numbers are written out
        return edge + "\n".join(f"{n}. {item}" if numbered else f"- {item}" for n, item in enumerate(found, 1)) + edge

    def picture(m: re.Match[str]) -> str:
        name = html.unescape(m[1] or m[2] or m[3] or "")
        return alone(f"![]({name})" if re.fullmatch(r"[^\s()]+", name) else f'<img src="{name}">')

    text = re.sub(r"[\ue000-\uf8ff]", "", value)
    text = re.sub(r"<(script|style)\b.*?</\1>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = _PRE.sub(pre, text)
    text = _CODE.sub(code, text).replace("\n", " ")
    text = _EDITOR_MATH.sub(editor_math, _FORMULA.sub(formula, text))
    text = text.replace(f":{_NO_HINT}:", ":" + keep(_NO_HINT) + ":")  # in prose it stays as it was typed
    text = _LIST.sub(items, _TABLE_TAG.sub(table, text))
    text = _PICTURE.sub(picture, text)
    text = _lines(_marks(_NO_BREAK.sub(r"\1", text)))
    text = re.sub(r"<li\b[^>]*>", "\n- ", text, flags=re.IGNORECASE)
    simple = r"</?(?:u|sub|sup)>"
    text = "".join(
        part if i % 2 else _LEFT.sub("", part) for i, part in enumerate(re.split(f"({simple})", text))
    )  # what is left of other markup goes, its text stays
    text = "".join(part if i % 2 else html.unescape(part) for i, part in enumerate(re.split(f"({simple})", text)))
    text = text.replace("\u00a0", " ").replace("$", "\\$")
    text = re.sub(rf"\s*{edge}+\s*", "\n", text)
    text = "\n".join(line.strip() for line in text.split("\n")).strip("\n")
    for _ in range(2):
        for n in range(len(kept) - 1, -1, -1):
            text = text.replace(chr(0xE000 + n), kept[n])
    return text


_INDENT = "\ue0fe"  # stands for a space that a code block begins a line with, while two fields are compared
_PRE_BLOCK = re.compile(r"<pre\b[^>]*>(.*?)</pre>", re.DOTALL | re.IGNORECASE)
_RENAMED = re.compile(r'(<img\b[^>]*?\bsrc="[^"]*?)-[0-9a-f]{40}(\.\w+")')


def _code_as_shown(m: re.Match[str]) -> str:
    """A code block as its lines with their indentation. Its colours and the spelling of its tags do not count:
    the plugin colours a block by itself."""
    inner = _BREAK.sub("\n", m[1].replace("&nbsp;", " ").replace("\u00a0", " ").replace("\r\n", "\n"))
    inner = re.sub(r"</?(?!(?:b|mark)\b)[a-zA-Z][^>]*>", "", inner)
    lines = [re.sub(r"^ +", lambda s: _INDENT * len(s[0]), line.rstrip()) for line in inner.strip("\n").split("\n")]
    return "<pre>" + "<br>".join(lines) + "</pre>"


def _same(value: str) -> str:
    """HTML without what never shows: how a line break or a quote is spelled, the kind of a space, <strong> for
    <b>, the language a code block is marked with (cards made before the plugin had the design carry none)."""
    value = re.sub(r"<(/?)strong\b[^>]*>", r"<\1b>", value)  # also in code, where the next step keeps <b>
    value = _lines(_PRE_BLOCK.sub(_code_as_shown, value).replace("&nbsp;", "\u00a0"), "<br>")
    value = re.sub(r"<(/?)strong\b[^>]*>", r"<\1b>", re.sub(r"<(/?)em\b[^>]*>", r"<\1i>", value))
    value = value.replace("&quot;", '"').replace("&#39;", "'").replace("&#x27;", "'")
    value = re.sub(r'<pre class="code lang-[a-z0-9]+">', '<pre class="code">', value)
    value = re.sub(r"\s+", " ", value.replace("\u00a0", " ")).strip()
    value = re.sub(r"(?:<br>\s*)+$", "", value)
    block = r"\\\[|\\\]|</?(?:pre|table|ul)\b[^>]*>|<img [^>]*>|<br>"  # a space next to these is never seen
    return re.sub(rf" ?({block}) ?", r"\1", value)


def faithful(value: str) -> bool:
    """Whether a field can be read as text and written again without a visible change."""
    return _same(to_html(to_text(value))) == _same(value)


def same_look(one: str, other: str) -> bool:
    """Whether two values of a field show the same on the card."""
    return _same(one) == _same(other)


def alike(one: str, in_anki: str) -> bool:
    """Whether a field shows the same as what Anki has for it. Anki gives a picture a longer name when a package
    brings another one under a name it has: that is still the picture of the card."""
    return same_look(one, _RENAMED.sub(r"\1\2", in_anki))


# --- counting --------------------------------------------------------------------------------------------------------


def words(text: str) -> int:
    """How much there is to read. A piece of code counts as one word, a formula as one or three, blocks not at all."""
    text = re.sub(r"(?m)^\s*\|.*$", " ", _IMAGE.sub(" ", _FENCE.sub(" ", _CLOZE.sub("", text).replace("}}", ""))))
    text, count = _TICKS.subn(" ", text)
    count += sum(1 if len(m[0]) < 20 else 3 for m in _MATH.finditer(text))
    return count + len(re.findall(r"\w[\w'’.,/%-]*", _MATH.sub(" ", text)))


def bold(text: str) -> list[str]:
    return re.findall(r"\*\*(.+?)\*\*", _FENCE.sub(" ", text), re.DOTALL)


def pictures(text: str) -> list[str]:
    """The file names of the pictures a field shows."""
    return _IMAGE.findall(text) + [m[1] or m[2] or m[3] for m in _IMG_TYPED.finditer(text)]


def plain(text: str) -> str:
    """A field without code, formulas and pictures: what is left is prose."""
    return _IMAGE.sub(" ", _MATH.sub(" ", _TICKS.sub(" ", _FENCE.sub(" ", text))))


def formulas(text: str) -> list[str]:
    """The inside of every formula of a field."""
    bare = _TICKS.sub(" ", _FENCE.sub(" ", text))
    return ["".join(filter(None, m.groups())) for m in _MATH.finditer(bare)]


def code_blocks(text: str) -> list[tuple[str, str]]:
    """(language, source) of every fenced block."""
    return _FENCE.findall(text)
