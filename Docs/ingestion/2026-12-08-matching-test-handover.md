# Handover: New York re-ingest, Upper East Side matching test

For a fresh session. Read this first; everything it names is on disk or on GitHub.

## The goal

Rebuild New York's stories from five guidebooks with the book engine (`src/ingest/`, on `main`), in a
scratch folder, then swap them in. Before running whole books, we test how well the engine matches the
same fact across books, using only the Upper East Side chapter of each book.

The owner's bars, in priority order:

1. **No wrong facts reach listeners.** This includes wrong cross-book matches.
2. **No interesting story is lost.** A story the checker rates 4 or 5 out of 5 must not lose its best detail.
3. **No repeats.** None at the same place, and at most 2 between places within 800 m of each other.
4. **A small review pile.** At most 100 items projected across all five books, at most half of them needless.

**Finish line, agreed 2026-12-08:** the test is done when one re-run of the two chapters passes all four
bars and a scan of the playing stories finds no wrong sentence. If the repeats bar still fails after the
third run, stop patching and take the design question below.

## Where things stand

- **Branch and pull request:** branch `ingest-match-check`, [pull request #26](https://github.com/SaiWebApps/Ondoway/pull/26),
  awaiting Sai's review. Four commits:
  - the checking tool
  - the six fixes from the first test
  - the two repeat fixes
  - the sentence checker's answer allowance (Sonnet thinks before answering; with the old 400-token
    allowance it once answered nothing)
- **Owner's fix plan:** a Claude doc, https://claude.ai/artifact/QJX8H11hVXSjNRkDVuwJP2. It records the six
  causes, the fixes and the owner's decisions.
- **Sai's open decision:** whether to drop "Frick Madison" from the Frick's other names in the shared place
  list. That list is `data/new_york/poi-raw.json`, which the tour engine reads.
- **Scratch runs:** all under `data-ingest/sandboxes/` (gitignored).
  - `ues-match-run1`: before the fixes.
  - `ues-match-run2`: after the six fixes.
  - `ues-match`: after the repeat fixes, which is the third run. Its Lonely Planet job was resumed from the
    checking step after the allowance fix.
  - Each has a `check/` folder holding the checker's inputs, the labels and `owner-review.md`.
- **The checking tool:** `make ingest-match-build` and `make ingest-match-tally`
  (`scripts/ingest_match_check.py`). The labels come from independent Claude Code checkers, which must never
  be one of the engine's own models.

## Results so far

| Bar | Run 1 | Run 2 (six fixes) | Run 3 (repeat fixes) |
|---|---|---|---|
| Wrong matches | 2 wrong, 1 unsure, of 5 | 1 wrong of 6, harmless | 4 wrong of 8; one a real number risk |
| Good stories lost | 16 not playing; 4 strong ones gone | 1 not playing; 0 strong ones gone | 2 not playing; 0 strong ones gone |
| Repeats at one place | 22 | 17 (14 across books) | 14 heard twice (12 across books) |
| Review pile, projected | 704 (fail) | 83 (pass) | 124 (fail; 3 items, 2 needless) |
| Wrong sentences playing | 5 found by hand | not scanned | 16 in 64 stories |
| Cost, both chapters | $6.67 | $4.81 | $4.94 (incl. $1.60 lost to a bug) |

## Run 3 against the finish line: not met

Run 3 used commit `cc18a9b`. Its evidence is in `data-ingest/sandboxes/ues-match/check/`, including the
new file `wrong-sentences.json`.

- **Wrong sentences are now the biggest problem.** An independent scan of all 64 stories that play found 16
  wrong sentences:
  - **7 say more than the source.** Examples: "built in 1799" where the source says "his country home in
    1799"; "artists working today" includes Mapplethorpe, who is dead; "all lent" where the source says gifts,
    donations and loans; an invented detail, "beneath the glass."
  - **5 tell something temporary as current.** Three of these come from the "Frick Madison" alias: stories
    about the Frick's temporary home play at the mansion and say "here."
  - **4 are garbled.** Examples: "counts 1.2 million years"; "hold that collection beloved."
  - The engine's own sentence checker passed all 16. Its check runs one sentence at a time against the
    claims, and it misses these.
- **Wrong matches:** the checker calls 4 of 8 wrong.
  - **One is a real number risk.** "Some 700 paintings" replaced "more than 1,700." They probably count
    different things, but the matching model called it an update over time.
  - **The other three mute a detail:** a "masterpiece" judgment dropped; a "landmark" line folded into a
    different fact; a film's 28 against 30 minutes marked as disputed.
- **Repeats:** 14 things are heard twice. 12 of them are across books, such as Isis, the 1870 founding,
  Leutze, Klimt and the Smithsonian. The "partly" answer was used 9 times, but repeats remain.
- **Lost stories:** 2 are not playing, both rated 3 of 5. One detail is lost: the Met opening its modern-art
  branch in the Breuer building.
- **Review pile:** 3 items, which projects to 124. This is a small, noisy sample. Two of the items are
  needless:
  - a 1901 against 1902 build date, for a building put up over several years;
  - 28 against 30 minutes for the same film.
- **Runs vary a lot.** Wrong matches went from 1 of 6 in run 2 to 4 of 8 in run 3. The review projection
  went from 83 to 124. Two chapters are a small sample, and the models answer differently each time.

**The agreed rule applies.** The repeats bar still fails after run 3, so stop patching and take the design
question below. Wrong sentences belong in that same look: they come from the step that writes and checks
each story, which a redesign would also touch.

## The causes found, and what was done

1. **A newer book overwrote older facts.** Fixed: the matching model now says "updated" (a change over time)
   or "conflict," and only an update replaces the older fact.
2. **The sentence checker read each sentence alone.** Fixed: it now sees the whole story, runs on Sonnet,
   and refuses changed events and garbled lines.
3. **Copying was built in before writing.** Fixed: the writer is shown the book's own phrases up front, every
   copied phrase is reported at once, and a copying sentence is dropped instead of the whole story.
4. **Repeats inside one book.** Fixed: stories are matched against the same book's earlier stories.
5. **The review pile held settled items.** Fixed: only items that need a person count; a resume clears its
   stale items; a story with too few facts is settled at once; a disputed fact is queued.
6. **Temporary facts played as current.** Fixed: they are told in the past tense.
7. **Repeats across books.** Two fixes, which did not clear the bar:
   - a story set aside for review no longer writes facts the word check found already told;
   - a new "partly" match retells a story without the part another story already tells.

## The design question for the fresh session

Every repeat fix so far patches one design choice. The engine **writes each story first, then reconciles it
afterwards** against what other books already told. That is why there are so many reconcile steps:
- merging,
- "updated" and "conflict,"
- "partly,"
- setting stories aside for review,
- retelling.

Each test round finds the next gap among them.

**The alternative is to reconcile before writing:**
1. gather every fact about a place from all the books;
2. remove duplicates and settle disagreements once;
3. then group the facts into stories and write them.

That would remove whole classes of problems. It is a real redesign of a part Sai approved, so it is a
decision for the owner and Sai together.

**What the fresh session should do:** take an independent, whole look. Read the engine code and the three
runs' evidence, not only this summary. Then recommend one of two things:
- keep the current design, naming exactly what is left; or
- move to reconciling before writing, with the smallest version that would pass the four bars.

## Working rules that matter here

- The owner reads plain words: short sentences, no jargon.
- Never touch Sai's tour code (`src/tour/`), the uploader or the story checks. Stories stay in the format the
  tour engine reads.
- Paid runs go through `make ingest-job` with `--max-usd`, under `caffeinate`. The owner approves each spend.
- Each fix is written test-first, then `make lint` runs. The full `make test` has not been run on the branch
  yet.

## Known limit in shared code

The shared batch reader (`_response_text` in `src/tour/certification_provider.py`) refuses a whole batch round when
any one answer in it has no text. That sinks every story in the round. It is Sai's code and was not
changed. The book engine now avoids triggering it by giving the Sonnet checker enough room to answer.
