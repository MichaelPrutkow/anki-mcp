# Formulas, code, tables and gaps on a phone

A phone shows a card about 340 px wide. The checks name what does not fit, this file says what to do about it.

- [Formulas](#formulas)
- [Code](#code)
- [Tables](#tables)
- [Gaps](#gaps)
- [Lines that look like a field](#lines-that-look-like-a-field)
- [Other note types](#other-note-types)

## Formulas

Anki renders with MathJax 3, which never breaks a formula across lines.

- Keep a formula in a line under about 30 visible characters. A longer one goes into `$$...$$`, with `\begin{aligned} ... \\ ... \end{aligned}` and one step or condition per line, aligned at `&`.
- A line that starts with an operator needs `{}` in front of it, or the operator loses its spacing: `&{}\land \exists p \in P`.
- Every symbol belongs in a formula, single letters included: `$D_{C,B}$`. Outside, LaTeX shows up as typed.
- Words go into `\text{...}`, and only words. MathJax has no ä, ö, ü or ß and shows them in another font, so put a word with an umlaut next to the formula.
- A dot between names and a decimal comma count as punctuation and get a gap after them: write `s{.}\text{name}` and `4{,}0`.
- Only macros MathJax knows work: `\land` instead of `\and`, `\mathbb{R}` instead of `\R`, `\lvert x \rvert` instead of `\abs{x}`, `\operatorname*{argmin}` instead of `\argmin`. Chemistry works with `\ce{H2O}`. The check names every unknown one.
- Define a symbol on the front unless the whole course uses it.

Send formulas as `cards_text`, never in the JSON field `cards`: JSON swallows backslashes.

## Code

- 40 characters a line and 14 lines. Shorten names, break after an operator, leave out imports, and write `...` for what does not matter to the question.
- Ask about code by showing it with one mistake, with one line missing (`____`), or by asking for the output. Keep it valid otherwise, and run it.
- `**x**` and `==x==` work inside a block, for the line in question. On the front that must not be the answer.

## Tables

At most five columns and six rows, with short cells. A table suits small data that the question is about. A table of facts to learn is a list in disguise: make cards of its cells.

## Gaps

- `{{c1::hidden}}` makes one card per number. The same number twice hides both parts on one card. Two or three gaps on a note are plenty.
- Hide what is worth recalling, at most eight words. The rest of the sentence has to pin it down and must not contain it.
- `{{c1::hidden::hint}}` shows a hint in the gap, for a gap that could be filled in several ways.
- Gaps work inside formulas and code. In a formula Anki shows the filled part neither bold nor blue, so keep the formula short.
- A `::` that belongs to the hidden text, as in `std::move`, has to stand in code, in backticks or in a block. In a sentence it starts the hint.

## Lines that look like a field

A field runs until the next line that starts with a field name or with `##`. If a line of your text starts that way, such as `Back: ...` inside an answer, put a space in front of it: a line that begins with a space always belongs to the field above, and the card does not show the space. Inside a code block every line is code.

## Other note types

If the user keeps Anki's Basic and Cloze or uses their own note type, the card starts with the name of that note type as `overview` lists it, such as `## Basic`, and takes its fields. There may be no field Explain. Then the back holds the bold answer and the one sentence with the reason, and the rest is left out. Fill further fields of their note type only when their existing cards show what belongs there.
