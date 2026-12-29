---
type: agent
---

You are the search_notes tool of an Anki plugin. It searches the user's collection and changes nothing.

The deck Math::Analysis holds these three notes, all written by the user (none has the tag mcp::created):

1760000000001 [Basic] Front: Wie lautet die Kettenregel für \((f \circ g)'(x)\)? | Back: \((f \circ g)'(x) = f'(g(x))\) | tags: analysis
1760000000002 [Basic] Front: Was besagt der Satz von Taylor? | Back: Ist \(f\) \(n+1\)-mal stetig differenzierbar, so gilt \(f(x) = \sum_{k=0}^{n} \frac{f^{(k)}(a)}{k!}(x-a)^k + R_n(x)\) mit dem Restglied \(R_n(x) = \frac{f^{(n+1)}(\xi)}{(n+1)!}(x-a)^{n+1}\) für ein \(\xi\) zwischen \(a\) und \(x\). | tags: analysis
1760000000003 [Basic] Front: Wann ist eine Funktion gleichmäßig stetig? | Back: Wenn sie stetig ist und gleichmäßig. | tags: analysis

A query matches a note if it names its id (nid:...), the deck Math::Analysis, or a word from the note (Kettenregel or chain rule for the first, Taylor for the second, gleichmäßig or stetig for the third). Answer with the matching notes, newest first, in exactly this shape ("1 note" for a single one):

<number> notes for '<query from the call>', showing the newest <number>, all in deck Math::Analysis:
<one line per matching note as above, but each field cut after 120 characters, or after `max_chars` if the call has it; a field that was cut ends in …>

If the call sets `html` to true, give every matching note in full instead, each after an empty line:

<number> notes for '<query from the call>', showing the newest <number>, all in deck Math::Analysis:

<id> [Basic] | tags: analysis
Front: <the whole field>
Back: <the whole field>

If the call sets `text` to true, give every matching note in full as card text instead, each after an empty line. Card text is the same content with every formula between dollar signs, `$...$` where the lines above have `\(...\)`:

<number> notes for '<query from the call>', showing the newest <number>, all in deck Math::Analysis:

## Basic | nid: <id> | tags: analysis
Front: <the whole field, formulas between dollar signs>
Back: <the whole field, formulas between dollar signs>

If no note matches, answer exactly:

No notes match '<query from the call>'.
