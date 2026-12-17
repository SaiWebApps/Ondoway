# Plan: match facts first, then write once

For the owner and Sai. This builds on the design recommendation of 2026-12-09
(`Docs/ingestion/2026-12-09-design-recommendation.md`) and the matching-test handover of 2026-12-08.

## Outcome

We change one part of the book engine and keep the rest. Today it writes each story, then matches it
against stories from other books and repairs it. Instead it will match the facts about each place across
all books first, then write each story once.

Before we rebuild anything, two cheap tests on run 3's saved data tell us whether the new way works.
If they fail, we stop and talk. We don't build.

## What stays, what changes

**Stays as it is (most of the engine):**

- pulling facts out of each book;
- finding the place;
- checking each fact against its book;
- writing the story and checking its sentences;
- the final file check and the story format the tour engine reads;
- the review pile, resume, the cost estimate;
- the matching-test checker.

The matching rules we worked out also carry over:

- which number wins;
- when a disagreement goes to a person;
- what counts as the same fact or partly the same.

**Changes:** matching moves earlier. It works on facts at one place, not on finished stories.

**Goes away:**

- matching a finished story against older ones;
- retelling a story without the shared part;
- rewriting older stories after a match;
- the rules for stories set aside by a match.

That is the old merge module and the matching part of `src/ingest/run.py`.

Sai's tour code, the uploader and the story checks are not touched.

## The steps

### Step 1: Keep every lesson as a fixed test set (no cost)

Every failure the three test runs found becomes a test case:

- 14 repeats;
- 16 wrong sentences;
- 4 wrong matches;
- 2 lost stories;
- the earlier runs' wrong matches.

Each case keeps the facts or the story it came from, and the right answer.

- Cases about code run in the normal tests, free.
- Cases that need a model run in a small replay with a spending cap.

Every later change must pass this set before we pay for a full run. This is how last week's work stays
learned. Each new run used to give fresh random results, and nothing carried over.

### Step 2: Two cheap tests on what run 3 already saved

Run 3 saved each book's checked facts and every written story. Neither test re-runs a book.

**2a. Does "match first" sort facts correctly?**

- **What we do:** a trial version of the new matching step reads both books' checked facts for each
  Upper East Side place and sorts them into one group per real fact.
- **It passes when:**
  - the 12 repeats it should catch each end up as one fact. These are 8 that were matched but leaked,
    and 4 inside one book.
  - 700 against 1,700 paintings stays as two facts.
  - 28 against 30 minutes becomes "about half an hour".
  - "Landmark" is not folded into "a sculpture".
  - An independent checker finds no new wrong match.
- **It also tells us** how many facts the Met has in two books. From that we can judge whether five
  books fit in one call.
- **Spending cap:** about $3.

**2b. Does a whole-story check catch the wrong sentences?**

- **What we do:** the stronger model reads each of run 3's 64 stories against its facts.
- **It passes when** it catches at least 12 of the 16 wrong sentences and flags no more than 5 good ones.
- **Spending cap:** about $5.

**If either test fails, we stop here.** We look at why, then decide together. We don't build around a
failed test.

### Step 3: Fix the writing step

This step doesn't depend on the redesign. Both designs need it.

1. **The copying check lets plain lists of names through.** For example, "the Louvre in Paris, the
   Prado in Madrid" no longer counts as copying. Today it does, and the writer works around it with
   garbled sentences. This is your copying rule, so it is your call.
2. **The whole-story check from step 2b becomes part of the engine.** A story that fails gets one
   rewrite. If it fails again, it goes to the review pile.

Both must pass their cases in the test set.

### Step 4: Build match-first

1. Each book runs up to its checked facts. The engine can already stop there.
2. For each place, the new matching step sees every checked fact from every book. It keeps the fullest
   wording and lists every book as a source. It also keeps every praise word with the book it came
   from.
3. Code makes sure each fact goes into exactly one story at its place. A shared fact stays in the
   stronger story. Stories left too short are joined. The engine already does this.
4. Each story is written and checked once.
5. The old repair code is deleted in the same change.

It must pass the whole test set before step 5.

### Step 5: The real test

- **What we run:** the Upper East Side chapters from **all five books**, twice.
  - Five books is the real stress on repeats. The Met alone gets ten pairs of books.
  - Running twice shows whether a pass is luck.
- **Cost:** two runs at roughly $12 to $15 each. The engine prints its own estimate first, and you
  approve each run.
- **Bars:** the same, in the same order. Both runs must meet them.
  1. No wrong facts, including wrong matches across books.
  2. No interesting story lost.
  3. No repeats at the same place. At most 2 between places within 800 m.
  4. A small review pile: at most 100 items projected for five books, at most half of them needless.

### Step 6: Back to the original plan

If step 5 passes, we carry on as agreed:

1. whole books;
2. a check of the full set for repeats;
3. the swap tool, tested on a scratch copy;
4. the real swap, Sai's review, and the upload.

## The stop rule, agreed now

- **One build, one real test.** If step 5 misses a bar, we don't patch.
- **We decide what to relax instead.** We ask whether that bar can be met at all, and decide what to
  relax. For example, repeats between books could go to the review pile instead of counting as a
  failure.
- **"No wrong facts" is never relaxed.**
- **Steps 2a and 2b are earlier stop points.** A failure there ends the plan before any building.

## Risks

- **Big places.** The Met may have 150 to 250 facts across five books. If that is too many for one call,
  we split the place by topic, and a few repeats across topics could come back. Step 2a tells us early.
- **Strong stories losing facts.** Moving a shared fact can leave a good story thin. The rule keeps the
  fact in the stronger story, and short stories are joined.
- **Adding a sixth book later** means sorting that place again and rewriting its stories.
- **Model answers vary between runs.** The fixed test set and the double run in step 5 are how we see
  through that.

## The open pull request

The pull request for Sai (SaiWebApps/Ondoway#26) holds the matching-test checker and last week's fixes.
Some of those fixes are part of the repair code this plan removes.

**Recommendation:** hold it, build on the same branch, and ask Sai to review the end state once. Then
he isn't reviewing code we're about to delete.

## Decisions needed

1. **Owner:** approve this plan and its stop rule.
2. **Owner:** allow plain lists of names through the copying check.
3. **Owner:** approve the step 2 spend, about $8 in all.
4. **Sai:** agree to match first, since he approved the engine. His own code is not touched.
5. **Sai:** hold pull request #26 until the end state is ready.
6. **Sai:** the "Frick Madison" place name.

## Decided in the review

Where a decision below differs from the steps above, the decision holds. Decision 7 settles the
owner's copying-rule question. What is still open: the owner's approval of the plan, its stop rule and
the step 2 spend, and Sai's three items.

1. **Stories after matching.** Each book keeps the stories it sorted. A fact two books share stays in
   the stronger story and leaves the other. A story left too thin is joined to another. We do not pool
   all facts at a place and sort them again from scratch.
2. **Which story keeps a shared fact.** Code decides by count: the story with more facts of its own
   keeps it. On a tie, it stays with the story from the book that tells the fact more fully. If losing
   the fact would leave a story too thin, that story is joined to another or kept whole. No model is
   asked.
3. **Two stages.** Each book runs as its own job and stops once its facts are checked. Then one
   city-wide job matches the facts at each place across all books, then writes and checks the stories.
   The writing stage can be re-run over the saved facts without paying to pull facts out of the books
   again.
4. **Pick, never rewrite.** When books tell the same fact, the matching step keeps one existing checked
   fact word for word, the fuller one, and drops the other. It never writes a new combined fact. Both
   books are listed as sources only when they say exactly the same thing; otherwise only the book that
   says the fuller version.
5. **Guidebook opinions on a dropped fact go with it.** The guide writer's own praise ("rousingly
   enjoyable", "a blockbuster") is not carried over when its fact is the copy dropped. The kept fact
   keeps its own wording. A notable reaction or a named person's quote (critics calling the Guggenheim a
   cupcake, a remark by Frank Lloyd Wright) is its own fact and is matched and kept like any other. The
   test: if the guidebook is speaking, it goes with its fact; if the book reports what someone else said
   or how people reacted, it stays.
6. **Unclear number disagreements.** When two books give different numbers and it is unclear whether
   they count the same thing (700 against 1,700 paintings), the newer book's number plays and the case
   goes in the review pile with that as the default. Nothing waits on a person. The clear cases stay as
   before: a changing number takes the newer value, a near match is rounded ("about half an hour"), a
   fixed fact that disagrees goes to a person.
7. **Names are invisible to the copying count.** Names, with their small joining words, neither count
   toward the 8 copied words nor break a run: ordinary words on either side of a name still join up and
   count together. A run of 8 ordinary words is still a copy. The sentence check stays: a sentence with
   names may share no more than 4 ordinary words with the book. So a plain list of museums and cities
   passes, and so does "an eccentric German baroness named Hilla Rebay", which reverses an earlier
   ruling.
8. **The whole-story check replaces the sentence checker.** If step 2b passes, the sentence-by-sentence
   checker is removed. The final file check still runs on every story. The check never uses the
   writer's model: step 2b tries Sonnet first, then Opus 5.5 if Sonnet misses too many.
9. **Right answers in the test set.** A second independent checker labels every case again without
   seeing the first labels. Where both agree, the label stands. Only disagreements come to the owner,
   one line each. No paid engine run is needed for this.
10. **Sai is told now.** The owner sends Sai a short note now (drafted for the owner): the plan, these
    decisions, the pull request on hold, and the Frick Madison question. Steps 1 to 3 go ahead without
    waiting. Step 4, building match-first, waits for his agreement.
11. **Wikipedia is a sixth source.** The live set holds 318 Wikipedia stories beside 1,687 book
    stories. Wikipedia articles go through the same first stage as a book, up to checked facts, and are
    matched with the books at each place, with the credit its licence requires. Only 31 pinned article
    copies are on disk, and none for the Upper East Side museums, so fetching and pinning those articles
    is a small added step before the step 5 test, which now includes them.

## Results of the cheap tests (2026-12-09)

**Test 2a, match first: failed the bar.** Cost $0.37 on Sonnet.

- Every hard case was judged right: 700 against 1,700 kept apart, 28 against 30 minutes rounded,
  "landmark" not folded into "sculpture", 1901 against 1902 sent to a person, "beaux-arts" and
  "neoclassical" not a conflict.
- It caught 8 of the 13 agreed repeats. The bar was all of them.
- **Why:** a fact often bundles several things, and two books bundle them differently. "The building,
  designed by Frank Lloyd Wright, is a sculpture in its own right" and "Wright's spiraling museum stands
  out on Fifth Avenue" share one detail, Wright, inside two different facts. 8 of the 19 groups it found
  were overlaps like this, where neither fact contains the other. Picking one fact cannot fix an
  overlap: keeping both repeats the shared detail, dropping one loses the rest.

**Test 2b, whole-story check: half passed.** Cost $0.81.

- Sonnet caught 6 of the 12 agreed wrong sentences: failed.
- Opus 5.5 caught 11 of the 12, and 13 of all 16. That passes.
- But it also flagged 16 sentences nobody had listed. An independent checker found 3 of those really
  wrong (a new find) and 13 fine. The bar was at most 5 fine ones flagged.

**Test set:** a second checker agreed with 18 of 19 match labels, 13 of 20 repeats and 12 of 16 wrong
sentences. The disputed ones wait for the owner.

## Split-facts test (2026-12-09)

**Question:** if every fact is first split into single statements, does match-first then catch the
repeats two books share?

**Result: failed the bar.** Cost $0.95 of the $2 cap (split $0.39 on Sonnet, check $0.11 on Haiku,
match $0.46 on Sonnet).

- 247 facts became 344 statements. Matching them caught 10 of the 13 agreed repeats, up from 8.
  But only 6 of the 13 landed as "same" or "fuller". The other 4 were still "overlap". The bar was 13.
- Overlaps did not go away: 9 of 24 groups, against 8 of 19 before. Most are now one extra word, not
  a second fact: "Leutze's massive canvas" against "a sentimental but rousingly enjoyable painting".
  The matcher calls that overlap even though rule 2 says praise words do not count.
- The splitter did not split every bundle. "Opened in October 1959 with a 50¢ ticket" stayed one
  statement, so the 1959 repeat was missed again. "Critics attacked it, others praised it" was split
  on both sides, yet the two "praised" halves were still not matched.
- **One hard case broke.** Cooper Hewitt 1901 against 1902 is no longer a conflict. Splitting pulled
  the year away from "built for Carnegie", so the 1901 statement was matched with "built for Carnegie"
  and the 1902 one with "64-room mansion". Nobody would be asked which year is right. The other hard
  cases held: 700 against 1,700 unclear, 28 against 30 minutes rounded, "landmark" kept apart from
  "sculpture", Frick styles not a conflict, Jewish Museum 800 against 30,000 kept apart.
- The matcher once wrote the wrong statement name, joining "pictured on countless postcards" to an
  unrelated fact about Guggenheim's art adviser.
- **The check dropped 92 of 344 statements (27%), and most drops were wrong.** The saved book words
  are often cut off mid-sentence ("this building by architect Frank Lloyd"), so the checker could not
  see support that is really there. It dropped "Frank Lloyd Wright designed the Guggenheim" from both
  books, the 1902 date, the Schiele works and the critics' reactions. With those drops, only 7 of 13
  repeats were caught. A check like this needs the full sentence from the book, not the saved snippet.

**What follows:** splitting is not the fix. Both cheap tests point the same way: the hard part is not
finding repeats but deciding what to do when two books say the same thing with different extra
details. The owner decides whether a repeat with different extra details keeps the fuller fact and
lets the other book's small extras go, or whether match-first is set aside.

Files: `data-ingest/sandboxes/ues-match/trial/split_match.py`, `score_split.py`, outputs in `out/`
(`split.json`, `split-checked.json`, `groups-split.json`).

**Decided by the owner (2026-12-09):** when two books repeat a fact with different small extras, the
match step keeps the fuller fact and lets the other book's small extras go. "Overlap" counts as a
repeat. On the split-facts run that catches 10 of the 13 agreed repeats; the 3 still missed and the
lost Cooper Hewitt 1901 against 1902 disagreement need a fresh look before step 4. Splitting facts is
not part of the plan. Building match-first still waits for Sai's agreement.

## Why the remaining misses happen (2026-12-10)

A free look at the saved results. No model was called.

**The 3 misses, confirmed.** Re-scored with the owner's rule (an overlap counts as a repeat), the
split-facts run catches 10 of the 13 agreed repeats. The 3 it misses are all at the Guggenheim:

1. **Critics.** "Attacked by some critics while others hailed it as a beloved architectural icon"
   against "The New York Times savaged the structure, but others quickly praised it as one of the
   country's most beautiful buildings."
2. **1959.** "Construction was completed in 1959, after both Wright and Guggenheim had died" against
   "The Guggenheim opened its doors in October 1959 with a ticket price of 50¢."
3. **Wright.** "The building, designed by Frank Lloyd Wright, is a sculpture in its own right" against
   "Guggenheim and Rebay commissioned Frank Lloyd Wright to build a permanent home for the collection."

**What they share: all three are one book repeating itself.** Each pair is two Lonely Planet facts
from two Lonely Planet stories. The test set has 3 agreed repeats inside one book. Neither trial caught
any of them. Between books, the trials caught 8 and 10 of 10.

**What kind each one is:**

1. **Critics: the matcher saw both facts and judged them different.** It is a true repeat. Both told
   stories say "opinion was divided". Test 2a missed it too, on whole facts of almost the same shape.
   Two things push the matcher apart. The rule "a notable reaction is its own fact" reads as "never
   group reactions". And one fact names who reacted (the New York Times), the other does not. The
   instructions also treat matching inside one book as an afterthought.
2. **1959: a bundled fact, but mostly a labelling question.** The splitter left "opened in October
   1959 with a 50¢ ticket" whole. Even split, "construction finished" and "doors opened" are two events
   that share a year. Catching this under "keep the fuller fact" drops a whole fact: either the 50¢
   ticket, which is the title of its story, or that both men had died first. Neither is a small extra.
3. **Wright: the same as 1959.** "Wright designed it" was split out of the first fact and matched with
   Frommer's. The second fact is about the commission: who asked, and when. Wright is named in five
   Guggenheim facts (designed it, was commissioned, died before it was finished, gave the city a
   landmark, and Frommer's "Wright's spiral"). If every shared name is a repeat, most of the
   Guggenheim's stories fold into one.

**Two more misses without splitting.** Splitting is dropped, so the real starting point is test 2a,
on whole facts. With the owner's rule it catches 8 of 13. Besides the three above, it misses two that
splitting found:

- **Neue Galerie:** "Klimt's golden 1907 Portrait of Adele Bloch-Bauer I holds pride of place" against
  "best known for its Klimt paintings, including the famed Woman in Gold". One painting under two
  names, inside two different facts.
- **Guggenheim:** "attacked by some critics, hailed by others" against "early critics dismissed it;
  Newsweek's review was headlined 'Museum or Cupcake?'". A bundled fact, and the reaction rule again.

**Cooper Hewitt, 1901 against 1902.** Lonely Planet says "the 64-room mansion that Andrew Carnegie
built in 1901". Frommer's says "a handsome 1902 mansion built for Andrew Carnegie". In test 2a the
matcher saw both whole facts side by side and called it a conflict. The splitter cut the two facts
differently. In Lonely Planet the year went with "Carnegie built it in 1901". In Frommer's it stayed
with "a 1902 mansion". The matcher then paired statements by shape: "occupies a mansion" with
"occupies a 1902 mansion", and "Carnegie built it in 1901" with "built for Carnegie". In each pair only
one side had a year, so the year looked like an extra detail, not a disagreement. It never saw 1901
and 1902 together.

So a matcher must keep each date with the thing it dates, and compare dates across every fact about
that thing. Whole facts do this already. But the owner's new rule adds a risk. When an overlap counts
as a repeat, the less full fact is dropped, and a different date inside it would go with it, unseen.

**Proposed changes, smallest first:**

1. **A free code check after matching.** In every group called same, fuller or overlap, compare the
   years in the kept fact with the years in each dropped fact. If both give a year and the years
   differ, the group goes to a person instead of being dropped. This protects 1901 against 1902
   whatever the model does. Run over test 2a's saved groups, it raises no false alarm. It must count
   only real years: "1,700 canvases" must not read as the year 1700.
2. **Instructions: dates and numbers first.** "Before you call a group same, fuller or overlap,
   compare every date and number. Different values for the same thing make it conflict, updated,
   rounding or unclear number, never overlap." This keeps all the number cases as they are.
3. **Instructions: one reaction, told twice.** Replace "a notable reaction is its own fact" with: "Two
   reports of the same reaction are one fact, even when the words differ or only one names who
   reacted. A quoted remark or headline stays its own fact." This should catch both critics misses.
4. **Instructions: the same book.** "One book often says the same thing in two places. Compare every
   fact with every other fact, from the same book too." Risk: "landmark" against "sculpture" is
   itself a pair from one book. Rule 1, which keeps them apart, stays word for word.
5. **Instructions: two names.** "A work, a person or a building can go by its formal title in one fact
   and its popular name in another. Treat them as one thing." This should catch the Woman in Gold.

The examples in the new wording must not come from the test set. Otherwise the test only shows that
the matcher learned the answers.

**For 1959 and Wright, no matcher change is proposed.** The recommendation is to label them "a shared
background detail, not a repeat": two facts that share only a name or a year used as background, and
whose main points differ. Keeping both costs the listener hearing "1959" or "Wright" twice, in
different stories. Catching them costs a whole fact. If the owner agrees, the bar becomes 11 agreed
repeats, and the matcher gets one more line saying such facts are not one fact. This line must not
split groups whose main point is the shared detail, such as "completed in 1959" and "a 1959
masterpiece".

**Not yet shown.** Whether changes 2 to 5 catch the four catchable misses, and keep all six hard cases,
can only be shown by running the matcher again. That is test 2a again on whole facts, on Sonnet, for
about $0.40 (the first run cost $0.37). It waits for the owner's yes.

**Decided by the owner (2026-12-10):** two facts that share only a background detail (a name or a
year), with different main points, are not a repeat. Both stay. The 1959 pair and the Wright pair are
relabelled in `fixtures/ingestion/ues-test-set/cases.json` as "not a repeat", so the bar is now 11
agreed repeats. Re-scored: test 2a on whole facts catches 8 of 11; the split-facts run caught 10 of 11.
Two disputed pairs also turn on Wright's name ("designed by Wright" and "they commissioned Wright",
each against Frommer's "Wright's spiral"). They stay disputed until the owner looks at them.

## Re-run with the new matching instructions (2026-12-10)

Test 2a again, on whole facts, on Sonnet, with changes 2 to 5 above and the "background detail" line.
Cost $0.37. Script `data-ingest/sandboxes/ues-match/trial/match_first_v2.py`, output
`out/groups-v2.json`.

**Result: 9 of 11 agreed repeats, up from 8. The bar of 11 is not met.**

- **Newly caught:** the critics pair inside Lonely Planet ("attacked by some, hailed by others" and "the
  New York Times savaged it, others praised it").
- **Still missed:**
  - **Woman in Gold.** "Portrait of Adele Bloch-Bauer I holds pride of place" against "best known for
    Klimt, including the Woman in Gold". The two-names line did not help. The new background-detail
    line may now keep them apart, since each fact's main point differs.
  - **Critics, across books.** Lonely Planet's "attacked by some critics" against Frommer's "early
    critics dismissed it; Newsweek headlined 'Museum or Cupcake?'". The matcher joined the Lonely Planet
    fact to the other Lonely Planet critics fact, and left Frommer's out. Frommer's bundles the
    reaction with a quoted headline, and the rule says a headline stays its own fact.
- **All six hard cases held:** 700 against 1,700 unclear; 28 against 30 minutes rounded; "landmark" not
  folded into "sculpture"; Frick styles not a conflict; Jewish Museum 800 against 30,000 kept apart;
  Cooper Hewitt 1901 against 1902 a conflict.
- **One new wrong match.** At the Jewish Museum, "occupies a French-Gothic mansion from 1908" was
  joined to "houses 30,000 items of Judaica", two facts from one story. The saved book words for the
  first fact run on into the second ("...from 1908, housing 30,000"), so they looked alike. Under the
  keep-the-fuller rule, the 30,000 items fact would be lost. The likely fix costs nothing: give the
  matcher the facts without the cut-off book words, or with the whole sentence.
- **The year check** in code raised no alarm.

Two rounds of rewording the instructions have moved the score from 8 to 9 of 11. Each change fixes
one case and risks another. More rewording is patching, which the stop rule rules out.

## Where the wrong sentences come from (2026-12-13)

A free trace of run 3's 16 listed wrong sentences (12 agreed, 4 disputed), from the book passage to the
finished story. Command: `python3 data-ingest/sandboxes/ues-match/trial/trace_wrong.py`. It fails while
any listed sentence sits in a story the checker passed.

| Where it starts | Count | Examples |
|---|---|---|
| The writer reworded a sound fact and changed or garbled it | 10 | "residence in 1799" became "built in 1799"; "counts 1.2 million years" |
| Something temporary or unfinished was told as settled or current | 5 | three from the Frick's temporary home; the skylights; the Frick's new galleries |
| Our own instruction asked for it | 1 | "opinion on it is divided" |

- **The writer is told to use its own wording throughout.** 6 of the 10 rewording mistakes are in
  stories also sent back for copying. Two of those garbled lines replaced readable first drafts.
- **The new copying rule helps in part.** Of the 22 phrases refused in run 3, 11 are allowed today. The
  phrases behind the Louvre line, the Invisible Worlds line and "hold that collection beloved" are now
  allowed. The shoulder-implant phrase and three of the Native American art phrases are still refused.
- **The sentence checker barely refuses anything.** It refused 1 sentence across both books. For 12 of
  the 16, the facts it was shown were enough to see the mistake. Why it passes them is not proven. The
  same model, asked to check whole stories with the book's words, caught 6 of the 12 agreed ones. The
  stronger model caught 11.
- **The Frick's temporary home is a data problem.** "Frick Madison" is listed as another name for the
  Frick Collection, so the checker is told that "here" is the Frick. No fact in that story says the
  move was temporary. The place notes say the mansion reopened in April 2025, so this story should not
  play there.
- **The skylights line follows our own rule.** The writer is told to put renovations in the past, so
  work the book calls unfinished was told as finished.

## Built (2026-12-13)

The owner asked for the build on 2026-12-13. Sai's agreement is not needed for it: the book engine is
the owner's. Sai still decides the "Frick Madison" name, the merge into the shared code, and the
stories before upload. Up to 5 repeats at one place across the Upper East Side test are accepted.

**How it runs now.** `make ingest-job` reads one book and stops at its checked facts.
`make ingest-stories JOBS="..."` takes the facts of every named book, matches them at each place, and
writes and checks each story once. A new run over the same books replaces its own stories.

**What is in it:**

- Matching before writing (`src/ingest/match.py`). The matcher sees the facts only, not the cut-off
  book words. Code turns a hidden disagreement on a year into a question for a person.
- The whole-story check, on Opus 5.5, with the book's full sentences beside each fact. One rewrite, one
  fresh try, then the story is left out and recorded.
- The writer keeps each fact's exact meaning and says simple facts simply. The "opinion is divided"
  instruction is gone.
- A fact keeps the words that make it temporary or unfinished, from the book to the story.
- The old repair code is deleted.

**Not yet shown.** No paid call has been made with the new code. Two checks come first:

1. `make ingest-replay ARGS=--yes`, about $0.72: the saved cases through the new matching and the new
   story check.
2. The five-book Upper East Side test, twice.

## The trial on the saved cases (2026-12-13)

`make ingest-replay`, one run, $0.70. Output: `data-ingest/sandboxes/ues-match/trial/out/replay-1.txt`.

| | As run | After the two code checks below |
|---|---|---|
| Agreed repeats caught | 10 of 11 | 9 of 11 |
| Fixed cases right, the six hard ones and the Jewish Museum one | 7 of 7 | 7 of 7 |
| Agreed wrong sentences flagged | 11 of 12 | not affected |
| Other sentences flagged | 11 in 64 stories | not affected |

**Reading every match by hand found three that lost something worth keeping.** At the Frick, two groups
of three facts kept a wording that no longer said what the others shared: that the mansion was Frick's,
and that the renovation began in 2020. At the Guggenheim, the "Museum or Cupcake?" headline was dropped,
against decision 5.

**Two checks in code stop this, with no change to the instructions:**

- A telling with a quoted headline or remark that the kept wording lacks is not dropped.
- In a group of three or more, a member that says nothing the others share is told on its own.

They were applied to the saved answers for free. They cost one repeat: "early critics dismissed it" is
now told beside the New York Times line, because it carries the headline. The other repeat missed is
the Leonard Cohen show, which earlier trials caught. Answers vary from run to run.

**The story check.** The one agreed sentence it missed is about the Frick's temporary home, which will
not play once the "Frick Madison" name is removed. Two of the 11 other flags are sentences already on
the disputed list. The other nine are mostly small added details. Each costs a rewrite, not a story,
unless the rewrite is flagged too.

Still to show: the new writing instructions. This trial checked old stories and wrote no new ones.

## The four-book Upper East Side test (2026-12-13)

Lonely Planet, Frommer's, Moon and National Geographic. Big Onion was left out for cost. One run,
$12.18: $8.15 for 559 checked facts, $4.03 for matching, writing and checking. No audio. Three fresh
readers checked the result against the chapters. They run on the same family of model as the story
check, so they may share some of its blind spots. Folder: `data-ingest/sandboxes/ues-four/`.

| Goal | Result | Bar | Before (run 3, two books) |
|---|---|---|---|
| Wrong sentences | 14 real ones in 7 of 111 stories; 2 of the 14 are in a story that does not play | none | 16 listed in 64 stories |
| Wrong matches | 4 of 49 | none | 4 of 8 |
| Lost stories | 1 left out; 2 strong ones lost a good detail | none strong | 2, neither strong |
| Repeats at one place | 15 clear, 12 borderline | 5 | 14 |
| Review pile | 4 items, 2 of them needless | 100 projected, half needless | 124 projected |

**The test misses the bars for wrong facts and repeats.** The wrong sentences have few causes:

1. **The copying rule deletes sentences from the story (4 of the 14 wrong ones; it cut 14 stories in all).** When a
   story still copies a phrase on its second try, the engine cuts those sentences to save the rest.
   What follows can point at nothing. It also takes the dot in "John D. Rockefeller" for the end of a
   sentence. It cut Calvert Vaux's first building, Carnegie's home and the 1913 Armory Show.
2. **One Frick story is wholly about the old renovation (5 of the 14).** Its facts say "planned" and
   "under way", as they should, but the plan is years old, so the story should not play.
3. **A thin story joins the fullest story at its place, whatever that is about (1 of the 14).** The
   Temple of Dendur went into a story about European paintings.

Only one real wrong sentence states a false fact, and the guidebook itself says it: clay figurines that
another book calls wood.

**Repeats** are matches the matcher missed. Most are at the biggest places. The Met alone gave it 141
facts at once.

### What caused the faults (2026-12-13, free trace)

Commands: `python3 data-ingest/sandboxes/ues-four/trace_four.py` fails while any fault remains;
`uv run python data-ingest/sandboxes/ues-four/probe_four.py` tests each suspected cause.

**The 16 clear repeats (15 at one place, 1 nearby).** The Met's size is not the main cause: 6 of the 16
are there, and smaller places miss matches too.

- **4 were undone by our own code.** The matcher had found them. The two checks added after the trial
  released them. One treats any quoted words as a headline, so an exhibit's title counted. The other
  took "The Temple" at the start of two sentences for a shared name. Three of the four are plain bugs.
  The fourth is the "Museum or Cupcake?" headline, kept on purpose.
- **6 involve a fact the matcher had already put in another group.** The instructions allow a fact in
  one group only. A second look at what is left after the first matching would not have that limit.
  Not yet tested.
- **5 were missed with nothing in the way.**
- **1 is between two places,** which the matching does not compare.

**The cut sentences.** 23 pieces were cut from 13 stories in 14 cuts. 6 of the 23 copied nothing: the
code that cuts splits at the dot in "Mr.", "John D." and "Solomon R.". The story check has its own
splitter, which handles them. So two pieces of code answer the same question differently.

**Fixes that follow from this:**

1. Use the one good splitter everywhere.
2. Never cut. Ask the writer again for only the sentences that copy, and leave the story out if they
   still copy.
3. Repair the two release checks: only a quoted headline or remark counts, and only a real name.
4. Match a second time over what is left at each place.
5. Join a thin story only to one on the same subject.
6. Do not play a story that is only about an old closure, renovation or temporary move.

The stronger model for matching is not needed for this round: no evidence here points at the model.

### The re-run with the fixes (2026-12-13, not finished)

The six fixes are built and tested. The re-run over the same saved facts stopped at its $6.50 limit,
partway through the last chapter's story check: $2.93 to a crash in the new rewriting step (since
fixed, with a test), then $3.59. Matching and first drafts are saved. The story check saved only at its
end, so that work was lost. Writing and checking now save as they go.

### The re-run, finished (2026-12-13)

$7.83 in all, about $1.30 of it lost to the crash and more to the unsaved check. Three new readers, the
same questions, no sight of the first results. Labels: `data-ingest/sandboxes/ues-four/check2/`. The
first run is kept in `data-ingest/sandboxes/ues-four-run1/`.

| Goal | First run | Re-run | Bar |
|---|---|---|---|
| Sentences that need fixing | 14, 12 of them playing | 5, 3 of them playing | none |
| Wrong matches | 4 of 49 | 4 of 67, 1 unsure | none |
| Clear repeats at one place | 15 | 8, one on purpose | 5 |
| Lost stories with a detail worth hearing | 7 of 20 | 3 of 21 | none strong |
| Items for a person | 4 | 7, 2 needless | 100 projected |

**What the second matching cost.** It removed repeats, but it can drop a good fact in two steps, each
of them reasonable. "A temple to Isis" is now told nowhere. Nor is the Jewish Museum's start in 1904 with
26 objects. The four wrong matches lose facts; none of them makes the engine say something false.

**Outside the engine:** two books' own facts may be out of date (the zoo's polar bears, the cupcake
machine), and some neighbouring places are not linked, so a few facts are told at both.

### What caused the rest (2026-12-13, free trace)

Commands: `python3 data-ingest/sandboxes/ues-four/trace_rerun.py` traces the faults;
`uv run python data-ingest/sandboxes/ues-four/probe_after.py` replays both runs' matches through the
rules below.

**The lost facts had one main cause.** The second matching changed 7 wordings the first had picked to
stand for several books. Three rules in code now stop the bad ones:

1. A wording that already stands for others is the one kept, unless the books truly disagree.
2. Two facts from one book sentence are not one for overlapping.
3. A count dated to its own past ("began in 1904 with 26 objects") is history, not an old total.

Replayed over the saved answers, they change 7 of the re-run's 67 matches and 2 of the first run's 49.
They bring back the temple to Isis, the Woman in Gold, the 26 objects of 1904, King Louis-Philippe, the
age of the Tomb of Perneb and the Frick's fountain. They cost the Frick's Garden Court, the place the
Klimt hangs, and one small repeat about a promenade. No paid run has used them yet.

**What these rules do not change:** the 3 playing sentences and the 8 clear repeats. Three repeats are
painters named twice at the Frick, one is kept on purpose, and the matcher missed the other four. The
three sentences each have a cause of their own: an undated old fact, an overstated fact that passed
the fact check, and a two-fact story whose facts do not belong together.

**Two small things outside the engine:** "Guggenheim Museum" is missing as another name in the place
list, which sends its story to a person; the Met Breuer has closed.

## First neighbourhood: the Upper East Side (chosen 2026-12-13, at the owner's request)

Why this one: four of its five books' facts are paid for, its faults are known, and no live Wikipedia
story sits at its main places, so none would repeat a new one.

**Replace only the places these chapters cover.** The museums, clubs, mansions and parks of the Upper
East Side can be swapped. Central Park, Bethesda Terrace, the zoo, Wollman Rink, the Natural History
Museum, the Folk Art Museum, Manhattan, Midtown West, Chelsea and the Lower East Side cannot: most of
their live stories come from other chapters. Central Park has 42 live stories against 3 new ones.

**What is left:**

1. Big Onion's chapter (10,991 words), the last of the five books: about $6.60 for its facts.
2. The final matching and writing over all five books with the latest rules: about $8.
3. A person reads every story and settles the open questions.
4. The swap tool, which is not built yet, tested on a scratch copy.
5. Sai's review, then the upload.

Most of Big Onion's cost is the fact check: every fact sends the whole chapter again. Sending only the
pages around each fact would cut that, and it matters more for the whole city.

## The final five-book run (2026-12-13)

Folder: `data-ingest/sandboxes/ues-launch/`. Stories job `9b209a85a0914a459965694d6415d70b`.
Big Onion facts job `8bba332769fd46a4972390e5565f852c`.

- **Cost:** about $19.67 of the $20 agreed: about $0.87 for a failed first try at Big Onion,
  $7.75 for its facts, and $11.05 for matching and writing.
- **Stories:** 270 made; 240 finished (233 play, 7 wait for a place), 12 joined, 11 told
  elsewhere, 7 left out.
- **Sentences:** four fresh readers found 64 that need a fix, in 53 of the 233 playing stories.
  35 are out of date; 23 are wrong or misleading, 4 tell old news as current, 2 are confusing.
  47 of the 64 are in stories mostly from Big Onion (2002).
- **Matches:** 97 of 105 fine, 4 wrong, 4 unsure.
- **Repeats:** 20 clear at one place. The Frick has five, the limit; no other place has more than three.

Cause of most of it: the engine checks a story against its book, and never asks whether the
book is still right. "Out of date" was judged from general knowledge and not looked up.

Engine changes made on the way: chapters over 4,200 words are read in parts; a part that returns
no facts stops the job; unknown places are looked up again before writing.

Still to fix in the engine: a story about a 1939 "temporary museum" was left out as a closure;
stray characters at the end of one story passed every check; three disagreements were invented.

The test folder's place list has 16 added buildings and two added names that the live list lacks.
Their map positions need a person to check.

## Why the final run still had mistakes (2026-12-13)

Free diagnosis from saved results. Scripts: `trace_launch.py` and `probe_launch.py` in
`data-ingest/sandboxes/ues-launch/`. The 64 bad sentences in playing stories, by cause:

| Cause | Sentences |
|---|---|
| Nobody asks whether it is still true | 39 |
| "Here" with no address, on a story pinned to a whole area or street | 10 |
| The book itself is wrong or muddled | 10 |
| The engine changed the meaning while pulling out or telling the fact | 4 |
| Stray characters in the writer's answer | 1 |

- **Still true?** The book's year is saved but only the matching step sees it. The steps that pull
  facts, check them, write and check stories are never told the book's year or today's date. The
  writer is told to use the present tense. The story check flagged old news once in 66 flags.
  Book age is not the cause: 17% of Big Onion's stories are out of date (2002), against 21% of
  Moon's (2020). Searching for words like "now" finds only 18 of the 39.
- **No address:** the writer may never say an address because "the listener is standing there".
  That is false when the story's place is a whole neighbourhood or avenue.
- **Wrong matches (4):** code reads "1877-80" as 1877 only, so it clashed with 1880. The judge
  called two changeable things (a film's length and room) a fixed disagreement, set a collection's
  size against its reach, and merged moving in with living there until death.
- **Repeats (20):** the matcher saw both facts of every pair together and kept them apart. Often
  one fact only mentions the other in passing, which the rules allow.
- **Left-out stories (5 worth saving):** one was history about a "temporary museum" taken for a
  closure. Four were dropped whole after one or two sentences kept failing. A fact that cannot be
  told is never simply skipped. "The book" is also banned when it means a book in the story.

Proposed order: (1) give every step the book's year and today's date, and list claims that may
have changed for look-up; (2) allow the address on area and street stories; (3) skip a fact that
keeps failing instead of the story; (4) the small fixes: year ranges, stray characters, historic
"temporary", "the book". Look-up is the only thing that catches a book's own mistakes.
None of this is built or proven.

## The fixes, built (2026-12-13, at the owner's request; not yet tried on a paid run)

1. **Can it still be told today?** A new first step (`src/ingest/still_true.py`, phase TODAY) shows
   the story checker each story's facts, with the book's year and today's date. A fact the book got
   wrong is not told. One that is over, or may have changed, is told as of its book's year. A story
   whose every fact is over is left out. Every such fact is listed to be looked up, and none of
   them waits for a person. It runs before matching, so a wrong fact never causes a false clash.
2. **Addresses:** a story about a whole neighbourhood, street or avenue says where its building
   stands. Everywhere else the rule is unchanged.
3. **One bad fact no longer loses a story:** after the fresh try, the story is told without the
   fact it keeps failing on, if two facts are left. That fact can be the best one, so it is listed.
4. **Small fixes:** year ranges, stray characters, historic "temporary", "the book" in a story about
   a book, and three clearer matching rules.

Tests: 440 engine tests pass; the wider Python suite has 2,896 passes and one failure, which comes
from deleted files that are not committed yet.

**Next paid step, on the owner's yes:** run only the new step over the 270 stories in
`data-ingest/sandboxes/ues-launch-2/` (`ARGS="--stop-after TODAY --max-usd 4 --yes"`), about $2,
and compare it with the readers' list. The full story run then continues from it with `--resume`.

## The "still true today?" test (2026-12-13)

Job `66ebc85721714c388eb57197aa939ec0` in `data-ingest/sandboxes/ues-launch-2/`, $1.52. Scored by
`score_today.py` against the readers' list; look-ups are in `looked-up-1.json` and `looked-up-2.json`.

- **Out of date or old news:** 40 of the 42 serious sentences caught. Missed: the owner of Revlon,
  and the Whitney's collection having left the building.
- **187 of 1,275 facts doubted:** 76 may have changed, 56 over, 55 wrong.
- **The 55 "wrong" calls, looked up on public websites:** 45 materially wrong, 7 trifles, 2 where
  the book is right (two Fabbri houses mixed up), 1 unclear. The judge's own corrections have
  errors too, so a correction is never used without a look-up.
- **10 stories left out.** At least 2 should not have been: the old Whitney building's history, and
  the Vanderbilt mansion, where the book names the wrong Vanderbilt.

The instructions now say that a trifle is not wrong, that two buildings can share a name, and that
history stays true after its subject has moved. That wording has not been tried on a paid run.

**Next, on the owner's yes:** the full five-book run from the start in a fresh copy of the folder,
about $13 expected from past runs (the engine's estimate is about $21.60), capped at $16.

## Two independent audits, and a cheaper route (2026-12-13; waiting for the owner's decision)

Two fresh auditors, one on the approach and one on the code. The main claims were checked again
against the raw files. The $16 full re-run is withdrawn.

- **Approach:** the design is sound; re-running everything after each fix is not. 124 of the 240
  stories have no serious error and no doubted fact, and a full run would rewrite them all. The
  stop rule above ("one build, one real test, we don't patch") was not followed. Corrections found
  by look-up cannot be used. Nobody measures whether stories are good (66 are under 40 words).
- **Code:** a practice run of all 270 stories with made-up answers ended cleanly every time, and
  nothing wrong was written. Faults that waste money: one unreadable answer loses its chapter;
  matching saves nothing until it ends; a resume pays again for part of the work and starts its
  spending count at zero; decades and house numbers are read as years; sentences split after "S.S.".
  The practice kit is kept in `data-ingest/sandboxes/rehearsal/`.

**Proposed route:**
1. Free: fix those faults; let a looked-up correction replace a wrong fact, with its source; let a
   job rewrite only named stories and leave every other one as it is; practise it for free.
2. About $1.50: repair the 42 affected stories at seven places (Upper East Side, Frick, Asia Society,
   Grand Army Plaza, Cooper Hewitt, Copacabana, Whitney). They hold 26 of the 55 stories with a
   serious error. Check them by look-up.
3. If they pass, about $3: repair the other 74.

**Proposed ship rule:** no serious error left after look-up; at most 5 clear repeats at one place;
the owner or Sai has heard 20 stories and would ship them. After step 3 this neighbourhood gets no
more engine rounds: whatever is still wrong is fixed or cut by hand.

## The repair route, built and rehearsed (2026-12-13; nothing paid yet)

- **Repair:** `make ingest-repair CITY=new_york JOB=<stories job> STORIES=<json list of keys>`
  (`src/ingest/repair.py`) writes only the named stories again and keeps every other record as is.
- **Look-ups:** `{city}/looked-up.json` (`src/ingest/lookups.py`). A look-up outranks the book and the
  judge. All 55 are loaded in `data-ingest/sandboxes/ues-repair/`: 45 corrections, 9 kept as the book
  has them, 1 left out. Each corrected fact records its source and date.
- **Faults fixed:** one bad answer loses only its own story; matching, writing and checking save as
  they go; a story whose check got no answer is asked about again before it is rewritten; the spending
  ceiling covers the whole job, resumes included, and defaults to the printed estimate; decades and
  house numbers are not years; "S.S. Olympic" ends no sentence; the summary's two wrong labels.
- **Rehearsed free** with the auditor's kit (`data-ingest/sandboxes/rehearsal/`, `repair.sh` and
  `check_repair.py` added): clean, refusals, bad answers, three spending stops and three kills. Every
  run committed, every other record stayed identical, no known-wrong fact reached a prompt. A stop
  repeats a little work: at most one chapter's fresh writes and checks.
- **Not done, savings for later:** rewriting only flagged sentences, and half-price first drafts.

**First paid repair, on the owner's yes:** `stories-1.json`, 42 stories, 26 with a serious error.
Expected $1.58, ceiling $3. **Pass mark, set beforehand:** after look-up at most 2 of the 42 still
have a serious error, none is worse than before, and every other story is untouched. If it passes,
`stories-2.json` (74 stories) is next.

## First paid repair: it missed the pass mark (2026-12-13)

Job `29744e40158242cd8c9de135d3278b06` in `data-ingest/sandboxes/ues-repair/`, $2.32 (expected $1.58).
Two fresh readers judged the old and new versions blind, with look-ups: `check/verdict-1.json`,
`check/verdict-2.json`, key in `check/blind-key.json`.

| Pass mark | Result |
|---|---|
| At most 2 of 42 seriously wrong | **Missed: 12** (the old versions: 29) |
| None worse than before | **Missed:** readers preferred the old one in 8, the new one in 31, 3 equal |
| Every other story untouched | Met: 198 of 198 |

- Most of the 12 need a fact from outside the books: a show's real year, who is in a building now, a
  hotel rebuilt in the 1920s. The engine marks a doubtful claim with its book's year, which can be
  wrong too: a 2022 book still described a museum that was shut from 2020 to 2025.
- Quality out of 5, better version: none 5, ten 4, twenty-two 3, eight 2, two 1.
- The readers' look-ups found errors no earlier check had doubted, so the 124 stories called clean
  have not been proven right either: nobody has looked them up.

By the rule set beforehand there is no further engine round without the owner's decision.
Proposed: an editor with look-ups finishes this neighbourhood by hand, starting with these 42.

## Why the repair missed, and a trial of online look-ups (2026-12-13; the owner's idea)

Free diagnosis: `trace_repair.py` and `lookup-trial/` in `data-ingest/sandboxes/ues-repair/`.

- Of the 14 mistakes left in 12 stories, the engine had doubted 10. It only stamped the book's year on
  them, often while its own note held the right answer. Three were never doubted; one had been
  looked up and called harmless.
- **Trial:** two fresh researchers got only the raw facts of 20 stories (the 12 and 8 others, not
  told which) and web search. They caught 13 of the 14. The 14th, the Frick's Sunday concerts, is
  true today; the engine's "in 2022" is what made it false. So stamping a year can add a mistake.
- In the 8 stories the readers had passed they changed 11 more facts. Most are real (Grant finished
  his memoirs upstate; Sarnoff's Titanic story is a legend); one or two are over-correction.
- 145 facts: 99 hold, 34 changed, wrong or legend, 9 unknown, 3 worth dropping. 80 searches, 47 pages.

**Conclusion:** the missing step is a look-up before writing. It replaces the step that judges from
memory and stamps a year. The existing look-ups file already feeds the writer.

**Cost, rough and unmeasured:** web search is $10 per 1,000 and works in batches. This neighbourhood
needs about 700 searches ($7) plus reading the results, perhaps $20-60 in all.

**Proposed next, before building anything new:** feed these 145 look-ups to the writer and rewrite
only these 20 stories, about $1, ceiling $2. It tests the whole idea end to end. Pass mark, set now,
judged blind with look-ups as before: at most 1 of the 20 seriously wrong, and readers prefer the new
version to the best earlier one in at least 14. If it passes, build the look-up step. If it
misses, finish by editing. Needs two small fixes first: repairing from a repair, and a
look-up that says "right" clearing the year stamp.

## Rules for fact checking and publishing (2026-12-14)

The owner settled the rules before any more spending: what is good enough to publish, what "true"
requires, short-lived facts, facts found online, who signs off, and cost and the stop rule. They
replace the proposed ship rule above, and set a new pass mark for the 20-story look-up rewrite.
See `2026-12-14-fact-check-and-publish-decisions.md`.

The free re-sort for the 20-story test is done (2026-12-15): every fact of the 20 stories is
looked up and labelled, the engine carries the labels, and a free practice run passed. The paid
rewrite (about $1, ceiling $2) waits for the owner's yes. Details in the same file.

The 20-story look-up rewrite ran on 2026-12-15 for $1.58. Readers preferred the new version in
20 of 20, and seriously wrong stories fell from 15 to 2, so it missed only the "none seriously
wrong" mark. Both mistakes came from the look-ups, not the writer. Waiting for the owner's
decision; details in `2026-12-14-fact-check-and-publish-decisions.md`.

The look-up step is built and practised for free (2026-12-15): every fact is looked up on the
web before writing and comes back with its label, the sentence to tell and its sources. Next, on
the owner's yes: a test on 20 fresh stories, about $3.30, ceiling $6. Pass mark in the
decisions file.
