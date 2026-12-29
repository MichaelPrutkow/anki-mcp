"""Cards as text: reading the format, and the way to Anki's HTML and back."""

import json
from pathlib import Path

import pytest

from anki_mcp import design
from anki_mcp.cardtext import (
    Card,
    alike,
    blocks,
    bold,
    cloze_spans,
    code_blocks,
    faithful,
    formulas,
    head,
    pictures,
    read_cards,
    restore_backslashes,
    to_html,
    to_text,
    words,
    write_card,
)

EXAMPLES = Path(__file__).parent.parent / "skills" / "create-cards" / "examples.md"
DATA = Path(__file__).parent / "data"


def fields_of(kind: str) -> tuple[str, tuple[str, ...]] | str:
    made = design.NOTE_TYPES.get(kind)
    return (made.name, made.written) if made else f"no note type '{kind}'"


def examples() -> list[Card]:
    cards, problems = read_cards(EXAMPLES.read_text(encoding="utf-8"), fields_of, preamble=True)
    assert not problems
    return cards


def test_a_card_is_read_with_its_number_tags_and_notes() -> None:
    text = "## basic | id: 01-03 | deck: Biology::Cells | tags: trap prio-A\nFront: Why?\nBack: **Because.**\nWhy: it sticks"
    [card], problems = read_cards(text, fields_of)
    assert not problems
    assert (card.kind, card.id, card.deck, card.tags) == ("basic", "01-03", "Biology::Cells", ["trap", "prio-A"])
    assert card.fields == {"Front": "Why?", "Back": "**Because.**"}
    assert card.notes == {"Why": "it sticks"}  # for the author, never a field
    assert write_card(card) == text


def test_a_field_runs_over_lines_until_the_next_field() -> None:
    text = "## basic\nFront: What does it print?\n```python\nx = {1: 2}\nprint(x)\n```\nBack: **`{1: 2}`**\n\nA dict."
    [card], problems = read_cards(text, fields_of)
    assert not problems
    assert card.fields["Front"] == "What does it print?\n```python\nx = {1: 2}\nprint(x)\n```"
    assert card.fields["Back"] == "**`{1: 2}`**\n\nA dict."


def test_what_looks_like_a_card_or_a_field_inside_code_is_code() -> None:
    text = "## basic\nFront: What is the title?\n```markdown\n## Results\nBack: none\n```\nBack: **Results**"
    [card], problems = read_cards(text, fields_of)
    assert not problems and card.fields["Back"] == "**Results**"
    assert "## Results\nBack: none" in card.fields["Front"]


def test_problems_name_the_card_the_line_and_the_fields() -> None:
    text = "stray\n## basic\nFront: a\nAnswer: b\n## nope\nFront: c\n## cloze | colour: red\nText: {{c1::x}}"
    cards, problems = read_cards(text, fields_of)
    assert problems == [
        "line 1: text before the first card. Each card starts with '## basic' or '## cloze'",
        "card 2 (line 5): no note type 'nope'",
        "card 3 (line 7): 'colour: red' is not 'id: <number>', 'deck: <name>' or 'tags: <a b>'",
    ]
    # "Answer: b" is no field name of any note type, so it is content of the field before
    assert cards[0].fields == {"Front": "a\nAnswer: b"}


def test_a_field_of_another_note_type_is_not_swallowed() -> None:
    text = "## cloze\nText: {{c1::Rome}} is on the Tiber\nFront: again?\nTags: x"
    _, problems = read_cards(text, fields_of)
    assert len(problems) == 2
    assert (
        "line 3, 'Front:' is no field. Cloze (Explain) has: Text, Back, Explain, Context, Gloss, Source." in problems[0]
    )
    assert "Tags, deck and id go into the '##' line" in problems[1]


def test_a_field_that_is_there_twice_is_a_problem() -> None:
    _, problems = read_cards("## basic\nFront: a\nBack: b\nBack: c", fields_of)
    assert problems == [
        "card 1 (line 1): Back appears twice, again in line 4. If that line is content, begin it with a space"
    ]


def test_an_empty_text_and_a_file_with_a_title() -> None:
    assert blocks("")[1] == ["no card. Each card starts with a line '## basic' or '## cloze'"]
    found, problems = blocks("# Chapter 1\n\nnotes\n\n## basic\nFront: a", preamble=True)
    assert not problems and [(line, top) for line, top, _ in found] == [(5, " basic")]


def test_the_head_takes_a_note_id_for_exported_cards() -> None:
    card, problems = head(" Basic | nid: 1700000000123 | tags: a")
    assert not problems and (card.kind, card.nid, card.tags) == ("Basic", 1700000000123, ["a"])
    assert write_card(card).startswith("## Basic | nid: 1700000000123 | tags: a")


@pytest.mark.parametrize(
    ("text", "made"),
    [
        ("**Both read 0.** Then `n += 1`.", '<b>Both read 0.</b> Then <code class="n">n += 1</code>.'),
        ("==marked== and *slanted*", "<mark>marked</mark> and <i>slanted</i>"),
        ("$a < b$ holds", r"\(a \lt  b\) holds"),
        ("Why is $x^2 \\geq 0$?", 'Why is <span class="nb">\\(x^2 \\geq 0\\)?</span>'),
        ("see\n$$\\int_0^1 x\\,dx$$\nbelow", r"see\[\int_0^1 x\,dx\]below"),
        ("a < b & c", "a &lt; b &amp; c"),
        ("H<sub>2</sub>O<br>next", "H<sub>2</sub>O<br>next"),
        ("<div>x</div>", "&lt;div&gt;x&lt;/div&gt;"),
        ("costs \\$5, not $5", "costs $5, not $5"),
        ("one\ntwo", "one<br>two"),
        ("k = 2, about 5 ms", "k\u00a0=\u00a02, about 5\u00a0ms"),
        ("![](curve-a.png)", '<img src="curve-a.png">'),
        ('<img src="tree-a.png">', '<img src="tree-a.png">'),
        ("- one\n- **two**", "<ul><li>one</li><li><b>two</b></li></ul>"),
    ],
)
def test_text_becomes_html(text: str, made: str) -> None:
    assert to_html(text) == made


def test_code_blocks_get_their_colours_and_keep_their_signs() -> None:
    made = to_html("```python\ndef f(x):  # doubles\n    return 'a' if x < 2 else **x * 2**\n```")
    assert made == (
        '<pre class="code lang-python"><span class="w">def</span> f(x):  <span class="k"># doubles</span><br>'
        '    <span class="w">return</span> <span class="s">\'a\'</span> <span class="w">if</span> x &lt; 2 '
        '<span class="w">else</span> <b>x * 2</b></pre>'
    )
    # an unknown language is shown as it is, an apostrophe opens no string there
    assert to_html("```http\nGET /it's HTTP/1.1\n```") == '<pre class="code lang-http">GET /it\'s HTTP/1.1</pre>'
    assert "lang-cpp" in to_html("```c++\nint x;\n```") and "lang-sql" in to_html("```postgresql\nSELECT 1\n```")


def test_tables_with_and_without_a_head() -> None:
    made = to_html("| | sick | healthy |\n|---|---|---|\n| positive | 40 | 10 |")
    assert made == (
        '<table class="t"><tr><th></th><th>sick</th><th>healthy</th></tr>'
        "<tr><td>positive</td><td>40</td><td>10</td></tr></table>"
    )
    assert to_html("| a | $x$ |\n| b | `y` |") == (
        '<table class="t"><tr><td>a</td><td>\\(x\\)</td></tr><tr><td>b</td><td><code class="n">y</code></td></tr></table>'
    )


def test_gaps_survive_formulas_and_braces() -> None:
    text = r"Bayes: $P(A \mid B) = \dfrac{ {{c1::P(B \mid A)}} \; P(A) }{ {{c2::P(B)}} }$"
    made = to_html(text)
    assert "{{c1::P(B \\mid A)}}" in made and "{{c2::P(B)}}" in made and made.startswith("Bayes: \\(")
    assert [(n, hidden) for _, _, n, hidden in cloze_spans(text)] == [(1, r"P(B \mid A)"), (2, "P(B)")]
    # a brace right after or before a gap's marks would end the gap for Anki
    assert to_html(r"{{c1::$\frac{1}{2}$}}") == r"{{c1::\(\frac{1}{2}\)}}"
    assert to_html(r"${{c1::{a}}}$") == r"\({{c1:: {a} }}\)"
    assert to_html('d = {{c1::{"k": {}}}}') == 'd = {{c1:: {"k": {} } }}'
    assert (
        to_html('```json\n{"a": {"b": {{c1::1}}}}\n```') == '<pre class="code lang-json">{"a": {"b": {{c1::1}}}}</pre>'
    )
    with pytest.raises(ValueError, match="c1 is never closed"):
        cloze_spans("{{c1::open")
    assert to_html("{{c1::open") == "{{c1::open"


@pytest.mark.parametrize(
    ("text", "made"),
    [
        # in code and in a formula "::" is an operator, and Anki would take the rest for the hint of the gap
        (
            "`a::b` and {{c1::`xs[::-1]`::slice}}",
            '<code class="n">a::b</code> and {{c1::<code class="n">xs[:<!-- -->:-1]</code>::slice}}',
        ),
        (
            "```cpp\ny = {{c1::std::move}}(x);\nxs[::2]\n```",
            '<pre class="code lang-cpp">y = {{c1::std:<!-- -->:move}}(x);<br>xs[::2]</pre>',
        ),
        (
            "```python\n{{c1::a {{c2::b[::2]}}}}\n```",
            '<pre class="code lang-python">{{c1::a {{c2::b[:<!-- -->:2]}}}}</pre>',
        ),
        ("`{{c1::std::move}}`", '<code class="n">{{c1::std:<!-- -->:move}}</code>'),
        ("${{c1::a::b}}$", "\\({{c1::a:<!-- -->:b}}\\)"),
        ("{{c1::Rome::a city}}", "{{c1::Rome::a city}}"),  # in a sentence it is the hint
        ("{{c1::std:<!-- -->:move}} moves", "{{c1::std:<!-- -->:move}} moves"),  # typed as Anki's manual says
    ],
)
def test_colons_in_the_code_of_a_gap_are_no_hint(text: str, made: str) -> None:
    assert to_html(text) == made
    assert to_text(made) == text and faithful(made)


def test_every_example_card_reads_back_as_it_was_written() -> None:
    cards = examples()
    assert len(cards) == 18
    pinned = json.loads((DATA / "examples-html.json").read_text(encoding="utf-8"))
    for card in cards:
        for name, text in card.fields.items():
            made = to_html(text)
            # The decks that were built by hand hold exactly this HTML. If it changes, every card of theirs counts as
            # changed the next time its file is applied.
            assert made == pinned[card.id][name], (card.id, name)
            assert faithful(made), (card.id, name)
            if "$$" not in text and "\n|" not in text:  # these get lines of their own on the way back
                assert to_text(made) == text, (card.id, name)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("<div>one</div><div><br></div><div>two</div>", "one\n\ntwo"),  # as Anki's editor stores three lines
        ("a<div>b</div><div>c</div>", "a\nb\nc"),
        ("<div><strong>Bold</strong> and <em>slanted</em> &quot;quoted&quot;</div>", '**Bold** and *slanted* "quoted"'),
        ("5&nbsp;ms &lt; 1 s, costs 5 $", "5 ms < 1 s, costs 5 \\$"),
        ("x <ul><li>a</li><li>b</li></ul> y", "x\n- a\n- b\ny"),
        (  # a code block is its lines: the plugin marks and colours it its own way
            '<pre><code class="language-python">def f(xs):\n    return [x for x in xs if x &lt; 2]</code></pre>',
            "```python\ndef f(xs):\n    return [x for x in xs if x < 2]\n```",
        ),
    ],
)
def test_html_from_ankis_editor_reads_as_text_without_a_visible_change(value: str, text: str) -> None:
    assert to_text(value) == text and faithful(value)


def test_two_fields_are_alike_if_they_show_the_same() -> None:
    made = to_html("```python\nif x:\n    return 1\n```\n**Yes.** It returns.")
    assert alike(made, "<pre><code>if x:\n    return 1</code></pre><strong>Yes.</strong>&nbsp;It returns.<br>")
    assert not alike(made, made.replace("    ", "  "))  # indentation shows in code
    assert not alike(made, made.replace("returns", "comes back"))
    # Anki renames a picture that a package brings under a name it has for another one.
    assert alike('<img src="tree.png">', '<img src="tree-5c79d92f0d1dfc71e1d5f73fcb028a0679176b7f.png">')
    assert not alike('<img src="tree.png">', '<img src="bush.png">')


def test_a_code_block_right_after_the_name_of_a_field_ends_where_it_ends() -> None:
    text = "## basic\nFront: ```python\nx = 1\n```\nWhat is x?\nBack: **1.** It is set.\n\n## basic\nFront: Next?\nBack: **Yes.** Sure."
    cards, problems = read_cards(text, lambda kind: ("Basic (Explain)", ("Front", "Back", "Explain")))
    assert not problems and [list(card.fields) for card in cards] == [["Front", "Back"], ["Front", "Back"]]
    assert cards[0].fields["Front"] == "```python\nx = 1\n```\nWhat is x?"


def test_a_line_that_begins_with_a_space_is_content_and_a_card_is_written_that_way() -> None:
    fields = {
        "Front": "```yaml\nBack: no field\n## no card\n```\nWhat does the file set?",
        "Back": "**Nothing.** These lines are text:\nExplain: like this\n## and this\nNote: and this stays as it is",
    }
    card = Card("basic", id="01-09", fields=fields, notes={"Why": "one\nExam: two"})
    names = ("Front", "Back", "Explain")
    written = write_card(card, names)
    assert "\n Explain: like this\n ## and this\nNote: and this stays as it is\n" in written
    assert "\nBack: no field\n## no card\n" in written  # code is never read as anything else
    again, problems = read_cards(
        written + "\n\n## basic | id: 01-10\nFront: Next?\nBack: **Yes.** Sure.", lambda kind: ("B", names)
    )
    assert not problems and len(again) == 2 and again[0].notes == {"Why": "one\n Exam: two"}
    assert all(alike(to_html(again[0].fields[name]), to_html(text)) for name, text in fields.items())


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ('<span style="color: red">red</span> <font color="#00f">blue</font>', "red blue"),
        ("<code>memcpy(dst, src, n)</code>", "`memcpy(dst, src, n)`"),
        ("<code>a<br>b</code> and <code></code>x", "```\na\nb\n```\nand x"),
        (
            '<anki-mathjax>x^2</anki-mathjax> is <anki-mathjax block="true">\\frac{1}{2}</anki-mathjax>',
            "$x^2$ is\n$$\\frac{1}{2}$$",
        ),
        (
            "<table><tbody><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2<br>3</td></tr></tbody></table>",
            "| a | b |\n|---|---|\n| 1 | 2 3 |",
        ),
        ("<ol><li>first</li><li>second</li></ol>", "1. first\n2. second"),
        ('<img src="my heart.png" width="300"><img alt="x" src=\'a.png\'>', '<img src="my heart.png">\n![](a.png)'),
        ('<a href="https://example.com">a link</a><script>x()</script>', "a link"),
    ],
)
def test_other_html_is_read_as_far_as_a_cards_text_can_hold_it(value: str, text: str) -> None:
    assert to_text(value) == text
    assert not faithful(value)  # something is gone or looks different, so nobody writes it back unasked
    assert faithful(to_html(text))  # what was read is stable from here on


def test_operators_in_code_are_no_emphasis() -> None:
    made = to_html("```python\nx**2 + y**2\nf(**a, **b)\n2 ** 3 ** 2\nreturn **x * 2**\na == b == c\na==b==c\n```")
    assert made.count("<b>") == 1 and "<b>x * 2</b>" in made and "<mark>" not in made
    made = to_html("```sql\nSELECT **COUNT**(*) FROM t WHERE x = ==NULL==\n```")
    assert '<b><span class="w">COUNT</span></b>(*)' in made and '<mark><span class="w">NULL</span></mark>' in made
    assert "<b>" not in to_html("```c\nchar **argv, **env;\n```")


def test_backslashes_that_json_took_come_back_only_in_formulas() -> None:
    text, restored = restore_backslashes("$\x0crac{1}{2} \text{ and } \rho$ but a\ttab and `\tcode`")
    assert text == "$\\frac{1}{2} \\text{ and } \\rho$ but a\ttab and `\tcode`"
    assert restored == ["\\frac", "\\text", "\\rho"]


def test_counting_reads_what_the_learner_reads() -> None:
    text = "**Both read 0** before `n += 1` runs, so $n = 1$.\n```python\nx = 1\n```\n![](a.png)"
    assert words(text) == 8  # code and a short formula count as one word each, the block and the picture as none
    assert words(r"$\int x\,e^{x}\,dx = (x-1)\,e^{x} + C$") == 3  # a long formula takes longer to read
    assert bold(text) == ["Both read 0"]
    assert pictures(text + '\n<img src="b.png">') == ["a.png", "b.png"]
    assert formulas(text) == ["n = 1"]
    assert code_blocks(text) == [("python", "x = 1")]
    assert words("{{c1::one two}} three") == 3
