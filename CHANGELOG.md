# Changelog

## Unreleased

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
