# Extractor tightening — scope (stage 01)

Status: v3 LOCKED and ported (owner, 2026-11-24) — `src/ingest/prompts/decompose.py`
(`_TOUR_MATERIAL`, `_NOT_TOUR_MATERIAL`, `_STORY_OVER_INVENTORY`) + the P3 omission check
(`prompts/judge.py` quotes the same constants). Production render is byte-identical to the
offline v3 prompt on all 4 chunks. Paid P1–P3 confirmation RUN 2026-11-24 (results below): waste 30.7% → 6.8%, cost −36%, recall 95.6% raw; C1 and C3 not met. **ACCEPTED by owner 2026-11-25 as is** — no further P1 iteration. Still owed before push/merge: full `make test`. Later: re-port to `onboard-content`'s copy of src/ingest if that branch is kept. Branch: `corpus-workbench` (owner ruling
2026-11-23; `src/ingest` does not exist on `main`). Base: `6c4bfdb` (PR #22 merged).

## Problem — measured, not estimated

The Moon pilot (`data-ingest/sandboxes/pilot-moon/new_york/beats.json`, 344 beats) spends
extraction, claim-judging, narration and narration-judging on content that can never play:

| beat_type | beats | share | ships today? |
|---|---|---|---|
| practicalities | 71 | 21% | no — blocked at upload (`upload_paris._beat_blocked`, ruling 2026-09-13) |
| stop_orientation | 24 | 7% | plays on arrival, but samples include admission prices and shop stock |
| sidebar + transit | 12 | 3% | structural |
| **structural total** | **107** | **31%** | |

Type alone undercounts. Sampled `sensory_observation` (77) and `factoid` (27) beats include
guidebook *listings* — Anthropologie, Top Hat, Made Nice, Match 65 Brasserie, Arlene's
Grocery — shop/restaurant/bar copy no walking tour would narrate. `place_category` cannot
separate them (shops are `other`, like 189 of the 344 beats), so the listing share is
unmeasured; a cheap-model classifier pass at baseline will measure it.

Second defect (from the hardening session): catalog claims ("the museum holds an extensive
collection… a helicopter hangs from the ceiling") — the fact without the story behind it.

## Where the fix lands

- **P1 decompose** (`src/ingest/prompts/decompose.py`) — today told to be exhaustive; has
  no notion of tour-worthiness. Earliest, cheapest place to stop paying for non-tour facts.
- **P3 omission check** (`src/ingest/judge_claims.py`, re-ask via `decompose(omitted=)`) —
  MUST share the same exclusion rule, or it flags every skipped listing as an omission and
  re-asks for it (a loop that costs more than today).
- **P2 group** assigns `beat_type`; unchanged unless D1 keeps practicalities.

## In scope
- **T1** One shared "not tour material" rule (pure logistics; commercial listings with no
  history/architecture/story), used verbatim by P1's prompt and P3's omission check.
- **T2** P1 prefers the story behind a fact (cause, person, change) over inventory; a bare
  catalog line becomes at most a factoid, never the beat's lead claim.
- **T3** Fixed calibration set, run before and after on the SAME code except the change,
  each job `--stop-after P3` (extraction, grouping, claim judging, omission re-ask — every
  criterion is measured there; narration P4–P7 is most of the spend and is skipped):

  | chunk | bytes | why |
  |---|---|---|
  | moon `chunk-01-walk1-dumbo-wallst-chinatown-les` | 23,168 | noisiest: 30/63 structural in pilot |
  | moon `chunk-04-walk4-upper-east-side-central-park` | 20,234 | landmark-heavy: recall guard (5/39) |
  | lonely-planet `chunk-05-union-square-flatiron-gramercy` | 14,373 | listings guidebook: 14/33 |
  | natgeo `chunk-01-lower-manhattan` | 23,878 | story-rich walking book: recall guard |

  Older sandbox outputs (pilot-moon, step2c/d, jobB-*) predate the copying fixes, so they
  pick the chunks but are NOT the baseline.

## Out of scope
P4–P7 changes, cross-book dedup, the `onboard-content` port (re-port after this lands),
any full-book or full-city run, a visitor-info channel for practicalities (see D1).

## Acceptance criteria (all on the T3 set)
- **C1** Structural + listing beats ≤ 5% of output (baseline measured first).
- **C2** Story recall ≥ 95%: every non-structural, non-listing claim from the baseline run
  has a matching claim after; misses listed by name for owner review (refusal can be the
  regression — a lost story is worse than a kept listing).
- **C3** Catalog-shaped lead claims halved, OR a blind A/B by a judge model that did not
  author either side prefers "after".
- **C4** Total pipeline cost per chunk ≤ baseline.
- **C5** No new copying or grounding violations; `make lint` clean; touched tests green.

## Cost
Correction: the earlier "$0.50" counted P1 only. The full Moon pilot spent $17.52 for 7
chunks (~$2.50/chunk, all stages; actual/projected 0.16). P1–P3 per chunk projects ~$2.25
on the runner's conservative table; actual expected well under that. Baseline (4 chunks,
P1–P3) and each revision run are priced by the runner's own $0 estimate (`make ingest-job`
without `--yes`) before any owner go; ceiling `--max-usd 10` per run.

## Offline baseline (2026-11-23, $0 API)
Production P1 prompt answered by Opus subagents (`scripts/ingest_offline.py`, answers in
gitignored `data-ingest/offline/baseline/`), graded by the pipeline's own gates, labeled by
Sonnet subagents (judge ≠ author). Claim-level, P1 only — directional, not the paid proof.

| chunk | kept | tour | listing | practicality | orientation | non-tour | catalog |
|---|---|---|---|---|---|---|---|
| moon chunk-01 (Dumbo/Chinatown) | 271 | 114 | 133 | 22 | 2 | 57% | 50 |
| moon chunk-04 (UES/Central Park) | 252 | 139 | 65 | 16 | 32 | 44% | 35 |
| LP chunk-05 (Union Sq/Flatiron) | 254 | 150 | 47 | 27 | 30 | 40% | 18 |
| natgeo chunk-01 (Lower Manhattan) | 348 | 246 | 66 | 23 | 13 | 29% | 53 |
| **total** | **1,125** | **649** | **311** | **88** | **58** | **42%** | **156** |

Correction: `stop_orientation` is SPATIAL and kept (ruling 2026-09-13: where you stand/face,
played on arrival), so orientation is not waste. Waste = listing + practicality = 399/1,125 = **35%**.

Findings: listings, not practicalities, are the bulk of the waste (28% of claims vs 8%);
C1's bar counts listing + practicality only;
even the "control" chunks are 29–44% non-tour, so no chunk is a clean recall guard — C2
must be read per tour claim, not per chunk. A third noise class seen in samples: context-free
background facts ("Frank Munsey was a publisher"); tracked, not yet in the rubric. 9 LP claims
dropped by the leak gate; none elsewhere.

## Offline v1 (2026-11-23, $0 API)
Production prompt + two paragraphs (tour-material rule, story over inventory); template in
gitignored `data-ingest/offline/v1/template.txt`. Waste = listing + practicality.

| chunk | claims | waste | catalog | recall (raw) | recall (excl. baseline catalog) |
|---|---|---|---|---|---|
| moon chunk-01 | 271 → 112 | 57% → 9% | 50 → 2 | 89% | 91% (9 lost) |
| moon chunk-04 | 252 → 125 | 32% → 5% | 35 → 17 | 89% | 94% (6 lost) |
| LP chunk-05 | 254 → 110 | 29% → 0% | 18 → 5 | 88% | 89% (15 lost) |
| natgeo chunk-01 | 348 → 199 | 25% → 0% | 53 → 17 | 82% | 92% (14 lost) |
| **total** | **1,125 → 546** | **35% → 3.5%** | **156 → 41** | | **92% (44 lost of 554)** |

C1 met (3.5% ≤ 5%), C3 met (catalog −74%), C2 NOT met (92% < 95%). Losses: (a) life of
public squares/parks (buskers, skaters on the Mall, lunch crowds) — the venue-ambience ban
leaked onto public places; (b) a few core facts (Ellis Island "12 million processed
1892–1954", Trinity's neo-Gothic arches, "Central Park, every New Yorker's backyard").
Caveat: recall compares two independent runs, so run-to-run variance is inside the 8% —
a second production-prompt run is needed as the noise floor before judging v2.

## Offline v2 + noise floor (2026-11-23, $0 API)
v2 = v1 plus: keep what a place means to the city, the life of public spaces, every date /
number / scale; event schedules are logistics; the venue rule covers commercial businesses
only. Noise run = the unchanged production prompt run a second time (`data-ingest/offline/
baseline2/`). Recall excludes baseline-catalog claims; "prompt-caused" = lost by v2 but not
by the noise run.

| chunk | noise run kept | v2 kept | v2 waste | prompt-caused losses |
|---|---|---|---|---|
| moon chunk-01 | 100% | 89.5% | 10% | 11 |
| moon chunk-04 | 100% | 100% | 10% | 0 |
| LP chunk-05 | 99.3% | 95.9% | 3% | 5 |
| natgeo chunk-01 | 95.3% | 91.1% | 1% | 11 |
| **total** | **98.2%** | **93.9%** | **5.1%** (noise run 34%) | **27 of 554 → 95.1%** |

Catalog claims 156 → 51 (−67%). C1 borderline (5.1% vs ≤5%), C2 met only once noise is
netted out (95.1%), C3 met. v1's "core" NatGeo losses (Trinity's arches, Ellis 1915) were
run variance: the production prompt lost them too. Remaining prompt-caused losses: Chinatown
food culture tied to restaurants (dim sum, noodles, the name Usagi), a venue story with a
date (Marc Jacobs on Bleecker since 2001 — a miss of D2), Ellis Island exhibit features,
"one of the historic parts" framing. Judges vary in strictness (some self-reported lenient
matching), so ±1–2 points is the honest precision here.

## Offline v3 (2026-11-23, $0 API) — candidate to lock
v3 = v2 plus: a venue story with a date (opened, founded, replaced, changed its street) is
kept; what a dish, food or custom is and where it comes from is culture, kept even inside
restaurant copy (owner ruling D3, 2026-11-23). Template `data-ingest/offline/v3/template.txt`.

| | v2 | v3 |
|---|---|---|
| stories kept, raw | 93.9% | 94.0% |
| stories kept, prompt-caused only | 95.1% | **95.5%** |
| waste (listing + practicality) | 5.1% | 7.8%* |
| catalog claims (baseline 156) | 51 | 56 |

*v3's measured waste is inflated by the labeling rubric lagging D3: samples scored "listing"
include food culture ("Spätzle is a classic dish of Austria"), dated venue stories ("Frankie
Shop stands where Pixiemarket was"), and neighbourhood character ("trendy bars draw young
people to the Lower East Side"). The rubric must be updated to D2/D3 before the paid run.
Marc Jacobs on Bleecker (2001) is now kept; dim sum is back.

Precision limit: the same rules gave Moon chunk-04 100% in v2 and 95.3% in v3 — per-chunk
run variance is about ±5 points, so v2 vs v3 is a tie within noise. Offline iteration has
reached what it can resolve; the paid P1–P3 run on the real model is the next measurement.

## Owner rulings (2026-11-23)
- **D1 Practicalities: stop extracting them.** Already blocked from the graph, so every one
  is pure spend; poi-raw carries the planner's numbers (`visit_seconds_inside`, `queue_*`).
  Reverses the 2026-09-13 holding-pen ruling. The `practicalities` beat_type and the upload
  block stay, so legacy data still validates and a stray one still cannot ship.
- **D2 Listings bar: exclude a shop/restaurant/bar unless the passage gives it history,
  architecture or a story** (Katz's stays; Anthropologie goes).
- **D3 Food culture: keep** what a dish/food/custom is and where it comes from, even when
  the passage mentions it inside restaurant copy (2026-11-23).

## Paid P1–P3 confirmation (2026-11-24, $14.31 actual)
Same 4 chunks, `--stop-after P3`, real pipeline models. Before = `6c4bfdb` (old prompt, run from a
throwaway worktree, since removed); after = `c898a91` (this change: P1 rules AND the P3 omission
check, so the numbers measure both). Kept = claims P3 judged entailed. Labeled by Sonnet with the
rubric updated to D2/D3 (food culture, dated venue history, public-space life = tour); both sides
labeled with the same rubric. Outputs in gitignored `data-ingest/offline/paid/`.

| | before | after |
|---|---|---|
| kept claims | 737 | 474 |
| tour claims | 442 | 395 |
| listing / practicality | 168 / 58 | 23 / 9 |
| **waste (C1, claims)** | **30.7%** | **6.8%** |
| stories (beats) | 211 | 156 |
| waste stories (practicalities type, or majority listing/practicality claims) | 73 (34.6%) | 13 (8.3%) |
| practicalities beats | 40 | 5 |
| catalog claims (C3) | 87 | 52 (−40%) |
| **cost, 4 chunks (C4)** | **$8.74** | **$5.57 (−36%)** |
| P3 refused at attempt 1 / dropped | 44 / 18 (of 737) | 28 / 12 (of 474) |

Per chunk, after-waste: Moon chunk-01 12.4%, Moon chunk-04 7.5%, LP 7.9%, NatGeo 0.7%.

**C2 recall: 372 / 389 = 95.6%** of before tour claims (catalog excluded) are carried by an after
claim, by per-chunk Sonnet matchers. Caveats: (1) no second before run, so run-to-run variance
(offline floor ≈2%) is inside the losses; (2) an audit of 24 sampled matches found 1 false match
(Nighthawks/Flatiron), so the true figure is likely a point or two lower. Lost, by name (17):
- Real losses against the rulings: Oyster Stout brewed with oysters (D3 food culture), Opening
  Ceremony selling since 2002 (D2 dated venue history), Lower East Side draws young creatives to
  its shops and restaurants ×2 (public-space life), Statue of Liberty crown's 354 steps, Little
  Italy as a centre for new arrivals, Einstein's Ellis Island record (Swiss, Berlin), Union Square
  as a "Noah's Ark" of New York, Flatiron towering over its district.
- Thin or logistics-like: Lower Manhattan densely packed and diverse; the statue holds a torch;
  WTC visit is moving; Bleecker "ahead of the style curve"; Chinatown food cheap and exotic; Hester
  Street Fair draws crowds; Union Square crowds overwhelming; Christmas market in late November.

Verdict against the criteria: C4 met; C5 not worse (refusal rate 6.0% → 5.9%, no leak drops);
C2 at the bar but not proven above it; **C1 not met** (6.8% vs ≤ 5%; Moon chunk-01 carries most
of it); **C3 not met** (−40% vs halved; blind A/B not run). **Owner decision 2026-11-25: accepted as is.** The D2/D3 misses above are known and not being chased.
