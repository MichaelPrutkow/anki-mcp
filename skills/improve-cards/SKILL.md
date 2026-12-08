---
name: improve-cards
description: Works on the user's existing Anki cards - searches the collection, finds the cards they struggle with from their review history (again rate, lapses, FSRS difficulty, leeches, red flags), works out why each one fails and fixes it without losing its review history, deletes cards and undoes earlier changes. Use when the user asks what is in their collection, wants cards corrected, improved, cleaned up or removed, asks which cards are hard for them, or wants to undo something this plugin did.
---

# Improving existing cards

If `overview` and the other anki tools are not among your tools, call `get_device_info` (search for it if it is not loaded) and search for the anki tools again. If they are still missing, follow step 1 of the `check-setup` skill.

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

No hits usually means the query is malformed, not that nothing matches.

The result shows the newest 20 matches and names their deck. When it ends with `More with offset=20`, call again with that `offset` to read on.

## Card numbers

Some users have numbers on their cards. "Biology 37" is the note `"deck:Biology" ">#37<"`; `search_notes` and `stats` show the number as `#37`, and `overview` says which decks are numbered.

- The server adds the numbers and keeps them through `update_notes`. Never write one into a field.
- `number_cards` switches numbering on for a top-level deck, numbers notes that have none (added by hand, copied) and with `remove` takes the numbers off. Call it only when the user asks for that. When `draft_commit` reports notes without a number, pass it on and let the user decide. If they want no numbers in that deck, `number_cards` with `remove` also stops the reminders for it.

## Exporting

`export_notes` writes every match of a search in full into a Markdown file (an absolute path ending in `.md`), formulas with `$` and cloze answers in bold: for notes or a summary of a week's cards, without reading them all into the chat.

## Finding the cards that do not work

1. Call `sync`, so reviews from the phone count. If it fails, go on without it.
2. Call `stats`, with `scope` set to the deck the user cares about (for example `deck:"Analysis 2"`).
3. For each weak note, read its fields (`search_notes` with `nid:<id>` and a higher `max_chars` shows all of it) and pick the most likely cause:

| Signal | Likely cause | Fix |
| --- | --- | --- |
| LONG_ANSWER, LIST_LIKE, MANY_CLOZES | the card asks for several facts | split it: rewrite the card into the first part and add the others as new cards |
| high again rate, short answer | the question is ambiguous, or a similar card interferes | add the qualifier that pins the answer down |
| SLOW | the answer is worked out, not recalled | add an example card or a picture (`visuals` skill) |
| LEECH, many lapses | the concept is not understood | add a prerequisite card or a small worked example |
| FLAGGED | the user marked it while studying | the strongest signal; read the card carefully |
| none of the above | the material is hard | leave it and say so |

4. Propose the fixes in the chat, note by note: what is wrong and the new text. New cards from splits, examples and prerequisites go into one draft with `draft_add`, written by the rules of the `create-cards` skill and shown to the user as its workflow says (`draft_review` where it exists).
5. Change nothing until the user approves. Then apply the approved rewrites with `update_notes`, add the approved new cards with `draft_commit`, and report the batch ids.

## Changing cards

- `update_notes` changes fields and keeps the review history. Prefer it to deleting and adding a new card.
- Send only the fields that change, each with its full new content. Like `draft_add`, it repairs LaTeX that lost a backslash in JSON and lists formatting problems.
- Keep every cloze number of a cloze note. A number that disappears leaves an empty card behind, which only the user can remove in Anki, and `update_notes` warns about it: put the number back unless the user wanted that card gone.
- Notes without the tag `mcp::created` were written by the user, and `update_notes` needs `force=true` for them. Their client then also asks them in a dialog; if they decline there, nothing was changed.
  - If the user asked you to fix this particular note ("in my card on eigenvalues the sign is wrong, fix it"), that request is their OK: change it with `force=true` right away. In the report, show the new text, say that it was their own note, and give the batch id for `undo`.
  - Changes you come up with yourself, for example after `stats` or during a cleanup, need the user's OK first: propose them and wait, as in "Finding the cards that do not work".
- The formatting rules of the `create-cards` skill apply to every field you write.
- To add a picture to an existing card, make it with the tools from the `visuals` skill and put its `<img>` tag into the field.

## Tags, decks and suspending

`organize_notes` adds and removes tags, moves all cards of notes to another deck, and suspends cards or brings them back (`suspend=false`). Fields and review history stay as they are. Suspending is the gentle alternative to deleting a card the user does not want to see for now. For the user's own notes it needs `force=true`, under the same rule as `update_notes`.

## Deleting

Delete a card only when it should not exist at all, and ask the user first. `delete_notes` removes only notes this plugin created, and their review history is lost for good. Their client also asks them in a dialog, and so does `undo` with `force=true` before it deletes studied cards. If they decline there, nothing was deleted: leave it unless they ask again. Its batch id brings the content back with `undo`, but not the history.

## Undoing

- `draft_commit`, `update_notes`, `organize_notes`, `delete_notes`, `number_cards` and `math_css` return a batch id. `undo` with that id deletes the notes a commit added, restores the fields `update_notes` or `number_cards` changed, takes back tags, moves and suspensions, adds deleted notes back as new cards, or removes the formula CSS.
- Notes the user studied or edited since are left alone and listed. `undo` with `force=true` takes them too: for a commit it deletes them, review history included, for an update it overwrites what was changed since. Only when the user says so.
- If `undo` reports notes Anki did not save (usually one is open in Anki's editor), call it again once the cause is gone: it then does only what is left.
