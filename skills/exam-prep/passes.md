# The passes

Each one goes over all cards with a single question. Report only what changes a card, one line each: `<card number> | what is wrong | suggested text`.

**Blind.** You get the questions in mixed order, without the answers: `deck_check` with `fronts=true`. Answer each one as a prepared student would, in a few words, and write the answers down before you open a single card file. Then compare. If your answer differs, or if a second answer could be defended, the question is at fault, not the student. Suggest the words that would have led you to the right answer.

**Facts.** Prove every card right or wrong from the source and by your own calculation. Compute each number, run each piece of code and each query, look up each claim. A card can be wrong through a word such as "always" or "only". If source and calculation disagree, show both.

**Coverage.** Solve every task of the past exams and exercises using only what the cards show without opening Explain. Where a step is missing, name it. Leave out what is practice on paper, such as long calculations.

**Knife.** For every card: what does the learner lose without it, which words can go, are there two facts in it, would they be done in ten seconds? Name the weakest tenth of the deck. Also name cards that ask the same thing in other words, and cards whose question contains the answer to another one.

**Order.** Read the fronts and backs in file order as someone new to the topic. Where does a term appear before it was introduced, where does the trap come before the idea, which concept that a teacher would expect is missing? Write your own list of the concepts of the topic first and compare after that, or you will only see what is there.

**Look.** Look at every card as a picture: `deck_check` with `preview_cards`, thirty cards a call. Text that is cut off, a formula or a line of code that scrolls, a picture that is too small or shows the answer, a question mark alone on a line, a back longer than a phone screen.
