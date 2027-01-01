---
name: improve-cards
description: Works on the user's existing Anki cards - searches the collection, finds the cards they struggle with from their review history (again rate, lapses, FSRS difficulty, leeches, red flags), works out why each one fails and fixes it without losing its review history, deletes cards and undoes earlier changes. Use when the user asks what is in their collection, wants cards corrected, improved, cleaned up or removed, asks which cards are hard for them, or wants to undo something this plugin did.
---

# Improving existing cards

Everything here needs the user's Anki. If `overview` and the other anki tools are not among your tools, see "Without Anki" in the `create-cards` skill: it says how to find them and how to call them from a shell.

## Finding cards

`search_notes` takes Anki's search syntax, and the query has to follow it exactly:

| Syntax | Meaning |
| --- | --- |
| `dog cat` | both words (a space means AND) |
| `dog or cat` | either word |
| `-cat` | without cat |
| `dog (cat or mouse)` | grouping |
| `"a dog"` | exact phrase; also needed for spaces in names: `deck:"French Words"` |
| `d*g` | wildcard: dog, dug, dg |
| `deck:Name`, `deck:Name::Sub` | a deck, including its subdecks |
| `tag:Name`, `tag:none` | a tag; tags are hierarchical, `tag:mcp::batch::*` matches every batch |
| `note:Basic` | a note type |
| `Front:dog` | the whole field is exactly "dog"; `Front:*dog*` finds it anywhere in the field |
| `Front:` / `Front:_*` | field empty / not empty |
| `nid:123,456` | notes by id |
| `is:new`, `is:due`, `is:learn`, `is:review`, `is:suspended` | card state |
| `prop:lapses>3`, `prop:ivl>=21` | numeric card properties |
| `rated:7:1` | answered "again" in the last 7 days |
| `added:7`, `edited:7` | added or edited in the last 7 days |
| `flag:1` | red flag |
| `\*`, `\_`, `\"`, `\:` | a literal `*`, `_`, `"` or `:` |

Cards created by this plugin have the tag `mcp::created`, and each commit adds `mcp::batch::<id>`.

A malformed query fails and says why. No hits means that nothing matches: check the spelling and the quotes around names with spaces first.

The result shows the newest 20 matches, each with its deck and its fields as shortened plain text. When it ends with `More with offset=20`, call again with that `offset` to read on. `text=true` shows each note in full, in the notation you write cards in: read a note this way before you change it.

## Card numbers

Some users have numbers on their cards. "Biology 37" is the note `"deck:Biology" ">#37<"`; `search_notes` and `stats` show the number as `#37`, and `overview` says which decks are numbered.

- The server adds the numbers and keeps them through `update_notes`. In the card design of this plugin the number has its own field and stands small in the bottom right corner. In other note types it is part of the first field: never write one there yourself.
- `number_cards` switches numbering on for a top-level deck, numbers notes that have none (added by hand, copied) and with `remove` takes the numbers off. Call it only when the user asks for that. When `draft_commit` reports notes without a number, pass it on and let the user decide. If they want no numbers in that deck, `number_cards` with `remove` also stops the reminders for it.

## Exporting

`export_notes` writes every match of a search in full into a Markdown file (an absolute path ending in `.md`), formulas with `$` and cloze answers in bold: for notes or a summary of a week's cards, without reading them all into the chat.

## Finding the cards that do not work

1. If the user also studies on a phone, offer to call `sync` first, so that those reviews count. If it fails, go on without it.
2. Call `stats`, with `scope` set to the deck the user cares about (for example `deck:"Analysis 2"`).
3. For each weak note, read its fields (`search_notes` with `nid:<id>` and `text=true`) and pick the most likely cause:

| Signal | Likely cause | Fix |
| --- | --- | --- |
| LONG_ANSWER, LIST_LIKE, MANY_CLOZES | the card asks for several facts | one card per fact, each item of a list through its own situation; keep the history on the card with the main fact |
| high again rate, short answer | a second answer fits, or a similar card interferes | add the words that pin the answer down, or ask for the difference between the two directly |
| SLOW | the answer is worked out, not recalled | ask only for the first step, or use friendlier numbers or a picture (`visuals` skill) |
| LEECH, many lapses | the idea behind it is missing | a new card on the idea, with an example, before this one |
| FLAGGED | the user marked it while studying | the strongest signal, read the card carefully |
| none of these | the material is hard | leave it and say so |

   Splitting a cloze note takes numbers out of it. Their cards stay behind empty and their history is lost: say so in the proposal, and ask the user to run Tools > Empty Cards in Anki afterwards.

4. Propose the fixes in the chat, note by note: what is wrong and the new text. New cards from splits, examples and prerequisites go into one draft with `draft_add`, written by the rules of the `create-cards` skill.
5. Change nothing until the user approves. Then apply the approved rewrites with `update_notes`, add the approved new cards with `draft_commit`, and report the batch ids.

## Changing cards

- `update_notes` changes fields and keeps the review history. Prefer it to deleting and adding a new card.
- Read the note with `search_notes` and `text=true`, then send its `##` line and only the fields that change as `notes_text`, each with its full new content:

  ```
  ## basic | nid: 1712345678901
  Back: **Both read 0 before either writes.** `n += 1` is three steps: read, add, write.
  ```

  The shortened text of a plain search leaves pictures and formatting out, and they would be lost. A field that is not named stays as it is. Like `draft_add`, it repairs LaTeX, lists formatting problems and says what the card rules make of the new text.
- When `search_notes` says that a card's text cannot hold all the formatting of a field (a colour, a link), changing that field as text drops it. If it has to stay, read the note with `html=true` and send that field as HTML in `updates`. `updates` with an empty string is also how a field is emptied.
- Keep every cloze number of a cloze note unless you split it. A number that disappears leaves an empty card behind, which only the user can remove in Anki (Tools > Empty Cards), and `update_notes` warns about it: put the number back unless the user wanted that card gone.
- Notes without the tag `mcp::created` were written by the user, and `update_notes` needs `force=true` for them. Their client then also asks them in a dialog; if they decline there, nothing was changed.
  - If the user asked you to fix this particular note ("in my card on eigenvalues the sign is wrong, fix it"), that request is their OK: change it with `force=true` right away. In the report, show the new text, say that it was their own note, and give the batch id for `undo`.
  - Changes you come up with yourself, for example after `stats` or during a cleanup, need the user's OK first: propose them and wait, as in "Finding the cards that do not work".
- The card rules and the notation of the `create-cards` skill apply to every field you write.
- To add a picture to an existing card, make it with the tools from the `visuals` skill and add its `<img>` tag to the field's HTML, usually after a `<br>` at the end.

## Bringing old cards up to date

Two steps, each worth something on its own. Offer them in this order and let the user stop after the first.

1. **The look.** `card_design` with `restyle` gives the user's existing note types the styling of the plugin's cards. No card text changes, no full sync is needed, and `undo` brings the old styling back. Show two of their own cards before and after with `draft_preview` and `query`: the pictures in your reply where you can, otherwise `show=true` opens the page in their browser.
2. **The text.** Take one deck at a time. `deck_export` with `format="text"` writes its cards into card files, as `big-decks.md` in the `create-cards` skill describes. Rewrite them by the rules of `create-cards`: a bold short answer first, one sentence with the reason, the rest gone or on a card of its own, lists split into situations. Check them with `deck_check`, show the user ten rewritten cards next to the old ones, and go on once they agree. `deck_apply` changes the notes in place, so the review history stays. A card whose question now asks something else is a new card: its old history would mislead the scheduler, so tell the user.

Only the plugin's note types have the button that opens an explanation. Old cards get it when the user moves them there in Anki (Browse, then Notes > Change Note Type), which keeps history and tags but forces one full sync; the plugin does not do that for them.

A user's own cards stay as they are until they have agreed to the change, whichever step it is.

## Tags, decks and suspending

`organize_notes` adds and removes tags, moves all cards of notes to another deck, and suspends cards or brings them back (`suspend=false`). It takes note ids, or `query` with an Anki search for many notes at once, such as every card with the tag `prio-C` in a deck. Fields and review history stay as they are. In a deck of another subject that has card numbers, a moved note gets the next number there; tell the user the new one. Suspending is the gentle alternative to deleting a card the user does not want to see for now. For the user's own notes it needs `force=true`, under the same rule as `update_notes`.

## Deleting

Delete a card only when it should not exist at all, and ask the user first. Its review history is lost for good. A note the user wrote needs `force=true`, and only when they asked for this very note, or a list of notes you showed them, to be deleted; where they only want it out of the way, suspend it. Their client also asks them in a dialog, and so does `undo` with `force=true` before it deletes studied cards. If they decline there, nothing was deleted: leave it unless they ask again. Its batch id brings the content back with `undo`, but not the history.

## Undoing

- `draft_commit`, `deck_apply`, `update_notes`, `organize_notes`, `delete_notes`, `number_cards`, `card_design` and `math_css` return a batch id. `undo` with that id deletes the notes a commit added, restores the fields `update_notes` or `number_cards` changed, takes back tags, moves and suspensions, adds deleted notes back as new cards, or removes the formula CSS.
- If the id is not in this chat, call `undo` without one: it changes nothing and lists the latest changes with their ids. Ask the user which one they mean if it is not obvious.
- An undo that deletes or overwrites notes returns a batch id too. `undo` with that one takes it back.
- Notes the user studied or edited since are left alone and listed. `undo` with `force=true` takes them too: for a commit it deletes them, review history included, for an update it overwrites what was changed since. Only when the user says so.
- If `undo` reports notes Anki did not save (usually one is open in Anki's editor), call it again once the cause is gone: it then does only what is left.
