"""The card rules that the program checks."""

from pathlib import Path

import pytest

from anki_mcp import design
from anki_mcp.cardtext import Card, read_cards
from anki_mcp.rules import Finding, check, check_together, flags

EXAMPLES = Path(__file__).parent.parent / "skills" / "create-cards" / "examples.md"
BASIC, CLOZE = design.BASIC.written, design.CLOZE.written
LONG = " ".join(["word"] * 46)


def basic(front: str, back: str, **more: str) -> Card:
    return Card("basic", fields={"Front": front, "Back": back, **more}, line=1)


def cloze(text: str, **more: str) -> Card:
    return Card("cloze", fields={"Text": text, **more}, line=1)


def found(card: Card, level: str, **how) -> list[str]:
    is_cloze = card.kind == "cloze"
    return [f.text for f in check(card, CLOZE if is_cloze else BASIC, is_cloze, **how) if f.level == level]


def errors(card: Card, **how) -> list[str]:
    return found(card, "error", **how)


def hints(card: Card, **how) -> list[str]:
    return found(card, "check", **how)


def test_the_example_cards_break_no_rule() -> None:
    def fields_of(kind: str) -> tuple[str, tuple[str, ...]]:
        return design.NOTE_TYPES[kind].name, design.NOTE_TYPES[kind].written

    cards, problems = read_cards(EXAMPLES.read_text(encoding="utf-8"), fields_of, preamble=True)
    assert not problems
    entries = [(card.id, card, fields_of(card.kind)[1], card.kind == "cloze") for card in cards]
    alone = [f for _, card, names, is_cloze in entries for f in check(card, names, is_cloze)]
    assert [f for f in alone if f.level == "error"] == []
    # 01-02 quotes a claim and 01-08 answers with a letter: reasons to leave a hint as it is
    assert len(alone) <= 2, [f"{f.card}: {f.text}" for f in alone]
    assert check_together(entries) == []


@pytest.mark.parametrize(
    ("card", "said"),
    [
        (basic("", "x"), "Front is empty"),
        (basic("Why?", " "), "Back is empty"),
        (basic(LONG, "**x**"), "Front has 46 words, at most 45: split the card or move the rest into Explain"),
        (basic("Why?", "**x**", Explain=" ".join(["word"] * 91)), "Explain has 91 words, at most 90: split the card"),
        (
            basic("What prints?\n```python\n" + "x" * 41 + "\n```", "**x**"),
            "Front: a line of python has 41 characters, a phone shows 40: break it after an operator or shorten the names",
        ),
        (basic("What prints?\n```python\nx = 1", "**x**"), "Front: a code block is never closed"),
        (
            basic(r"Why is \frac{1}{2} small?", "**x**"),
            r"Front: LaTeX outside a formula, it shows as typed: put '\frac'",
        ),
        (basic("Why?", "<span>**x**</span>"), "Back: '<span>' shows as typed. A card's text is Markdown"),
        (cloze("Rome is on the Tiber"), "Text has no gap: write {{c1::hidden}}"),
        (cloze("{{c1::Rome}} is on the {{c3::Tiber}}"), "the gaps are numbered [1, 3], not 1, 2, 3"),
        (cloze("{{c1::Rome is on the Tiber"), "c1 is never closed: }} is missing"),
    ],
)
def test_errors_say_what_to_do(card: Card, said: str) -> None:
    [error] = errors(card)
    assert error.startswith(said)


def test_a_missing_picture_is_an_error_where_pictures_can_be_looked_up() -> None:
    card = basic("Which point?\n![](curve-a.png)", "**Q.**\n![](gone.png)")
    assert errors(card, has_picture=lambda name: name == "curve-a.png") == ["Back: there is no picture gone.png"]
    assert errors(card) == []


def test_limits_are_hints_in_a_note_type_of_the_users() -> None:
    card = basic(LONG, "**x**")
    assert errors(card, strict=False) == []
    assert hints(card, strict=False) == ["Front has 46 words, at most 45: split the card"]
    # without a bold answer only a list is worth a word there: their cards were not written for the design
    assert hints(basic("What are the Baltic states?", "Estonia, Latvia, Lithuania"), strict=False) == [
        "the answer reads like a list: give every item a card of its own"
    ]
    assert (
        hints(basic("Why does ice float?", "It is less dense than water, because of its lattice."), strict=False) == []
    )


@pytest.mark.parametrize(
    ("card", "said"),
    [
        (basic(" ".join(["word"] * 33) + "?", "**x**"), "Front has 33 words: aim for 20"),
        (basic("Why?", "It just is."), "no bold short answer on the back"),
        (basic("Why?", "**a** and **b** and **c**"), "more than two bold parts on the back"),
        (basic("Why?", "**" + " ".join(["word"] * 13) + "**"), "the short answer has 13 words"),
        (basic("Is a heap a tree?", "**Yes.**"), "a yes/no question is a coin flip"),
        (basic("Ist ein Heap ein Baum?", "**Ja.**"), "a yes/no question is a coin flip"),
        (basic("Name the three goals of security.", "**CIA**"), "asks for a list"),
        (basic("Nenne die drei Schutzziele.", "**CIA**"), "asks for a list"),
        (
            basic("Why does binary search need sorted arrays?", "**Binary search on sorted arrays**"),
            "the question already says the answer",
        ),
        (basic("What does the lecture say about heaps?", "**x**"), "Front: 'lecture' talks about its source"),
        (basic("Why?", "**x** — and more"), "Back: '—' is a dash used as a pause"),
        (basic("Why?", "**x** → y"), "Back: '→' is an arrow in running text"),
        (basic("Why?", "**x** plays a key role"), "Back: 'plays a key role' is filler"),
        (basic("Why?", "**x** $\\text{Größe}$"), "Back: MathJax has no ä, ö, ü, ß"),
        (basic("Why?", "**x**", Gloss="TTL means time to live"), "Gloss reads like (TTL = time to live)"),
        (cloze("{{c1::a}} {{c2::b}} {{c3::c}} {{c4::d}}"), "4 gaps on one note"),
        (cloze("{{c1::one two three four five six seven eight nine}} x"), "c1 hides 9 words"),
        (cloze("{{c1::std::move}} casts to an rvalue."), "c1: Anki shows what follows '::' as the hint"),
        (cloze("{{c1::Outer::Inner::f}} is the full name."), "c1: Anki shows what follows '::' as the hint"),
        (basic("What prints?\n```\n" + "x\n" * 14 + "x\n```", "**x**"), "Front: 15 lines of code, a phone shows 14"),
    ],
)
def test_hints_name_the_habit(card: Card, said: str) -> None:
    assert errors(card) == []
    assert any(hint.startswith(said) for hint in hints(card)), hints(card)


@pytest.mark.parametrize(
    "card",
    [
        basic(
            "Was passiert bei einem Deadlock?",
            "**Zwei Transaktionen warten aufeinander.** Keine gibt ihre Sperre frei.",
        ),
        basic("Why is the sky blue?", "**Blue light scatters most.** Short waves hit more molecules."),
        basic("Was the result 1 or 2, and why?", "**1.** Both threads read 0."),  # asks for the reason
        basic("What is $\\frac{1}{2} + \\frac{1}{3}$?", "$$\\frac{5}{6}$$"),  # the formula is the answer
        basic(
            "Which join keeps rows without a partner?", "**The outer join.**\n```sql\nSELECT * FROM a LEFT JOIN b\n```"
        ),
        cloze("A {{c1::mutex}} lets only {{c2::one thread}} in at a time."),
        cloze("$E = {{c1::mc^2}}$", Back="Mass is energy."),
        cloze("{{c1::Rome::a city}} is the capital of {{c2::Italy}}."),  # a hint
        cloze("`{{c1::std::move}}` casts to an rvalue, {{c2::`a::b::c`}} names c."),  # code
        cloze("{{c1::An outer {{c2::gap::hint}}::hint}} holds an inner one."),
    ],
)
def test_good_cards_get_no_finding(card: Card) -> None:
    assert errors(card) == [] and hints(card) == []


def test_cards_are_checked_against_each_other() -> None:
    one = basic("Why does binary search need a sorted array to work?", "**It halves the range.**")
    two = basic("Why does binary search need a sorted array to work?", "**x**")
    three = basic("What halves the range in every step of a search in a sorted array?", "**Binary search.**")
    entries = [(f"#{n}", card, BASIC, False) for n, card in enumerate([one, two, three], start=1)]
    texts = [(f.card, f.text, f.other) for f in check_together(entries)]
    assert ("#1", "asks almost the same as #2: which one goes?", "#2") in texts
    assert check_together(entries, similar=False) == []

    asked = basic("Which step of a binary search halves the range of a sorted array?", "**x**")
    told = basic("How does a binary search in a sorted array get by with few steps?", "**halves the range**")
    [finding] = check_together([("#1", asked, BASIC, False), ("#2", told, BASIC, False)])
    assert (finding.card, finding.other) == ("#2", "#1") and "gives this answer away: halves the range" in finding.text


def test_a_number_that_is_used_twice_is_an_error() -> None:
    cards = [Card("basic", id="01-01", fields={"Front": "a", "Back": "b"}) for _ in range(2)]
    [finding] = check_together([(card.id, card, BASIC, False) for card in cards])
    assert finding == Finding("01-01", "error", "the number 01-01 is taken: the learner's progress hangs on it")


def test_a_deck_of_gaps_gets_one_hint() -> None:
    gaps = [(f"#{n}", cloze(f"Fact {n} is {{{{c1::this number {n}}}}}"), CLOZE, True) for n in range(6)]
    asks = [(f"#{n}", basic(f"Why does thing number {n} happen at all?", "**x**"), BASIC, False) for n in range(6, 20)]
    [finding] = check_together(gaps + asks, similar=False)
    assert finding.text == "6 of 20 notes are gaps: most of them ask better as a question"


def test_flags_are_the_short_names_for_statistics() -> None:
    card = basic("Name the three goals.", "**" + " ".join(["word"] * 13) + "**")
    assert flags(check(card, BASIC, False)) == ["LIST_LIKE", "LONG_ANSWER"]
