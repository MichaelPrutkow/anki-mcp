"""Card fields as HTML that is safe to put into a page.

The review view shows cards inside the Claude app, where a script could call this server's tools. A field
can hold anything, also text copied from a web page, so nothing of it is passed on as it came: it is parsed
and written out again from a short list of tags and attributes. Everything else is dropped, text is escaped.
"""

import html
import re
from html.parser import HTMLParser

_TAGS = frozenset(
    [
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
    {"color", "background-color", "font-weight", "font-style", "text-decoration", "text-align", "vertical-align"}
)
_STYLE_VALUE = re.compile(r"[#\w\s.%-]{1,40}|(?:rgb|hsl)a?\([\d\s.,%/]{1,40}\)")
_SPAN = re.compile(r"[1-9]\d?")
_FILE_NAME = re.compile(r"[^/\\:?#]+")  # a file of Anki's media folder: no path, no URL

IMAGE_ATTRIBUTE = "data-image"  # the view asks the server for the file with this name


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
        kept: dict[str, str] = {}
        if style := _style(given.get("style", "")):
            kept["style"] = style
        if tag in ("td", "th"):
            kept.update({name: given[name] for name in ("colspan", "rowspan") if _SPAN.fullmatch(given.get(name, ""))})
        if tag == "img":
            name = html.unescape(given.get("src", "")).strip()
            if not _FILE_NAME.fullmatch(name):
                self.out.append("[image]")  # from the web or a data URL: the view can load neither
                return
            kept = {IMAGE_ATTRIBUTE: name}  # nothing else: the view sizes images itself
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
    """The field with only harmless formatting left. An image becomes <img data-image="name">, without a src."""
    writer = _Writer()
    writer.feed(value)
    return writer.finish()
