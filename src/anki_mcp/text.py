"""Field content as text: for search results, the chat preview, formatting checks, repairs and Markdown."""

import html
import re
import unicodedata
from collections.abc import Iterator
from html.entities import html5
from urllib.parse import quote

from anki_mcp.cardtext import NEW_BREAK, restore_backslashes, to_html
from anki_mcp.mathjax_names import ENVIRONMENTS, MACROS

# src="x", src='x' or src=x: Anki shows all three.
_SRC = r"""\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))"""
_IMAGE = re.compile(rf"<img\b[^>]*?{_SRC}[^>]*>", re.IGNORECASE)
IMAGE_SRC = re.compile(rf"(<img\b[^>]*?){_SRC}", re.IGNORECASE)  # group 1: the tag up to its src
_ANY_IMAGE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
# Tags that end the line before them, opening ones too: "Question?<pre>code" is not one word.
_BREAK = re.compile(
    r"<br\s*/?>|</?(?:div|p|li|ul|ol|dl|dt|dd|pre|table|tr|hr|h[1-6]|blockquote)\b[^>]*>", re.IGNORECASE
)
_ITEM = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_CELL_END = re.compile(r"</t[dh]>(?=\s*<t[dh]\b)", re.IGNORECASE)  # between two cells of a table row
_TAG = re.compile(r"</?[a-zA-Z][^>]*>|<!--.*?-->|<!\[[^>]*>", re.DOTALL)  # not "a < b, b > c", which stays text
_SPACE = re.compile(r"[ \t\r\f\v]+")
_SCRIPT = re.compile(r"<su([bp])\b[^>]*>(.*?)</su\1>", re.DOTALL | re.IGNORECASE)
_CLOZE = re.compile(r"\{\{c([\d,]+)::")  # {{c1::, or {{c1,2:: for a deletion that is on several cards
_CLOZE_BRACE = re.compile(r"\{\{c[\d,]+::|\\.|[{}]", re.DOTALL)
_MATH = re.compile(r"\\\(.*?\\\)|\\\[.*?\\\]", re.DOTALL)
_CODE = re.compile(r"<(pre|code)\b.*?</\1>", re.DOTALL | re.IGNORECASE)
_INDENT = re.compile(r"(^|<br\s*/?>|<(?:pre|code)\b[^>]*>)([ \t]+)", re.MULTILINE | re.IGNORECASE)
_MASKS = re.compile(r"(?:\{\{c[\d,]+::image-occlusion:[^{}]*\}\}(?:<br\s*/?>|\s)*)+")  # as Anki stores them in a field
# How search results and previews show what is no text. In a field it would only be these words.
PLACEHOLDER = re.compile(r"\[image(?:: [^\]]*)?\]|\[masks\]")


def image_name(m: re.Match[str], at: int = 1) -> str:
    """The file name an _IMAGE (at=1) or IMAGE_SRC (at=2) match holds, whichever way it was quoted."""
    return html.unescape(m[at] or m[at + 1] or m[at + 2] or "")


def _script(m: re.Match[str]) -> str:
    """2<sup>8</sup> as 2^8 and 10<sup>-3</sup> as 10^(-3). Without its tags the first would read 28."""
    text = html.unescape(_TAG.sub("", m[2])).strip()
    sign = "^" if m[1].lower() == "p" else "_"
    return "" if not text else f"{sign}{m[2]}" if len(text) == 1 else f"{sign}({m[2]})"


def strip_html(value: str, names: bool = False) -> str:
    """One line of plain text. names=True keeps the file names of pictures: the same question about another picture
    is another card, for Anki's duplicate check too."""
    text = _MASKS.sub(" [masks] ", value)
    if names:
        text = _IMAGE.sub(lambda m: f" [image: {image_name(m)}] ", text)
    text = _CELL_END.sub(" | ", _SCRIPT.sub(_script, _ANY_IMAGE.sub(" [image] ", text)))
    text = _TAG.sub("", _BREAK.sub(" ", text))
    return " ".join(html.unescape(text).split())


# The tags of an HTML-like label in Graphviz. The "<" of a plain label like "x<y" is not one.
_LABEL_TAG = re.compile(r"</?(?:table|t[dr]|font|[bhv]r|img|su[bp]|[biosu])\b[^<>]*>", re.IGNORECASE)


def label_text(label: str, node: str) -> str:
    """What a Graphviz node with this label says: \\N is its name, and \\n, \\l and \\r end a line."""
    text = re.sub(r"\\(.)", lambda m: {"N": node, "n": " ", "l": " ", "r": " "}.get(m[1], m[1]), label)
    return " ".join(html.unescape(_LABEL_TAG.sub(" ", text)).split())


def readable(value: str) -> str:
    """Field content for the chat: line breaks and the indentation of code kept, images as [image: name], other
    markup removed."""
    text = _CODE.sub(lambda m: _INDENT.sub(lambda i: i[1] + "\x01" * len(i[2].expandtabs(4)), m[0]), value)
    text = _IMAGE.sub(lambda m: f"\n[image: {image_name(m)}]\n", text)
    text = _CELL_END.sub(" | ", _SCRIPT.sub(_script, _ITEM.sub("\n- ", text)))
    text = _TAG.sub("", _BREAK.sub("\n", text))
    lines = (_SPACE.sub(" ", line).strip() for line in html.unescape(text).splitlines())
    return "\n".join(line.replace("\x01", " ") for line in lines if line.strip("\x01"))


def prose(value: str) -> str:
    """Plain text with every formula and every piece of code reduced to one word, for counting words and commas."""
    return strip_html(_MATH.sub(" [formula] ", _CODE.sub(" [code] ", value)))


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def nfc(value: str) -> str:
    """Anki stores every field in this form of Unicode, so 'ä' typed as 'a' + dots compares equal to 'ä'."""
    return unicodedata.normalize("NFC", value)


def cloze_ords(fields: dict[str, str]) -> list[int]:
    numbers = (n for value in fields.values() for of in _CLOZE.findall(value) for n in of.split(","))
    return sorted({int(n) for n in numbers if n})


_DROPPED = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def as_stored(value: str) -> str:
    """The text as Anki keeps it in a field: without control characters, in its form of Unicode."""
    return nfc(_DROPPED.sub("", value))


# --- repairs -------------------------------------------------------------------------

REPAIRED = "Repaired (Anki, the browser or MathJax would have misread it):"

# A LaTeX command written with one backslash in a JSON string loses it if it starts with b, f, n, r or t:
# "\text" arrives as a tab and "ext", "\frac" as a form feed and "rac". Other letters make the JSON invalid.
_LOST = {"\x08": "b", "\x0c": "f", "\n": "n", NEW_BREAK: "n", "\r": "r", "\t": "t"}
_CONTROL = re.compile(r"[\x02\x08\x0c\n\r\t]([a-zA-Z]*)")
_NEW_LINE = re.compile(  # after these a formula goes on in the next line
    r"(?:\\\\(?:\s*\[[^\]]*\])?|\\cr|\\h(?:dash)?line|"
    r"\\begin\{[^}]*\}(?:\[[^\]]*\])?(?:\{(?:[^{}]|\{[^{}]*\})*\})?)$"
)
# These never begin a line of a longer formula: "mid" or "sim" there is a variable, not what is left of \nmid.
_RELATIONS = frozenset(
    ("ncong", "neq", "ngeq", "ngtr", "nleq", "nless", "nmid", "notin")
    + ("nparallel", "nprec", "nsim", "nsubseteq", "nsucc", "nsupseteq")
)
_RAW_LT = re.compile(r"<(?!br\s*/?>)", re.IGNORECASE)
_VALUE = r"""\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>]+)"""
_ATTRIBUTE = r"""(?:\s+|(?<=["']))[a-z0-9_:.-]+"""  # browsers need no space after a quoted value
# A complete tag, a formula, or a "<" that starts neither and so is meant as a character. A browser takes "<n; i++)"
# for a tag and drops the rest of the field. Tags of one letter need values: "a <b and c> d" is none, and neither are
# "<Größe>" and the start of "<b->next". Word leaves "<![if ...]>" behind.
_WHOLE_TAG = (
    rf"(?P<tag><(?:!--|!\[|/[a-z][a-z0-9:-]*\s*>|[a-z](?:{_ATTRIBUTE}{_VALUE})*\s*/?>|"
    rf"[a-z][a-z0-9:-]*[a-z0-9](?:{_ATTRIBUTE}(?:{_VALUE})?)*\s*/?>))"
)
_AFTER_AMPERSAND = r"&(?P<word>[a-z][a-z0-9]*;?)"
_PIECE = re.compile(rf"{_WHOLE_TAG}|(?P<math>{_MATH.pattern})|{_AFTER_AMPERSAND}|<", re.DOTALL | re.IGNORECASE)
_PIECE_OF_CODE = re.compile(rf"{_WHOLE_TAG}|{_AFTER_AMPERSAND}|<", re.IGNORECASE)
_AMPERSAND = re.compile(_AFTER_AMPERSAND, re.IGNORECASE)
# Code, a formula, or one whose every backslash was doubled: \\(\\frac{1}{2}\\). Code and formulas are only skipped.
_DOUBLED = re.compile(
    rf"{_CODE.pattern}|(?<!\\)(?P<doubled>\\\\\(.*?\\\\\)|\\\\\[.*?\\\\\])|{_MATH.pattern}", re.DOTALL | re.IGNORECASE
)
_SINGLE = re.compile(r"(?<!\\)(?:\\\\)*\\(?!\\)")  # an odd number of backslashes
_DOUBLED_NAME = re.compile(r"(?<!\\)\\\\(?=([a-zA-Z]{2,})|[{}&#_$%,;:!|])")
_DOUBLED_SIGN = re.compile(r"(?<!\\)\\\\(?:[,;:!%]|\{.*?\\\\\}|\|.*?\\\\\|)", re.DOTALL)  # but "\\{}+ b" is a new line
_HAS_ROWS = re.compile(r"\\(?:begin\b|[a-zA-Z]*matrix|cases|eqalign|substack)")
_BRACE = re.compile(r"\\.|[{}]", re.DOTALL)
_PERCENT = re.compile(r"(\\.)|%", re.DOTALL)
# What these hold is words, a colour or a link, not a formula: "%", "#" and "&" mean themselves in it.
_ARGUMENT = r"\s*\{[^{}]*\}"
_TEXT_GROUP = re.compile(
    rf"\\(?:(?P<words>text(?:bf|it|rm|sf|tt|up|normal)?|[mhf]box|colorbox{_ARGUMENT}|fcolorbox{_ARGUMENT * 2})|"
    r"(?:text)?color|href|style|class|cssId)\s*(?:\[[^\]]*\]\s*)?\{|\\bbox\s*\[[^\]]*\]"
)
# MathJax takes words as they are and shows the backslash of "\%", "\_" or "\," in \text{...}.
_ESCAPED_IN_WORDS = re.compile(r"\\(?:([%_#]|&amp;|&)|[,;: ])")
_MATH_IN_WORDS = re.compile(rf"(?<!\\)\$[^$]*\$|{_MATH.pattern}", re.DOTALL)


def _in_mid_line(math: str, at: int) -> bool:
    """Whether the line break at this place interrupts a line of the formula. A "u", "e" or "i" after it then looks
    like what JSON left of \\nu, \\ne or \\ni."""
    if math[:at].rstrip(" ").endswith("\n"):  # nobody leaves a line of a formula empty
        return True
    before = math[:at].strip()
    return not _NEW_LINE.search(before) if before else not math.rstrip(" ").endswith("\n")


def _segments(math: str) -> Iterator[tuple[str, str]]:
    """A formula cut where \\text{...} and its like begin and end, and what each piece is: "math", "words" or "name"."""
    done = 0
    for m in _TEXT_GROUP.finditer(math):
        if m.start() < done:  # inside the group before
            continue
        depth, end = 1, len(math) if m[0].endswith("{") else m.end()
        for brace in _BRACE.finditer(math, m.end(), end):
            depth += {"{": 1, "}": -1}.get(brace[0], 0)
            if not depth:
                end = brace.end()
                break
        yield math[done : m.start()], "math"
        yield math[m.start() : end], "words" if m["words"] else "name"
        done = end
    yield math[done:], "math"


def _misread(word: str, in_code: bool) -> bool:
    """Whether a browser takes the start of this word after a "&" for a sign: some names need no semicolon, so it
    shows "&notEmpty" as "¬Empty" and "&param" as "¶m"."""
    if word in html5 and (word.endswith(";") or not in_code or word in ("lt", "gt", "amp", "quot", "nbsp")):
        return False
    return html.unescape(f"&{word}") != f"&{word}"


def _close_clozes(value: str) -> tuple[str, list[str]]:
    """Part every "}}" that closes braces of LaTeX or code: Anki ends a cloze at the first "}}", so
    {{c1::\\frac{1}{\\sqrt{2}}}} would lose its last braces, and {{c1::\\{0,1\\}}} the one of the set. A formula gets a
    space, which it ignores, code a comment, which nobody sees. Unchanged if the braces do not add up. Returns the
    field and what was put in."""
    formulas = [m.span() for m in _MATH.finditer(_CODE.sub(lambda m: " " * len(m[0]), value))]
    out, between, done = [], [], 0
    open_braces: list[int] = []  # per open cloze, the braces open inside it
    at = 0
    while m := _CLOZE_BRACE.search(value, at):
        at = m.end()
        if m[0].startswith("{{c"):
            open_braces.append(0)
        elif not open_braces or m[0][0] == "\\" and m[0] != "\\}":
            continue
        elif m[0] == "{":
            open_braces[-1] += 1
        elif m[0] == "\\}" or open_braces[-1]:
            open_braces[-1] -= m[0] == "}"
            if value.startswith("}", at):
                between.append(" " if any(start < at < end for start, end in formulas) else "<!-- -->")
                out += [value[done:at], between[-1]]
                done = at
        elif value.startswith("}", at):
            open_braces.pop()
            at += 1
    return (value, []) if open_braces else ("".join(out) + value[done:], between)


def repair(value: str, newlines: bool = True) -> tuple[str, list[str]]:
    """Give formulas back the backslashes JSON took, and take out what Anki, a browser or MathJax would misread: a
    "<" that starts no tag, a "&" that starts no sign, a "%" that starts a comment, a "}}" that ends a cloze too early.

    newlines=False for plain text, where the line breaks of a formula are real: a line that starts with
    "sim(a, b)" must stay as it is and not become \\nsim. A NEW_BREAK is never sure to be one. Returns the field and
    what was repaired.
    """
    repaired: list[str] = []

    def halved(m: re.Match[str]) -> str:
        if not m["doubled"] or _SINGLE.search(m[0]):
            return m[0]
        repaired.append("doubled backslashes")
        return m[0].replace("\\\\", "\\")

    def lost(m: re.Match[str], name: str) -> bool:
        if name not in MACROS or _LOST[m[0][0]] != "n":
            return name in MACROS
        if m[0][0] == "\n" and not newlines:
            return False
        if len(name) > 2 and name not in _RELATIONS:
            return True
        math, at = m.string[2:-2], m.start() - 2
        # Nobody breaks the line of a formula in a sentence, but many break that of a displayed one.
        in_sentence = m.string.startswith("\\(")
        return _in_mid_line(math, at) and (in_sentence or len(name) > 2 and bool(math[:at].strip()))

    def restore(m: re.Match[str]) -> str:
        name = _LOST[m[0][0]] + m[1]
        if lost(m, name):
            repaired.append("\\" + name)
            return "\\" + name
        return m[0]

    def single(m: re.Match[str]) -> str:
        if m[1] and m[1] not in MACROS:
            return m[0]
        repaired.append("doubled backslashes")
        return "\\"

    def halve_inside(math: str) -> str:
        """The same where only the \\( \\) around the formula came with one backslash."""
        inside = math[2:-2]
        if not _SINGLE.search(inside) and (
            _DOUBLED_SIGN.search(inside) or any(name in MACROS for name in _DOUBLED_NAME.findall(inside))
        ):
            repaired.append("doubled backslashes")
            return math[:2] + inside.replace("\\\\", "\\") + math[-2:]
        if math.startswith("\\(") and not _HAS_ROWS.search(math):  # there "\\" cannot begin a new one
            return _DOUBLED_NAME.sub(single, math)
        return math

    def percent(m: re.Match[str]) -> str:
        if not m[1]:
            repaired.append("% as \\%")
        return m[1] or "\\%"

    def bare(m: re.Match[str]) -> str:
        repaired.append(f"{html.unescape(m[0])} in \\text")
        return " " if not m[1] else "&amp;" if m[1].startswith("&") else m[1]

    def words(piece: str) -> str:
        return piece if _MATH_IN_WORDS.search(piece) else _ESCAPED_IN_WORDS.sub(bare, piece)

    def formula(math: str) -> str:
        math = halve_inside(_CONTROL.sub(restore, math))
        math = "".join(
            _PERCENT.sub(percent, piece) if kind == "math" else words(piece) if kind == "words" else piece
            for piece, kind in _segments(math)
        )
        return _RAW_LT.sub(escaped, _AMPERSAND.sub(ampersand, math))

    def escaped(_: re.Match[str]) -> str:
        repaired.append("< as &lt;")
        return "&lt;"

    def ampersand(m: re.Match[str], in_code: bool = True) -> str:
        if not _misread(m["word"], in_code):
            return m[0]
        repaired.append("& as &amp;")
        return f"&amp;{m['word']}"

    def piece(m: re.Match[str]) -> str:
        if m["math"]:
            return formula(m["math"])
        return m[0] if m["tag"] else ampersand(m, in_code=False) if m["word"] else escaped(m)

    def piece_of_code(m: re.Match[str]) -> str:
        return m[0] if m["tag"] else ampersand(m) if m["word"] else escaped(m)

    value = _DOUBLED.sub(halved, value)
    parts, done = [], 0
    for code in _CODE.finditer(value):  # MathJax leaves code alone, so "\(" is no formula there
        parts += [_PIECE.sub(piece, value[done : code.start()]), _PIECE_OF_CODE.sub(piece_of_code, code[0])]
        done = code.end()
    fixed, between = _close_clozes("".join([*parts, _PIECE.sub(piece, value[done:])]))
    repaired += [f"}}}} inside a cloze as }}{sign}}}" for sign in between]
    return fixed.replace(NEW_BREAK, "\n"), list(dict.fromkeys(repaired))


# --- formatting checks ---------------------------------------------------------------

_LOOSE_LATEX = re.compile(r"\\[a-zA-Z]+|[_^]\{")
# A digit after "$" is mostly a price, unless a sign of a formula follows: "$2^n$". "10$, 20$" are prices too, and
# "$PATH and $HOME" or "$PATH:$HOME" are variables: a formula ends right before its "$".
_DOLLAR_MATH = re.compile(
    r"\$\$[^$]+\$\$|\$(?:[^$\s\d,.;:)]|\d[^$\s]*[\^_=+{\\])(?:[^$]*[^$\s])?\$(?![A-Z_])|\[/?\$\$?\]|\[/?latex\]"
)
_TOKEN = re.compile(r"\\(?:([a-zA-Z]+)|.)", re.DOTALL)
_DEFINED = re.compile(r"\\(?:(?:re)?newcommand\s*\{?|def\s*|DeclareMathOperator\*?\s*\{)\s*\\([a-zA-Z]+)")
_ENVIRONMENT = re.compile(r"\\(begin|end)\s*\{([^}]*)\}")
_LEFT_RIGHT = re.compile(r"\\(left|right)(?![a-zA-Z])")
_ONE_BACKSLASH = re.compile(r"(?<!\\)\\(?=\s)")
_ESCAPED = re.compile(r"\\[^a-zA-Z]")
_ALIGNS = re.compile(r"\\(?:begin\b|[a-zA-Z]*matrix|cases|eqalign)")  # in these "&" separates columns
_TWICE = re.compile(r"([\^_])\s*(?:\{[^{}]*\}|\\[a-zA-Z]+|[^\s{}\\^_])\s*\1")  # x^a^b
_ROW_BREAK = "\\\\"  # two backslashes
_CONTROL_LEFT = re.compile(r"[\x08\x0c\r\t]")
_COMMAND = re.compile(r"\\(?!(?:eq)?ref\b)([a-zA-Z]+)")
_SHORT_NAME = re.compile(rf"\n([uei]|{'|'.join(sorted(name[1:] for name in _RELATIONS))})(?![a-zA-Z])")
_HTML_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)\b[^>]*>")
_COMMENT = re.compile(r"<!--(?!\s*-->).*?(?:-->|$)", re.DOTALL)  # an empty one parts braces, see _close_clozes
_ALLOWED_TAGS = ("br", "b", "i", "ul", "li", "pre", "code", "img")
_DASH = re.compile(r"—| – ")
_SINGLE_ROW = {"equation", "equation*"}
_MARKDOWN = re.compile(
    r"(?<![\w*])\*\*(?=\S)[^*]+(?<=\S)\*\*(?![\w*])|```|(?<![\w`])`[^`\n]+`(?![\w`])|^[ \t]*#{1,6}[ \t]+\S.*|"
    r"\|[ \t]*:?-{3,}|!\[[^\]\n]*\]\([^)\n]+\)|\[[^\]\n]+\]\(https?://[^)\n]+\)",
    re.MULTILINE,
)
# What is left of Markdown once a card's text is HTML: a sign whose partner is missing.
_LEFT_OVER = re.compile(r"\*\*\S|\S\*\*|```|(?<![\w=])==(?=\S)|(?<=\S)==(?![\w=])|\$\$|(?<!\\)\$(?=[\\a-zA-Z({])")
_CLOZE_TOKEN = re.compile(r"\{\{c([\d,]+)::|\}\}")
_NO_CLOZE = re.compile(r"\{\{(?!c[\d,]+::)\s*[cC]([\d,]+)\s*::?|(?<!\{)\{\s*[cC](\d+)\s*::")
_OPEN_CODE = re.compile(r"<(pre|code)\b(?!.*</\1>)", re.DOTALL | re.IGNORECASE)
_STRING = r'(?:[^"\\\n]|\\.|"(?:[^"\\\n]|\\.)*")*"(?:[^"\\\n]|\\.)*'  # a line that opens a string and does not close it
_BROKEN_STRING = re.compile(rf'^(?!.*"""){_STRING}\n(?!.*"""){_STRING}$', re.MULTILINE)
_SCOPE = re.compile(r"(?:^|\W)(?:std|boost|crate)$")  # what stands before "::" in C++ and Rust, and is no answer

# What KaTeX, LaTeX packages or habit offer and MathJax in Anki does not know, with what it does know.
_INSTEAD = {
    "and": r"\land",
    "or": r"\lor",
    "rarr": r"\rightarrow",
    "larr": r"\leftarrow",
    "lrarr": r"\leftrightarrow",
    "harr": r"\leftrightarrow",
    "Rarr": r"\Rightarrow",
    "rArr": r"\Rightarrow",
    "Larr": r"\Leftarrow",
    "lArr": r"\Leftarrow",
    "Lrarr": r"\Leftrightarrow",
    "lrArr": r"\Leftrightarrow",
    "hArr": r"\Leftrightarrow",
    "Harr": r"\Leftrightarrow",
    "uarr": r"\uparrow",
    "darr": r"\downarrow",
    "R": r"\mathbb{R}",
    "N": r"\mathbb{N}",
    "Z": r"\mathbb{Z}",
    "Q": r"\mathbb{Q}",
    "C": r"\mathbb{C}",
    "E": r"\mathbb{E}",
    "Reals": r"\mathbb{R}",
    "reals": r"\mathbb{R}",
    "natnums": r"\mathbb{N}",
    "Complex": r"\mathbb{C}",
    "cnums": r"\mathbb{C}",
    "abs": r"\lvert x \rvert",
    "norm": r"\lVert x \rVert",
    "eps": r"\varepsilon",
    "bm": r"\boldsymbol",
    "exist": r"\exists",
    "empty": r"\emptyset",
    "isin": r"\in",
    "infin": r"\infty",
    "plusmn": r"\pm",
    "sub": r"\subset",
    "sube": r"\subseteq",
    "supe": r"\supseteq",
    "lang": r"\langle",
    "rang": r"\rangle",
    "bull": r"\bullet",
    "tg": r"\tan",
    "ctg": r"\cot",
    "arctg": r"\arctan",
    "cosec": r"\csc",
    "defeq": r"\coloneqq",
    "textsc": r"\text",
    "mathds": r"\mathbb",
    "mathbbm": r"\mathbb",
    "argmin": r"\operatorname*{argmin}",
    "argmax": r"\operatorname*{argmax}",
} | {op: rf"\operatorname{{{op}}}" for op in ("sgn", "Tr", "tr", "rank", "diag", "Var", "Cov", "ggT", "kgV")}


def _braces_balanced(math: str) -> bool:
    depth = 0
    for m in re.finditer(r"\\.|[{}]", math, re.DOTALL):
        if m[0] == "{":
            depth += 1
        elif m[0] == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _environment_problems(math: str) -> list[str]:
    problems, stack = [], []
    for kind, raw in _ENVIRONMENT.findall(math):
        env = raw.strip()
        if kind == "begin":
            if env not in ENVIRONMENTS:
                problems.append(f"MathJax has no environment '{env}'")
            stack.append(env)
        elif not stack or stack.pop() != env:
            problems.append(f"\\end{{{env}}} does not match its \\begin")
    problems.extend(f"\\begin{{{env}}} is never closed" for env in stack)
    return problems


def _math_problems(math: str, defined: set[str]) -> list[str]:
    """What breaks one formula, inside its delimiters."""
    problems = []
    if not _braces_balanced(math):
        problems.append("unbalanced { } in a formula")
    problems += _environment_problems(math)
    sides = _LEFT_RIGHT.findall(math)
    if sides.count("left") != sides.count("right"):
        problems.append("\\left and \\right do not pair up")
    rows = [env.strip() for kind, env in _ENVIRONMENT.findall(math) if kind == "begin"]
    # With real row breaks next to it, a lone "\\ " is TeX's explicit space, not a row break that lost a backslash.
    if any(env not in _SINGLE_ROW for env in rows) and _ROW_BREAK not in math and _ONE_BACKSLASH.search(math):
        problems.append("a single '\\' before a space: a new row is '\\\\' (four backslashes in JSON)")
    if _CONTROL_LEFT.search(math):
        problems.append("a control character in a formula: a LaTeX command lost its backslash in JSON")
    segments = list(_segments(math))
    # An escaped sign becomes a dot: in "\{a_n\}_{n \in N}" the second index belongs to the brace, not to the a.
    bare = _ESCAPED.sub(".", html.unescape("".join(piece if kind == "math" else "x" for piece, kind in segments)))
    if "&" in bare and not _ALIGNS.search(bare):
        problems.append("'&' outside an environment: use \\begin{aligned} ... \\end{aligned}, or \\& for the character")
    if "#" in bare and not defined:
        problems.append("a '#' in a formula: write \\#")
    if m := _TWICE.search(bare):
        problems.append(f"'{m[0]}' has two exponents or two indices: put braces around what belongs together")
    if short := sorted({m[1] for m in _SHORT_NAME.finditer(math) if _in_mid_line(math, m.start())}):
        letters, named = "', '".join(short), " or ".join(f"\\n{letter}" for letter in short)
        problems.append(f"a line break before '{letters}' in a formula: was {named} meant?")
    formula = "".join(piece for piece, kind in segments if kind == "math")
    unknown = sorted({name for name in _TOKEN.findall(formula) if name and name not in MACROS and name not in defined})
    if unknown:
        named = ", ".join(f"\\{n} (use {_INSTEAD[n]})" if n in _INSTEAD else f"\\{n}" for n in unknown)
        problems.append(f"MathJax in Anki does not know {named}")
    words = " ".join(_TEXT_GROUP.sub("", piece, count=1) for piece, kind in segments if kind == "words")
    if shown := [name for name in _COMMAND.findall(_MATH_IN_WORDS.sub(" ", words)) if name in MACROS]:
        problems.append(f"MathJax shows \\{shown[0]} inside \\text{{}} as text: close \\text{{}} before it")
    return problems


def _cloze_problems(value: str) -> list[str]:
    """What is wrong with the clozes of a field, read the way Anki reads them."""
    problems = []
    if m := _NO_CLOZE.search(_CODE.sub(" ", value)):
        problems.append(f"'{m[0]}' is no cloze and stays on the card as text: write {{{{c{m[1] or m[2]}::...}}}}")
    opened: list[re.Match[str]] = []
    for token in _CLOZE_TOKEN.finditer(value):
        if token[0] != "}}":
            opened.append(token)
            continue
        if not opened:
            continue
        start = opened.pop()
        content = value[start.end() : token.start()]
        if m := _OPEN_CODE.search(content):
            problems.append(f"c{start[1]} ends inside <{m[1]}>: if that }}}} belongs to the answer, write }}<!-- -->}}")
        answer, colons, hint = _filled_in(content).partition("::")  # clozes inside bring their own "::"
        hidden, shown = strip_html(answer), strip_html(hint)
        spaced = answer.endswith(" ") and hint.startswith(" ")
        in_code = spaced or _OPEN_CODE.search(answer) or _SCOPE.search(answer)
        if colons and (in_code or not hidden or "::" in hint):
            hidden, shown = truncate(hidden, 30), truncate(shown, 30)
            problems.append(
                f"c{start[1]} hides only '{hidden}' and shows '{shown}' as its hint: if '::' belongs to the answer, "
                "write :<!-- -->:"
            )
    problems += [f"c{start[1]} is never closed: }}}} is missing" for start in opened]
    return problems


def lint(fields: dict[str, str], as_text: bool = False) -> list[str]:
    """Formatting slips that Anki accepts but renders wrong. as_text: the fields were made from a card's text, where
    Markdown is the way to write and a sign that is left over has no partner."""
    problems = []
    for name, value in fields.items():
        no_code = _CODE.sub(" ", value)
        # Without the row breaks: "\\\\[4pt]" and "\\\\(" open no formula.
        bare = no_code.replace(_ROW_BREAK, "")
        if bare.count("\\(") != bare.count("\\)") or bare.count("\\[") != bare.count("\\]"):
            problems.append(f"{name}: unbalanced \\( \\) or \\[ \\]")
            continue
        text = _MATH.sub(" ", no_code)
        outside = _TAG.sub(" ", _BREAK.sub("\n", text))
        if as_text:
            if m := _LEFT_OVER.search(outside):
                shown = truncate(m[0].strip(), 30)
                problems.append(f"{name}: '{shown}' shows as typed: it has no partner, or a space where none belongs")
        elif m := _DOLLAR_MATH.search(outside):
            problems.append(f"{name}: '{m[0][:30]}' does not render in Anki, use \\( \\) or \\[ \\]")
        elif loose := next((word for word in outside.split() if _LOOSE_LATEX.search(word)), None):
            problems.append(f"{name}: LaTeX outside \\( \\): '{loose}'")
        if not as_text and (m := _MARKDOWN.search(outside)):
            shown = truncate(m[0].strip(), 30)
            problems.append(f"{name}: '{shown}' is Markdown, which Anki shows as it is: use <b>, <code>, <pre>, <img>")
        if _CONTROL_LEFT.search(text):
            problems.append(f"{name}: a control character (tab, form feed): text that lost a backslash in JSON?")
        code = [html.unescape(_TAG.sub("", _BR.sub("\n", m[0]))).replace("'\"'", "") for m in _CODE.finditer(value)]
        if any(_MATH.search(source) for source in code):
            problems.append(f"{name}: a formula inside <code> stays source text: if it should render, take it out")
        if any(_BROKEN_STRING.search(source) for source in code):
            problems.append(f'{name}: a line break inside "..." in code: was \\n meant?')

        defined = set(_DEFINED.findall(value))
        seen: list[str] = []
        for math in _MATH.findall(no_code):
            seen += [p for p in _math_problems(math[2:-2], defined) if p not in seen]
        problems += [f"{name}: {p}" for p in [*seen, *_cloze_problems(value)]]

        tags = sorted({t.lower() for t in _HTML_TAG.findall(_MATH.sub(" ", value))} - set(_ALLOWED_TAGS))
        if tags and not as_text:
            allowed = " ".join(_ALLOWED_TAGS)
            problems.append(f"{name}: <{'>, <'.join(tags)}> (keep to {allowed}; if it is meant as text, write &lt;)")
        if m := _COMMENT.search(value):
            problems.append(f"{name}: Anki does not show the comment '{truncate(m[0], 30)}': as text, write &lt;!--")
        if _DASH.search(text) and not as_text:  # for a card's text the card rules say so
            problems.append(f"{name}: a dash used as a pause, use a comma, a colon or two sentences")
    return problems


# --- plain text in, Markdown out -----------------------------------------------------

_BLOCK_TAG = r"</?(?:ul|ol|li|div|p|pre|table|thead|tbody|tr|td|th|hr|br)\b[^>]*>"
_PRE_BLOCK = re.compile(r"<pre\b.*?</pre>", re.DOTALL | re.IGNORECASE)
_TAG_ALONE = re.compile(_WHOLE_TAG, re.IGNORECASE)


def line_breaks_to_html(value: str) -> str:
    """Line breaks typed in plain text become <br>. Formulas and <pre> blocks keep theirs, and around the tags of a
    list or table they go."""
    blocks: list[str] = []

    def keep(m: re.Match[str]) -> str:
        blocks.append(m[0])
        return f"<pre>{len(blocks) - 1}</pre>"

    value = _PRE_BLOCK.sub(keep, value)
    value = _TAG_ALONE.sub(lambda m: re.sub(r"\s*\n\s*", " ", m[0]), value)
    value = re.sub(rf"[ \t]*\n\s*(?={_BLOCK_TAG})", "", value, flags=re.IGNORECASE)
    value = re.sub(rf"({_BLOCK_TAG})[ \t]*\n\s*", r"\1", value, flags=re.IGNORECASE)
    parts, pos = [], 0
    for m in _MATH.finditer(value):
        parts += [value[pos : m.start()].replace("\n", "<br>"), m[0]]
        pos = m.end()
    parts.append(value[pos:].replace("\n", "<br>"))
    return re.sub(r"<pre>(\d+)</pre>", lambda m: blocks[int(m[1])], "".join(parts))


def render(source: str) -> tuple[str, str, list[str]]:
    """The text of a field as the HTML that goes to Anki: formulas get back the backslashes JSON took, Markdown
    becomes HTML, and what MathJax would misread is repaired. Returns the text as it was meant, its HTML and what
    was repaired."""
    meant, lost = restore_backslashes(source.replace("\r\n", "\n").strip("\n"))
    fixed, done = repair(to_html(meant), newlines=False)
    return meant, fixed, [*lost, *done]


def prepare(value: str, newlines: bool = True) -> tuple[str, list[str]]:
    """A field as Claude sent it, made ready for Anki: repaired, and with <br> for its line breaks. Returns it and
    what was done to it."""
    fixed, done = repair(value.replace("\r\n", "\n"), newlines)
    fixed = fixed.strip("\n")
    with_breaks = line_breaks_to_html(fixed)
    return with_breaks, [*done, "line breaks as <br>"] if with_breaks != fixed else done


# A cloze deletion with no other one inside. Group 1 is the answer, with a hint after it: {{c1::answer::hint}}.
_CLOZE_DELETION = re.compile(r"\{\{c[\d,]+::((?:(?!\{\{c[\d,]+::|\}\}).)*)\}\}", re.DOTALL)


def _filled_in(value: str, bold: bool = False) -> str:
    """The text with every cloze deletion replaced by its answer, from the inside out: Anki allows one in another."""
    mark = "\x01"  # around the answers; only the outermost one keeps it

    def answer(m: re.Match[str]) -> str:
        return mark + m[1].split("::", 1)[0].replace(mark, "") + mark

    while _CLOZE_DELETION.search(value):
        value = _CLOZE_DELETION.sub(answer, value)
    return value.replace(mark, "**" if bold else "")


def comparable(value: str) -> str:
    """Lower-case plain text without cloze markup, for finding near-duplicates."""
    return strip_html(_filled_in(value)).lower()


_PRE = re.compile(r"<pre\b[^>]*>(?:\s*<code\b[^>]*>)?(.*?)(?:</code>\s*)?</pre>", re.DOTALL | re.IGNORECASE)
_BR = re.compile(r"<br\s*/?>\n?", re.IGNORECASE)
_SCRIPT_TAG = re.compile(r"<(/?su[bp])\b[^>]*>", re.IGNORECASE)
_INLINE_CODE = re.compile(r"<code\b[^>]*>(.*?)</code>", re.DOTALL | re.IGNORECASE)
_TABLE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.DOTALL | re.IGNORECASE)
_ROW = re.compile(r"<tr\b[^>]*>(.*?)(?=</tr>|<tr\b|$)", re.DOTALL | re.IGNORECASE)
_CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)(?=</t[dh]>|<t[dh]\b|$)", re.DOTALL | re.IGNORECASE)


def _table(m: re.Match[str]) -> str:
    """An HTML table as a Markdown one. The first row becomes the header, which Markdown insists on."""
    rows = []
    for row in _ROW.findall(m[1]):
        cells = [" ".join(_BREAK.sub(" ", cell).split()).replace("|", "\\|") for cell in _CELL.findall(row)]
        rows.append("| " + " | ".join(cells) + " |")
        if len(rows) == 1:
            rows.append("|" + " --- |" * len(cells))
    return "\n\n" + "\n".join(rows) + "\n\n"


def to_markdown(value: str, media: str = "") -> str:
    """Field content as Markdown: formulas between $ or $$, cloze answers in bold, code fenced, pictures linked in
    the folder 'media'."""
    blocks: list[str] = []

    def keep(text: str) -> str:
        blocks.append(text)
        return f"\x00{len(blocks) - 1}\x00"

    def formula(m: re.Match[str]) -> str:
        math = _filled_in(html.unescape(_BREAK.sub("\n", m[0][2:-2])).strip())
        return keep(f"\n\n$$\n{math}\n$$\n\n" if m[0].startswith("\\[") else f"${math}$")

    def picture(m: re.Match[str]) -> str:
        name = image_name(m)
        on_the_web = name.startswith(("http://", "https://", "data:"))
        return f"![]({name if on_the_web or not media else quote(f'{media}/{name}')})"

    def code(m: re.Match[str]) -> str:
        source = html.unescape(_TAG.sub("", _filled_in(m[1])))
        mark = "``" if "`" in source else "`"
        return keep(f"{mark}{source}{mark}" if source.strip() else source)

    def block(m: re.Match[str]) -> str:
        source = html.unescape(_TAG.sub("", _BR.sub("\n", _filled_in(m[1])))).strip("\n").rstrip()
        return keep(f"\n\n```\n{source}\n```\n\n")

    text = _MATH.sub(formula, _INLINE_CODE.sub(code, _PRE.sub(block, value)))
    text = _TABLE.sub(_table, _filled_in(text, bold=True))
    text = _IMAGE.sub(picture, text)
    text = re.sub(r"</?b\b[^>]*>", "**", text, flags=re.IGNORECASE)
    text = re.sub(r"</?i\b[^>]*>", "*", text, flags=re.IGNORECASE)
    text = _ITEM.sub("\n- ", text)
    text = re.sub(r"<br\s*/?>", "  \n", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:ul|ol|div|p)\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = _SCRIPT_TAG.sub(lambda m: keep(f"<{m[1].lower()}>"), text)  # Markdown has no sign for them
    text = html.unescape(_TAG.sub("", text)).replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\x00(\d+)\x00", lambda m: blocks[int(m[1])], text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
