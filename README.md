<p align="center">
  <img src=".claude-plugin/icon.png" alt="" width="96">
</p>

<h1 align="center">Anki MCP</h1>

<p align="center">A Claude plugin and MCP server that writes Anki cards, with pictures, into your collection.</p>

<p align="center">
  <a href="https://github.com/MichaelPrutkow/anki-mcp/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/MichaelPrutkow/anki-mcp/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <img alt="Anki 23.10+" src="https://img.shields.io/badge/Anki-23.10%2B-orange">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
</p>

<p align="center">
  <a href="https://github.com/MichaelPrutkow/anki-mcp/releases/download/anki--v3.3.0/demo.mp4"><img src="docs/demo.webp" alt="Demo: Claude turns a lecture on Transformers into Anki cards with pictures, shows the draft and adds it after approval" width="960"></a>
</p>

Most AI agents hand you an `.apkg` or a `.csv` and stop there. Anki MCP works on the collection itself. Give it
whatever you have: slides, PDFs, pictures, pasted text, a YouTube video. The cards land in the deck you name,
even with pictures where it makes sense! Change them later and the review history stays.

Claude writes each card once, as plain text. Everything after that is code: the design, the checks and the
preview you approve. So showing 200 cards costs one tool call and practically no output tokens.

> Unofficial. Not affiliated with Ankitects.

## Features

- **Pictures:** Graphviz graphs, trees and automata, figures cropped from PDFs, plots, image occlusion.
  Drawings share one style and stay readable on a phone.
- **Card design:** left-aligned text, the short answer bold and blue, the explanation behind a button,
  light and dark, made for a phone. It comes as two note types of its own: your existing cards stay as
  they are, and you can keep your own note types too.
- **Card rules:** one fact per card, a short answer first, no yes/no questions, a list becomes one card per
  item, no [chatbot voice](https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing). Every card is
  checked before you see it, down to a formula that would run off a phone screen.
- **Approval:** cards are shown before they are added, the way your phone will show them: as a page that
  opens in your browser, or as pictures where the client can show them. Clients with dialogs, such as
  Claude Code, also ask directly. "Commit directly" skips this, for example in scheduled runs.
- **Big decks:** above about 50 cards the deck lives in text files next to your notes. One call brings
  every change into Anki. Review history, what you edited in Anki by hand and your own tags stay.
- **Without Anki:** no Anki in reach, as in a cloud session or with only a phone? The cards come as an
  `.apkg` file. A later file from the same cards updates them and keeps the progress.
- **Weak cards:** finds cards that keep failing and rewrites them. Review history is kept.
- **Exam prep:** `/anki:exam-prep` turns a whole course into one deck. It reads every past exam, exercise
  sheet and lecture, plans the deck backward from what the exams ask, writes it chapter by chapter and
  checks it in six separate passes. You approve the plan before any card is written.
- **Parallel sessions:** several sessions can write to the same collection at once, also while you review.
- **Card numbers:** optional small `#37` on every note, to refer to a card as "Biology 37". Counted per
  top-level deck and never reassigned.
- **Undo:** every change can be taken back, also in a later chat.

## Setup

### Requirements:

- [AnkiConnect](https://ankiweb.net/shared/info/2055492159) (add-on code: `2055492159`)
- `python3` (macOS: `xcode-select --install`)
- Optional: [Graphviz](https://graphviz.org/download/) for graphs
- Optional: [uv](https://docs.astral.sh/uv/), `curl -LsSf https://astral.sh/uv/install.sh | sh` (if Anki
  is older than 25.07 or not a standard install)

### Claude desktop app

*Customize → Plugins → Add → Add marketplace*, enter `MichaelPrutkow/anki-mcp`.

### Claude Code

```
/plugin marketplace add MichaelPrutkow/anki-mcp
/plugin install anki@michaelprutkow
```

### Codex

```
codex plugin marketplace add MichaelPrutkow/anki-mcp
```

Then install the plugin under `/plugins`.

### First run

Ask for "check my Anki setup". The first start downloads about 30 MB. If the tools are missing on a slow
connection, the download is still going on: wait a minute and start a new session.

> [!IMPORTANT]
> The plugin writes to your real collection. Back it up first (*File → Export → Anki Collection Package*).

## Usage

Just prompt it and the matching skill is picked on its own. A slash command forces one.

| Skill | For |
| --- | --- |
| `/anki:create-cards` | cards from any material |
| `/anki:visuals` | graphs, PDF figures, plots, image occlusion |
| `/anki:improve-cards` | fixing weak cards, search, delete, undo |
| `/anki:exam-prep` | a whole course as a deck planned from the past exams (slash command only) |
| `/anki:check-setup` | checking the installation |

## Tools

| Tool | |
| --- | --- |
| `overview`, `search_notes`, `stats`, `draft_show` | read decks, notes, review stats, drafts |
| `pdf_figures`, `youtube_transcript` | find figures in a PDF, read a video's transcript or outline |
| `draft_add`, `draft_add_occlusion`, `draft_edit` | build a draft |
| `draft_preview`, `deck_check` | see cards as a phone shows them, check a deck kept in card files |
| `stage_image`, `render_graph` | pictures |
| `export_notes`, `deck_export` | notes as a Markdown file, cards as an `.apkg` file or as card files |
| `draft_commit`, `deck_apply`, `update_notes`, `organize_notes`, `delete_notes`, `number_cards`, `card_design`, `math_css`, `undo`, `sync` | write to Anki |

Only the tools in the last row change the collection. The two rows at the top change nothing at all; the
ones in between write drafts, pictures, previews and exports to your disk, so your client may ask before
it runs them. `draft_preview` and `deck_check` open the page with the cards in your browser when Claude
asks for it. `deck_apply` backs the deck up first and writes what you edited in Anki back into the card
files. Notes the plugin did not create are never deleted, and are changed only on request or after
approval. The only files it opens are images, PDFs, card files and its own Markdown exports.

Every tool also runs from a shell, for sessions that cannot start the server:
`python3 server.py tools`, then `python3 server.py call overview`.

## Other MCP clients

The server also runs without the plugin, in Cursor or anything else that speaks MCP. That gives the tools
without the skills.

```bash
git clone https://github.com/MichaelPrutkow/anki-mcp.git
cd anki-mcp && uv sync --no-dev
```

```json
{
  "mcpServers": {
    "anki": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/anki-mcp", "--no-dev", "-m", "anki_mcp"]
    }
  }
}
```

Or without a checkout, straight from GitHub:

```json
{
  "mcpServers": {
    "anki": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/MichaelPrutkow/anki-mcp", "anki-mcp"]
    }
  }
}
```

## Settings

None required. If AnkiConnect does not listen on `http://127.0.0.1:8765`, set `ANKI_CONNECT_URL`.

## Privacy

Everything runs locally, nothing is sent to me. Drafts, the undo journal and deck backups live in
`~/.anki-mcp`, pictures and previews in `~/Pictures/Anki MCP`. The network is only used to install
dependencies and, on request, for YouTube, image URLs and AnkiWeb sync. Details in [PRIVACY.md](PRIVACY.md).

## Limitations

- Needs macOS 13 or Linux. No Windows support yet.
- Needs a client that runs local MCP servers. A plain chat in the browser cannot reach one. A cloud
  session with a shell can still write, check and preview cards and hand you an `.apkg` file.
- The card design is for new cards. Existing note types can get its styling, but the button for the
  explanation needs the plugin's note types, and moving old cards there is done in Anki (*Change Note
  Type*) and costs one full sync.
- A second `.apkg` file cannot see what you changed in Anki since the first. Card files with Anki running
  can.
- Anki is started automatically on macOS, and on Linux if an `anki` command exists.
- Whatever asks in a dialog (adding cards, numbering, deleting, changing your own notes) needs a normal
  session. In threads of a Claude project the Claude app declines such dialogs by itself, and nothing is
  changed. There only "commit directly" adds cards.
- Near-duplicates are flagged, not blocked, and only checked against the newest 1500 notes of a deck.
- Undoing a delete restores the card without its review history.
- Image occlusion supports rectangles only.

## Gallery

Six of the example cards of the `create-cards` skill, as the preview draws them.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/cards-dark.png">
    <img src="docs/cards.png" alt="Six cards as a phone shows them: the short answer bold and blue, the explanation below it, two drawings, code, a formula and a table" width="820">
  </picture>
</p>

## Contributing

Bug reports and ideas go to [issues](https://github.com/MichaelPrutkow/anki-mcp/issues). Tests and evals are
described in [CONTRIBUTING.md](CONTRIBUTING.md), changes in [CHANGELOG.md](CHANGELOG.md).

## Credits

[AnkiConnect](https://git.sr.ht/~foosoft/anki-connect),
[youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api),
[pdfplumber](https://github.com/jsvine/pdfplumber), [Pillow](https://python-pillow.org),
[Graphviz](https://graphviz.org), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

MIT, by [Michael Prutkow](https://prutkow.com).
