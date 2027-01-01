# Changelog

## Unreleased

- Claude decides how it splits a large deck: whether it uses agents, for what, how many, and with which model
  and effort. The fixed numbers in `exam-prep` are gone, and so are the fixed model, effort and turn limit of
  the agents. It still tells you the size first and waits for your yes.
- `exam-prep` also starts when you ask for a deck on a whole course. Before, only the slash command did.
- The agent that checks facts can search the web, and the one that reads sources can use the shell, which it
  needs where the Anki tools are not connected.
- A long card or a wide line of code is a hint. Before, `draft_add` and `deck_check` refused a side of more
  than 45 words, also when you wanted it that way. What would be broken in Anki is still refused.
- `delete_notes` deletes notes you wrote yourself if you ask for it. It needs `force=true`, and the dialog
  says how many of them are yours.
- `draft_preview` with a search says so when it shows only the first 60 notes.

## 4.1.0 (2026-12-29)

- You approve the cards as they look, and Claude no longer types them into the chat as well. `draft_preview`
  and `deck_check` take `show`, which opens the page with all cards in your browser. Where a client can put
  pictures into a reply, as in a cloud session, they come there. Before, every card was written out a second
  time just to be shown, which doubled the output tokens of a card. The text still comes if you ask for it
  or if nothing can be opened.
- Without Anki, `draft_add` names `deck_export` as the step after your approval. It said `draft_commit`,
  which cannot work there.
- README: what the plugin saves in tokens, and one gallery picture that follows the light or dark page.

## 4.0.1 (2026-12-29)

- The page with all cards is one file that opens on every device. Its pictures are inside, and its formulas
  are set once by the browser that takes the pictures. Before, it only opened on the computer it was written
  on, so a cloud session had nothing to hand over. On a phone it shows one card below the other.
- The pictures of `draft_preview` and `deck_check` have nothing behind the cards any more, so they sit on a
  light and on a dark chat alike. Dark mode writes files of its own (`cards-…-dark.html`,
  `cards-…-dark-1.png`) and no longer replaces the light ones.
- `python3 server.py help <tool>` also lists the fields of the objects in a list, such as `edits` and
  `replace` of `draft_edit` or `masks` of `draft_add_occlusion`.
- The hint about cards without a picture names the topic of a draft once instead of every card, and leaves
  out what another card of the draft already shows as a picture.

## 4.0.0 (2026-12-29)

The card design

- New cards get one look: left-aligned text, the short answer bold and blue, the explanation behind a
  button, light and dark mode, made for a phone. It comes as two note types, `Basic (Explain)` and
  `Cloze (Explain)`, which are added to Anki with the first cards. No full sync is needed.
- Your existing cards and note types stay as they are. To keep your own note types for new cards too, say so
  once, or let Claude call `card_design` with `use="own"`. `card_design` also shows the design before
  anything changes, sets the word on the button, and with `restyle` gives your own note types the same
  styling. `undo` takes the styling back.
- Card numbers have their own field in the new note types and stand small in a corner of the card.

Cards

- Claude writes cards as plain text with light Markdown: `**bold**`, `` `code` ``, code blocks, `$formulas$`,
  tables, lists, pictures and gaps. The server builds the HTML, so a lost backslash or an open tag no longer
  ends up on a card. The old way with HTML fields still works.
- The server checks every card against the card rules and names what stands out: a long front or back, an
  answer that is not first, a list, a yes/no question, too many gaps, a card that says what another one says.
  Claude fixes it or leaves it for a reason before you see the cards.
- `draft_preview` draws the cards as a phone shows them, 375 px wide, with Anki's own formulas, and says
  what runs off the screen. Claude looks at the pictures, and you get a page with all cards.
- The `create-cards` skill is new: a short answer first and one sentence with the reason, questions about
  reasons, consequences and mistakes instead of terms, one card per item of a list, few gaps. From about
  30 cards on you see ten first.
- Cards that are in Anki are read and changed in the same text: `search_notes` with `text` shows a note as
  it would be written, and `update_notes` takes the fields that change as `notes_text`. It says what the
  card rules make of the new text.

Big decks, files and working without Anki

- A deck of more than about 50 cards can live in text files, one per chapter, with a fixed number on every
  card. `deck_check` reads and checks them and compares them with Anki. `deck_apply` backs the deck up, adds
  the new cards and updates the changed ones. Review history, your own tags and what you edited in Anki stay,
  and a card that changed on both sides waits for your decision.
- `deck_export` writes a draft, card files or a deck from Anki into an `.apkg` file, with or without review
  history, and writes a deck from Anki as card files. The same card always gets the same id, so a later file
  updates it instead of adding a copy.
- Without Anki, as in a cloud session, cards are still written, checked and previewed, and you get the
  `.apkg` file to open on your phone.
- Every tool can be called from a shell: `python3 server.py call <tool> '<json>'`. That is for sessions
  that cannot start the server.

Pictures

- `render_graph` draws in one style: dark lines, 15 pt text, a white ground, every drawing 1000 px wide,
  so text is the same size on every card. The `visuals` skill brings the same style for matplotlib.
- `render_graph` and `stage_image` say when the text of a picture gets too small to read on a phone.

Skills and agents

- `exam-prep` plans the deck backward from the past exams, writes it into card files chapter by chapter and
  checks it in six separate passes: blind, facts, coverage, knife, order, look. `deck_check` with `fronts`
  returns only the questions for the blind pass.
- The agent `card-auditor` is now `card-reviewer` and does one pass per run. Writer and reviewer use your
  model instead of a fixed one.
- `organize_notes` takes an Anki search in place of note ids, for example to suspend every card with the tag
  `prio-C` at once.
- `improve-cards` can bring old cards up to date in two steps: the look, then the text deck by deck.

The rest of this list was written as 3.6.0, which was never released on its own.


Safety

- Every change goes into the undo journal before it is made, not after Anki has answered. When Anki answered
  too late or you pressed Esc, notes were changed or deleted and nothing could bring the old text back.
- `undo` looks at what is in Anki now. It takes back what the batch did and leaves alone what you wrote,
  moved or studied since. Before, it went by the time of the last change: it refused after a change of the
  plugin's own, and deleted an edit you made in the first minute.
- `undo` of a commit no longer deletes copies you made in Anki of a card the plugin added.
- An undo can be undone, and a batch in steps: what was left alone or failed the first time is still there for
  the next call. A forced undo that overwrites newer text can be taken back too.
- Deleted cards come back suspended and in their own decks if they were, also from a Custom Study deck, and next
  to a card that says the same. They only come back in the Anki profile they were deleted from.
- No card number is there twice after an undo. A note that comes back gets the next number if another card has
  its own by now.
- A dialog answers only for what it showed. What was edited in Anki or added to the draft while it was open is
  left alone, and "Don't ask again" for deleting no longer covers a forced undo of cards you studied.
- A PostScript file that is named like a picture is no longer opened. Ghostscript would have run it.
- Masks are not put on a picture that was changed since, and `stage_image` does not follow a link that forwards
  into your own network.
- The launcher deletes every variable of your shell that it does not know by name, without looking at it.

New

- `undo` without a batch id lists the latest 20 changes, so you can also take back one from an earlier chat.
- `search_notes` with `html` shows fields as Anki stores them, and it names the pictures of a note. Without it
  Claude did not see lists, bold text and pictures, and lost them when it corrected a card. `update_notes`
  now also says when a picture or sound is no longer on a card.
- `stats` lists the cards you flagged red first, and counts answers you gave early in a filtered deck.
- A note that moves into another deck with card numbers gets the next number there.
- `draft_edit` finds text the way it is shown, also across lines and with `&` and `<`. Its regular expressions
  know `\g<1>` and `\g<0>`.
- `stage_image` also opens AVIF, TIFF and BMP, and says what to do with an SVG file or the link of a web page.
- When the Claude app declines a confirmation by itself, as in threads of a project, Claude now tells you so
  and where it works. Before, it took that for your no.

Fixed on cards

- `x<y` and `i<n` cut off the rest of the card in Anki, while the preview showed all of it. Of `<branch_name>`,
  `<Größe>` and `a<b->size` the part in brackets was missing.
- `}}` in a formula or in code ended the cloze around it too early.
- `%` in a formula made the rest of it disappear.
- Formulas with every backslash doubled showed up as source text.
- Code in `<pre>` lost its indentation.
- `E = h\nu` turned into `E = hu`: `\nu`, `\ne` and `\ni` are repaired now too, and so is `\notin` at the start of
  a formula.
- `&notEmpty` in code showed up as `¬Empty`, because a browser reads the start of it as a name for a sign.
- Claude is told about more that Anki does not show as meant: Markdown, HTML comments, a `::` that turns half of an
  answer into its hint, misspelled clozes and those that end inside code, `$2^n$`, `&`, `#`, double exponents in
  formulas, and commands inside `\text{}`.
  `update_notes` only names what the change brings, not what the card had before.
- The preview, `search_notes` and `export_notes` no longer show 2<sup>8</sup> as 28 or run table cells
  together. The preview keeps the indentation of code.
- `export_notes` writes tables as Markdown tables and links pictures to Anki's media folder.
- In numbered decks and inside a draft, the same question about another picture was refused as a duplicate.
- `replace` in `draft_edit` changed the masks of image occlusion cards when it looked for a word like "left".
- Text like `[image: heart.png]`, which only stands for a picture when Claude reads a card, no longer gets into a
  field in place of the picture.
- Tags with a space in them stay one tag, with `_`, as in Anki.

Pictures and PDFs

- PDF figures come with what belongs to them: the numbers and names of the axes, the labels of arrows, the names
  of bars and slices. Titles, questions, lists and running text next to them stay out.
- They are found and cut out in the right place on turned pages, pages with a crop box and slides with a frame or a
  coloured bar. Captions with a tab or for two pictures are recognised. `pdf_figures` says when it left pages out.
- Masks find formulas, minus signs, umlauts, upward axis names and labels that are part of longer ones, and they
  cover the letters in plots by matplotlib and in PDFs made by macOS, where half a line stayed readable.
- A label that stands on a picture twice needs a mask at each place. The result says which labels can still be read.
- An animated GIF stays animated. Photos in a wide colour space no longer look pale. Graphs with a transparent
  background are no longer black on black.

YouTube

- `youtube_transcript` prefers a transcript somebody wrote in the video's own language to one a machine heard or
  translated, and takes `en-US` where you ask for `en`.
- It gives up when YouTube does not answer, says when YouTube blocks your connection, and no longer passes an
  empty answer on as a transcript. A long part comes in pieces of 30,000 characters.

Fixed elsewhere

- `undo` of `organize_notes` works after one of the notes was deleted. It finds decks that were renamed since,
  and names decks that are empty now.
- `undo` of a text change keeps the card number.
- Requests right after a change failed now and then with the AnkiConnect most people have, because the plugin used a
  connection again that Anki was closing.
- With that AnkiConnect, taking off the tag `Exam` also took off `Exam::2024`.
- In an Anki that is not in English, cards for a new deck could be refused.
- `stats` failed on collections with many reviews. It now takes about a fifth of the time. Its true retention is
  counted by the rule Anki uses, and rescheduled cards are no reviews any more.
- After Anki was started by the plugin, the first call no longer comes too early.
- When Anki is busy syncing, waits at the profile chooser or wants an editor window closed, the message says so.
- Waiting for another Claude session no longer blocks the whole server when you press Esc.
- A cut-off `draft_commit` is finished by the next one, without adding a card twice, also when several cards ask the
  same question.
- Deck names with a no-break space or with `ß` are found.
- A regular expression that never ends is stopped after two seconds.
- New note types and renamed fields in Anki are noticed right away.
- A damaged draft or counter file no longer stops the server or the tools.
- Two sessions that start at the same time without uv no longer break each other's installation, and different
  versions of the plugin no longer share one environment. A slow first download goes on after the Claude app gave
  up waiting for it.
- Without uv, a Python file in the folder Claude was opened in is no longer run during the installation.
- The plugin installs on Intel Macs again. It needs macOS 13.

Under the hood

- With uv, no `uv` process stays in memory next to the server.
- The tests cover both versions of the MCP protocol for every dialog, and starts of the launcher from an empty
  folder.

## 3.5.2 (2026-12-08)

Taken back

- `draft_review` and the review view inside the chat (3.5.0 and 3.5.1) are gone again. The Claude desktop
  app opens no view for the server of a plugin, so there was nothing to see there. This version works like
  3.4.0: Claude shows the cards as text, and `draft_commit` asks before it adds them. The view is kept on
  the `draft-review-view` branch until the app shows it.
- The picture pass that 3.5.0 added to the skills went with it.

## 3.5.1 (2026-12-08)

Fixed

- A client can say that it shows the review view and still not show it. The Claude desktop app does so
  for the server of a plugin, in its chats and in its Code sessions, so 3.5.0 showed you nothing there.
  `draft_review` now notices that a view never asked for its cards: called again for that draft, it
  returns the cards as text, and as long as no view has opened at all it does so for every draft from
  then on. Tell Claude when nothing appears.
- Claude Code hands Claude the data meant for the view instead of the text next to it, so the note on
  what to do after the review got lost. It is now part of both.

## 3.5.0 (2026-12-08)

New

- `draft_review` shows a draft inside the chat, in clients with MCP Apps.
  You go through the cards one by one, with their pictures, rendered formulas and the answers of cloze cards filled in: keep,
  discard, or type what Claude should change. Arrow keys work, `Keep all` takes the rest at once, and
  `Finish` hands the result to Claude. The cards and pictures go from the server straight to the view, not
  through Claude. Other clients get the cards as text, as before.
- `draft_commit` after a review adds the cards you kept and does not ask again in a dialog. Cards you
  wanted changed stay in the draft with your note until Claude has edited them.
- The review is optional: "commit directly" still adds the cards without showing them, and a scheduled run
  never opens it.
- Claude makes pictures more often without being asked. The skills now have a picture pass that looks at
  the figures of the source, and they say to try a picture when in doubt, since you can drop it in the
  review.

## 3.4.0 (2026-12-06)

Safety

- `undo` only takes a real batch id. The id goes into an Anki search, and a made-up one like
  `x OR deck:*` matched every note of the collection, which `undo` would then have deleted.
- Tools say honestly what they change. `draft_add`, `draft_edit`, `draft_add_occlusion`, `stage_image`
  and `render_graph` were marked read-only although they write drafts and pictures to disk. They no
  longer are, so your client may ask before it runs them, and it no longer runs two of them at once.
- `update_notes` with `force=true` on notes you wrote yourself asks you in a dialog, like deleting does.
- Graphviz sources can no longer read files through `<IMG>` in a label.
- A proxy set in your environment no longer gets the requests to Anki on your own computer.

New

- `organize_notes`: add and remove tags, move notes to another deck, suspend cards and bring them back.
  `undo` reverts it.
- `export_notes` writes notes to a Markdown file. It replaces `save_to` of `search_notes`, which now
  only reads.
- `search_notes` names the deck of every note and reads on with `offset`.
- `overview` shows which decks have card numbers, `stats` shows the number and the deck of a weak note.
- `draft_edit` can change a card's note type and allow a duplicate. `draft_add_occlusion` takes a
  `note_type` if you have several Image Occlusion note types.
- A card can use a picture that is already in Anki's media folder.
- `number_cards` with `remove` also ends the reminders for that deck.
- `undo` with `force=true` also restores notes edited since an update, and `undo` can be called again
  for notes Anki did not save the first time.
- Photos stay JPEG instead of becoming PNGs several times their size.

Fixed

- Pictures with a transparent background came out black. They get a white background now, and phone
  photos keep their rotation.
- Deck names are spelled as Anki spells them. `math` no longer looked like a new deck next to `Math`
  while Anki put the cards into `Math` all the same.
- Line breaks in a field sent as JSON become `<br>` instead of vanishing on the card.
- In cards sent as plain text, a line of a formula that starts with `sim`, `prec`, `leq`, `mid` and the
  like is no longer turned into `\nsim`, `\nprec` and so on.
- `\\[4pt]` and `\ ` in a formula no longer raise formatting warnings.
- `<img src='x.png'>` and `<img src=x.png>` count as pictures, not only double quotes.
- If Anki stops answering while cards are being added, the ones that made it are found again: they get
  their batch id and leave the draft instead of being added twice on the next try.
- A deck is no longer created for a card that then fails. A picture deleted before the commit holds back
  only its own card, and so does a note type that was renamed in Anki.
- A draft that starts with an image occlusion card takes other cards afterwards.
- Each image occlusion card has its own picture of its masks, in the `previews` subfolder. Before, the
  second card on an image overwrote the first one's, and a picture named `x-masks` could be overwritten.
- `update_notes` leaves notes that already have the content alone instead of recording an empty change,
  warns when a cloze number disappears (its card stays behind empty), and no longer reports "not saved"
  for text with decomposed umlauts.
- `undo` of an update checks that Anki saved every note.
- `undo` of `math_css` removes the block even if you changed the styling since.
- A damaged line in the undo journal no longer blocks every undo.
- Text typed after a card number in Anki's editor lands inside the number's markup. The number is still
  recognized, and `number_cards` moves the text back out.
- A new number never goes into a field the front of the card does not show, such as the id field of
  Image Occlusion Enhanced.
- PDF pages whose corner is not at (0, 0) no longer fail. `pdf_figures` says when it searched only the
  first 20 of the pages asked for, and a damaged or locked PDF gets a clear message.
- YouTube links of every kind are read (`youtu.be`, shorts, live, embed, a bare id); a blocked or
  removed video gets a clear message.
- `stats`: one wrong answer on a new card no longer outranks a card that keeps failing, only a red
  flag counts as flagged, and cards that are merely overdue are no longer listed as weak.
- A dropped connection to Anki is reported as such instead of as an internal error.
- On Python older than 3.13, which includes the one inside Anki, Claude got every tool description with
  the indentation of the source code in it.
- Image downloads stop at 10 MB while loading, not after.

Under the hood

- With uv, the Python environment lives in the plugin's data folder and is no longer rebuilt after every
  plugin update. If uv cannot set it up, the server starts on Anki's Python instead of not at all.
- Drafts and counters are locked across Claude sessions, and files are replaced in one step.
- Leftovers are cleaned up at start: mask pictures older than 14 days, text positions of deleted
  pictures, lock and temporary files of drafts that are gone.
- Type checks with pyright, lint with a pinned ruff, tests on Python 3.11 and 3.13, and a test that keeps
  the tool list of the evals in step with the server. The evals now mock the tools their graders are
  about (`delete_notes`, `math_css` and others did not exist for Claude there).
- A test for the writing tools against a real Anki (`ANKI_LIVE=write`): it works in a deck of its own,
  deletes it again and checks that the rest of the collection is as it was.
- Removed what earlier versions left behind: the upgrade of drafts from early versions, `py.typed`, the
  ignore rules for MCPB bundles.
- Anki 26.05 and newer works without uv again: the server uses the Python inside `Anki.app` (macOS) or
  the Linux install. It only knew the venv of the old 25.07 launcher, which a fresh install no longer has.
- The server no longer gets your whole environment, only what it needs (PATH, HOME, locale, proxy and
  certificate settings, `ANKI_*`, `XDG_*`). Keys and tokens set in your shell stay out of it.

## 3.3.0 (2026-12-03)

- Card numbers, off by default. `number_cards` puts a small `#37` on every note of a top-level deck, so
  you can say "GBS 37 is too vague". New cards from `draft_commit` get the next number, `update_notes`
  keeps it, `search_notes` shows it. Running `number_cards` again catches up on cards added by hand and
  on copied numbers; `remove` takes them off, `undo` reverts.
- Duplicate checks ignore the number.
- Shorter README.

## 3.2.0 (2026-11-24)

- Confirmation dialogs (MCP elicitation). Before `draft_commit` adds cards, `delete_notes` deletes
  notes or `undo` with `force=true` deletes studied cards, the server asks you in a dialog of your
  client, so the approval no longer depends on Claude alone. "Don't ask again in this session" turns
  it off until the server restarts, separately for adding and for deleting.
- `draft_commit` has a `confirm` parameter. Claude sets it to `false` when you said to commit
  directly, so that still runs without any question. Deleting has no such switch.
- Clients without elicitation work as before. Both the 2026-07-28 protocol and older ones are
  supported.

## 3.1.0 (2026-11-24)

Changes for the Anthropic plugin directory.

- The plugin starts its server with `python3` and `server.py` instead of a shell script. On macOS this
  needs Apple's Command Line Tools, which most people already have for git.
- AnkiConnect's `apiKey` is no longer supported, and `ANKI_CONNECT_API_KEY` is gone. An `apiKey` set in
  AnkiConnect gets an error message that says how to clear it.
- The script that lists MathJax's macros is no longer in the plugin; CONTRIBUTING.md says how to get it.
- `plugin.json` names the icon for the directory listing.

## 3.0.2 (2026-11-24)

- When you ask Claude to fix one of your own notes, it changes it right away and tells you how to undo
  it. Fixes it finds on its own, for example in your review statistics, still wait for your OK.
- Evals for both cases.

## 3.0.1 (2026-11-24)

- Fixed: in the first five minutes after the computer started, `overview` listed no note types and
  `draft_add` rejected every note type.

## 3.0.0 (2026-11-24)

The project is now called **Anki MCP**, and the repository moved to
[MichaelPrutkow/anki-mcp](https://github.com/MichaelPrutkow/anki-mcp). Old links redirect.

- `delete_notes` returns a batch id. `undo` adds the deleted notes back with their fields, tags and
  deck, without their review history.
- New settings `ANKI_CONNECT_URL` and `ANKI_CONNECT_API_KEY`, for AnkiConnect on another address or
  with an API key. A missing key gets an error message that says how to fix it.
- Anki starts on its own on Linux too, if the `anki` command exists.
- Pictures live in `~/Pictures/Anki MCP`. The old folder `~/Pictures/Anki for Claude` is renamed on
  the first start.
- Complete privacy policy, now also at [prutkow.com/anki-mcp/privacy](https://prutkow.com/anki-mcp/privacy/).
- CI on macOS and Linux, more evals, CONTRIBUTING, SECURITY and issue templates.

## 2.2.0 (2026-11-23)

- The server starts with Anki's own Python when uv is missing, so Anki 25.07+ needs nothing else.
- `echo=false` for `draft_add` and `draft_edit`, so cards committed without review are not repeated.
- Find and replace across a draft with `draft_edit`.
- Every unknown MathJax macro is named; LaTeX that lost a backslash in JSON is repaired.
- `math_css` lets long formulas scroll sideways on phones.
- `search_notes` can write all matches into a Markdown file.
- Tags per call, near-duplicate hints, more evals.

## 2.1.0 to 2.1.6 (2026-10-10 to 2026-10-11)

- The tools show up in normal chats of the Claude desktop app and in Cowork, not only in Claude Code.
- `cards_text`: cards with LaTeX as plain text, without JSON escaping.
- Icon, documentation, support and privacy links.

## 2.0.0 and 2.0.1 (2026-10-09 to 2026-10-10)

A Claude plugin with skills and agents instead of a bare MCP server.

- Drafts: cards are checked, shown in the chat and only added after approval.
- Pictures: Graphviz graphs, PDF figures, image files and image occlusion.
- `stats` finds the cards you struggle with, `update_notes` fixes them without losing their history.
- An undo journal for every change.

## 1.0.0 (2026-08-25)

The first MCP server: decks, adding, updating and deleting notes, undo by batch and YouTube
transcripts.
