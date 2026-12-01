# Story richness — findings, finish line and fixes (2026-11-30)

Branch `corpus-workbench`. Follows `2026-11-23-extractor-tightening-scope.md` (v3, accepted).
Status (2026-11-30): tools, audits, two prompt changes and the paid P2 confirmation are done
and committed. Extractor prompt work has stopped (see the verdict and "Kept because" below).

## What changed our mind

A blind test (pipeline story vs narration straight from the book, 20 places, three judges) had
the book winning (free length: Moon 2/14/14, Big Onion 0/1/29 pipeline/tie/book; length-matched
2/12/16 and 3/6/21). It narrated ONE grouping story per place. The downstream writer
(Sai's place-recipe writer on `origin/main`: the place_recipes and authoring modules, authoring lines 311-375) gets
EVERY beat at a place (cap by tier: 12 at tier 4-5, 4 at tier 3, 1 at tier 1-2, then a
tap-for-more full telling), fuses and reorders them, adds nothing, and keeps each beat's
hedges. So grouping fragmentation (old G1) and telling order (old G2) are the writer's job:
dropped. The old E2 ("stance") example inverted the source ("Washington slept here? ... you
might win the bet" means he was there): dropped. "Beats the book passage" is not a bar - the
book's wording can't ship and both sides were stand-in narrators.

## Finish line for the extractor (20 frozen places, `scripts/ingest_richness_stops.json`)

1. Fact coverage >= 95% (facts in the book-side narration, colour excluded, partials counted).
2. Place purity: claims about another place are not filed at a place.
3. Quotes by a named person kept whole.
4. Waste and cost: v3's accepted figures.

## Audit (four auditors: Sonnet and Fable per book; judge-checked)

- Coverage, facts at the place / including partials: Moon 94-97% / 97%, Big Onion 88-92% /
  95-98%. Met. Real losses: Washington's quote cut in half; Zenger's 1735 trial (c208)
  extracted then refused by P3; a few dropped qualifiers.
- Purity failed: about 18-21% of claims at a place were about another place (Lower East Side
  10/14, Wall Street 32/92, Hanover Sq 6/19 India House, Municipal Bldg 3/7 City Hall).
  Auditor agreement 98% (Moon), 89% (Big Onion).

## Cause of the purity failure: the P2 re-ask

Of the 4 audited units, the 2 re-asked after a one-claim story was refused (Big Onion ch. 1,
Moon ch. 1) misfiled; the 2 not re-asked (Moon ch. 2, 5) were clean. Moon's other re-asked
units (ch. 3, 4, 6, 7) were not audited, so this is a correlation over 4 units. `GROUP_REDO_TEMPLATE` carried only the tie-break,
places and claims - not "one story at one place", the beat types or the two-claim rule.
Offline (Opus stand-ins, graded by `group()`, scored against the audit labels), both re-asked
units:

| | today's re-ask | fixed re-ask (problems + whole first ask) |
|---|---|---|
| misfiled claims left at the wrong place | 7 (India House stays at Hanover) | 1 |
| correctly filed claims moved away | 46 (35 of them one Wall Street block) | 11 |
| claims dropped by grouping | 3 | 0 |

One answer per unit, stand-in model. The fixed re-ask behaves like a first ask (first ask on
today's prompt: 13 moved away, 1 left; 55 of 56 misfiled claims moved). A
prompt rule for "buildings are their own places" was tried and made things worse (35 correct
claims moved away; museum split from the building that houses it): not adopted. 8 of Moon's 9
"dropped claims" were this same re-ask (one-claim stories pruned), not P3.

## Prompt changes (both red-first; undo runs: each test fails with its change reverted)

- `src/ingest/prompts/group.py`: the re-ask is the problems plus the whole first-ask prompt.
  Test: `tests/test_ingest_prompts.py::test_group_redo_prompt_carries_every_rule_of_the_first_ask`.
- `src/ingest/prompts/decompose.py` `_WHOLE_QUOTATION` (E1): keep a named speaker's quotation
  whole in one claim. Offline: whole in 2/2 runs vs 1/2 on one chunk (stand-in model, not significant); the whole
  quote passed the span and copying gates in both runs.
  Test: `test_decompose_keeps_a_named_speakers_quotation_whole_in_every_ask`.

## Not fixed, by choice

- P3 wrongly refuses about 4 of ~800 claims (Zenger, Woolworth gargoyles, prison-ship deaths,
  Dutch land grants). Claim judge is Haiku 4.5 for both looks. A stronger second look is a
  role-table and cost change for ~0.5% of claims: deferred.
- Places with more told stories than their tier's short-telling cap (Goldman Sachs, Hanover
  Sq, Federal Hall at cap 1; Fraunces 5 > 4) play one fragment on arrival. Judge with Sai's
  writer before changing grouping.

## Paid confirmation plan (P2 only)

What runs: the current code (re-ask fix + E1; E1 is P1 and does not run here) on frozen P1
claims. `--stop-after P2` (new; `tests/test_ingest_job_cli.py::test_stop_after_p2_...`) so
no P3 judge spend. Sandboxes are copies of the two jobs with P2/P3 removed:
`data-ingest/sandboxes/p2confirm-bigonion-r1` (Big Onion ch. 1, 363 claims) and
`p2confirm-moon-r1` (all 7 Moon chunks, 677 claims). Whole Moon, not just ch. 1, so the 4
re-asked units never audited (ch. 3, 4, 6, 7) get a before/after too. One run each.

Cost (estimate from measured tokens: 12,274 out for 363 claims, ~34 per claim; Opus 5 at
$5 / $25 per M): first asks ~$1.10, with re-asks at past rates ~$2.00, x1.4 overrun ~$3.
Caps: `--max-usd 1.5` Big Onion, `--max-usd 2.5` Moon. The cap is checked before each call,
so each job can overshoot by one whole call (worst case 64,000 output tokens, about $1.75):
worst case about $7.50 in all, plus any unmetered call (a timeout is billed but never metered).
Moon's P2 is all-or-nothing: P2.json is written after all 7 units, so a timeout or the cap at
unit k loses the spend on units 1 to k-1 (a resume buys them again).

Logs: the copied job logs already hold the old run's events. Baselines: Big Onion 313 lines
(last seq 313), Moon 771 (last seq 771); score only events after the new `resumed` event.
Frozen before launch: `data-ingest/richness/p2confirm/preregistered.json` (56 misfiled and
241 correctly filed claims, both auditors agreeing; sha256 a46862ce57c6f673...) and the scorer
`score_p2.frozen.py` (sha256 cc4b3d18ad19c2d7...).

Scoring ($0 afterwards): re-asks per unit from the job log; placement of the 56 claims both
auditors called other-place and of the claims both called this-place (scorer as offline);
then a whole-unit purity audit (two auditor models) of every unit's stories, old P2 vs new P2.

Decided before the run:
- PASS: at the 20 places, at most 5 of the 56 misfiled claims still at the wrong place;
  at most 15 correctly filed claims moved away; no claim lost to a second-failure prune;
  whole-unit other-place rate on re-asked units under 5%.
- FAIL: misfiling persists on a FIRST ask (no new `stories_refused` attempt 1 for that unit)
  - then the re-ask is not the whole cause. Stop extractor prompt work there and report; no
  further paid iteration.
- INCONCLUSIVE: a misfiling unit was re-asked (the log keeps only the refusal reasons, not the
  first answer, so first ask and re-ask cannot be told apart), or a result sits on a threshold
  (4-5 of 56 still misfiled, 12-15 correct moved away): reported as not distinguishable from
  noise.
- One run is one sample: a FAIL is strong evidence, a PASS is weak.

## Paid confirmation result (2026-11-30, $3.82: Big Onion $1.45, Moon $2.37; no unmetered call seen)

Frozen scorer and lists matched their hashes (arms renamed only). At the 20 places: misfiled
claims still at the wrong place 56 -> 7; correctly filed claims moved away 0 -> 9; the 3
comparisons stayed. "Moved" is not "now right": 48 new place names await review and the 43
Big Onion moves were not placement-audited. Big Onion c364/c365 are missing in both runs (not in
P1; not a prune).

Re-asks this run: Big Onion (one-claim factoids) and Moon ch. 2, 3, 7. Moon ch. 1 - re-asked and
misfiled last time - got a clean first ask; its changed placements were judged right (19 of 20
both auditors agreeing). Placement audit of the 59 Moon claims whose place changed (two
auditors, 53 agreed): new right 30, old right 23 - 22 of those in ch. 3, re-asked in both runs,
where the full-prompt re-ask filed venue claims under Manhattan / Madison Square Park / Union
Square (n=1 per arm). Ch. 7's re-ask still lost 2 stories (no lens) and 2 claims (orphans).
The whole-unit purity audit was not run.

Verdict under the rules above: NOT PASS (7 > 5; claims lost in ch. 7). FAIL by the literal rule
on one claim: moon05 c20 (ABC studios) misfiled on a first ask, as in the old run. Everything
else INCONCLUSIVE (Big Onion was re-asked). Rule consequence: stop extractor prompt work.

Found on the way: re-asks themselves are the unstable step, and some are avoidable - the P2 prompt
never says a story needs a lens, while `gates.py` refuses a story with none (the schema allows an
empty list; `minItems` is outside the structured-output subset the tests pin). Not fixed.

## Kept because

- The P2 re-ask change: at the 20 places, claims at the wrong place fell 56 -> 7 against 0 -> 9
  correct claims moved away, and a re-ask now carries the rules it is asked to obey. Known
  cost: in Moon ch. 3 the full-prompt re-ask moved 22 correctly filed venue claims to
  Manhattan / Madison Sq Park / Union Sq (one sample each way), and ch. 7 still lost 2
  stories and 2 claims. Re-asks stay the unstable step either way.
- E1 (whole quotes) never ran on the production model (the paid run started after P1); the
  only evidence is 2/2 vs 1/2 offline, not significant. Kept because the copying gate already
  exempts a named speaker's quotation, so the sentence can help or do nothing, not refuse more.

## Still owed

1. Craft: run Sai's place-recipe writer on these 20 places (not our narrator).
2. Full `make test` at merge. Committed 2026-11-30 on owner override after an environmental
   `make test` failure (:8000 in use during concurrent dev-data repair; Flutter shard rewrote
   `mobile/pubspec.lock`, 2 goldens off by 0.05%); the pure and db+live tracks never ran.
   Verified instead: all 26 `tests/test_ingest_*.py` files and `make lint`.
3. Optional, owner's call (prompt work is stopped): say in the P2 prompt that a story needs a
   lens, to remove avoidable re-asks.

## Tools (step 1)

`make ingest-offline-render-group / -score-group` (P2 on frozen claims, graded by `group()`),
`make ingest-richness-build / -pair / -tally` (blind pairwise test, balanced X/Y key: judges lean
to slot Y). Outputs only in gitignored `data-ingest/` (book text; public repo).
