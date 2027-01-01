---
name: exam-prep
description: Turns a whole course (lecture PDFs, exercise sheets, past exams, transcripts) into an Anki deck that is planned backward from the exam, written chapter by chapter into card files, checked in separate passes and handed over with a plan of new cards per day up to the exam date. Use when the user wants to prepare for an exam with a deck on the whole course, or hands over the material of a course for that, also if they do not name the skill. For cards from one source or a few topics, use create-cards.
---

# Exam preparation

The aim is a deck with which the learner can answer every task of the past exams, and tasks nobody has seen yet, without carrying one card too many. This takes hours and uses a good part of the user's limits, so agree on the size before you start and spend the effort where the exam puts its points.

Read the `create-cards` skill and its `big-decks.md` first (`${CLAUDE_PLUGIN_ROOT}/skills/create-cards/`). Work in a folder in the user's project, by default `anki/<course>/`: `plan/` for what you find out, `cards/` and `img/` for the deck, `decisions.md` for the choices.

If the anki tools are missing, see "Without Anki" in `create-cards`. Everything here works without Anki except the comparison with existing cards.

## 1. Ask once

Ask in one message for whatever you cannot find yourself: the sources, the exam date and format (minutes, paper or oral, allowed aids), the grade they want, the deck, the language, topics they already struggle with, and whether a past exam should stay unseen as a mock. If so, no card may use its stories or numbers, and you say nothing about its content.

Then say how large this will get: how many pages and exams there are, roughly how many cards you expect, and if you want to use agents, for what and how many. Go on once they agree, and ask again if it gets much larger than you said.

How you split the work is up to you: what you do yourself, what you give to agents, how many run at once, and which model and effort each task needs. Agents pay off where the work splits cleanly and cost the user's limits every time, so use as many as the course needs and no more. There are `anki:source-analyst`, `anki:card-writer`, `anki:visual-designer` and `anki:card-reviewer`, and you can give a task to any other agent if it fits better. Three rules hold however you split it:

- Whoever wrote cards does not check them.
- No two agents write to the same file.
- Only you talk to the user and bring cards into Anki.

## 2. Read backward

1. **Past exams and their solutions.** For every task: topic, points, what is asked, which words or steps earn the points, the usual mistake. Compute and run what you can: sample solutions contain errors, note each one.
2. **Exercises,** the current ones first. What is new compared with last year is suspicious: it can come up although no past exam has it.
3. **The user's own mistakes,** from their solutions, notes or chats, and from `stats` for the existing deck.
4. **Lectures,** for what the exams take for granted and for topics the exams have not reached yet.

Write one file per topic, `plan/NN-topic.md`, with three lists: what has to be known, how it gets asked, what goes wrong. Analysts can do this, each with a group of sources that belong together.

## 3. Agree on the plan

Write `plan/overview.md`, one row per topic: share of the exam points, planned number of cards, share with priority A, B and C, pictures needed, what you leave out on purpose. The share of cards roughly follows the share of points. Where it does not, say why, for example because a topic is trained on paper.

Show the table and wait for the user's approval. This is the cheapest moment to change direction.

## 4. Finish two chapters first

Write two or three chapters that differ in kind, for example one with formulas, one with code or pictures, one with terms. Take them through all checks and the preview, and show them to the user: the pictures in your reply where you can, otherwise `deck_check` with `show=true` opens the page in their browser. What you both decide here about length, tone and pictures goes into `decisions.md` and holds for the rest.

## 5. Write the rest

Every chapter in the same style. If writers do it, they get the finished chapters to read, the plan of their topic, the words the course uses for its things, and the boundaries to neighbouring topics, so that no two of them write the same card. Each writer gets a file and a range of numbers of its own.

Within a chapter: idea, formula, trap. No term appears before the card that introduces it, and still no card depends on another. Add a few cards that show one pattern in two places of the course, because exams like to ask across chapters.

Pictures as in the `visuals` skill, all in one style.

## 6. Check in separate passes

Run the passes in `passes.md`, each for itself: blind, facts, coverage, knife, order, look. Whoever looks for everything at once overlooks most of it. Passes that do not wait for each other, such as blind, facts and coverage, can run side by side. Correct before a pass that builds on them: knife, order and look judge the corrected cards.

Expect a lot in the first round: a first draft is too large and has more mistakes than it seems. Then run a second round over all cards, and from then on only over new and changed ones, until a round finds nothing serious. At the end, read the whole deck once yourself from start to finish.

## 7. Into Anki

Follow "From the files into Anki" in `big-decks.md`: preview, numbers, approval, backup, `deck_apply`, comparison. If the user said to add everything without seeing it, skip the approval but not the checks. If older cards on the course exist, say which ones the new deck replaces, and ask whether to suspend or delete them. Never do that on your own.

## 8. Hand over

Report briefly:

- how many cards there are per priority, and what the deck deliberately leaves out,
- how many new cards a day are needed until the exam, with a week to spare, and that this number goes into the options of the deck in Anki under "New cards/day". The plugin leaves deck options alone. If time is short, offer to suspend the `prio-C` cards, which `organize_notes` does in one call with `query`,
- which kinds of tasks have to be practised on paper, since cards train recall and not carrying out,
- the errors you found in the course material,
- where the files are, and that changes go there.
