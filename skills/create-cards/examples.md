# Example cards: every kind of card once, from different subjects

The numbers after `id:` belong to decks that are kept in files, as `big-decks.md` describes. Leave them out of an ordinary draft.

## basic | id: 01-01 | tags: why
Front: Binary search needs a sorted array. What goes wrong on an unsorted one?
Back: **It can throw away the half with the target.** One comparison only says something about a whole half if the values are in order.
Explain: Search 5 in `[7, 3, 9, 1, 5]`. The middle value is 9, and 5 is smaller, so the search goes left. But 5 is at the right end.
Why: Without the reason, "must be sorted" is a phrase to recite, and nobody thinks of it when it matters.

## basic | id: 01-02 | tags: trap
Front: "The p-value is 0.03, so there is a 3 % chance that the null hypothesis is true." What is wrong with this?
Back: **It assumes the null hypothesis, it does not rate it.** 0.03 is the chance of data at least this extreme if the null hypothesis holds.
Explain: Test 1,000 ideas of which only 10 are true. About 30 of the 990 wrong ones still reach a p-value of 0.03 or less, so most of these hits are false alarms.
Why: The most common wrong statement about p-values, and it sounds right.

## basic | id: 01-03 | tags: compare
Front: One red blood cell lies in pure water, another in strong salt water. What happens to each?
Back: **Water: it swells and bursts. Salt: it shrinks.** Water moves to the side with more dissolved particles.
Explain: The membrane lets water through but holds back most of the salt. A plant cell in pure water would not burst, because its wall holds.
Why: Asked apart, the two directions get mixed up. Asked together, the rule behind them sticks.

## basic | id: 01-04 | tags: first-step
Front: You integrate $\int x\,e^{x}\,dx$ by parts. Which factor do you differentiate, and why?
Back: **$x$, because it becomes 1.** What is left is $\int e^{x}\,dx$, and that one you know.
Explain: The other way round, the power of $x$ would grow with every step. The result: $$\int x\,e^{x}\,dx = (x-1)\,e^{x} + C$$
Why: The whole integral needs paper. The decision that makes it work does not.

## basic | id: 01-05 | tags: calc
Front: How many addresses does an IPv4 network with the prefix /26 have?
Back: **64.** $32 - 26 = 6$ bits are left for the hosts, and $2^{6} = 64$.
Explain: Two of them are not for devices. The first is the address of the network, the last one reaches all devices at once. So 62 devices fit.
Why: One step in the head with friendly numbers shows that the formula is understood.

## basic | id: 01-06 | tags: trap code
Front: What does the second call return?
```python
def add(x, items=[]):
    items.append(x)
    return items

add(1)
add(2)
```
Back: **`[1, 2]`** The default list is created once, when the function is defined. Both calls share it.
Explain: The usual way out is `items=None` as the default, and a new list inside the function.
Why: Reading code with a trap is faster and closer to real work than a rule about defaults.

## basic | id: 01-07 | tags: diagnose
Front: `ping 8.8.8.8` works, `ping example.com` does not. What is broken?
Back: **Name resolution (DNS).** Packets reach the internet, only the name is not turned into an address.
Gloss: (DNS = Domain Name System)
Why: Goes from the symptom to the cause, the direction that is needed when something is broken.

## basic | id: 01-08 | tags: figure
Front: At which point is $f'(x) = 0$ and $f''(x) < 0$?
![](curve-a.png)
Back: **At Q.** The curve is flat there and bends down, so Q is a local maximum.
Why: Reading the two conditions off a curve shows what they mean.

## basic | id: 01-09 | tags: figure first-step
Front: 2 was just inserted. Which node must become the root, so that this search tree is balanced again?
![](tree-a.png)
Back: **5.** The tree leans to the left twice, so one rotation to the right at 8 is enough.
![](tree-b.png)
Why: Before and after in one glance, instead of a rule for four cases.

## basic | id: 01-10 | tags: concept
Front: Two threads each run `n += 1` once, starting at $n = 0$. Why can the result be 1?
Back: **Both read 0 before either of them writes.** `n += 1` is three steps: read, add, write.
Explain: This is a race condition. With a lock around the line, the second thread waits until the first has written, and then reads 1.
Why: The situation instead of the definition of a race condition.

## cloze | id: 01-11 | tags: formula
Text: Bayes: $P(A \mid B) = \dfrac{ {{c1::P(B \mid A)}} \; P(A) }{ {{c2::P(B)}} }$
Back: $P(A)$ is what you believed before you knew about $B$.
Why: A formula with one missing part is the best use of a gap.

## basic | id: 01-12 | tags: language
Front: Ayer ____ (ir) al cine con Ana. Which form?
Back: **Fui.** One finished event in the past takes the indefinido. *Iba* would describe a habit.
Context: Spanish, first person singular
Why: The form is asked in a sentence that decides between two tenses.

## basic | id: 01-13 | tags: concept
Front: A bietet sein Fahrrad für 100 € an. B antwortet: „Für 80 € nehme ich es.“ Was ist Bs Antwort rechtlich?
Back: **Eine Ablehnung und zugleich ein neuer Antrag.** Wer das Angebot ändert, nimmt es nicht an.
Explain: § 150 Abs. 2 BGB. Ein Vertrag kommt erst zustande, wenn A dem neuen Antrag zustimmt.
Why: Der Fall fragt die Regel ab, ohne sie zu nennen.

## basic | id: 01-14 | tags: concept
Front: An attacker changes the amount of a bank transfer on its way. Which protection goal is broken?
Back: **Integrity.** The data still arrives and may even be secret, but it is no longer correct.
Why: One of three items of a list. Each has a situation that only it fits.

## basic | id: 01-15 | tags: concept
Front: A flood of requests takes a web shop offline for a day. Which protection goal is broken?
Back: **Availability.** Nothing was read or changed, the service just cannot be used.
Why: The second item of the same list.

## basic | id: 01-16 | tags: concept
Front: Someone copies a customer list and leaves it untouched. Which protection goal is broken?
Back: **Confidentiality.** Nothing is missing or changed, but the wrong person can read it.
Why: The third one.

## basic | id: 01-17 | tags: why
Front: The central bank raises interest rates. Why do the prices of old bonds fall?
Back: **New bonds pay more.** An old bond with its low fixed payment only sells at a discount.
Why: Cause and effect in one step, no definition needed.

## basic | id: 01-18 | tags: calc
Front: A test for a disease gave these results. What is its recall?

| | sick | healthy |
|---|---|---|
| positive | 40 | 10 |
| negative | 20 | 930 |
Back: **2/3.** It found 40 of the 60 sick people. The 10 false alarms belong to the precision.
Explain: Precision asks the other way round: how many of the positive ones are really sick? Here 40 of 50.
Why: The two are mixed up all the time. Which numbers belong together is the whole idea.
