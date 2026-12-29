# Privacy policy

*Anki MCP, last updated 29 December 2026*

Anki MCP is a Claude plugin and MCP server that runs on your own computer. It has no account, no
analytics and no telemetry. It sends nothing to me or to anyone else for tracking.

## Your Anki collection

The server talks to your running Anki through the AnkiConnect add-on on `http://127.0.0.1:8765`, or
the address you set in `ANKI_CONNECT_URL`. Your cards and your review history stay on your computer.
The plugin only changes your collection when Claude calls one of its writing tools, and it only
deletes notes it created itself.

## Files on your computer

- **Drafts**, cards that are not in Anki yet: `~/.anki-mcp/drafts`. A draft is deleted when all its
  cards are added, or after 14 days.
- **Undo journal**: `~/.anki-mcp/journal.jsonl`. For every change it keeps the note ids, the fields before
  and after, and the content of added and deleted notes, so the change can be undone. It stays until you
  delete it.
- **Card number counters**, only if you use card numbers: `~/.anki-mcp/numbering.json`, deck ids and
  the highest number of each.
- **Card design**: `~/.anki-mcp/design.json`, whether new cards get the plugin's note types or your own,
  and the word on the button.
- **Deck backups**: `~/.anki-mcp/backups`. Before `deck_apply` changes a deck, Anki writes it there with
  its review history, as an `.apkg` file. The newest three of each deck are kept.
- **Card files**, only for a deck you keep as text: the files are yours and lie where you put them.
  `deck_apply` writes what you edited in Anki back into them and keeps `anki-state.json` next to them:
  note ids, tags and checksums of what Anki got last, so the next run changes only what changed.
- **Pictures** for cards: `~/Pictures/Anki MCP`, on Linux in the pictures folder of your system. Anki gets
  a copy when a card that uses one is added. Pictures of cards as a phone shows them, the pages that go
  with them, and pictures that show where the masks of an image occlusion card sit are in its `previews`
  subfolder and are deleted after 14 days. The hidden `.labels` subfolder keeps the words on a figure or
  graph and where they stand, until the picture is deleted.
- **Exports**: a Markdown file, an `.apkg` file or a folder of card files, only when you ask for one and
  only at the path you name.
- **Dependencies**: a Python environment in the plugin's data folder, made by uv or, if uv is not
  installed, with the Python that comes with Anki. An update that needs other versions makes a new one, and
  the old one is deleted a month later.

Next to drafts, counters and the Python environment there are empty `.lock` files. They keep two Claude
sessions from writing the same file at once.

To remove everything: if you use them, first let Claude take off the card numbers and undo the formula
styling, because that needs the plugin. Then uninstall it and delete `~/.anki-mcp` and
`~/Pictures/Anki MCP`. The cards it added stay in Anki with the tag `mcp::created`, and their pictures in
Anki's media folder.

## Network

The plugin connects to the internet only in these cases:

- **First start**, and after an update that needs other versions: uv or pip downloads the plugin's
  dependencies from the Python Package Index (pypi.org). If there is no suitable Python, uv downloads that
  too, from its makers (astral.sh or GitHub). The same happens once for matplotlib if Claude draws a plot
  and it is not installed.
- **YouTube**: when you ask for a video, `youtube_transcript` sends the video's id to YouTube to get
  its transcript.
- **Image URLs**: when you give an image by its web address, `stage_image` downloads it from there.
- **AnkiWeb**: when you ask for it or agree to it, `sync` makes Anki sync with AnkiWeb under your own Anki
  account.

The pictures of cards are taken by a browser on your computer, Chrome or one like it, or the one inside
Anki. It is started without a window and cut off from the network, so a card cannot load anything while
its picture is taken. When Claude asks for it, the page with your cards is opened in your own browser. It
is a file on your computer with only harmless formatting from your cards: no script of a card or a note
type is on it, and it loads nothing from the web.

## Claude

What the tools return, for example your cards, your review statistics or text from a PDF, becomes part
of your conversation with Claude. Anthropic handles that conversation under its own
[privacy policy](https://www.anthropic.com/legal/privacy).

## Contact

Open an issue at https://github.com/MichaelPrutkow/anki-mcp/issues or write to
[michael.prutkow@tum.de](mailto:michael.prutkow@tum.de).
