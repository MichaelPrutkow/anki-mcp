"""Card fields and templates as HTML that is safe to put into a page.

The preview opens cards in a browser, and its page stays on the user's computer for them to open. A field can hold
anything, also text copied from a web page, so nothing of it is passed on as it came: it is parsed and written out
again from a short list of tags and attributes. No script, no address outside the computer. Everything else is
dropped, text is escaped.
"""

import html
import re
from html.parser import HTMLParser

_TAGS = frozenset(
    [
        "a",
        "b",
        "strong",
        "i",
        "em",
        "u",
        "s",
        "sub",
        "sup",
        "small",
        "mark",
        "code",
        "pre",
        "kbd",
        "p",
        "div",
        "span",
        "ul",
        "ol",
        "li",
        "blockquote",
        "center",
        "table",
        "thead",
        "tbody",
        "tr",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ruby",
        "rt",
        "rp",
    ]
)
_VOID = frozenset({"br", "hr", "img"})
# Their content is no card text: it goes with them. Any other unknown tag is dropped and its content kept.
_WITH_CONTENT = frozenset(
    [
        "script",
        "style",
        "iframe",
        "object",
        "svg",
        "math",
        "template",
        "noscript",
        "title",
        "textarea",
        "select",
        "head",
        "xmp",
        "noembed",
        "noframes",
        "plaintext",
        "audio",
        "video",
        "canvas",
    ]
)
_STYLES = frozenset(
    [
        "color",
        "background-color",
        "font-weight",
        "font-style",
        "font-size",
        "text-decoration",
        "text-align",
        "vertical-align",
        "opacity",
        "display",
    ]
)
_STYLE_VALUE = re.compile(r"[#\w\s.%-]{1,40}|(?:rgb|hsl)a?\([\d\s.,%/]{1,40}\)")
_NAMES = re.compile(r"[\w -]{1,80}")  # of a class or an id: what the note type's styling looks for
_SPAN = re.compile(r"[1-9]\d?")
_FILE_NAME = re.compile(r"[^/\\:?#]+")  # a file of Anki's media folder: no path, no URL


def _style(value: str) -> str:
    kept = []
    for declaration in value.split(";"):
        name, colon, setting = declaration.partition(":")
        name, setting = name.strip().lower(), setting.strip()
        if colon and name in _STYLES and _STYLE_VALUE.fullmatch(setting):
            kept.append(f"{name}:{setting}")
    return ";".join(kept)


class _Writer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._open: list[str] = []
        self._dropping: list[str] = []  # the tags whose content is being dropped, innermost last

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _WITH_CONTENT:
            self._dropping.append(tag)
        if self._dropping:
            return
        given = {name: value or "" for name, value in attrs}
        if tag == "font":  # what Anki's editor writes for coloured text
            tag, given = "span", {"style": f"color:{given.get('color', '')}"}
        if tag not in _TAGS and tag not in _VOID:
            return
        kept = {name: given[name] for name in ("class", "id") if _NAMES.fullmatch(given.get(name, ""))}
        if style := _style(given.get("style", "")):
            kept["style"] = style
        if tag in ("td", "th"):
            kept.update({name: given[name] for name in ("colspan", "rowspan") if _SPAN.fullmatch(given.get(name, ""))})
        if tag == "img":
            name = html.unescape(given.get("src", "")).strip()
            if not _FILE_NAME.fullmatch(name):
                self.out.append("[image]")  # from the web or a data URL: the preview loads nothing from outside
                return
            kept = {"src": name}  # nothing else: the styling sizes pictures
        attributes = "".join(f' {name}="{html.escape(value)}"' for name, value in kept.items())
        self.out.append(f"<{tag}{attributes}>")
        if tag not in _VOID:
            self._open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._dropping:
            if tag in self._dropping:
                while self._dropping.pop() != tag:
                    pass
            return
        if tag == "font":
            tag = "span"
        if tag in self._open:  # tags left open inside it are closed with it, so the result is well-formed
            while True:
                closed = self._open.pop()
                self.out.append(f"</{closed}>")
                if closed == tag:
                    break

    def handle_data(self, data: str) -> None:
        if not self._dropping:
            self.out.append(html.escape(data, quote=False))

    def finish(self) -> str:
        self.close()
        self.out.extend(f"</{tag}>" for tag in reversed(self._open))
        return "".join(self.out)


def sanitize(value: str) -> str:
    """The field, or the template of a note type, with only harmless formatting left. A picture keeps the name of
    its file, one from the web becomes the word [image]."""
    writer = _Writer()
    writer.feed(value)
    return writer.finish()


_IMPORT = re.compile(r"@import\b[^;]*;?", re.IGNORECASE)
_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE | re.DOTALL)


def sanitize_css(css: str) -> str:
    """The styling of a note type without anything it would fetch: no @import, no url() that leaves the folder."""

    def local(m: re.Match[str]) -> str:
        return m[0] if _FILE_NAME.fullmatch(m[2].strip()) else "none"

    return _URL.sub(local, _IMPORT.sub("", css)).replace("</", "<\\/")  # nor can it end the <style> it stands in
