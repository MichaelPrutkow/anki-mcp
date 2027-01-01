# Decks of more than about 50 cards

Such a deck lives in text files, and Anki holds the copy that is studied. The files can be searched, checked and corrected as a whole, and one call brings every change into Anki without touching the review history.

- [Files](#files)
- [From the files into Anki](#from-the-files-into-anki)
- [Without Anki](#without-anki)
- [A deck that is already in Anki](#a-deck-that-is-already-in-anki)

## Files

One file per chapter in a folder `cards/` of the user's project, named so that they sort in the order of the course: `cards/01-cells.md`, `cards/02-membranes.md`. They are in the text format of this skill, with a number on every card:

```
# Cells

deck: Biology::Cells

## basic | id: 01-07 | tags: trap prio-A
Front: ...
Back: **...** ...
Why: what the learner loses without this card
Exam: where it was asked
```

- **A number belongs to its card for good.** The review history hangs on it. Rewording a card keeps its number, a new card gets the next free one and stands where it should be learned, and a deleted number is never used again.
- The order in the files is the order in which new cards appear.
- A line `deck:` above the first card puts the cards of a file into a deck of their own, usually a subdeck. Without it they go into the deck that `deck_check` is given.
- `Why`, `Exam` and `Replaces` are notes for you and never reach Anki.
- Tags carry the priority: `prio-A` for what comes up almost surely, `prio-B` for what comes up regularly, `prio-C` for the rest. C can be suspended in one go when time runs out.
- Pictures lie in `img/` next to `cards/`, with their drawing scripts in `img/src/`.
- `anki-state.json` appears next to the cards. It remembers what Anki got, so keep it with the files and leave it alone.
- Write down choices that shape the deck in `decisions.md`: what you decided, why, and what you rejected. The user can read there how the deck came about, and you stay consistent in a later chat.

Whether you write such a deck alone or hand parts of it to agents is up to you; `anki:card-writer`, `anki:card-reviewer` and `anki:visual-designer` know this format. Tell the user the size before you start several. Give each writer a file and a range of numbers of its own, and let someone check the cards who did not write them.

If you cannot write files on the user's computer, keep one draft per chapter instead and commit them in the order of the course.

## From the files into Anki

1. **Start with ten cards** in the first file, so that the user sees the level before you write hundreds. Take them through steps 2 and 3, show the user these pictures as step 6 of the workflow says, and ask whether this is what they want. Then write the rest chapter by chapter, and read each chapter as the learner would, as the workflow of this skill describes.
2. **Call `deck_check`** with the folder and, the first time, the name of the deck. It reads the files, checks every card and the cards against each other, and compares them with Anki. Errors have to be fixed in the files first. Decide on every hint as with a draft.
3. **Look at the cards.** `deck_check` returns them as pictures when it gets `preview_cards`: `["all"]` for a new deck, thirty cards a call with the range for the next call, and later `["changed"]`.
4. **Tell the user what will happen**, in the numbers the check returned: new, changed, changed by them in Anki, no longer in the files. Give them the page with all cards instead of hundreds of cards in the chat: `deck_check` with `show=true` opens it in their browser.
5. **Call `deck_apply` after the user has said yes.** It makes a backup with the review history, adds the new cards, updates the changed ones, reads every note back and reports what differs. It returns batch ids for `undo`.

What the user changed in Anki wins: `deck_apply` writes their version into the file. A card that changed on both sides waits. Show the user both versions, ask, and pass its number in `use_file` or `use_anki`. A card that is gone from the files stays in Anki until the user decides, and then `removed` suspends or deletes it. Their own tags stay on the notes in every case.

Change cards in the files from now on. A change made in Anki, by the user or with `update_notes`, comes back into the file with the next `deck_apply`.

## Without Anki

`deck_export` with `cards` packs the files into an `.apkg` file that the user opens with Anki on a phone or a computer. A later file from the same card files updates the cards and keeps their progress, and it carries only the changed cards as changed, so the others stay as the user has them.

A file cannot look into Anki. If a card changed in the files and the user also changed it in Anki, the file overwrites their version and their own tags on that note. Say so when you hand over a second file, and use `deck_apply` once Anki is in reach.

## A deck that is already in Anki

`deck_export` with `format="text"` writes a deck from Anki as card files, one file per subdeck. A note without a number of its own is named by `nid:` and keeps its note type. From then on the deck is changed in the files as above, and the review history stays.
