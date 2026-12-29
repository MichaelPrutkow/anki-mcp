"""The plugin's card design: two note types with their fields, templates and styling.

What Anki stores once per note type lives here, what differs from card to card is only plain HTML in the fields.
A new note type, new template text and new CSS do not force a full sync, a field that is added or moved later does.
So every field a card may ever need is here from the start.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

CSS = (Path(__file__).parent / "card.css").read_text(encoding="utf-8")
# When the look last changed, in seconds. A package carries it as the age of its note types: Anki takes the styling
# from a package only if it is newer than its own, so what the user changed since stays.
CHANGED = 1_798_416_000  # 2026-12-28
BUTTON = "Explain"

_CONTEXT = '{{#Context}}<div class="ctx">{{Context}}</div>{{/Context}}'
_NUMBER = '{{#ID}}<div class="cid">{{ID}}</div>{{/ID}}'
_BELOW = (  # {{hint:...}} is built into Anki: a link that shows the field when it is tapped
    '{{#Explain}}<div class="more">{{hint:Explain}}</div>{{/Explain}}'
    '{{#Gloss}}<div class="gloss">{{Gloss}}</div>{{/Gloss}}' + _NUMBER
)


@dataclass(frozen=True)
class Design:
    id: int  # never changes: Anki updates the cards of a package only if their note type has the same id and fields
    name: str
    fields: tuple[str, ...]  # the question first: Anki looks for duplicates in the first field only
    template: str  # named as in Anki's own types: AnkiConnect moves cards to another type by template name
    front: str
    back: str
    cloze: bool = False

    @property
    def written(self) -> tuple[str, ...]:
        """The fields a card's text can fill. The number comes from the card's "##" line."""
        return self.fields[:-1]


def _type(id: int, name: str, first: str, template: str, cloze: bool) -> Design:
    question = f'<div class="q">{{{{{"cloze:" if cloze else ""}{first}}}}}</div>' + _CONTEXT
    answer = '<hr id="answer"><div class="a">{{Back}}</div>'
    if cloze:  # the filled gap may be all there is to say
        answer = "{{#Back}}" + answer + "{{/Back}}"
    fields = (first, "Back", "Explain", "Context", "Gloss", "Source", "ID")
    return Design(id, name, fields, template, question + _NUMBER, question + answer + _BELOW, cloze)


BASIC = _type(1767225600001, "Basic (Explain)", "Front", "Card 1", cloze=False)
CLOZE = _type(1767225600002, "Cloze (Explain)", "Text", "Cloze", cloze=True)
NOTE_TYPES = {"basic": BASIC, "cloze": CLOZE}
BY_NAME = {nt.name: nt for nt in NOTE_TYPES.values()}

_BUTTON_MARK = "/* the word on the button */"


def with_button(css: str, button: str) -> str:
    """A styling with this word on the button: "Erklärung", "Why?", "More".

    Anki labels the button with the name of the field. Renaming the field would work too, but a later package with
    the old name then no longer fits, and Anki puts a second note type next to the first.
    """
    word = button.replace("\\", "").replace('"', "").strip()
    css = without_button(css)
    if not word or word == BUTTON:
        return css
    return (
        css + f"{_BUTTON_MARK}\n.more a.hint {{ font-size: 0; }}\n"
        f'.more a.hint::before {{ content: "{word}"; font-size: 15px; }}\n'
    )


def styling(button: str = BUTTON) -> str:
    """The CSS of the plugin's note types."""
    return with_button(CSS, button)


def without_button(css: str) -> str:
    return css.split(_BUTTON_MARK)[0]


def fingerprint(css: str) -> str:
    """What a styling is recognised by, however Anki or an editor spaced it."""
    return hashlib.sha1(" ".join(css.split()).encode()).hexdigest()[:16]


# The styling of earlier versions. A note type that still has one of them was not changed by hand, so a newer
# version may replace it. Add the fingerprint of CSS here before changing card.css.
EARLIER = frozenset({"6cdf3d929d851b51"})  # the decks that were built by hand before the plugin had the design
