Deck 'Uni::OS', 3 files in {{input.path}}: 42 cards.
No errors.
Compared with Anki: 1 changed in the files, 1 changed on both sides, 40 the same.

Changed in the files, deck_apply updates them and their review history stays:
01-02 Back: "**Only one thread owns a lock at a time.** The second one is blocked until the owner releases it."

Changed on both sides since the last deck_apply. Nothing happens to these until the user has chosen: show them both versions and pass the number in use_file or use_anki.
01-05 Back
  in Anki, changed by the user: "**A semaphore counts permits.** I always forget: wait takes one, signal gives one back."
  in the file: "**A semaphore counts free permits.** `wait` takes one and blocks at zero, `signal` gives one back."

Tell the user these numbers and what changes. When they agree, call deck_apply.
For the user, all cards on one page: /Users/sam/Pictures/Anki MCP/previews/deck-Uni-OS.html
