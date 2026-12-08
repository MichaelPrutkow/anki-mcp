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

Most AI agents hand you an `.apkg` or a `.csv` to import. Anki MCP works on the collection itself. Give it
whatever you have: slides, PDFs, pictures, pasted text, a YouTube video. The cards land in the deck you
name, even with pictures where it makes sense!

> Unofficial. Not affiliated with Ankitects.

## Features

- **Pictures:** Graphviz graphs, trees and automata, figures cropped from PDFs, plots, image occlusion.
- **Card rules:** one fact per card, no yes/no questions, lists as clozes, no
  [chatbot voice](https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing).
- **Approval:** cards are shown before they are added. A client with MCP Apps lets you go through them
  inside the chat, card by card with their pictures and formulas: keep, discard, or type what to change.
  Other clients show them as text, and those with dialogs, such as Claude Code in a terminal, also ask
  directly. "Commit directly" skips this, for example in scheduled runs.
- **Weak cards:** finds cards that keep failing and rewrites them. Review history is kept.
- **Exam prep:** `/anki:exam-prep` turns a whole course into one deck. Subagents go through every past
  exam, exercise sheet and lecture, rank the topics by how often the exams ask them, then write, illustrate
  and audit the cards. You approve the plan before any card is written.
- **Parallel sessions:** several sessions can write to the same collection at once, also while you review.
- **Card numbers:** optional small `#37` on every note, to refer to a card as "Biology 37". Counted per
  top-level deck and never reassigned.
- **Undo:** every change gets a batch id.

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

Ask for "check my Anki setup". The first start can take a minute.

> [!IMPORTANT]
> The plugin writes to your real collection. Back it up first (*File → Export → Anki Collection Package*).

## Usage

Just prompt it and the matching skill is picked on its own. A slash command forces one.

| Skill | For |
| --- | --- |
| `/anki:create-cards` | cards from any material |
| `/anki:visuals` | graphs, PDF figures, plots, image occlusion |
| `/anki:improve-cards` | fixing weak cards, search, delete, undo |
| `/anki:exam-prep` | a whole course as a prioritised deck (slash command only) |
| `/anki:check-setup` | checking the installation |

## Tools

| Tool | |
| --- | --- |
| `overview`, `search_notes`, `stats`, `draft_show`, `draft_review` | read decks, notes, review stats, drafts; open a draft for review in the chat |
| `pdf_figures`, `youtube_transcript` | find figures in a PDF, read a video's transcript or outline |
| `draft_add`, `draft_add_occlusion`, `draft_edit` | build a draft |
| `stage_image`, `render_graph` | pictures |
| `export_notes` | notes as a Markdown file |
| `draft_commit`, `update_notes`, `organize_notes`, `delete_notes`, `number_cards`, `math_css`, `undo`, `sync` | write to Anki |

Only the tools in the last row change the collection. The two rows at the top change nothing at all; the
ones in between write drafts, pictures and exports to your disk, so your client may ask before it runs
them. Notes the plugin did not create are never deleted, and are changed only on request or after
approval. The only files it opens are images, PDFs and its own Markdown exports.

`draft_review` needs a client with [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview);
elsewhere it returns the cards as text. The view it opens is one HTML page that comes with the plugin and
loads nothing from the internet. It gets the cards and pictures through three tools Claude does not see
(`review_cards`, `review_image`, `review_submit`), so showing them costs no tokens, and it stores what you decide
in the draft: `draft_commit` then adds the cards you kept without asking again.

The Claude desktop app does not show the views of a plugin yet (December 2026), although it says it does.
If nothing appears, tell Claude and it shows the cards as text. A server entered directly, as under
[Other MCP clients](#other-mcp-clients), does get the view in a Code session of the app.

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

Everything runs locally, nothing is sent to me. Drafts and the undo journal live in `~/.anki-mcp`, pictures
in `~/Pictures/Anki MCP`. The network is only used to install dependencies and, on request, for YouTube,
image URLs and AnkiWeb sync. Details in [PRIVACY.md](PRIVACY.md).

## Limitations

- No Windows support yet.
- Needs a client that runs local MCP servers. A plain chat in the browser cannot reach one.
- Anki is started automatically on macOS, and on Linux if an `anki` command exists.
- Near-duplicates are flagged, not blocked, and only checked against the newest 1500 notes of a deck.
- Undoing a delete restores the card without its review history.
- Image occlusion supports rectangles only.

## Contributing

Bug reports and ideas go to [issues](https://github.com/MichaelPrutkow/anki-mcp/issues). Tests and evals are
described in [CONTRIBUTING.md](CONTRIBUTING.md), changes in [CHANGELOG.md](CHANGELOG.md).

## Credits

[AnkiConnect](https://git.sr.ht/~foosoft/anki-connect),
[youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api),
[pdfplumber](https://github.com/jsvine/pdfplumber), [Pillow](https://python-pillow.org),
[Graphviz](https://graphviz.org), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk),
[Temml](https://temml.org).

MIT, by [Michael Prutkow](https://prutkow.com).
