---
name: visuals
description: Adds pictures to Anki cards - drawings made for a phone screen with Graphviz or matplotlib, figures taken from PDFs, and image occlusion cards that hide the labels of a diagram. Use when a card is about something spatial or something the exam shows as a drawing (graphs, trees, automata, curves, circuits, anatomy, processes, any labelled diagram), even if the user did not ask for a picture, and whenever the user asks for images or image occlusion.
---

# Cards with pictures

A picture earns its place when the idea is in it: the learner has to read a curve, see which node moves, find the wrong arrow, compare before and after. If the exam shows it as a drawing, the card does too. A visiting order asked on a list of edges is a bad card, the same question on a drawn graph is a good one. Definitions and reasons stay text, and decoration only costs time at every repetition.

In a lecture full of diagrams every fifth card may have a picture, in others two or three do. If you added pictures on your own, say so in one sentence when you show the cards.

## Draw it or take it from the source

**Draw it new** for graphs, trees, curves, processes, schemas and everything else that is made of a few shapes. A drawing for the card shows only what the question needs, has text that can be read on a phone, looks like the other pictures of the deck, and can exist twice, as a front and a back.

**Take the original** with `pdf_figures` and `stage_image` when it is a photo, a scan or a complex illustration, or when the exam asks about exactly this figure. Crop tightly, without title, page number and logo.

**Hide labels** with `draft_add_occlusion` when the names of the parts are what has to be learned, as in anatomy or on a map.

## Rules for every picture

- It answers or asks one thing. Leave out what the question does not need.
- A card is about 340 px wide on a phone. Few elements, thick lines, large text: 15 pt on a picture 5 inches wide. The image tools say so when text gets smaller than a phone shows well.
- At most three colours, each with the same meaning in the whole deck: blue for what it is about, orange for what is new or asked, grey for what is empty or does not matter. Meaning never hangs on the colour alone.
- Labels stand next to the thing. A legend makes the learner look back and forth.
- The front gives nothing away, neither by a title, a highlighted path or a caption nor by the file name, which Anki shows in its editor. Name files neutrally: `tree-a.png`.
- For a change, draw before and after with every unchanged part in the same place, the first on the front and the second on the back.
- Compute every number and position that a picture shows. A drawn curve that is not the real one teaches the wrong thing.
- Use the notation of the course and the exam, even if you know a nicer one.

Look at every picture after making it, and once more on the card with `draft_preview`. Redo it if something overlaps, is cut off, is too small or tells the answer.

| Colour | Line or text | Fill |
|---|---|---|
| dark, for everything else | `#1c1c1e` | white |
| blue | `#1f6fd6` | `#d6e6fb` |
| orange | `#e8710a` | `#fde3cc` |
| grey | `#8a8f98` | `#eceef1` |

## Making it

- **Graphs, trees, automata:** `render_graph` with DOT source. It brings the look: dark lines, 15 pt text, every picture 1000 px wide. Set only shapes and the colours from the table, for example `2 [style=filled, fillcolor="#fde3cc", color="#e8710a"]`. For a front and a back, call it twice with the same nodes and edges and with labels of the same length, so that both line up.
- **Curves, bars, processes, everything else:** matplotlib with the helpers in `figstyle.md` in this folder. Save them once as `figstyle.py` next to your drawing scripts. `uv run --no-project --with matplotlib --with pillow python plot.py` works without an installation. Keep the script, so that a wrong number is a small change later. Then pass the PNG to `stage_image`.
- **Figures from a PDF:** `pdf_figures` lists the figures on the given pages (`3`, `2-5,8`, or `10-` for the rest) with id, region and caption. `show_page=true` adds a picture of the page with a 10 % grid. Then `stage_image` takes the PDF with the figure id, or a page and a `region` [left, top, right, bottom] in fractions.
- **Image files and links:** `stage_image` with the path, or with the link of the picture itself, not of the page it is on. `region` crops it. Convert an SVG file to PNG first.

The image tools save the picture into the user's images folder, show you a thumbnail and return what to write into the card: `![](tree-a.png)` in the text of a card. Anki gets a copy when the card is committed. A card in a draft gets the picture with `draft_edit`. A deck in card files finds a picture in the images folder or in `img/` next to `cards/`, and `deck_apply` brings it along. For a card that is already in Anki, follow "Changing cards" in the `improve-cards` skill.

The tools run on the user's computer and open files there. A file attached to the chat, or a plot from a sandbox of your own, has to be saved there first; if you cannot do that, ask the user where the file is. If the tools are missing, see "Without Anki" in the `create-cards` skill.

## Image occlusion

`draft_add_occlusion` turns a saved image into an Image Occlusion note (Anki 23.10 or newer).

- A mask is `{"label": "left ventricle"}` with the whole text of a label on a PDF figure or a graph node, or `{"region": [left, top, right, bottom]}` in fractions of the image for anything else.
- Every mask becomes its own card. Masks with the same `group` are asked together.
- A label that is on the image several times needs a mask for each place, with the same `group` if one card should ask for all of them. The result says which labels can still be read.
- `hide_all=true` (the default) hides all masks and asks for one. Use `false` when the other labels are needed as hints.
- Check the returned picture: every mask has to cover its label completely.
- If there is no Image Occlusion note type, follow the `check-setup` skill.
