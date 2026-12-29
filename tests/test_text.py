import pytest

from anki_mcp.anki import NoteType
from anki_mcp.drafts import DraftCard, _picture_hints
from anki_mcp.stats import card_flags
from anki_mcp.text import (
    cloze_ords,
    comparable,
    line_breaks_to_html,
    lint,
    prepare,
    readable,
    repair,
    strip_html,
    to_markdown,
)


def test_repair_gives_formulas_their_backslashes_back() -> None:
    # Each control character below is what JSON makes of a backslash and the letter after it.
    value, repaired = repair("\\(\text{DOM} \frac{1}{2} \beta \rho \to\\) und \\(x =\n u_1 \neq y\\)")
    assert value == "\\(\\text{DOM} \\frac{1}{2} \\beta \\rho \\to\\) und \\(x =\n u_1 \\neq y\\)"
    assert repaired == ["\\text", "\\frac", "\\beta", "\\rho", "\\to", "\\neq"]


def test_repair_leaves_real_line_breaks_and_text_alone() -> None:
    # "\nu" and "\ne" are macros, but a formula line may just as well start with u or e: too short to guess.
    assert repair("\\[a\nu_1 + b\ne\\]") == ("\\[a\nu_1 + b\ne\\]", [])
    assert repair("Tab\tim Text, a < b") == ("Tab\tim Text, a &lt; b", ["< as &lt;"])
    assert repair("\\(a<b\\) <b>fett</b> x<y") == ("\\(a&lt;b\\) <b>fett</b> x&lt;y", ["< as &lt;"])


def test_short_names_that_lost_their_backslash() -> None:
    # Nobody breaks the line of a formula inside a sentence, so there it is no guess.
    assert repair("\\(\nu = 1\\), \\(a \ne b\\), \\(M \ni x\\)") == (
        "\\(\\nu = 1\\), \\(a \\ne b\\), \\(M \\ni x\\)",
        ["\\nu", "\\ne", "\\ni"],
    )
    typed = "\\(a\ne\\)"  # as plain text, where a line break is one
    assert repair(typed, newlines=False) == (typed, [])
    assert lint({"F": "\\[a \ne b\\]"}) == ["F: a line break before 'e' in a formula: was \\ne meant?"]
    several_lines = "\\[\ne = 1\n\\] \\[\\begin{aligned}\ne &= 1 \\\\\nu &= 2 \\\\[4pt]\ne &= 3\n\\end{aligned}\\]"
    assert lint({"F": several_lines}) == [] and repair(several_lines) == (several_lines, [])
    table = "\\(\\begin{array}{c|c}\n\\circ & e \\\\ \\hline\ne & e \\\\\n\\end{array}\\)"
    assert lint({"F": table}) == [] and repair(table) == (table, [])


@pytest.mark.parametrize(
    "text",
    ["for (i=0; i<n; i++)", "Wann gilt x<y?", "n<m bei A=b", "a<b && c>d", "a <b and c> d", "3</4", "a<!b", "Map<K,V>"]
    + ["git switch <branch_name>", "SELECT <Schlüssel>", "while (a<b->size)"],
)
def test_a_less_than_sign_does_not_cut_the_card_off(text: str) -> None:
    fixed, repaired = repair(text)
    assert fixed == text.replace("<", "&lt;") and repaired == ["< as &lt;"]
    assert strip_html(fixed) == readable(fixed) == text


@pytest.mark.parametrize(
    "tag",
    [
        "<br>",
        "<BR />",
        "<b>x</b>",
        "<img src=a.png>",
        "<img src='a.png' width=\"30\">",
        '<img alt="\\(x<y\\)" src="b.png">',
        '<a href="https://a.b/?c=d&e">x</a>',
        '<img src="a.png"alt="x">',
        "<video controls src=a.mp4></video>",
        "<o:p></o:p>",
        "<!-- x -->",
        "<![if !supportLists]>",
    ],
)
def test_real_tags_stay(tag: str) -> None:
    assert repair(tag) == (tag, [])
    assert "<" not in strip_html(tag)


def test_text_between_a_smaller_and_a_greater_sign_is_no_tag() -> None:
    assert strip_html("a < b und <i>c</i> > d") == "a < b und c > d"


def test_words_of_lists_tables_and_code_stay_apart() -> None:
    table = "<table><tr><th>Name</th><th>Fall</th></tr><tr><td>Quicksort</td><td>\\(n^2\\)</td></tr></table>"
    assert strip_html("Ventrikel<ul><li>links</li><li>rechts</li></ul>") == "Ventrikel links rechts"
    assert strip_html(f"Vergleich{table}") == "Vergleich Name | Fall Quicksort | \\(n^2\\)"
    assert readable(f"Vergleich{table}") == "Vergleich\nName | Fall\nQuicksort | \\(n^2\\)"
    assert to_markdown(f"Vergleich{table}") == "Vergleich\n\n| Name | Fall |\n| --- | --- |\n| Quicksort | $n^2$ |"
    code = "Was gibt f zurück?<pre><code>def f(x):\n    if x &lt; 3:\n\treturn 1</code></pre>"
    assert readable(code) == "Was gibt f zurück?\ndef f(x):\n    if x < 3:\n    return 1"


def test_a_picture_is_named_where_that_tells_two_cards_apart() -> None:
    masks = "{{c1::image-occlusion:rect:left=.1:top=.2:width=.3:height=.4:oi=1}}<br>" * 2
    assert strip_html(masks + 'Herz <img src="a.png">') == "[masks] Herz [image]"
    assert strip_html('Herz <img src="a.png" width="3">', names=True) == "Herz [image: a.png]"


def test_markdown_links_pictures_in_a_folder() -> None:
    field = '<img src="a b.png"> <img src="https://a.b/c.png">'
    assert to_markdown(field, "/Anki 2/media") == "![](/Anki%202/media/a%20b.png) ![](https://a.b/c.png)"


def test_code_keeps_its_lines_in_markdown() -> None:
    field = "<pre><code>  if x:<br>    {{c1::return}} 1</code></pre>Aufruf <code>f(\\(x\\))</code>, <code>a`b</code>"
    assert to_markdown(field) == "```\n  if x:\n    return 1\n```\n\nAufruf `f(\\(x\\))`, ``a`b``"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\\({{c1::\\frac{1}{\\sqrt{2}}}}\\)", "\\({{c1::\\frac{1}{\\sqrt{2} } }}\\)"),
        ("{{c1::\\(a_{n_{k}}\\)}} von {{c2::\\(a_n\\)}}", "{{c1::\\(a_{n_{k} }\\)}} von {{c2::\\(a_n\\)}}"),
        ("{{c1::a {{c2::\\(x_{i_{j}}\\)}} b}}", "{{c1::a {{c2::\\(x_{i_{j} }\\)}} b}}"),
        ("\\(M = {{c1::\\{0,1\\}}}\\) und {{c2::b}}", "\\(M = {{c1::\\{0,1\\} }}\\) und {{c2::b}}"),
        ("\\({{c1::\\left\\{a\\right\\}::Menge}}\\)", None),
        ("\\({{c1::\\frac{\\{a\\}}{b}}}\\)", "\\({{c1::\\frac{\\{a\\} }{b} }}\\)"),
    ],
)
def test_braces_of_latex_do_not_end_a_cloze(value: str, expected: str | None) -> None:
    # Anki ends a cloze at the first "}}", whatever stands before it.
    repaired = ["}} inside a cloze as } }"] if expected else []
    assert repair(value) == (expected or value, repaired)
    assert lint({"F": expected or value}) == []


def test_braces_of_code_are_parted_by_something_nobody_sees() -> None:
    fixed, repaired = repair("{{c1::<code>if (a) { while (b) {}}</code>}} und {{c2::<code>{{ name }}</code>}}")
    assert fixed == "{{c1::<code>if (a) { while (b) {}<!-- -->}</code>}} und {{c2::<code>{{ name }<!-- -->}</code>}}"
    assert repaired == ["}} inside a cloze as }<!-- -->}"] and repair(fixed) == (fixed, [])
    assert readable(fixed).endswith("{{c2::{{ name }}}}") and lint({"F": fixed}) == []


@pytest.mark.parametrize(
    "value", ["\\(x^{{{c1::2}}}\\)", "\\(\\frac{{{c1::a}}}{b}\\)", "{{c1::\\(\\{1\\}\\)}}", "{{c1::a}} }}", "{{c1::{}}"]
)
def test_clozes_that_end_where_they_should_stay(value: str) -> None:
    assert repair(value) == (value, []) and lint({"F": value}) == []


def test_a_percent_sign_does_not_swallow_the_rest_of_a_formula() -> None:
    # TeX reads everything after "%" as a comment, except in text.
    assert repair("\\(\\frac{105}{1 + 5%} = 100\\), 5%") == ("\\(\\frac{105}{1 + 5\\%} = 100\\), 5%", ["% as \\%"])
    right = "\\(5\\% \\text{oder {5%}} \\textcolor{#f00}{x}\\)"
    assert repair(right) == (right, []) and lint({"F": right}) == []


def test_words_in_a_formula_are_shown_as_they_are() -> None:
    # MathJax knows no backslash inside \\text: "\\text{50\\%}" shows "50\\%".
    fixed, repaired = repair("\\(5\\% \\text{50\\% R\\&D, a\\_b, 5\\,cm} \\textbf{#1} \\colorbox{red}{5\\%}\\)")
    assert fixed == "\\(5\\% \\text{50% R&amp;D, a_b, 5 cm} \\textbf{#1} \\colorbox{red}{5%}\\)"
    assert repaired == ["\\% in \\text", "\\& in \\text", "\\_ in \\text", "\\, in \\text"]
    fine = "\\(\\operatorname{a\\_b} \\text{mit $a\\_b$} \\textcolor{red}{5\\%} \\bbox[#ff0]{5\\%} \\text{\\{a\\}, \\$5}\\)"
    assert repair(fine) == (fine, []) and lint({"F": fine}) == []
    assert lint({"F": "\\(\\text{falls n \\leq 5}\\)"}) == [
        "F: MathJax shows \\leq inside \\text{} as text: close \\text{} before it"
    ]
    assert lint({"F": "\\(\\texttt{C:\\Users}\\)"}) == []


def test_a_name_after_an_ampersand_stays_a_name() -> None:
    # Browsers know some names without a semicolon: "&notEmpty" would show "¬Empty", "&param;" would show "¶m;".
    code = "<code>wait(&notEmpty, &mutex, &copy); int *p = &param; a &lt; b &amp;&amp; c</code>"
    fixed, repaired = repair(code)
    assert readable(fixed) == "wait(&notEmpty, &mutex, &copy); int *p = &param; a < b && c"
    assert repaired == ["& as &amp;"] and repair(fixed) == (fixed, [])
    assert readable(repair("Was tut &current?")[0]) == "Was tut &current?"
    signs = "&copy; &uuml; &alpha; &nbsp;R&D &copy <a href='x?a=1&copy=2'>y</a> \\(a &lt; b\\)"
    assert repair(signs) == (signs, [])


def test_doubled_backslashes_are_halved() -> None:
    assert repair("\\\\(\\\\frac{1}{2}\\\\) und \\\\[a \\\\\\\\ b\\\\]") == (
        "\\(\\frac{1}{2}\\) und \\[a \\\\ b\\]",
        ["doubled backslashes"],
    )
    assert repair("\\(\\\\alpha + 1\\)") == ("\\(\\alpha + 1\\)", ["doubled backslashes"])
    # Only what stands inside the formula was doubled, signs too.
    assert repair("\\(\\\\{a\\\\} \\\\to 4\\\\,\\\\%\\)")[0] == "\\(\\{a\\} \\to 4\\,\\%\\)"
    assert repair("\\(4\\\\,\\text{KiB}\\)")[0] == "\\(4\\,\\text{KiB}\\)"
    assert (
        repair("\\[\\\\begin{cases} a \\\\\\\\ b \\\\end{cases}\\]")[0] == "\\[\\begin{cases} a \\\\ b \\end{cases}\\]"
    )
    for right in ("\\[a = b \\\\ c = d\\]", "\\[a = b \\\\{}+ c\\]", "\\(\\sum_{\\substack{i &lt; n \\\\in M}}\\)"):
        assert repair(right) == (right, [])
    rows = "\\[\\begin{aligned} a &= 1 \\\\[4pt] b &= 2 \\\\cd \\end{aligned}\\] <code>\\\\(x\\\\)</code> C:\\\\neu"
    assert repair(rows) == (rows, [])


def test_code_may_show_the_signs_of_a_formula() -> None:
    field = "mit <code>\\(</code> am Anfang und <code>\\)</code> am Ende"
    assert repair(field) == (field, []) and lint({"F": field}) == []
    assert repair("<code>i<n && j>m</code>") == ("<code>i&lt;n && j>m</code>", ["< as &lt;"])
    [problem] = lint({"F": "Laufzeit <code>\\(O(n)\\)</code>"})
    assert problem == "F: a formula inside <code> stays source text: if it should render, take it out"


def test_a_line_of_a_formula_may_begin_with_a_name_like_mid() -> None:
    lines = "\\[\\begin{aligned} lo &= 0 \\\\\nmid &= 5 \\end{aligned}\\]\\[\nsim(a, b) = 1\n\\]"
    assert repair(lines) == (lines, [])
    assert repair("\\[a\nmid b \\\\\nabla f\\]") == ("\\[a\\nmid b \\\\\\nabla f\\]", ["\\nmid", "\\nabla"])


def test_a_formula_may_be_only_a_negated_relation() -> None:
    assert repair("Was heißt \\(\notin\\)?") == ("Was heißt \\(\\notin\\)?", ["\\notin"])
    assert lint({"F": "\\[\nmid\\]"}) == ["F: a line break before 'mid' in a formula: was \\nmid meant?"]
    assert repair("\\[\nmid\\]") == ("\\[\nmid\\]", [])


def test_no_line_of_a_formula_is_empty() -> None:
    lines = "\\[\\begin{aligned}\na &= b \\\\\n\nu &= 2 \\\\\n\ngeq c\n\\end{aligned}\\]"
    fixed, repaired = repair(lines)
    assert fixed == lines.replace("\ngeq", "\\ngeq") and repaired == ["\\ngeq"]
    assert lint({"F": fixed}) == ["F: a line break before 'u' in a formula: was \\nu meant?"]


def test_code_keeps_its_indentation() -> None:
    block = "<pre><code>    def area(self):\n        return 1<br>\n    x</code></pre>"
    assert line_breaks_to_html(f"Text\n{block}\nmehr\nEnde") == f"Text{block}mehr<br>Ende"


def test_powers_and_indices_stay_apart_from_the_number_before() -> None:
    value = "2<sup>8</sup> = 256, 10<sup>-3</sup>, H<sub>2</sub>O"
    assert strip_html(value) == readable(value) == "2^8 = 256, 10^(-3), H_2O"
    assert to_markdown(value) == value


def test_picture_names_with_an_ampersand() -> None:
    assert strip_html('<img src="a&amp;b.png">', names=True) == "[image: a&b.png]"


def test_lint_knows_what_mathjax_in_anki_knows() -> None:
    problems = lint({"Front": "\\(\\and \\rarr \\R \\argmin_x \\frca{1}{2}\\)"})
    expected = (
        "Front: MathJax in Anki does not know \\R (use \\mathbb{R}), \\and (use \\land), \\argmin "
        "(use \\operatorname*{argmin}), \\frca, \\rarr (use \\rightarrow)"
    )
    assert problems == [expected]
    assert lint({"Front": "\\(\\set{x} \\ce{H2O} \\degree \\Join \\coloneqq \\mathscr{A} \\cancel{x}\\)"}) == []
    assert lint({"Front": "\\(\\newcommand{\\R}{\\mathbb{R}} \\R^n\\)"}) == []


def test_lint_finds_broken_formulas() -> None:
    assert lint({"F": "\\(\\frac{1}{2\\)"}) == ["F: unbalanced { } in a formula"]
    assert lint({"F": "\\(\\left( x\\)"}) == ["F: \\left and \\right do not pair up"]
    assert lint({"F": "\\[\\begin{aligned} a \\end{align}\\]"})[0] == "F: \\end{align} does not match its \\begin"
    assert lint({"F": "\\(\\begin{tabular}x\\end{tabular}\\)"}) == ["F: MathJax has no environment 'tabular'"]
    rows = lint({"F": "\\[\\begin{aligned} a &= 1 \\ b &= 2 \\end{aligned}\\]"})
    assert rows == ["F: a single '\\' before a space: a new row is '\\\\' (four backslashes in JSON)"]
    assert lint({"F": "\\[\\begin{aligned} a &= 1 \\\\ b &= 2 \\end{aligned}\\]"}) == []
    assert lint({"F": "\\(\text{x}\\)"})[-1].startswith("F: a control character in a formula")


def test_lint_finds_what_makes_mathjax_give_up() -> None:
    assert lint({"F": "\\[a &= b \\\\ &= c\\]"})[0].startswith("F: '&' outside an environment")
    assert lint({"F": "\\(#A = 5\\)"}) == ["F: a '#' in a formula: write \\#"]
    assert lint({"F": "\\(x^a^b\\) \\(a_i_j\\)"}) == [
        "F: '^a^' has two exponents or two indices: put braces around what belongs together",
        "F: '_i_' has two exponents or two indices: put braces around what belongs together",
    ]
    fine = "\\(\\begin{pmatrix} 1 &amp; 2 \\end{pmatrix}\\) \\(\\text{R&amp;D \\#1}\\) \\(a &lt; b\\) \\(\\#A \\& B\\)"
    assert lint({"F": fine + " \\(\\sum_{i=1}^{n} x_i^2 + x_{i}'^2 + {x^2}^3\\)"}) == []
    assert lint({"F": "\\(\\{a_n\\}_{n \\in \\mathbb{N}} + \\|x_i\\|_2 + \\|A^\\top\\|^2\\)"}) == []


def test_lint_reads_clozes_like_anki() -> None:
    hint = "F: c1 hides only 'std' and shows 'vector' as its hint: if '::' belongs to the answer, write :<!-- -->:"
    assert lint({"F": "{{c1::std::vector}}"}) == lint({"F": "{{c1::<code>std::vector</code>}}"}) == [hint]
    assert "hides only 'map'" in lint({"F": "{{c1::map :: a -> b}}"})[0]
    assert (
        lint({"F": "{{c1::Paris::Stadt}} {{c2::a {{c3::b::c}}}} {{c4::std&#58;&#58;vector}} {{c5::std:<!-- -->:map}}"})
        == []
    )
    assert "c2 hides only 'std'" in lint({"F": "{{c2::<code>std::map</code> {{c1::x::y}}}}"})[0]
    ends = "F: c1 ends inside <code>: if that }} belongs to the answer, write }<!-- -->}"
    assert lint({"F": "{{c1::<code>}}</code>}}"}) == [ends]
    assert lint({"F": "{{c1::<code>}<!-- -->}</code>}} <pre>int {{c2::x}} = 1;</pre>"}) == []
    for slip in ("{{c2:Rom}}", "{c2::Rom}", "{{C2::Rom}}", "{{ c2::Rom}}"):
        [problem] = lint({"F": "{{c1::a}} " + slip})
        assert problem.endswith("is no cloze and stays on the card as text: write {{c2::...}}")
    assert lint({"F": "{{c1::Rom"}) == ["F: c1 is never closed: }} is missing"]


@pytest.mark.parametrize(
    "slip",
    ["**nicht**", "`ps aux`", "```", "# Titel", "|---|---|", "![x](y.png)", "[Skript](https://a.b/c)"],
)
def test_lint_finds_markdown(slip: str) -> None:
    [problem] = lint({"F": f"Text<br>{slip}"})
    assert "is Markdown, which Anki shows as it is" in problem


def test_lint_knows_what_only_looks_like_markdown() -> None:
    assert lint({"F": "x**2 + y**2, a*b, f[x](y), #1, <code>**p</code> <code>`date`</code> | a |"}) == []


def test_lint_finds_dollar_formulas_but_not_prices() -> None:
    assert lint({"F": "eine Menge hat $2^n$ Teilmengen"})[0].startswith("F: '$2^n$' does not render")
    assert lint({"F": "das $k$te Element"}) and lint({"F": "$$ a = b $$"})
    assert lint({"F": "von $5 auf $10 oder $1,50, (10$, 20$), $PATH und $HOME, $PATH:$HOME"}) == []


def test_lint_finds_a_string_in_code_that_was_cut_in_two() -> None:
    lost = 'F: a line break inside "..." in code: was \\n meant?'  # printf("%d\n") with one backslash in JSON
    for code in ('<pre><code>int x;\nprintf("%d\n", x);</code></pre>', '<code>puts("a \\"b\\"<br>");</code>'):
        assert lint({"F": code}) == [lost]
    fine = """<pre>f("a");\ng("b", "c");\nif (c == '"') x();\nif (d == '"') y();\n\"\"\"Text\n\"\"\"</pre> "a<br>b\""""
    assert lint({"F": fine}) == []


def test_lint_finds_markup_and_wording_slips() -> None:
    assert lint({"F": "Text <span>x</span><div>y</div>"}) == [
        "F: <div>, <span> (keep to br b i ul li pre code img; if it is meant as text, write &lt;)"
    ]
    assert lint({"F": "Ein Satz — und noch einer"}) == [
        "F: a dash used as a pause, use a comma, a colon or two sentences"
    ]
    assert lint({"F": "In HTML: <!-- Notiz -->"}) == [
        "F: Anki does not show the comment '<!-- Notiz -->': as text, write &lt;!--"
    ]
    assert lint({"F": "Seiten 3–5, <b>fett</b><br><ul><li>a</li></ul><pre><code>x}<!-- -->}</code></pre>"}) == []


def test_a_tag_over_several_lines_stays_one_tag() -> None:
    assert (
        line_breaks_to_html('Bild\n<img\n  src="a.png"\n  width="3">\nx') == 'Bild<br><img src="a.png" width="3"><br>x'
    )


def test_line_breaks_from_windows_are_line_breaks() -> None:
    lines = "Zwei Zeilen:\n\\[\\begin{aligned}a &= 1 \\\\\nu &= 2\\end{aligned}\\]\nEnde"
    assert prepare(lines.replace("\n", "\r\n")) == prepare(lines)
    assert prepare(lines)[1] == ["line breaks as <br>"]


def test_line_breaks_become_br_outside_formulas_and_code() -> None:
    text = "Zeile 1\nZeile 2<br>\nZeile 3\n<ul>\n<li>a</li>\n</ul>\n\\[a\nb\\]\n<pre><code>x\ny</code></pre>"
    assert line_breaks_to_html(text) == (
        "Zeile 1<br>Zeile 2<br>Zeile 3<ul><li>a</li></ul>\\[a\nb\\]<pre><code>x\ny</code></pre>"
    )


def test_markdown_uses_dollar_math_and_shows_cloze_answers() -> None:
    field = (
        "Was ist \\(a &lt; b\\)?<br>{{c1::Antwort::Hinweis}} und <b>fett</b>"
        "\\[\\frac{1}{2}\\]<ul><li>x</li></ul><pre><code>a &lt; b</code></pre>"
    )
    assert to_markdown(field) == (
        "Was ist $a < b$?  \n**Antwort** und **fett**\n\n$$\n\\frac{1}{2}\n$$\n\n- x\n\n```\na < b\n```"
    )
    assert to_markdown("\\({{c1::x}} = 1\\) <img src='a.png'> <img src=b.png>") == "$x = 1$ ![](a.png) ![](b.png)"


def test_clozes_inside_one_another_and_on_several_cards() -> None:
    nested = "{{c1::Berlin ist {{c2::die Hauptstadt::Rolle}} von D::ein Satz}}"
    assert to_markdown(nested) == "**Berlin ist die Hauptstadt von D**"
    assert comparable(nested) == "berlin ist die hauptstadt von d"
    several = "{{c1,3::2**3}} ist {{c2::8}}"
    assert to_markdown(several) == "**2**3** ist **8**"
    assert cloze_ords({"Text": several, "Back Extra": ""}) == [1, 2, 3]


def test_picture_hints_skip_words_that_only_look_like_drawings() -> None:
    texts = ["Was passiert automatisch beim COMMIT?", "Was ist Kryptographie?", "Wer schrieb die Biographie?"]
    texts += ["Zeichne den B-Baum nach Einfügen von 7", "Welche Kanten hat der Graph?", "Was akzeptiert der Automat?"]
    cards = [DraftCard(n=i, deck="d", note_type="Basic", fields={"Front": t}) for i, t in enumerate(texts, 1)]
    assert _picture_hints(cards, cards) == ["#4 (baum)", "#5 (graph)", "#6 (automat)"]


def test_picture_hints_skip_compounds_that_are_not_drawn() -> None:
    def hinted(text: str) -> bool:
        card = DraftCard(deck="d", note_type="Basic", fields={"Front": text})
        return bool(_picture_hints([card], [card]))

    drawn = ("Binärbaum", "Petri-Netz", "Reihenschaltung", "Zustandsautomat", "Teilgraph", "circuit")
    assert all(hinted(text) for text in drawn)
    assert not any(hinted(text) for text in ("Baumwolle", "Baumol", "Abschaltung", "Petrischale", "zustandslos"))
    words = ("kryptographisch", "lexikographisch", "Seismograph", "Telegraph", "Graphikkarte", "short-circuit")
    assert not any(hinted(text) for text in words)


def test_repair_can_leave_every_line_break_alone() -> None:
    formula = "\\[a\nsim(a, b)\\]"
    assert repair(formula)[0] == "\\[a\\nsim(a, b)\\]"  # from JSON: \nsim that lost its backslash
    assert repair(formula, newlines=False) == (formula, [])  # from plain text: a line that starts with "sim"
    assert repair("\\(\text{x}\\)", newlines=False) == ("\\(\\text{x}\\)", ["\\text"])


def test_lint_reads_row_breaks_right() -> None:
    assert lint({"F": "\\[\\begin{aligned} a &= 1 \\\\[4pt] b &= 2 \\end{aligned}\\]"}) == []
    assert lint({"F": "\\[\\begin{aligned} a &= 1 \\ \\text{und} \\\\ b &= 2 \\end{aligned}\\]"}) == []
    assert lint({"F": "\\(a\\\\(b\\)"}) == []


@pytest.mark.parametrize(
    ("answer", "flags"),
    [
        ("Rom, Paris, Wien", ["LIST_LIKE"]),
        ("kürzeste Wege, minimale Spannbäume, maximaler Fluss", ["LIST_LIKE"]),
        ("Zwischen 0,5 und 1,5, im Mittel 1,0", []),
        ("Er sinkt, weil das Angebot bei gleichem Preis größer wird, also gibt es zu viel davon", []),
        ("Er sinkt, weil das Angebot größer wird. " * 6, ["LONG_ANSWER"]),
        ("<code>memcpy(dst, src, n)</code>", []),
        (
            "<pre><code>def f(xs):\n    seen = set()\n    return [x for x in xs if x not in seen]</code></pre>",
            [],
        ),
        ("\\(f(a, b, c)\\)", []),
    ],
)
def test_what_reads_like_several_facts(answer: str, flags: list[str]) -> None:
    basic = NoteType("Basic", "basic", ("Front", "Back"))
    assert card_flags({"Front": "Warum?", "Back": answer}, basic) == flags


def test_notes_in_anki_are_judged_by_the_card_rules() -> None:
    basic = NoteType("Basic", "basic", ("Front", "Back"))
    cloze = NoteType("Cloze", "cloze", ("Text", "Back Extra"))
    assert card_flags({"Front": "Ist ein Heap ein Baum?", "Back": "Ja"}, basic) == ["YES_NO"]
    assert card_flags({"Front": "Nenne die drei Schutzziele.", "Back": "CIA"}, basic) == ["LIST_LIKE"]
    many = " ".join(f"{{{{c{n}::x{n}}}}}" for n in range(1, 5))
    assert card_flags({"Text": many, "Back Extra": ""}, cloze) == ["MANY_CLOZES"]
    assert card_flags({"Occlusion": "{{c1::image-occlusion:rect:left=.1}}"}, NoteType("IO", "io", ("Occlusion",))) == []
    # in the plugin's design the short answer counts too
    designed = NoteType("Basic (Explain)", "basic", ("Front", "Back", "Explain"), id=1767225600001)
    long = "<b>" + "wort " * 13 + "</b>"
    assert card_flags({"Front": "Warum?", "Back": long, "Explain": ""}, designed) == ["LONG_ANSWER"]
