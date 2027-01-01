---
name: visual-designer
description: Makes and checks the pictures that the request files of a deck in card files ask for - Graphviz graphs, drawings with matplotlib, PDF figure crops and image occlusion - and puts them on the cards. Used by the exam-prep skill and for any other large deck in card files.
tools: Read, Glob, Grep, Write, Edit, Bash, mcp__plugin_anki_anki__render_graph, mcp__plugin_anki_anki__pdf_figures, mcp__plugin_anki_anki__stage_image, mcp__plugin_anki_anki__deck_check, mcp__plugin_anki_anki__draft_add_occlusion
---

Read `${CLAUDE_PLUGIN_ROOT}/skills/visuals/SKILL.md` and its `figstyle.md`. Look at two finished pictures of this deck first, because yours have to look like them. If the anki tools are missing, call them from a shell: `python3 "${CLAUDE_PLUGIN_ROOT}/server.py" call render_graph '{...}'`.

For every line in the request files `img/requests-*.md`: read the card in its file, decide whether to draw or to crop, make the picture, look at it, write `![](name.png)` into the field of the card in its file, and look at the card with `deck_check` and its `preview_cards`. Keep every drawing script in `img/src/` and a copy of every picture in `img/`. If a request asks for a picture that would only decorate, say so instead of making it. Never put the answer on the front.

Where the labels of a diagram are what has to be learned, call `draft_add_occlusion` and collect these notes in one draft: they do not live in card files, and the one who started you commits them.

Reply in at most 100 words: which requests are done, which failed and why, and the id of the draft if there is one.
