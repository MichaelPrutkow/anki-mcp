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
  <a href="https://github.com/MichaelPrutkow/anki-mcp/releases/download/anki--v3.3.0/demo.mp4"><img src="docs/demo.gif" alt="Demo: Claude turns a lecture on Dijkstra's algorithm into Anki cards with pictures, shows the draft and adds it after approval" width="960"></a>
</p>

<p align="center"><sub>Chat and card windows recreated and shortened. <a href="https://github.com/MichaelPrutkow/anki-mcp/releases/download/anki--v3.3.0/demo.mp4">Full quality video</a></sub></p>

Most card generators export an `.apkg` full of text. Anki MCP works on the collection itself, so a card
about a graph algorithm can show the graph and a card about a lecture figure can show the figure. Sources
can be slides, PDFs, YouTube videos or pasted text.

> Unofficial. Not affiliated with Ankitects.

## Features

- **Pictures:** Graphviz graphs, trees and automata, figures cropped from PDFs, plots, image occlusion.
- **Card rules:** one fact per card, no yes/no questions, lists as clozes, no
  [chatbot voice](https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing).
- **Approval:** cards are shown before they are added. Clients with dialogs, such as Claude Code, also ask
  directly. "Commit directly" skips this, for example in scheduled runs.
- **Weak cards:** finds cards that keep failing and rewrites them. Review history is kept.
- **Whole courses:** `/anki:exam-prep` builds a deck from slides, exercise sheets and past exams, weighted
  by what the exams ask.
- **Card numbers:** optional small `#37` on every note, to refer to a card as "GBS 37". Counted per
  top-level deck and never reassigned.
- **Undo:** every change gets a batch id.

## Setup

Requirements:

- macOS or Linux
- Claude Code or the Claude desktop app
- Anki with [AnkiConnect](https://ankiweb.net/shared/info/2055492159) (add-on code `2055492159`, restart afterwards)
- `python3`. On macOS it comes with the Command Line Tools (`xcode-select --install`).
- Anki 25.07+ installed as `Anki.app` in an Applications folder (dmg or Homebrew), or on Linux through
  `install.sh` with the default or `~/.local` prefix. Anything else (Anki 23.10+, distro package, Flatpak,
  other location) also needs [uv](https://docs.astral.sh/uv/).
- Optional: [Graphviz](https://graphviz.org/download/) for graphs

Claude Code:

```
/plugin marketplace add MichaelPrutkow/anki-mcp
/plugin install anki@michaelprutkow
```

Desktop app: *Customize → Plugins → Add → Add marketplace*, enter `MichaelPrutkow/anki-mcp`.

Then ask Claude to "check my Anki setup". The first start can take a minute.

> [!IMPORTANT]
> The plugin writes to your real collection. Back it up first (*File → Export → Anki Collection Package*).

## Usage

> Make flashcards from this lecture for my deck Analysis 2.

Claude picks the matching skill. A slash command forces one.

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
| `overview`, `search_notes`, `stats` | read decks, notes, review stats |
| `draft_add`, `draft_add_occlusion`, `draft_edit`, `draft_show` | build and review a draft |
| `stage_image`, `pdf_figures`, `render_graph` | pictures |
| `youtube_transcript` | transcript or outline of a video |
| `draft_commit`, `update_notes`, `delete_notes`, `number_cards`, `math_css`, `undo`, `sync` | write |

Only the tools in the last row change the collection. Notes the plugin did not create are never deleted,
and are edited only on request or after approval. The only files it opens are images, PDFs and its own
Markdown exports.

## Other MCP clients

The server also runs without the plugin, for example in Cursor. That gives the tools without the skills.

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

## Settings

None required. If AnkiConnect does not listen on `http://127.0.0.1:8765`, set `ANKI_CONNECT_URL`.
AnkiConnect's `apiKey` is not supported and has to stay empty.

## Privacy

Everything runs locally and no data is sent to the author. Drafts, undo journal and counters are stored in
`~/.anki-mcp`, pictures in `~/Pictures/Anki MCP`. The network is used for installing dependencies, and for
YouTube videos, image URLs and AnkiWeb sync when requested. Details in [PRIVACY.md](PRIVACY.md).

## Limitations

- No Windows support yet.
- Requires Claude Code or Cowork, since a plain chat cannot reach a local server.
- An open dialog in Anki blocks AnkiConnect until it is closed.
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
[Graphviz](https://graphviz.org), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

MIT, by [Michael Prutkow](https://prutkow.com).
