<p align="center">
  <img src=".claude-plugin/icon.png" alt="" width="96">
</p>

<h1 align="center">Anki MCP</h1>

<p align="center">Claude writes your Anki cards. With actual pictures. Straight into your collection.</p>

<p align="center">
  <a href="https://github.com/MichaelPrutkow/anki-mcp/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/MichaelPrutkow/anki-mcp/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <img alt="Anki 23.10+" src="https://img.shields.io/badge/Anki-23.10%2B-orange">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
</p>

<p align="center">
  <a href="docs/demo.mp4"><img src="docs/demo.gif" alt="Demo: Claude turns a lecture on Dijkstra's algorithm into Anki cards with pictures, shows the draft and adds it after approval" width="960"></a>
</p>

<p align="center"><sub>Chat and card windows recreated and shortened. <a href="docs/demo.mp4">Full quality video</a></sub></p>

I got tired of asking for an `.apkg` and getting a wall of text. So this talks to Anki directly: a card
about a graph algorithm shows the graph, a card about a lecture figure shows the figure. Feed it slides,
PDFs, YouTube videos or whatever you paste in.

> Unofficial. Not affiliated with Ankitects.

## What you get

- **Pictures.** Graphviz graphs, trees and automata, figures cropped from your PDF, plots, image
  occlusion. If the slides already have a good one, it just crops that.
- **Cards that aren't mush.** One fact per card, no yes/no questions, lists become clozes, no
  [chatbot voice](https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing).
- **You get the last word.** You see every card before it goes in. Clients with dialogs, like Claude
  Code, also ask you directly. Don't care? Say "commit directly" and schedule the whole thing.
- **Leech repair.** Finds the cards you keep failing, works out why and rewrites them. Review history
  stays.
- **Whole courses.** `/anki:exam-prep` turns slides, sheets and past exams into a deck weighted by what
  actually gets asked.
- **Card numbers**, if you want them. [More below](#card-numbers).
- **Undo.** Every change gets a batch id.

## Setup

You need:

- macOS or Linux
- Anki with [AnkiConnect](https://ankiweb.net/shared/info/2055492159) (add-on code `2055492159`, then restart)
- Claude Code or the Claude desktop app
- `python3`. On a Mac: if `git` works, you have it. Otherwise `xcode-select --install`.

Installed Anki with its 25.07+ launcher? That's all. Otherwise (23.10+) add [uv](https://docs.astral.sh/uv/).
[Graphviz](https://graphviz.org/download/) only if you want graphs.

Claude Code:

```
/plugin marketplace add MichaelPrutkow/anki-mcp
/plugin install anki@michaelprutkow
```

Desktop app: *Customize → Plugins → Add → Add marketplace*, enter `MichaelPrutkow/anki-mcp`.

Then say "check my Anki setup". The first start can take a minute.

**Back up your collection first** (*File → Export → Anki Collection Package*). This writes to the real thing.

## Usage

Just ask:

> Make flashcards from this lecture for my deck Analysis 2.

Claude picks the skill. Slash commands force one.

| Skill | For |
| --- | --- |
| `/anki:create-cards` | cards from any material |
| `/anki:visuals` | graphs, PDF figures, plots, image occlusion |
| `/anki:improve-cards` | fix weak cards, search, delete, undo |
| `/anki:exam-prep` | a whole course into a prioritised deck (only runs when you type it) |
| `/anki:check-setup` | is everything wired up? |

## Card numbers

You're on the train, a card annoys you, you don't want to type an essay on your phone.

> Number the cards in my deck GBS.

Every note gets a tiny grey `#37`. Later you just say "GBS 37 is too vague".

- Counts per top-level deck, subdecks included. Off until you ask.
- New cards from Claude get the next number by themselves.
- Numbers never move. Delete a card and you get a gap, not a reshuffle.
- Added cards by hand or duplicated one? "Number GBS again" fills in the blanks. Safe to repeat.
- "Remove the numbers" does that.

It's a bit of HTML at the end of the front (the header on image occlusion), so it syncs everywhere with
no template hacking. On the reverse card of "Basic (and reversed card)" it only shows on the answer side.

## Tools

| Tool | |
| --- | --- |
| `overview`, `search_notes`, `stats` | read decks, notes, review stats |
| `draft_add`, `draft_add_occlusion`, `draft_edit`, `draft_show` | build and review a draft |
| `stage_image`, `pdf_figures`, `render_graph` | pictures |
| `youtube_transcript` | transcript or outline of a video |
| `draft_commit`, `update_notes`, `delete_notes`, `number_cards`, `math_css`, `undo`, `sync` | write |

Only the last row touches your collection. It never deletes notes it didn't create, only opens images and
PDFs (plus its own Markdown exports), and edits your own notes only when you ask for it or agree.

## Other MCP clients

Works without the plugin too (Cursor etc.). You get the tools, not the skills.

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

There are none. AnkiConnect somewhere other than `http://127.0.0.1:8765`? Set `ANKI_CONNECT_URL`.
Leave AnkiConnect's `apiKey` empty, it isn't supported.

## Privacy

Runs on your machine, nothing comes to me. Drafts, undo journal and counters live in `~/.anki-mcp`,
pictures in `~/Pictures/Anki MCP`. The internet is only touched for dependencies, and when you ask for a
YouTube video, an image URL or an AnkiWeb sync. Details in [PRIVACY.md](PRIVACY.md).

## Sharp edges

- No Windows yet.
- Needs Claude Code or Cowork. A plain chat can't reach a local server.
- An open dialog in Anki blocks AnkiConnect until you close it.
- Anki starts by itself on macOS, and on Linux if there's an `anki` command.
- Near-duplicates get flagged, not blocked, and only against the newest 1500 notes of a deck.
- Undoing a delete brings the card back, not its history. Fix cards instead of deleting them.
- Image occlusion is rectangles only.

## Contributing

[Issues](https://github.com/MichaelPrutkow/anki-mcp/issues) welcome. Tests and evals:
[CONTRIBUTING.md](CONTRIBUTING.md). What changed: [CHANGELOG.md](CHANGELOG.md).

## Credits

[AnkiConnect](https://git.sr.ht/~foosoft/anki-connect),
[youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api),
[pdfplumber](https://github.com/jsvine/pdfplumber), [Pillow](https://python-pillow.org),
[Graphviz](https://graphviz.org), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

MIT, by [Michael Prutkow](https://prutkow.com).
