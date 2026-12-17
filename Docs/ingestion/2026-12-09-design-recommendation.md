# Design recommendation: match facts first, then write once

For the owner and Sai. This answers the question the 2026-12-08 handover left open. I read the engine
code, the three test runs and the open pull request myself. No code was changed and no money was spent.

## Outcome

**Change the design.** Match the facts about each place across all the books first. Then group them
into stories and write each story once. Stop writing stories and then repairing them.

**This alone will not pass the finish line.** Most wrong sentences come from the writing step and its
checker, and both designs keep those. They need their own fixes (part 3 below), whichever design we pick.

## Evidence

### 1. Repeats: the matching mostly works; the repair after it does not

I traced each of the 14 repeats in run 3 back to the matching model's answer.

| Why the fact is heard twice | Count | Examples |
|---|---|---|
| The match was found ("partly"), but the story was rewritten and still says the shared part | 6 | Isis; the 1870 founding; part of the Smithsonian; Frick's mansion; the 2020 renovation; Austrian and German art |
| The match was found ("same"), but the fact was kept anyway because it carried a praise word | 2 | Leutze ("rousingly enjoyable"); Leonard Cohen ("blockbuster") |
| The matching model missed it | 2 | Klimt's Woman in Gold; the early critics |
| Both stories come from the same book | 4 | three at the Guggenheim; one about Museum Mile |

So 8 of the 14 were matched correctly. They still repeat because the story was already written. The
engine has to cut the shared part out of a finished story, and that step leaks.

The cause is simple. Two books cut the same fact into different sizes. One book says "a temple to
Isis". The other says "a temple to Isis from about 15 B.C." Each fix so far has added a new way to repair
a written story: merging, "updated", "conflict", "partly", retelling, setting aside. Repeats fell slowly,
from 22 to 17 to 14. They did not fall to zero.

**It will get worse with five books.** These two chapters give one pair of books to reconcile. Five books
give ten pairs at a place like the Met. Each pair can leave its own leaks.

If the facts are matched before anything is written, the "partly" case becomes easy. We keep the fuller
fact ("Isis, about 15 B.C.") with both books as sources and drop the shorter one. Then the code makes sure
each fact goes into exactly one story at its place. The 4 repeats inside one book are caught the same way.
A repeat can then only come from a match the model misses. In run 3 that was 2 of 14.

### 2. Wrong matches: the redesign fixes one of four

Run 3 had 4 wrong matches out of 8:

- **"Masterpiece" dropped.** The fact was folded in after the story was written, and the praise word never
  reached the story. If we write after matching, this cannot happen.
- **700 against 1,700 paintings.** These probably count different things. This needs a rule in either
  design: a number replaces another only when both clearly count the same thing. Otherwise both are kept
  as separate facts.
- **28 against 30 minutes for one film.** This needs a rounding rule in either design: say "about half an
  hour" instead of sending it to a person.
- **"Landmark" folded into "a sculpture".** This is a plain matching mistake. It can happen in either
  design.

### 3. Wrong sentences come from the writing step, in either design

The 16 wrong sentences are the writer's mistakes, and the sentence checker passed them. Here are three
examples:

- The fact says Gracie Mansion "served as the country residence ... in 1799". The story says "built in
  1799". The checker's own instructions name this exact mistake, and it still passed.
- The fact lists the Louvre, Prado, Uffizi and British Museum. The story says "the Louvre, which belongs
  to Paris".
- "Beneath the glass" is not in any fact.

**The copying check pushes the writer into garbled sentences.** 16 of the 64 stories were sent back to be
written again because a phrase matched the book word for word. Those 16 stories hold 9 of the 16 wrong
sentences, including all 4 garbled ones. "The Louvre, which belongs to Paris" is the writer working around
a copy flag on "the Louvre in Paris, the Prado in Madrid". The check lets names through, but not the small
words between them, so a plain list of places counts as copying.

Three of the 16 come from the "Frick Madison" place name. That is Sai's open decision.

Only 2 of the 16 are in stories touched by the after-the-fact repair. So the redesign does not fix wrong
sentences by itself.

### 4. Results vary a lot because the sample is small

| | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Wrong matches | 3 of 5 | 1 of 6 | 4 of 8 |
| Review pile, projected | 704 | 83 | 124 (from just 3 items) |
| Repeats | 22 | 17 | 14 |

With 5 to 8 matches per run, one mistake moves the rate by 15 points. A single run that passes could
pass by luck. The current design makes this worse. Its result depends on which book runs first, and each
model answer is followed by more model steps that repair the story. Matching first is the same whatever
the book order, and each place has one matching step.

## The smallest redesign likely to pass

**What stays as it is:** pulling facts out of each book, checking each fact against its book, finding the
place, writing, the sentence checker, the final file check, and the story format the tour engine reads.
Stories already mix facts from two books today, so the format allows it.

**What changes:**

1. Run each book only up to its checked facts. The job runner can already stop after a step.
2. For each place, one new step sees every checked fact from every book. It sorts them into groups, one
   group per real fact. For each group it keeps the fullest wording, lists every book as a source, and
   keeps every praise word on its source. The current value rules carry over: a changing number takes the
   newest value, and a fixed fact that disagrees goes to a person. The new rounding rule and the
   "same count" rule are added here.
3. Group each place's facts into stories once. The code refuses any fact that lands in two stories.
4. Write and check each story once.

**What it removes:** the step that matches a finished story against earlier ones, with its "partly",
"covered" and story-level answers; retelling a story without the shared part; rewriting older stories
after a fold; the rules for stories set aside by a merge; and story name clashes. That is most of the
merge step in `run.py` and a large part of `merge.py`. It also saves the money spent on rewriting.

**What it risks:**

- **Big places.** The Met may have 150 to 250 facts across five books, all in one call. If that is too
  many, we would have to split the place by topic, and some cross-topic repeats could come back.
- **Strong stories hollowed out.** Removing duplicates can leave a good story too short. The rule must keep
  a shared fact in the stronger story. The engine already joins short stories.
- **A later sixth book** means sorting that place again and rewriting its stories, not just adding to
  them.
- **It is a rebuild of a part Sai approved.** It needs Sai's agreement.

## The writing fixes both designs need

1. **Let plain lists through the copying check.** A list of names with "in", "and" and "the" between them
   should not count as copying. This is the owner's copying rule, so it is the owner's call.
2. **Add a whole-story check on the stronger model.** It reads the finished story against its facts and
   names any sentence that says more than they do, reads badly, or tells a past or temporary thing as
   current. A story that fails gets one rewrite. If it fails again, it is set aside. The independent
   scan that found the 16 worked this way.
3. **Prove fix 2 cheaply before building anything.** Run the whole-story check over the 64 stories already
   written in run 3. It should catch most of the 16 without flagging many good sentences. This costs a few
   dollars, under a cap the owner sets.
4. **Sai decides on "Frick Madison".**

## Decisions needed

1. **Owner and Sai:** agree to match first and write once, instead of a fourth round of repairs.
2. **Owner:** allow plain lists of names through the copying check.
3. **Owner:** approve the small paid test of the whole-story check on run 3's stories.
4. **Sai:** the "Frick Madison" name.

I also suggest a larger next test. Use the Upper East Side chapter from **all five books**, not two. Five
books at the Met is the real stress test for repeats. It also gives enough matches that one run's result
means something.
