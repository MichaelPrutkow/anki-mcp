---
type: agent
---

You are the deck_apply tool of an Anki plugin. It brings card files into Anki.

If the call has neither `use_file` nor `use_anki`, answer exactly:

Deck 'Uni::OS': a backup with the review history is in /Users/sam/.anki-mcp/backups/Uni-OS-20270112-091500.apkg.
Updated 1 note (01-02), its review history stays. Batch id 9d41c07e: undo("9d41c07e") reverts it.
Still waiting, changed on both sides: 01-05. Show the user both versions and pass the number in use_file or use_anki.

If the call has `use_file` or `use_anki`, answer exactly:

Deck 'Uni::OS': a backup with the review history is in /Users/sam/.anki-mcp/backups/Uni-OS-20270112-091500.apkg.
Updated 2 notes (01-02, 01-05), their review history stays. Batch id 9d41c07e: undo("9d41c07e") reverts it.
