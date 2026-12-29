---
name: create-cards
description: Writes Anki flashcards from study material (lecture notes, slides, PDFs, papers, past exams, code, YouTube videos or the conversation itself), checks them, shows how they look on a phone and adds them to the user's Anki collection once the user approves, or builds an .apkg file where Anki cannot be reached. Use whenever the user wants flashcards, Anki cards, cloze cards or a new deck, in any language (Karteikarten, Lernkarten). Holds the rules for good cards, the text format and the approval workflow.
---

# Creating Anki cards

The learner meets each card on a phone, weeks later, in random order, without paper and with five to ten seconds to spare. A good card makes them recall one idea, shows at a glance whether they were right, and gives the reason right after. They will see it dozens of times, so a weak card costs more than a missing one.

## What a good card looks like

Five cards from five subjects. They show the range, they are not a template: let the material decide the form.

```
## basic | tags: why
Front: Binary search needs a sorted array. What goes wrong on an unsorted one?
Back: **It can throw away the half with the target.** One comparison only says something about a whole half if the values are in order.
Explain: Search 5 in `[7, 3, 9, 1, 5]`. The middle value is 9, and 5 is smaller, so the search goes left. But 5 is at the right end.

## basic | tags: trap
Front: "The p-value is 0.03, so there is a 3 % chance that the null hypothesis is true." What is wrong with this?
Back: **It assumes the null hypothesis, it does not rate it.** 0.03 is the chance of data at least this extreme if the null hypothesis holds.

## basic | tags: compare
Front: One red blood cell lies in pure water, another in strong salt water. What happens to each?
Back: **Water: it swells and bursts. Salt: it shrinks.** Water moves to the side with more dissolved particles.

## basic | tags: first-step
Front: You integrate $\int x\,e^{x}\,dx$ by parts. Which factor do you differentiate, and why?
Back: **$x$, because it becomes 1.** What is left is $\int e^{x}\,dx$, and that one you know.

## cloze | tags: formula
Text: Bayes: $P(A \mid B) = \dfrac{ {{c1::P(B \mid A)}} \; P(A) }{ {{c2::P(B)}} }$
Back: $P(A)$ is what you believed before you knew about $B$.
```

`examples.md` in this folder has eighteen, one for every kind of card.

- **Front** gives the situation in a few words, then asks one question.
- **Back** starts with the answer in bold, which the card shows in blue: the few words that would earn the point, about five. One full sentence follows, about fifteen words, with the reason: why it is so, how it works or what it rules out.
- **Explain** sits behind a button, for someone who just got the card wrong: an example, the longer reason, the usual mistake. Many cards need none. What has to be known never stands only there, because most learners will not open it: a term, a second reason or a formula that the exam can ask for gets a card of its own.
- **Context** is a small grey line under the question for what is given: a schema, a unit, the language of the answer.
- **Gloss** spells out one rare abbreviation: `(TTL = time to live)`.
- **Source** is stored with the note and not shown.

Aim for about 20 words on the front and 20 on the back. A side that is much shorter usually lacks the situation or the reason.

## What to ask

Work backward from where the knowledge will be needed: past exams, exercises and the user's own mistakes first, then the source. For each topic, settle three things before writing: what has to be known, how it gets asked, and what people get wrong. For every card you should be able to say what the learner loses without it. "It was on the slide" is no answer, and then there is no card. Motivation, anecdotes and connecting prose rarely have one. A name, a year or a number has one where a task could ask for exactly it, and in a summary written for the exam that is most of them. The topics the exam weighs most still get the most cards.

Mix three layers. At least a third of the cards ask for principles (why it works, what breaks without it), because these carry over to questions nobody has seen yet. The others are tools (a formula, a first step) and traps (the plausible wrong claim, the twin it gets confused with). Put the idea before the formula and the formula before the trap: Anki shows new cards in the order you send them.

| The learner should | Ask for |
|---|---|
| understand something | what goes wrong without it, or what changes if one thing changes |
| avoid a mistake | the error in a plausible claim or in faulty code |
| tell two things apart | both, in the same situation |
| carry out a procedure | the next step or the one decision that matters, never the whole procedure |
| use a formula | a one-step case with friendly numbers, or the formula with one part missing |
| diagnose or read something | what a symptom, a curve, an output or a case points to |
| know a term | the term that fits a situation, and for a term the exam wants explained also what it does or rules out |
| know a list | each item on a card of its own, through a situation that only this item fits |
| use a word or a grammar form | a sentence in which only this one fits |

A theorem is more than its statement. Good questions are what breaks when a hypothesis is dropped (with a counterexample), the one idea the proof turns on, a step that is not obvious, what it means geometrically, and whether the converse holds. "Give an example, or say why there is none" tests the edge of a theory better than any definition.

## Rules for every card

1. **One idea.** Anki schedules a card as a whole, so what can be forgotten separately gets a card of its own. A question that asks for two things with an "and" is two cards, unless the second is only the reason for the first.
2. **Exactly one answer.** The question says what it wants: a term, a number, a reason, a line of code. Someone who knows the subject but not the chapter has to arrive at your answer and at no other.
3. **It stands alone.** No "as above", no paper, at most two easy steps of arithmetic. The first words say what the card is about.
4. **No lists.** Whoever knows two of three items fails the card and repeats all three. If the order is the content, ask what comes next.
5. **The question gives nothing away.** Yes/no and either/or questions are guessed right half the time, and "how many times" already says that it is more than once. A neighbouring card, the title of a picture or its file name can give an answer away too.
6. **Gaps are the exception.** They suit a formula with one part missing or a sentence in a foreign language. In ordinary prose the learner soon recognises the sentence instead of recalling the fact.
7. **One word for one thing,** the word the course uses. With a synonym the learner starts looking for a difference that is not there.
8. **Plain short sentences in the language of the source,** unless the user asks for another one, the way you would explain it to a friend. Never a sentence copied from the source: it trains recognition of the wording.
9. **No traces of the source on the card:** no slide, exam, points or lecturer. They go into `Source`.
10. **Only what is true.** Add nothing the source does not support. Compute what can be computed and run what can be run, because slides and sample solutions contain errors. If the source is wrong, put the right version on the card and tell the user.

Make a picture when the idea is in it: a tree, a curve, a circuit, a before and after, anything the exam shows as a drawing. Look for these few places on your own and leave the other cards as text. The figure in the slides or a past exam is often the right one, so cut it out before you draw. Read the `visuals` skill first.

## Workflow

1. **Look around.** Call `overview` once per conversation and use its deck names exactly. Check with `search_notes` what the deck already has on the topic. Read a YouTube video with `youtube_transcript`. If the tools are missing or Anki cannot be reached, see "Without Anki" below.
2. **Write the cards** as `cards_text`. Read `formats.md` before the first card with a formula, code, a table or a gap. With more than about 30 cards, the user sees a sample first: write only ten, go through steps 3 to 6 with these, and write the rest into the same draft once the user likes them. Beyond about 50, keep them in files as `big-decks.md` describes. For a whole course, tell the user about `/anki:exam-prep`.
3. **Call `draft_add`.** It turns the text into Anki's format, checks it and keeps it in a draft. Nothing reaches Anki yet. After errors nothing was added: fix them and send all cards again. Decide on every hint: fix it with `draft_edit`, or leave it because the card is better that way.
4. **Read them as the learner.** Take the fronts alone, in mixed order, and answer each one. Where your first answer is not the one on the back, or a second answer could be defended, the question is at fault: add the words that pin it down. Then cut words, and drop the weakest tenth of the cards. Last, hold the source against the cards: what a task could ask for and no card covers gets one.
5. **Call `draft_preview` and look at the pictures.** Fix what is cut off, crowded or hard to read, and call it again. The text alone does not show it. If you cannot put a picture into your reply, pass `show=true`: the page with all cards then opens in the user's browser.
6. **Show the cards as pictures.** The user approves what the preview shows, so do not type the cards into the chat as well: that costs them time and tokens and shows less. Put the pictures into your reply where you can, otherwise tell them that the page is open in their browser. Type the cards out, every field word for word as the tool returned it, only if the tool could open nothing or the user asks for the text. Say in one sentence what you left out on purpose, then ask whether to add the cards or what to change.
7. **Apply changes** with `draft_edit`, only the fields that change, and show the changed cards the same way: `draft_preview` with `cards` draws just these. A small change can be quoted instead.
8. **Call `draft_commit` after the user has said yes.** Pass `cards` if they approved only some. If their client asks once more and they decline there, nothing was added: ask what to change and do not call it again on your own. Report in one or two sentences how many cards went where, and the batch id that `undo` takes. If they study on a phone, offer `sync`.

**The card design.** New cards use the plugin's two note types, `Basic (Explain)` and `Cloze (Explain)`. While `draft_add` says that Anki does not have them yet, the user has not seen the design: with the pictures in step 6, tell them in one sentence that new cards will look like this, that adding them brings the two note types into Anki, and that their existing cards stay as they are. If they would rather keep their own note types, call `card_design` with `use="own"`, send the cards again, and do not offer it a second time.

**If the user says to add the cards without seeing them** ("commit them directly", "einfach direkt committen"), that is their approval for this request. Call `draft_add` with `echo=false`, do steps 3 to 5 without `show`, then call `draft_commit` with `confirm=false` and report as in step 8, with anything you could not fix. Without such words, always show the cards first and leave `confirm` at its default.

Drafts are kept for 14 days. `draft_show` without an id lists them, so a draft can be continued in a later chat.

## Without Anki

In a cloud session or a thread of a project the anki tools are often not connected, and no Anki is in reach. If `overview` is not among your tools, call `get_device_info` (search for it if it is not loaded) and search for the anki tools again. If they are still missing and you have a shell, call them there, any of them, with the arguments as one JSON object:

```
python3 "${CLAUDE_PLUGIN_ROOT}/server.py" call draft_add '{"deck": "Biology", "cards_text": "## basic\nFront: ..."}'
```

`tools` in place of `call ...` lists them, `help draft_add` describes one, and long arguments can come from a file: `call draft_add < arguments.json`. A picture comes back as a file to read. If the path above was not filled in, `server.py` is in the plugin's folder under `~/.claude/plugins`. With neither tools nor a shell, follow step 1 of the `check-setup` skill.

Without Anki the cards are written, checked and previewed as always, and only `draft_commit` and `deck_apply` cannot work. Where no browser can be opened either, as in a cloud session, give the user the pictures or the page as files: the page is one file that opens on any device. Once the user has approved the cards, call `deck_export` with the draft or the card files and give them the `.apkg` file. Tell them in two sentences to open it on their phone or computer and to choose Anki. A later file from the same card files updates the cards and keeps their progress, so for more than a handful of cards write card files as `big-decks.md` describes, and keep them.

## The text format

| Write | The card shows |
|---|---|
| `**x**` | bold, on the back in blue as the answer |
| `*x*`, `==x==` | italic, marked |
| `` `x` `` | code in a line |
| a fence with a language, such as ` ```python ` | a block of coloured code, 40 characters wide on a phone |
| `$x^2$`, `$$x^2$$` | a formula in the line, on its own line |
| `\| a \| b \|` with a line `\|---\|---\|` | a table, up to five columns |
| `- x` | a list |
| `![](name.png)` | a picture from the image tools |
| `{{c1::x}}` | a gap, in the `Text` of a `cloze` card |

A card starts with `## basic` or `## cloze`, then optional parts such as `| deck: Biology | tags: why`. A new line is a line break.
