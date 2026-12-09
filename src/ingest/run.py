"""The job runner: one source through P0 intake → P7 commit.

Docs/ingestion/rebuild-spec.md §3 (the phase table), §5 (the front door),
§1 D12/D13 and CONTEXT.md pin the shapes below. The phases themselves are
the slice 3-6 modules (`decompose`, `group`, `judge_claims`, `narrate`,
`judge_narration`, `merge`); this module only sequences them, persists
each phase's output to the job before the next starts, and assembles
what those modules deliberately left to the runner.

`run_job(job_id, store, client)`:

- P0 intake — a book source is a chunk dir with a manifest (D12): every
  chunk the manifest names becomes one `Unit` carrying the job's as_of and
  rights basis; the manifest's `publisher` (every one has it) feeds the
  leak gate through `narrate.publishers_from_manifest`. A url source is
  refused here with a clear reason: no pinned-revision reader exists yet.
  The city's files are read here (`city_files.load`) so an unreadable one
  stops the job before any call. Before P1
  the cost estimate — `P1_PLAN`…`P6_PLAN` over the unit texts, a
  projection; `cap_bound_usd` bounds every planned call, but not the
  re-narrations ADR-0005's hold defaults add (one P4, and P5, per held
  story) — is the job's first
  event; it arms the mock and the live
  client refuses to run without it.
- P1 decompose, P2 group per unit.
- P3 judge claims per story, then the unit's omission check; an
  omission finding re-asks P1 ONCE for that unit (`decompose(...,
  omitted=, existing=)`) for the omitted facts ONLY, whose new claims
  are grouped and judged on their own and appended to the first pass
  (owner ruling A, slice 10) — with no second omission check. Exactly
  one re-ask per phase per item: the phases enforce their own budgets;
  the runner never adds a retry.
- P4 narrate, P5 judge narration per story, `publishers=` passed. A
  narration held at P4, or still held after P5, gets one more try
  (ADR-0005); one still held after that is left out: never merged,
  written only as its own beat flagged held, which the export skips.
- P6 merge per story against the engine's own stories already at its
  place (the city's other stories carry no fact list to merge into):
  none there → the story is new without a merge call
  (logged `merge_skipped`); a held outcome → a D13 queue item, nothing
  applied, and after the reruns its ADR-0005 default: written as its own
  beat, re-narrated, or left out, recorded on the item; otherwise
  `merge.apply`, then P4/P5 run again for every id in
  `MergeOutcome.rerun` before P7 (every beat a claim folded into counts as
  changed). A `new` story's record is assembled here:
  `beat_id = city/slug(place)/story_slug`, the story's enrichment fields,
  P5's narration, its duration and review. When some of its claims folded
  into existing beats, the record holds only the unmatched ones and is
  narrated again (P4/P5); left below its arc minimum it is a merge queue
  item instead, and with nothing left it writes no beat (`merge_absorbed`). A story at a new place
  (`story.new_poi`) and a narration P5 held both become queue items too.
- P7 checks the engine's records with its own validator against the chunks
  root (the chunk dir's parent), then `city_files.commit` writes each unheld
  story into the city's story file in the format every other tool reads
  (the story checker runs there too) and the full records beside it;
  nothing reaches disk otherwise, and the book log records the chunk.

A `UnitHeld` from any phase drops that unit (or that story) with the
phase's own `unit_held`/`beat_held` event as the log line; every other
exception ends the job in `error` with its message, the phases that
landed still on the job so `run_job` can be called again to resume.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.ingest import city_files, judge_claims, judge_narration, llm, merge, model, narrate
from src.ingest.decompose import P1_MAX_TOKENS, P1_PLAN, ClaimDraft, UnitHeld, decompose
from src.ingest.group import P2_MAX_TOKENS, P2_PLAN, Enrichment, Story, group
from src.ingest.jobs import PHASES, IngestJob, IngestJobStore
from src.ingest.judge_claims import (
    OMISSIONS_PLAN,
    P3_MAX_TOKENS,
    P3_OMISSIONS_MAX_TOKENS,
    P3_PLAN,
    P3_RESTATE_MAX_TOKENS,
    JudgedClaim,
)
from src.ingest.judge_narration import P5_MAX_TOKENS, P5_PLAN, JudgedNarration
from src.ingest.merge import P6_MAX_TOKENS, P6_PLAN
from src.ingest.narrate import P4_MAX_TOKENS, P4_PLAN, BeatHeld, NarrationDraft
from src.ingest.unit import Unit, load_unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = REPO_ROOT / "data"

#: Validator codes P7 holds per beat instead of refusing the whole file
#: (owner ruling 2026-09-21, after job B lost nine folds to three beats).
HOLDABLE_AT_COMMIT: tuple[str, ...] = ("ARC_TOO_FEW_CLAIMS", "NARRATION_LIFT")

#: Every phase's plan with the FAN-OUT its rows are priced by (the phase
#: modules document it: P3 per claim, P4/P6 per story, P5 per sentence,
#: P1/P2/omissions per unit). Slice 9's judge caught the runner pricing
#: every row as one call per unit, which made the printed figure a floor.
PLAN_ROWS: tuple[tuple[llm.PhaseCall, str], ...] = (
    *((row, "unit") for row in P1_PLAN),
    *((row, "unit") for row in P2_PLAN),
    *((row, "claims") for row in P3_PLAN),
    *((row, "unit") for row in OMISSIONS_PLAN),
    *((row, "stories") for row in P4_PLAN),
    *((row, "sentences") for row in P5_PLAN),
    *((row, "stories") for row in P6_PLAN),
)

#: The flat plan, for callers that only need the rows.
PLAN: tuple[llm.PhaseCall, ...] = tuple(row for row, _kind in PLAN_ROWS)

#: The max_tokens each plan row's call actually asks for, aligned with
#: PLAN/PLAN_ROWS by index. A row prices its EXPECTED output (what a run
#: is projected to produce); the cap is the headroom the call reserves
#: for thinking plus the answer, and it is what bounds spend.
CAPS: tuple[int, ...] = (
    *(P1_MAX_TOKENS for _row in P1_PLAN),
    *(P2_MAX_TOKENS for _row in P2_PLAN),
    P3_MAX_TOKENS,
    P3_RESTATE_MAX_TOKENS,
    P3_MAX_TOKENS,
    P3_MAX_TOKENS,
    *(P3_OMISSIONS_MAX_TOKENS for _row in OMISSIONS_PLAN),
    *(P4_MAX_TOKENS for _row in P4_PLAN),
    P5_MAX_TOKENS,
    P4_MAX_TOKENS,
    P5_MAX_TOKENS,
    *(P6_MAX_TOKENS for _row in P6_PLAN),
)

#: How often each plan row's call actually fires, aligned with PLAN:
#: first asks always; re-ask rows at the rate MEASURED on the first real
#: job (2026-09-12, LP Upper East Side): the omission re-ask and the P2
#: redo fired on the one unit (1.0); 9 of ~100 claims were refused once
#: (0.09, restate + re-judge); 5 of 71 narration sentences (0.07, revise +
#: re-judge); no narration failed its gate (P4 redo 0.0); the P6 re-ask
#: is a stated projection (0.1) until a merge runs.
REASK_RATES: tuple[float, ...] = (
    1.0, 1.0,  # P1 first ask, omission re-ask
    1.0, 1.0,  # P2 group, redo
    1.0, 0.09, 0.09, 0.09,  # P3 judge, restate, re-judge, second look (job B saw 0.20)
    1.0,  # omissions
    1.0, 0.0,  # P4 narrate, redo
    1.0, 0.07, 0.07,  # P5 judge, revise, re-judge
    1.0, 0.1,  # P6 merge, re-ask
)


#: A job may stop after these phases (`run_job(stop_after=)`): the plan rows
#: each stop runs are the first N of PLAN — P3's stage includes the omission
#: check, and P3's own plan carries the author's restate row.
STOP_AFTER_ROWS: dict[str, int] = {
    # P2 alone over frozen P1 claims: the production-model check of the P2 re-ask fix
    # (Docs/ingestion/2026-11-30-story-richness-plan.md), with no P3 judge spend.
    "P2": len(P1_PLAN) + len(P2_PLAN),
    "P3": len(P1_PLAN) + len(P2_PLAN) + len(P3_PLAN) + len(OMISSIONS_PLAN),
}


def stage_spend(estimate: llm.CostEstimate, stop_after: str) -> dict[str, float]:
    """The projection, first pass, expectation and cap bound of the plan rows
    a job stopping after `stop_after` runs — the same arithmetic as the whole
    job's figures, over its first rows only."""
    n = STOP_AFTER_ROWS[stop_after]
    rows = estimate.rows[:n]
    caps = dict(zip((id(row) for row in rows), CAPS[:n], strict=True))
    return {
        "projected": _price_rows(rows, lambda row: row.output_tokens),
        "first_pass": sum(
            row.usd for row, first in zip(rows, FIRST_PASS[:n], strict=True) if first
        ),
        "expected": sum(row.usd * rate for row, rate in zip(rows, REASK_RATES[:n], strict=True)),
        "cap_bound": _price_rows(rows, lambda row: row.calls * caps[id(row)]),
    }


def expected_usd(estimate: llm.CostEstimate) -> float:
    """What a run is expected to cost: every row at its expected output,
    weighted by how often its call fires (REASK_RATES)."""
    return sum(
        row.usd * rate for row, rate in zip(estimate.rows, REASK_RATES, strict=True)
    )



def _price_rows(rows: Sequence[llm.PhaseCost], output_tokens_of) -> float:
    """Price rows at the estimate's own table and batch discount, with the
    output tokens `output_tokens_of(row)` says."""
    total = 0.0
    for row in rows:
        price_in, price_out = llm.PRICES_USD_PER_MTOK[row.model_id]
        usd = (row.input_tokens / 1_000_000) * price_in
        usd += (output_tokens_of(row) / 1_000_000) * price_out
        if row.batch:
            usd *= llm.BATCH_DISCOUNT
        total += usd
    return total


def projection_usd(estimate: llm.CostEstimate) -> float:
    """What the job is projected to cost: every row at its expected output."""
    return _price_rows(estimate.rows, lambda row: row.output_tokens)


def cap_bound_usd(estimate: llm.CostEstimate) -> float:
    """The true upper limit: every row at the max_tokens its call asks
    for. A run can legitimately bill past the projection; never past this."""
    caps = dict(zip((id(row) for row in estimate.rows), CAPS, strict=True))
    return _price_rows(estimate.rows, lambda row: row.calls * caps[id(row)])

#: The input each plan row's call actually carries, aligned with PLAN_ROWS:
#: only the P1 and P3 prompts embed the passage (`unit`); P2 sees every
#: claim of the unit (`claims_unit`); P4, P5 and P6 see one story's claims
#: (`claims_story`). Measured on slice 9's first real job (2026-09-12): a
#: P3 request carried 6,410 input tokens, a P5 request 418.
INPUT_BASIS: tuple[str, ...] = (
    *("unit" for _row in P1_PLAN),
    *("claims_unit" for _row in P2_PLAN),
    "unit",  # P3 judge
    "unit",  # P3 restate (the author sees the passage)
    "unit",  # P3 re-judge
    "unit",  # P3 second look at a refused claim as written
    *("unit" for _row in OMISSIONS_PLAN),
    *("claims_story" for _row in P4_PLAN),
    *("claims_story" for _row in P5_PLAN),
    *("claims_story" for _row in P6_PLAN),
)

#: Measured 2026-09-12 on the Lonely Planet Upper East Side chunk: 82
#: claims from 130 source sentences (0.63 per sentence), 55 committed
#: claims in 20 stories (~3 per story, stories = claims // 4), 71
#: narration sentences judged for 55 claims (1.3 per claim), ~70 input
#: tokens per claim as P2/P4/P5 see it (a P5 request was 418 tokens with
#: its prompt).
CLAIMS_PER_SENTENCE: float = 0.63
CLAIMS_PER_STORY: int = 3
NARRATION_SENTENCES_PER_CLAIM: float = 1.3
CLAIM_TOKENS: int = 70


#: Which rows of PLAN (by index) are a phase's FIRST ask, as opposed to
#: the re-ask rows every plan prices as if each item were refused once.
#: The first-pass sum is the expected spend when nothing is refused; the
#: whole plan is the projection with every re-ask; CAPS bound it.
FIRST_PASS: tuple[bool, ...] = tuple(
    index == 0
    for plan in (P1_PLAN, P2_PLAN, P3_PLAN, OMISSIONS_PLAN, P4_PLAN, P5_PLAN, P6_PLAN)
    for index in range(len(plan))
)


def fanout(unit: Unit) -> dict[str, int]:
    """The fan-out a unit is priced by, from its own sentence count and the
    ratios measured on the first real job (CLAIMS_PER_SENTENCE,
    NARRATION_SENTENCES_PER_CLAIM, stories = claims // 4). Named in the
    cost_estimate event, measured again by every run's summary — a
    projection, not a bound."""
    n = max(1, len(judge_narration.sentences(unit.text)))
    claims = max(1, round(n * CLAIMS_PER_SENTENCE))
    return {
        "claims": claims,
        "stories": max(1, claims // 4),
        "sentences": max(1, round(claims * NARRATION_SENTENCES_PER_CLAIM)),
    }


def _scaled_plan(fan: dict[str, int]) -> list[llm.PhaseCall]:
    return [
        llm.PhaseCall(
            phase=row.phase,
            role=row.role,
            calls_per_unit=row.calls_per_unit * (1 if kind == "unit" else fan[kind]),
            overhead_tokens=row.overhead_tokens,
            expected_output_tokens=row.expected_output_tokens,
        )
        for row, kind in PLAN_ROWS
    ]


def _sum_estimates(parts: Sequence[llm.CostEstimate]) -> llm.CostEstimate:
    """Row-wise sum of per-unit estimates (every part prices the same plan,
    so rows align by index)."""
    rows: list[llm.PhaseCost] = []
    for index in range(len(parts[0].rows)):
        same = [part.rows[index] for part in parts]
        first = same[0]
        rows.append(
            llm.PhaseCost(
                phase=first.phase,
                role=first.role,
                model_id=first.model_id,
                batch=first.batch,
                calls=sum(r.calls for r in same),
                input_tokens=sum(r.input_tokens for r in same),
                output_tokens=sum(r.output_tokens for r in same),
                usd=sum(r.usd for r in same),
            )
        )
    return llm.CostEstimate(
        units=sum(p.units for p in parts),
        rows=rows,
        total_input_tokens=sum(p.total_input_tokens for p in parts),
        total_output_tokens=sum(p.total_output_tokens for p in parts),
        total_usd=sum(p.total_usd for p in parts),
        prices_cached_on=parts[0].prices_cached_on,
    )


def estimate_job(client: llm.ModelClient, units: Sequence[Unit]) -> llm.CostEstimate:
    """Price the whole job: each unit under its own fan-out, every row on
    the input its call actually carries (INPUT_BASIS), summed. The
    `unit`-basis rows are priced by the client over the unit's real token
    count (which also arms the client's estimate gate, one `estimate` per
    unit); the claims-basis rows are priced here over the measured claim
    sizes, at the same table and batch discount."""
    if not units:
        return client.estimate([], list(PLAN))
    parts = []
    for unit in units:
        fan = fanout(unit)
        priced = client.estimate([unit.text], _scaled_plan(fan))
        rows = []
        for row, call, basis in zip(priced.rows, PLAN, INPUT_BASIS, strict=True):
            if basis == "unit":
                rows.append(row)
                continue
            basis_tokens = (
                fan["claims"] * CLAIM_TOKENS
                if basis == "claims_unit"
                else CLAIMS_PER_STORY * CLAIM_TOKENS
            )
            input_tokens = row.calls * (basis_tokens + call.overhead_tokens)
            price_in, price_out = llm.PRICES_USD_PER_MTOK[row.model_id]
            usd = (input_tokens / 1_000_000) * price_in
            usd += (row.output_tokens / 1_000_000) * price_out
            if row.batch:
                usd *= llm.BATCH_DISCOUNT
            rows.append(
                llm.PhaseCost(
                    phase=row.phase, role=row.role, model_id=row.model_id, batch=row.batch,
                    calls=row.calls, input_tokens=input_tokens,
                    output_tokens=row.output_tokens, usd=usd,
                )
            )
        parts.append(
            llm.CostEstimate(
                units=1,
                rows=rows,
                total_input_tokens=sum(r.input_tokens for r in rows),
                total_output_tokens=sum(r.output_tokens for r in rows),
                total_usd=sum(r.usd for r in rows),
                prices_cached_on=priced.prices_cached_on,
            )
        )
    return _sum_estimates(parts)

#: Manifest fields P0 requires (D12); as_of and rights basis come from the job.
MANIFEST_FIELDS: tuple[str, ...] = ("chunks", "publisher")


class JobRefused(Exception):  # noqa: N818 — a refusal, not an error class
    """P0 refused the job before any model call; the message says why."""


def data_root_from_env() -> Path:
    """`INGEST_DATA_ROOT` (a per-test or per-proof root) or the repo's data/."""
    value = os.getenv("INGEST_DATA_ROOT")
    return Path(value) if value else DEFAULT_DATA_ROOT


def client_from_env(events: llm.EventSink) -> llm.ModelClient:
    """The model client the front door runs jobs with, from `INGEST_PROVIDER`.

    `mock` needs `INGEST_MOCK_SCRIPT`, a JSON file of scripted answers
    (the mock never fabricates); `anthropic` is the live client. Unset or
    anything else fails closed — a job must never spend by default.
    """
    provider = os.getenv("INGEST_PROVIDER", "").strip().lower()
    if provider == "mock":
        script_path = os.getenv("INGEST_MOCK_SCRIPT", "")
        if not script_path:
            raise ValueError(
                "INGEST_PROVIDER=mock needs INGEST_MOCK_SCRIPT (a scripted answers file)"
            )
        return mock_client_from_script(Path(script_path), events)
    if provider == "anthropic":
        return llm.AnthropicClient(events)
    raise ValueError(
        f"INGEST_PROVIDER must be 'mock' or 'anthropic', got {provider!r}; "
        "an ingest job never spends by default"
    )


def mock_client_from_script(path: Path, events: llm.EventSink) -> llm.MockClient:
    """A MockClient scripted from a JSON file: `{"answers": {role: [...]},
    "batch_answers": {custom_id: {...}}}`, each answer `{text, model_id,
    stop_reason?}`."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))

    def answer(item: dict[str, Any]) -> llm.MockAnswer:
        return llm.MockAnswer(
            text=item["text"],
            model_id=item["model_id"],
            stop_reason=item.get("stop_reason", "end_turn"),
        )

    return llm.MockClient(
        events,
        answers={
            role: [answer(a) for a in items] for role, items in raw.get("answers", {}).items()
        },
        batch_answers={cid: answer(a) for cid, a in raw.get("batch_answers", {}).items()},
    )


# ── P0 intake ───────────────────────────────────────────────────────────────


def intake(job: IngestJob) -> tuple[list[Unit], dict[str, Any]]:
    """The job's units and its manifest (P0). Raises JobRefused."""
    if job.source.kind != "book":
        raise JobRefused(
            "url sources are not ingested yet: no pinned-revision reader exists; "
            "chunk the page as a book source for now"
        )
    chunk_dir = Path(job.source.chunk_dir or "")
    manifest_path = chunk_dir / "manifest.json"
    if not manifest_path.is_file():
        raise JobRefused(f"chunk dir {chunk_dir} has no manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    missing = [f for f in MANIFEST_FIELDS if not manifest.get(f)]
    if missing:
        raise JobRefused(f"manifest {manifest_path} lacks {missing}")
    filenames: list[str] = []
    for entry in manifest["chunks"]:
        filename = entry.get("filename") if isinstance(entry, dict) else None
        if not filename:
            raise JobRefused(f"manifest {manifest_path} names a chunk without a filename")
        filenames.append(filename)
    if job.source.chunks is not None:
        wanted = {Path(name).stem for name in job.source.chunks}
        known = {Path(name).stem for name in filenames}
        unknown = sorted(wanted - known)
        if unknown:
            raise JobRefused(
                f"manifest {manifest_path} does not name chunk(s) {unknown}; "
                f"it names {sorted(known)}"
            )
        filenames = [name for name in filenames if Path(name).stem in wanted]
    units: list[Unit] = []
    for filename in filenames:
        units.append(
            load_unit(
                chunk_dir.parent,
                city=job.city,
                source_id=chunk_dir.name,
                chunk=Path(filename).stem,
                as_of=job.as_of,
                rights_basis=job.rights_basis,
            )
        )
    if not units:
        raise JobRefused(f"manifest {manifest_path} names no chunks")
    return units, manifest


def load_beats(city_dir: Path) -> tuple[list[dict[str, Any]], list[model.Beat]]:
    """The engine's own records still in force for the city, as read and as
    beats; both [] when it has none. The city's other stories are not
    among them."""
    records = city_files.load(city_dir).engine_records
    return records, [model.Beat.model_validate(r) for r in records]


def load_pois(data_root: Path, city: str) -> list[dict[str, Any]]:
    path = data_root / city / "poi-raw.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


# ── Record assembly ─────────────────────────────────────────────────────────


def claim_record(judged: JudgedClaim) -> dict[str, Any]:
    return {
        "claim_id": judged.draft.claim_id,
        "text": judged.draft.text,
        "kind": judged.draft.kind,
        "status": "resolved",
        "sources": [judged.draft.source.model_dump(mode="json")],
        "resolved_value": None,
        "resolution": None,
        "verdict": judged.verdict.model_dump(mode="json"),
    }


#: Exclude path for `beat_record`: every source's in-process `span` text,
#: across every claim. The committed corpus carries only the `{byte_span,
#: sha256}` pointer; the verbatim span is recovered from the local chunk on
#: demand (`model.Source.recover`).
_COMMIT_EXCLUDE = {"claims": {"__all__": {"sources": {"__all__": {"span"}}}}}


def beat_record(beat: model.Beat) -> dict[str, Any]:
    """A beat as it is WRITTEN to the corpus: its JSON dump with every source's
    verbatim `span` dropped, so beats.json holds only the pointer. The one
    Beat -> committed-dict boundary; `_dump` keeps `span` for the job-local
    phase checkpoints and queue files, which are not the corpus."""
    return beat.model_dump(mode="json", exclude=_COMMIT_EXCLUDE)


def assemble_record(
    city: str,
    story: Story,
    judged: Sequence[JudgedClaim],
    narration: JudgedNarration,
    *,
    review: model.Review | None = None,
) -> model.Beat:
    """A `new` story's record: P6 only reports `new`; the runner owns the
    beat (beat_id = city/slug(place)/story_slug, Enrichment → Beat fields,
    P5's narration, its duration, its review unless one is given)."""
    return model.Beat(
        beat_id=f"{city}/{model.slug(story.place)}/{story.story_slug}",
        city_name=city,
        poi_name=story.place,
        story_slug=story.story_slug,
        title=story.title,
        beat_type=story.beat_type,
        lenses=list(story.lenses),
        claims=[claim_record(j) for j in judged],
        narration=narration.narration,
        duration_sec=narration.duration_sec,
        review=review if review is not None else narration.review,
        **story.enrichment.model_dump(),
    )


def story_of_beat(beat: model.Beat) -> Story:
    """The Story a committed beat corresponds to, for a P4/P5 rerun."""
    return Story(
        title=beat.title,
        story_slug=beat.story_slug,
        place=beat.poi_name,
        new_poi=False,
        lenses=list(beat.lenses),
        beat_type=beat.beat_type,
        enrichment=Enrichment(),
        claim_ids=[c.claim_id for c in beat.claims if c.status == "resolved"],
    )


def _rerun_span(source: model.Source, chunks_root: Path | None) -> str:
    """The span text a P4/P5 rerun reads for `source`: its in-process `span`
    when the record still carries one, else the verbatim passage recovered from
    the local chunk through the pointer (whitespace-normalized to the bound
    form). "" when neither is available — the rerun's lift gate reads the chunk
    directly, so an unrecoverable span only loses this secondary measure."""
    if source.span:
        return source.span
    if chunks_root is None:
        return ""
    chunk_path = chunks_root / source.source_id / f"{source.chunk}.txt"
    if not chunk_path.is_file():
        return ""
    try:
        return " ".join(source.recover(chunk_path.read_text(encoding="utf-8")).split())
    except ValueError:
        return ""


def with_recovered_spans(beat: model.Beat, chunks_root: Path | None) -> model.Beat:
    """`beat` with every source's verbatim span read back from its chapter.

    A saved record carries only each source's pointer. A fold binds a claim's
    verdict over the spans of every source it cites (`merge.apply`), and P7's
    validator binds over the spans it recovers, so a claim folded into while
    its spans are missing is bound over less text than P7 checks and the
    whole file is refused."""
    return beat.model_copy(
        update={
            "claims": [
                claim.model_copy(
                    update={
                        "sources": [
                            source.model_copy(update={"span": _rerun_span(source, chunks_root)})
                            for source in claim.sources
                        ]
                    }
                )
                for claim in beat.claims
            ]
        }
    )


def judged_of_beat(beat: model.Beat, chunks_root: Path | None = None) -> list[JudgedClaim]:
    """A beat's RESOLVED claims as the JudgedClaims P4/P5 read (texts, spans and
    judgments). A claim with several sources carries every span, newline-joined,
    so the lift gate sees all of them, and the judgments its sources make that
    its text does not carry (ADR-0004). A record read back from the corpus
    carries no verbatim span, so each source's span is recovered from the chunk
    through its pointer (`chunks_root`, `_rerun_span`)."""
    out: list[JudgedClaim] = []
    for claim in beat.claims:
        if claim.status != "resolved":
            continue
        spans = "\n".join(_rerun_span(s, chunks_root) for s in claim.sources)
        source = claim.sources[0].model_copy(update={"span": spans})
        out.append(
            JudgedClaim(
                draft=ClaimDraft(
                    claim_id=claim.claim_id, text=claim.text, kind=claim.kind, source=source
                ),
                verdict=claim.verdict,
                judgments=tuple(model.claim_judgments(claim.model_dump())),
            )
        )
    return out


# ── Serialization helpers (phase outputs are JSON-safe dicts) ───────────────


def _dump(obj: Any) -> Any:
    return obj.model_dump(mode="json")


def _unique_slug(story: Story, taken: set[str]) -> Story:
    """`story`, its slug suffixed `-2`, `-3`, ... if the unit already has it
    (an omission re-ask's story grouped apart from the first pass); `taken`
    gains the slug used."""
    slug, n = story.story_slug, 2
    while slug in taken:
        slug, n = f"{story.story_slug}-{n}", n + 1
    taken.add(slug)
    return story if slug == story.story_slug else story.model_copy(update={"story_slug": slug})


def _free_slug(city: str, story: Story, taken: set[str]) -> Story:
    """`story` under a slug whose beat id (city/place/slug) is not in `taken`,
    suffixed `-2`, `-3`, ...; `taken` gains the beat id used."""
    prefix = f"{city}/{model.slug(story.place)}/"
    slug, n = story.story_slug, 2
    while prefix + slug in taken:
        slug, n = f"{story.story_slug}-{n}", n + 1
    taken.add(prefix + slug)
    return story if slug == story.story_slug else story.model_copy(update={"story_slug": slug})


def join_short_stories(
    stories: Sequence[Story], judged: Mapping[str, Sequence[Any]]
) -> tuple[list[Story], dict[str, list[Any]], list[tuple[str, dict[str, Any]]]]:
    """Settle every story left with fewer judged claims than its beat type needs
    (`model.arc_too_short`) as soon as its claims are judged, never at commit: it
    joins the story at its place with the most claims that has enough, and with
    none there it is left out. A story with no claims left is untouched (P4 skips
    it). Returns the stories, their judged claims by slug, and one event per story
    settled."""
    count = {story.story_slug: len(judged.get(story.story_slug, ())) for story in stories}
    short = {
        story.story_slug for story in stories
        if count[story.story_slug] and model.arc_too_short(story.beat_type, count[story.story_slug])
    }
    kept = [story for story in stories if story.story_slug not in short]
    out = {slug: list(claims) for slug, claims in judged.items() if slug not in short}
    events: list[tuple[str, dict[str, Any]]] = []
    for story in stories:
        if story.story_slug not in short:
            continue
        settled = {"story_slug": story.story_slug, "place": story.place,
                   "claims": count[story.story_slug], "beat_type": story.beat_type}
        hosts = [k for k in kept if k.place == story.place and count[k.story_slug]]
        if not hosts:
            events.append(("story_left_out", settled))
            continue
        host = max(hosts, key=lambda k: count[k.story_slug])
        index = kept.index(host)
        kept[index] = host.model_copy(update={"claim_ids": [*host.claim_ids, *story.claim_ids]})
        out[host.story_slug] = [*out[host.story_slug], *judged[story.story_slug]]
        count[host.story_slug] += count[story.story_slug]
        events.append(("story_joined", {**settled, "into": host.story_slug}))
    return kept, out, events


def told_elsewhere(
    outcome: merge.MergeOutcome | None, beats: Sequence[model.Beat]
) -> list[str]:
    """The texts of the claims at the place that a story's `partly` claims repeat in
    part, each once, in the order the outcome names them."""
    if outcome is None:
        return []
    text_of = {(b.beat_id, c.claim_id): c.text for b in beats for c in b.claims}
    refs = dict.fromkeys(o.told_at for o in outcome.claims if o.told_at is not None)
    return [text_of[ref] for ref in refs if ref in text_of]


def _story_key(unit: Unit, story: Story) -> str:
    return f"{unit.key}:{story.story_slug}"


@dataclass
class _HeldStory:
    """A story P6 could not place, and what the corpus holds of it."""

    story: Story
    claims: list[JudgedClaim]
    narration: JudgedNarration
    disposition: list[dict[str, Any]]
    reasons: list[str] = field(default_factory=list)
    dropped_beats: set[str] = field(default_factory=set)
    answered: list[dict[str, Any]] = field(default_factory=list)
    judge_story: str | None = None


#: What the corpus holds of a held story's claim, per claim:
#: `written` — its fold landed in an existing beat and survived, so an
#: applier must NOT write it again; `absorbed` — `covered`, stated in full
#: by claims already there, so it is never written; `dropped` — its fold was
#: given back when a beat's rerun was held; `unmatched` — never written, the
#: story's own beat was never assembled.
_CLAIM_WRITTEN: frozenset[str] = frozenset(
    {"same", "contested", "supersedes", "superseded"}
)


def _mark_dropped(disposition: list[dict[str, Any]], beat_id: str) -> None:
    for row in disposition:
        if row["beat_id"] == beat_id and row["status"] == "written":
            row["status"] = "dropped"


def _disposition(
    claims: Sequence[JudgedClaim], outcome: merge.MergeOutcome | None
) -> list[dict[str, Any]]:
    decided = {o.claim_id: o for o in (outcome.claims if outcome is not None else [])}
    by_words = outcome.matched_by_words if outcome is not None else {}
    rows = []
    for claim in claims:
        o = decided.get(claim.draft.claim_id)
        if claim.draft.claim_id in by_words:
            # The signature found it already told at the place: never written again.
            beat_id, existing = by_words[claim.draft.claim_id]
            rows.append({
                "claim_id": claim.draft.claim_id, "status": "matched_by_words",
                "beat_id": beat_id, "existing_claim_id": existing,
                "applied_claim_id": None, "covered_by": [],
            })
            continue
        if o is None or o.outcome == "new":
            status, beat_id, existing = "unmatched", None, None
        elif o.outcome == "covered":
            status, beat_id, existing = "absorbed", o.existing_beat_id, o.existing_claim_id
        elif o.outcome in _CLAIM_WRITTEN:
            status, beat_id, existing = "written", o.existing_beat_id, o.existing_claim_id
        else:  # a kind no rule writes: treat as never written, never silently lost
            status, beat_id, existing = "unmatched", o.existing_beat_id, o.existing_claim_id
        rows.append(
            {
                "claim_id": claim.draft.claim_id,
                "status": status,
                "beat_id": beat_id,
                "existing_claim_id": existing,
                # WHERE THE FACT LIVES NOW, which is not `existing_claim_id`
                # for a supersedes/superseded fold: there the matched claim is
                # the one demoted to a dated belief and the new claim lands
                # under a fresh id (merge.ClaimOutcome). An applier keying on
                # the matched id would look at the wrong claim.
                "applied_claim_id": o.applied_claim_id if o is not None else None,
                # `absorbed` only: EVERY claim that states it together. A
                # covered answer always names at least two, and the row's
                # single id is just the first — a reviewer checking that one
                # claim alone would not find the fact and might "correct" the
                # absorption by writing a duplicate.
                # A covered claim that stayed `new` across beats keeps its
                # refs on the outcome for its event; its row is unmatched.
                "covered_by": (
                    [list(ref) for ref in o.covered_by] if status == "absorbed" else []
                ),
            }
        )
    return rows


# ── The runner ──────────────────────────────────────────────────────────────


class _Run:
    """One `run_job` invocation's working state."""

    def __init__(
        self, job: IngestJob, store: IngestJobStore, client: llm.ModelClient, data_root: Path,
        *, defaults: bool = True,
    ) -> None:
        self.job = job
        #: ADR-0005: every hold gets its safe default inside the job. Off
        #: only for tests of the hold machinery itself.
        self.defaults = defaults
        #: Where each source's chapter text lives (P0's `chunks_root`): the
        #: lift gate reads the chapter, never only a claim's cited span.
        self.chunks_root: Path | None = None
        self.store = store
        self.client = client
        self.data_root = Path(data_root)
        self.city_dir = self.data_root / job.city
        self.beats_path = self.city_dir / "beats.json"
        self.log_path = self.city_dir / "book-log.json"
        #: Stories P6 could not place, by slug — one review item each, built
        #: as the phase goes and written once the reruns settled.
        self._held_stories: dict[str, _HeldStory] = {}
        #: The phase now running, recorded on every review item it queues so a
        #: resume that runs it again can withdraw them.
        self.phase_now: str | None = None

    # -- events --
    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        self.store.append_event(self.job.id, "info", kind, data=payload)

    def done(self, phase: str, output: dict[str, Any]) -> None:
        self.store.set_phase(self.job.id, phase, output)

    def output(self, phase: str) -> dict[str, Any] | None:
        return self.store.phase_output(self.job.id, phase)

    def arm(self, units: Sequence[Unit]) -> None:
        """Print the job's cost estimate — the projection over every phase's
        plan — as a job event, arming the client's estimate gate."""
        estimate = estimate_job(self.client, units)
        self.emit(
            "cost_estimate",
            {**estimate.as_dict(), "fanout": {u.key: fanout(u) for u in units}},
        )

    # -- P0 --
    def p0(self) -> tuple[list[Unit], list[str], Path]:
        saved = self.output("P0")
        if saved is None:
            units, manifest = intake(self.job)
            load_beats(self.city_dir)  # an unreadable city file stops the job before any call
            publishers = narrate.publishers_from_manifest(manifest)
            chunks_root = Path(self.job.source.chunk_dir or "").parent
            self.arm(units)
            self.done(
                "P0",
                {
                    "units": [_dump(u) for u in units],
                    "publishers": publishers,
                    "chunks_root": str(chunks_root),
                    "book_title": manifest.get("book_title", ""),
                    "author": manifest.get("author", ""),
                },
            )
            return units, publishers, chunks_root
        units = [Unit.model_validate(u) for u in saved["units"]]
        # A resumed run has a fresh client: arm it again ($0 on the mock,
        # a free count on the live client); the estimate is logged again.
        self.arm(units)
        return units, list(saved["publishers"]), Path(saved["chunks_root"])

    # -- P1 --
    def p1(self, units: Sequence[Unit]) -> dict[str, list[ClaimDraft]]:
        saved = self.output("P1")
        if saved is not None:
            return {
                key: [ClaimDraft.model_validate(c) for c in claims]
                for key, claims in saved["claims"].items()
            }
        claims: dict[str, list[ClaimDraft]] = {}
        for unit in units:
            try:
                claims[unit.key] = decompose(unit, self.client, events=self.emit)
            except UnitHeld:
                continue  # the phase logged unit_held; D13: a log line
        self.done("P1", {"claims": {k: [_dump(c) for c in v] for k, v in claims.items()}})
        return claims

    # -- P2 --
    def p2(
        self, units: Sequence[Unit], claims: dict[str, list[ClaimDraft]], pois: list[dict]
    ) -> dict[str, list[Story]]:
        saved = self.output("P2")
        if saved is not None:
            return {
                key: [Story.model_validate(s) for s in stories]
                for key, stories in saved["stories"].items()
            }
        stories: dict[str, list[Story]] = {}
        for unit in units:
            if unit.key not in claims:
                continue
            try:
                stories[unit.key] = group(
                    claims[unit.key], unit, pois, self.client, events=self.emit
                )
            except UnitHeld:
                continue
        self.done("P2", {"stories": {k: [_dump(s) for s in v] for k, v in stories.items()}})
        return stories

    # -- P3 --
    def _judge_stories(
        self, unit: Unit, claims: Sequence[ClaimDraft], stories: Sequence[Story]
    ) -> dict[str, list[JudgedClaim]]:
        # ONE round per stage for the whole unit, not one per story: judging
        # story by story bought a P3 batch round each time, and a round costs
        # about 1.3 minutes whatever it carries (job 32d5c8de…, 2026-09-19:
        # 52 P3 rounds, 2h12 of a 3h41 chunk). Same requests, same discount.
        try:
            return judge_claims.judge_unit(stories, claims, unit, self.client, events=self.emit)
        except UnitHeld:
            return {}

    def p3(
        self,
        units: Sequence[Unit],
        claims: dict[str, list[ClaimDraft]],
        stories: dict[str, list[Story]],
        pois: list[dict],
    ) -> tuple[dict[str, list[Story]], dict[str, dict[str, list[JudgedClaim]]]]:
        saved = self.output("P3")
        if saved is not None:
            final_stories = {
                key: [Story.model_validate(s) for s in items]
                for key, items in saved["stories"].items()
            }
            judged = {
                key: {slug: [JudgedClaim.model_validate(j) for j in items]
                      for slug, items in per_story.items()}
                for key, per_story in saved["judged"].items()
            }
            return final_stories, judged
        final_stories: dict[str, list[Story]] = {}
        judged: dict[str, dict[str, list[JudgedClaim]]] = {}
        reasked: list[str] = []
        for unit in units:
            if unit.key not in stories:
                continue
            unit_claims = claims[unit.key]
            unit_stories = stories[unit.key]
            unit_judged = self._judge_stories(unit, unit_claims, unit_stories)
            try:
                found = judge_claims.omissions(unit, unit_claims, self.client, events=self.emit)
            except UnitHeld:
                found = []
            if found:
                # One P1 re-ask for the unit, for the omitted facts ONLY
                # (owner ruling A, slice 10): the new claims are grouped and
                # judged on their own and appended; the first pass is never
                # re-run, and a re-ask that fails keeps it. No second
                # omission check (one re-ask per phase per item).
                reasked.append(unit.key)
                try:
                    added = decompose(
                        unit, self.client, events=self.emit, omitted=found, existing=unit_claims
                    )
                    added_stories = (
                        group(added, unit, pois, self.client, events=self.emit) if added else []
                    )
                except UnitHeld:
                    added, added_stories = [], []
                taken = {story.story_slug for story in unit_stories}
                added_stories = [_unique_slug(story, taken) for story in added_stories]
                if added_stories:
                    unit_judged = {
                        **unit_judged,
                        **self._judge_stories(unit, added, added_stories),
                    }
                    unit_claims = [*unit_claims, *added]
                    unit_stories = [*unit_stories, *added_stories]
            unit_stories, unit_judged, settled = join_short_stories(unit_stories, unit_judged)
            for kind, payload in settled:
                self.emit(kind, payload)
            final_stories[unit.key] = unit_stories
            judged[unit.key] = unit_judged
        self.done(
            "P3",
            {
                "stories": {k: [_dump(s) for s in v] for k, v in final_stories.items()},
                "judged": {
                    k: {slug: [_dump(j) for j in items] for slug, items in per.items()}
                    for k, per in judged.items()
                },
                "reasked_units": reasked,
            },
        )
        return final_stories, judged

    # -- P4 --
    def p4(
        self,
        units: Sequence[Unit],
        stories: dict[str, list[Story]],
        judged: dict[str, dict[str, list[JudgedClaim]]],
        publishers: Sequence[str],
    ) -> dict[str, NarrationDraft]:
        saved = self.output("P4")
        if saved is not None:
            return {k: NarrationDraft.model_validate(d) for k, d in saved["drafts"].items()}
        self.phase_now = "P4"
        drafts: dict[str, NarrationDraft] = {}
        for unit in units:
            for story in stories.get(unit.key, []):
                claims = judged.get(unit.key, {}).get(story.story_slug)
                if not claims:
                    continue
                try:
                    drafts[_story_key(unit, story)] = narrate.narrate(
                        story, claims, self.client, events=self.emit, publishers=publishers,
                        passages=[unit.text],
                    )
                except BeatHeld as held:
                    retried = self._narrate_once_more(story, claims, publishers, judge=False)
                    if retried is not None:
                        drafts[_story_key(unit, story)] = retried
                        self.emit("hold_default", {
                            "kind": "narration_held", "story_slug": story.story_slug,
                            "phase": "P4", "applied": "renarrated",
                        })
                        continue
                    self._queue_held_narration(
                        story, claims, held.reason, phase="P4",
                        default={"applied": "left_out"} if self.defaults else None,
                    )
        self.done("P4", {"drafts": {k: _dump(d) for k, d in drafts.items()}})
        return drafts

    # -- P5 --
    def p5(
        self,
        units: Sequence[Unit],
        stories: dict[str, list[Story]],
        judged: dict[str, dict[str, list[JudgedClaim]]],
        drafts: dict[str, NarrationDraft],
        publishers: Sequence[str],
    ) -> dict[str, JudgedNarration]:
        saved = self.output("P5")
        if saved is not None:
            return {k: JudgedNarration.model_validate(n) for k, n in saved["narrations"].items()}
        self.phase_now = "P5"
        # ONE round per stage for the unit, not one per story: 49 P5 rounds at
        # a median 1.2 min were 1h18 of a 3h41 chunk (job 32d5c8de…). A story
        # the judge cannot answer is still held on its own, never the job
        # (slice 9 job 2 attempt 3 died on an uncaught hold in P6).
        narrations: dict[str, JudgedNarration] = {}
        for unit in units:  # per UNIT, like every other phase: a failed round
            # can then cost at most one chunk, never the whole job.
            items = [
                (_story_key(unit, story), story, drafts[_story_key(unit, story)],
                 judged[unit.key][story.story_slug])
                for story in stories.get(unit.key, [])
                if _story_key(unit, story) in drafts
            ]
            if not items:
                continue
            unit_narrations, held_narrations = judge_narration.judge_narration_unit(
                items, self.client, events=self.emit, publishers=publishers,
                passages=[unit.text], address_check=True,
            )
            narrations.update(unit_narrations)
            for story, claims, reason in held_narrations.values():
                self._queue_held_narration(story, claims, reason, phase="P5")
        self.done("P5", {"narrations": {k: _dump(n) for k, n in narrations.items()}})
        return narrations

    # -- queue items --
    def _passages(self, sources: Sequence[model.Source]) -> list[str]:
        """What the lift gate reads for `sources`: each cited chapter once, and
        for a source whose chapter file is missing, that source's own spans —
        so the gate is never weaker than the span-only gate it replaced.
        A missing chapter is logged `passage_missing`."""
        texts: list[str] = []
        found: set[tuple[str, str]] = set()
        for source_id, chunk in sorted({(s.source_id, s.chunk) for s in sources}):
            path = (self.chunks_root / source_id / f"{chunk}.txt") if self.chunks_root else None
            if path is not None and path.exists():
                texts.append(path.read_text(encoding="utf-8"))
                found.add((source_id, chunk))
            else:
                self.emit("passage_missing", {"source_id": source_id, "chunk": chunk})
        texts.extend(s.span for s in sources if (s.source_id, s.chunk) not in found)
        return texts

    def _narrate_once_more(
        self, story: Story, claims: Sequence[JudgedClaim], publishers: Sequence[str],
        *, judge: bool = True,
    ) -> Any:
        """ADR-0005's one more try at a held narration: P4 again (and P5 when
        `judge`), or None — when defaults are off, or the try is held too."""
        if not self.defaults:
            return None
        passages = self._passages([c.draft.source for c in claims])
        try:
            draft = narrate.narrate(story, claims, self.client, events=self.emit,
                                    publishers=publishers, passages=passages)
            if not judge:
                return draft
            judged = judge_narration.judge_narration(
                story, draft, claims, self.client, events=self.emit, publishers=publishers,
                passages=passages, address_check=True,
            )
        except BeatHeld:
            return None
        return None if judged.review.held else judged

    def _queue_held_narration(
        self, story: Story, claims: Sequence[JudgedClaim], reason: str, *, phase: str,
        narration: str | None = None, duration_sec: int = 0,
        default: dict[str, Any] | None = None,
    ) -> None:
        shown = {
            "story": _dump(story),
            "claims": [c.draft.text for c in claims],
            # Whole, so a held story can be re-narrated without paying for
            # P1-P3 again (slice 9 job 1 run 4 lost four stories).
            "judged_claims": [_dump(c) for c in claims],
            "narration": narration,
            "phase": phase,
            "reason": reason,
        }
        self.store.queue(
            phase=self.phase_now,
            job_id=self.job.id, city=self.job.city, kind="narration_held",
            story_slug=story.story_slug, place=story.place, reason=reason, shown=shown,
            held_back={"claims": len(claims), "duration_sec": duration_sec},
            default=default,
        )

    def _queue_new_place(self, beat: model.Beat, story: Story) -> None:
        shown = {"beat": _dump(beat), "reason": f"new_poi: {story.place}"}
        self.store.queue(
            phase=self.phase_now,
            job_id=self.job.id, city=self.job.city, kind="new_place",
            story_slug=story.story_slug, place=story.place, reason=shown["reason"],
            shown=shown, held_back={"claims": len(beat.claims), "duration_sec": beat.duration_sec},
        )

    def _queue_disagreement(
        self, story: Story, fold: merge.ClaimOutcome, beats: Sequence[model.Beat]
    ) -> None:
        """A fact two sources state differently that no rule settles plays nowhere
        until a person decides, so it is queued with every source's value."""
        beat = next(b for b in beats if b.beat_id == fold.existing_beat_id)
        claim = next(c for c in beat.claims if c.claim_id == fold.applied_claim_id)
        values = [
            {"source_id": s.source_id, "as_of": s.as_of, "stated_value": s.stated_value}
            for s in claim.sources
        ]
        shown = {"beat_id": beat.beat_id, "claim_id": claim.claim_id, "claim": claim.text,
                 "values": values}
        self.store.queue(
            phase=self.phase_now,
            job_id=self.job.id, city=self.job.city, kind="facts_disagree",
            story_slug=story.story_slug, place=beat.poi_name,
            reason="sources disagree: " + " vs ".join(
                str(v["stated_value"]) for v in values
            ),
            shown=shown, held_back={"claims": 1, "duration_sec": 0},
        )

    def _hold_story(
        self, unit_key: str, story: Story, claims: Sequence[JudgedClaim], reason: str,
        narration: JudgedNarration, *, outcome: merge.MergeOutcome | None = None,
    ) -> None:
        """Hold a story for review, ONCE per job however many times P6 could
        not place it (owner ruling 2026-09-22). Two items for one story
        carried overlapping claim sets — the dropped-merge item lists every
        judged claim, including folds that landed in OTHER beats and are in
        the corpus — so accepting both would write facts the corpus already
        holds. One item, all its claims, every reason, and a per-claim
        disposition saying what the corpus actually has."""
        # The disposition describes the WHOLE story, not the subset this
        # path happened to carry: a claim absorbed or folded away is exactly
        # what an applier must not write again, and it is never in `kept`.
        if outcome is not None and outcome.judged:
            claims = list(outcome.judged)
        # Keyed by UNIT and slug, as every other per-story map in P6 is:
        # slugs are unique within a unit only, so two chunks can both hold a
        # "how-the-museum-came-to-be". Keyed by slug alone, the second story
        # would vanish into the first one's item.
        key = f"{unit_key}:{story.story_slug}"
        pending = self._held_stories.get(key)
        if pending is None:
            self._held_stories[key] = pending = _HeldStory(
                story=story, claims=list(claims), narration=narration,
                disposition=_disposition(claims, outcome),
            )
        elif len(claims) > len(pending.claims):
            # The later hold knows about more of the story (the dropped-merge
            # path carries every judged claim, the remainder path only what
            # was left): keep the fuller set, never a subset, and rebuild the
            # disposition over it — then re-apply every drop already recorded,
            # which the rebuild would otherwise forget.
            pending.claims = list(claims)
            if outcome is not None:
                pending.disposition = _disposition(claims, outcome)
                for beat_id in pending.dropped_beats:
                    _mark_dropped(pending.disposition, beat_id)
        if outcome is not None:
            pending.answered = outcome.answered or pending.answered
            pending.judge_story = outcome.judge_story or pending.judge_story
        if reason not in pending.reasons:
            pending.reasons.append(reason)

    def _drop_folds_into(self, beat_id: str, unit_key: str, story_slug: str) -> None:
        """A reverted beat gave back every fold made into it: those claims are
        no longer in the corpus, whatever else the story's folds did."""
        pending = self._held_stories.get(f"{unit_key}:{story_slug}")
        if pending is None:
            return
        pending.dropped_beats.add(beat_id)
        _mark_dropped(pending.disposition, beat_id)

    def _default_for_held_story(
        self, pending: _HeldStory, publishers: Sequence[str], taken: set[str]
    ) -> tuple[model.Beat | None, dict[str, Any]]:
        """ADR-0005's default for a held merge: the claims the corpus does not
        hold (per the disposition) become the story's own beat, re-narrated
        over just those claims, under a beat id nothing else uses. Left out
        when the corpus holds every claim, when too few remain for the beat
        type, or when the new narration is held."""
        keep_ids = [
            r["claim_id"] for r in pending.disposition if r["status"] in ("unmatched", "dropped")
        ]
        kept = [c for c in pending.claims if c.draft.claim_id in keep_ids]
        if not kept:
            return None, {"applied": "left_out", "why": "the corpus already holds every claim"}
        beat_type = pending.story.beat_type
        if model.arc_too_short(beat_type, len(kept)):
            n = len(kept)
            return None, {"applied": "left_out", "why": (
                f"{n} claim{' is' if n == 1 else 's are'} below the arc minimum "
                f"for beat_type {beat_type!r}"
            )}
        story = _free_slug(
            self.job.city, pending.story.model_copy(update={"claim_ids": keep_ids}), set(taken)
        )
        narration = self._narrate_once_more(story, kept, publishers)
        if narration is None:
            return None, {"applied": "left_out", "why": "its new narration was held"}
        beat = assemble_record(self.job.city, story, kept, narration)
        taken.add(beat.beat_id)
        return beat, {"applied": "written_as_own_story", "beat_id": beat.beat_id}

    def _flush_held_stories(
        self, publishers: Sequence[str] = (), taken: set[str] | None = None
    ) -> list[model.Beat]:
        """One `merge_held` item per story, after the reruns settled, each
        with its default applied (ADR-0005); returns the beats the defaults
        wrote."""
        written: list[model.Beat] = []
        taken = set() if taken is None else taken
        for pending in self._held_stories.values():
            default: dict[str, Any] | None = None
            if self.defaults:
                beat, default = self._default_for_held_story(pending, publishers, taken)
                if beat is not None:
                    written.append(beat)
                self.emit("hold_default", {
                    "kind": "merge_held", "story_slug": pending.story.story_slug, **default,
                })
            reason = "; ".join(pending.reasons)
            shown = {
                "story": _dump(pending.story),
                "claims": [c.draft.text for c in pending.claims],
                "judged_claims": [_dump(c) for c in pending.claims],
                "narration": pending.narration.narration.text,
                "judge_story": pending.judge_story,
                "judge_claims": pending.answered,
                "claim_disposition": pending.disposition,
                "reason": reason,
            }
            self.store.queue(
                phase=self.phase_now,
                job_id=self.job.id, city=self.job.city, kind="merge_held",
                story_slug=pending.story.story_slug, place=pending.story.place,
                reason=reason, shown=shown,
                held_back={
                    # Ranked by what the corpus is MISSING: a written or
                    # absorbed claim is already stated there.
                    "claims": sum(
                        1 for r in pending.disposition
                        if r["status"] in ("unmatched", "dropped")
                    ),
                    "duration_sec": pending.narration.duration_sec,
                },
                default=default,
            )
        self._held_stories.clear()
        return written

    # -- P6 --
    def _rerun(
        self, beat: model.Beat, publishers: Sequence[str], told: Sequence[str] = ()
    ) -> tuple[model.Beat | None, str]:
        """P4/P5 again for a beat whose resolved texts changed. `(None,
        reason)` when no judged narration comes back (held at P4 or P5): the
        caller keeps the beat as it was on disk — a merged beat carrying its
        old narration has a stale claims_hash and P7's validator would refuse
        the whole file — and queues the stories whose merges it dropped."""
        story = story_of_beat(beat)
        claims = judged_of_beat(beat, self.chunks_root)
        # Every source of every resolved claim: a folded claim cites two books,
        # and judged_of_beat keeps only its first source's chapter.
        passages = self._passages(
            [s for c in beat.claims if c.status == "resolved" for s in c.sources]
        )
        try:
            draft = narrate.narrate(story, claims, self.client, events=self.emit,
                                    publishers=publishers, passages=passages, told=told)
        except BeatHeld as held:
            return None, f"P4: {held.reason}"
        try:
            judged = judge_narration.judge_narration(
                story, draft, claims, self.client, events=self.emit, publishers=publishers,
                passages=passages, address_check=True, told=told,
            )
        except BeatHeld as held:
            return None, f"P5: {held.reason}"
        if judged.review.held:
            self._queue_held_narration(
                story, claims, judged.review.reason or "", phase="P5",
                narration=judged.narration.text, duration_sec=judged.duration_sec,
            )
        return beat.model_copy(
            update={
                "narration": judged.narration,
                "duration_sec": judged.duration_sec,
                "review": judged.review,
            }
        ), ""

    def p6(
        self,
        units: Sequence[Unit],
        stories: dict[str, list[Story]],
        judged: dict[str, dict[str, list[JudgedClaim]]],
        narrations: dict[str, JudgedNarration],
        publishers: Sequence[str],
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Returns the whole file's records after the merge — an untouched
        beat exactly as it was read, a changed or new one dumped — plus
        per-unit counts for the book log."""
        saved = self.output("P6")
        if saved is not None:
            return saved["records"], saved["per_unit"]
        self.phase_now = "P6"
        raw, existing = load_beats(self.city_dir)
        existing = [with_recovered_spans(b, self.chunks_root) for b in existing]
        raw_by_id = {r["beat_id"]: r for r in raw}
        new_records: list[model.Beat] = []
        #: A new beat as it was before this job's later stories folded into it,
        #: the version a held re-narration reverts it to.
        assembled: dict[str, model.Beat] = {}
        #: Folds that left a fact contested, queued for a person once the reruns
        #: settle (a reverted beat takes its folds back).
        contested: list[tuple[Story, merge.ClaimOutcome]] = []
        rerun: list[str] = []
        applied: list[str] = []
        changed_ids: set[str] = set()
        per_unit: dict[str, dict[str, Any]] = {}
        # Who touched which place, per unit, and which stories merged into
        # which beat — so a merge dropped by a failed rerun counts as nothing.
        touched_by: dict[str, dict[str, set[str]]] = {}
        merged_into: dict[
            str, list[tuple[str, Story, list[JudgedClaim], JudgedNarration, merge.MergeOutcome]]
        ] = {}
        # Claims absorbed as `covered`, per unit: recorded in P6 and the book
        # log, not only the event stream.
        covered_by_unit: dict[str, list[dict[str, Any]]] = {}
        for unit in units:
            touched = touched_by.setdefault(unit.key, {})
            extracted = 0
            for story in stories.get(unit.key, []):
                key = _story_key(unit, story)
                if key not in narrations:
                    continue
                claims = judged[unit.key][story.story_slug]
                narration = narrations[key]
                if narration.review.held:
                    retried = self._narrate_once_more(story, claims, publishers)
                    if retried is not None:
                        narration = retried
                        self.emit("hold_default", {
                            "kind": "narration_held", "story_slug": story.story_slug,
                            "applied": "renarrated",
                            "beat_id": f"{self.job.city}/{model.slug(story.place)}/"
                                       f"{story.story_slug}",
                        })
                    else:
                        self._queue_held_narration(
                            story, claims, narration.review.reason or "", phase="P5",
                            narration=narration.narration.text,
                            duration_sec=narration.duration_sec,
                            default={"applied": "left_out"} if self.defaults else None,
                        )
                        if self.defaults and not story.new_poi:
                            # Left out means left out: never merged, so none of
                            # its facts fold into a beat a tour plays, and no
                            # merge default writes it again. Written only as its
                            # own beat, held (the export skips it), restorable.
                            taken = {b.beat_id for b in existing} | {
                                b.beat_id for b in new_records
                            }
                            beat = assemble_record(
                                self.job.city, _free_slug(self.job.city, story, taken),
                                claims, narration,
                            )
                            new_records.append(beat)
                            extracted += 1
                            touched.setdefault(story.place, set()).add(story.story_slug)
                            continue
                if story.new_poi:
                    beat = assemble_record(
                        self.job.city, story, claims, narration,
                        review=model.Review(held=True, reason=f"new_poi: {story.place}"),
                    )
                    self._queue_new_place(beat, story)
                    new_records.append(beat)
                    extracted += 1
                    touched.setdefault(story.place, set()).add(story.story_slug)
                    continue
                # The same book's earlier stories at the place are candidates too:
                # one book can tell a fact in two stories. A held one is not, since
                # a fact folded into it would play nowhere.
                candidates = [
                    b for b in [*existing, *(n for n in new_records if not n.review.held)]
                    if b.poi_name == story.place
                ]
                if not candidates:
                    self.emit(
                        "merge_skipped",
                        {"story_slug": story.story_slug, "place": story.place,
                         "reason": "no beat at the place; the story is new"},
                    )
                    outcome = None
                else:
                    try:
                        outcome = merge.merge(
                            story, claims, candidates, self.client, events=self.emit
                        )
                    except BeatHeld as held:
                        # Slice 9 job 2 attempt 3 (2026-09-15): an invalid merge
                        # answer, twice, raised here and ended a ten-hour job.
                        self._hold_story(unit.key, story, claims, held.reason, narration)
                        continue
                    if outcome.held:
                        self._hold_story(
                            unit.key, story, claims, outcome.reason or "", narration,
                            outcome=outcome,
                        )
                        continue
                folds = (
                    [o for o in outcome.claims if o.existing_beat_id is not None]
                    if outcome is not None else []
                )
                if outcome is not None and (outcome.story != "new" or folds):
                    for beat in new_records:
                        if any(o.existing_beat_id == beat.beat_id for o in folds):
                            assembled.setdefault(beat.beat_id, beat)
                    merged = merge.apply(outcome, [*existing, *new_records])
                    existing, new_records = merged[: len(existing)], merged[len(existing) :]
                    contested.extend((story, o) for o in folds if o.outcome == "contested")
                    applied.append(story.story_slug)
                    texts = {c.draft.claim_id: c.draft.text for c in claims}
                    covered_by_unit.setdefault(unit.key, []).extend(
                        {
                            "story_slug": story.story_slug,
                            "claim_id": o.claim_id,
                            "text": texts[o.claim_id],
                            "covered_by": [list(ref) for ref in o.covered_by],
                        }
                        for o in folds
                        if o.outcome == "covered"
                    )
                    # A covered claim changes no existing beat: never re-dump it.
                    targets = {o.existing_beat_id for o in folds if o.outcome != "covered"}
                    for target in sorted(targets):
                        changed_ids.add(target)
                        merged_into.setdefault(target, []).append(
                            (unit.key, story, list(outcome.judged or claims), narration, outcome)
                        )
                    rerun.extend(i for i in outcome.rerun if i not in rerun)
                if outcome is None or outcome.story == "new":
                    new_story, kept = story, list(claims)
                    if folds:
                        # Its matched claims now live in the beats that hold
                        # them; its own beat is the rest, narrated again.
                        unmatched = {o.claim_id for o in outcome.claims if o.outcome == "new"}
                        absorbed = [o.claim_id for o in outcome.claims if o.outcome == "covered"]
                        if absorbed and unmatched and model.arc_too_short(
                            story.beat_type, len(unmatched)
                        ):
                            # An absorbed claim is written NOWHERE, so a story
                            # left below its arc minimum would lose its
                            # remainder to a queue (owner ruling 2026-09-22).
                            # Keeping a claim the corpus already states beats
                            # losing one it does not.
                            self.emit(
                                "merge_covered_refused",
                                {"story_slug": story.story_slug, "place": story.place,
                                 "claim_ids": absorbed, "kept": len(unmatched),
                                 "beat_type": story.beat_type},
                            )
                            unmatched |= set(absorbed)
                            covered_rows = covered_by_unit.get(unit.key, [])
                            covered_by_unit[unit.key] = [
                                c for c in covered_rows
                                if not (c["story_slug"] == story.story_slug
                                        and c["claim_id"] in set(absorbed))
                            ]
                        kept = [c for c in claims if c.draft.claim_id in unmatched]
                        new_story = story.model_copy(
                            update={"claim_ids": [c.draft.claim_id for c in kept]}
                        )
                        if not kept:
                            self.emit(
                                "merge_absorbed",
                                {"story_slug": story.story_slug, "place": story.place},
                            )
                            touched.setdefault(story.place, set()).add(story.story_slug)
                            continue
                        if model.arc_too_short(story.beat_type, len(kept)):
                            # Written, it would make P7 refuse the whole file.
                            self._hold_story(
                                unit.key, new_story, kept,
                                f"after folding, {len(kept)} claim is below the arc "
                                f"minimum for beat_type {story.beat_type!r}",
                                narration, outcome=outcome,
                            )
                            continue
                    beat = assemble_record(self.job.city, new_story, kept, narration)
                    # Facts another story already tells here, which this story's
                    # `partly` claims repeat in part: it is told again without them.
                    told = told_elsewhere(outcome, [*existing, *new_records])
                    if told or (folds and len(kept) != len(claims)):
                        # With folds present, kept == claims holds IFF the
                        # refusal above fired (every other fold kind drops its
                        # claim from `unmatched`), so the story's content is
                        # exactly what P4/P5 already narrated — and a covered
                        # fold changes no existing beat. Narrating again would
                        # buy a paid call for a byte-identical result.
                        renarrated, reason = self._rerun(beat, publishers, told)
                        if renarrated is None:
                            self._hold_story(
                                unit.key, new_story, kept,
                                f"its unmatched claims could not be re-narrated ({reason})",
                                narration, outcome=outcome,
                            )
                            continue
                        beat = renarrated
                    if any(b.beat_id == beat.beat_id for b in [*existing, *new_records]):
                        self.emit(
                            "beat_id_collision",
                            {"story_slug": story.story_slug, "beat_id": beat.beat_id},
                        )
                        # Never a bare drop: its claims are judged and
                        # narrated, and a story never joins the beat it
                        # collides with any more (owner ruling 2026-09-22).
                        self._hold_story(
                            unit.key, new_story, kept,
                            f"the place already holds a beat with this story's slug "
                            f"({beat.beat_id})",
                            narration, outcome=outcome,
                        )
                        continue
                    new_records.append(beat)
                    extracted += 1
                touched.setdefault(story.place, set()).add(story.story_slug)
            per_unit[unit.key] = {"chunk": unit.chunk, "beats_extracted": extracted}
        reverted: set[str] = set()

        def rerun_each(beats: list[model.Beat], original) -> list[model.Beat]:
            """`beats` with every one in `rerun` narrated again, or put back as
            `original(beat_id)` gave it when its re-narration is held — and every
            story whose merge it dropped queued."""
            kept: list[model.Beat] = []
            for b in beats:
                if b.beat_id not in rerun:
                    kept.append(b)
                    continue
                renarrated, reason = self._rerun(b, publishers)
                if renarrated is not None:
                    kept.append(renarrated)
                    continue
                reverted.add(b.beat_id)
                kept.append(original(b.beat_id))
                for unit_key, story, story_claims, narration, dropped_outcome in merged_into.get(
                    b.beat_id, []
                ):
                    self._hold_story(
                        unit_key, story, story_claims,
                        f"merge into {b.beat_id} dropped: its re-narration was held ({reason})",
                        narration, outcome=dropped_outcome,
                    )
                    self._drop_folds_into(b.beat_id, unit_key, story.story_slug)
                    if story.story_slug in applied:
                        applied.remove(story.story_slug)
                    touched_by[unit_key].get(story.place, set()).discard(story.story_slug)
            return kept

        if rerun:
            self.emit("rerun", {"beat_ids": list(rerun)})
            existing = rerun_each(
                existing, lambda beat_id: model.Beat.model_validate(raw_by_id[beat_id])
            )
            new_records = rerun_each(new_records, assembled.__getitem__)
            if reverted:
                self.emit("rerun_reverted", {"beat_ids": sorted(reverted)})
        for story, fold in contested:
            if fold.existing_beat_id not in reverted:
                self._queue_disagreement(story, fold, [*existing, *new_records])
        # ADR-0005: a held story's default may write it as a beat of its own.
        taken = {b.beat_id for b in existing} | {b.beat_id for b in new_records}
        new_records.extend(self._flush_held_stories(publishers, taken))
        for unit_key, entry in per_unit.items():
            entry["pois_touched"] = sorted(
                place for place, slugs in touched_by.get(unit_key, {}).items() if slugs
            )
            # A merge dropped by a reverted rerun absorbed nothing.
            entry["covered"] = [
                c for c in covered_by_unit.get(unit_key, []) if c["story_slug"] in applied
            ]
        changed_ids.update(rerun)
        changed_ids -= reverted
        records = [
            *(
                beat_record(b) if b.beat_id in changed_ids else raw_by_id[b.beat_id]
                for b in existing
            ),
            *(beat_record(b) for b in new_records),
        ]
        self.done(
            "P6",
            {
                "records": records,
                "per_unit": per_unit,
                "new": [b.beat_id for b in new_records],
                "applied": applied,
                "covered": [c for entry in per_unit.values() for c in entry["covered"]],
                "rerun": rerun,
                "changed": bool(new_records or applied or set(rerun) - reverted),
            },
        )
        return records, per_unit

    # -- P7 --
    def _holdable_at_commit(
        self, raw: list[dict[str, Any]], errors: Sequence[str]
    ) -> dict[str, list[str]]:
        """The NEW beats of `raw` that fail only checks in HOLDABLE_AT_COMMIT,
        by beat_id with their errors (owner ruling 2026-09-21) — or {} when
        any other error is present or a failing beat is already on disk
        (holding it would delete it), so the whole file is still refused.
        Pure: P7 queues them only once the file without them validates."""
        failing: dict[str, list[str]] = {}
        for error in errors:
            code, _, rest = error.partition(" ")
            label = rest.split(":", 1)[0]
            if code not in HOLDABLE_AT_COMMIT:
                return {}
            failing.setdefault(label, []).append(error)
        ids = {r.get("beat_id") for r in raw}
        on_disk = {r.get("beat_id") for r in load_beats(self.city_dir)[0]}
        if not set(failing) <= ids or set(failing) & on_disk:
            return {}
        return failing

    def _queue_held_at_commit(
        self, record: dict[str, Any], beat_errors: Sequence[str]
    ) -> None:
        self.store.queue(
            phase=self.phase_now,
            job_id=self.job.id, city=self.job.city, kind="commit_held",
            story_slug=record["story_slug"], place=record["poi_name"],
            reason="; ".join(beat_errors),
            shown={"beat": record, "errors": list(beat_errors)},
            held_back={
                "claims": len(record.get("claims", [])),
                "duration_sec": record.get("duration_sec") or 0,
            },
        )
        self.emit("commit_held", {"beat_id": record["beat_id"], "errors": list(beat_errors)})

    def p7(
        self, records: list[dict[str, Any]], per_unit: dict[str, dict[str, Any]],
        chunks_root: Path,
    ) -> None:
        saved = self.output("P7")
        if saved is not None:
            return
        self.phase_now = "P7"
        raw = records
        p6 = self.output("P6") or {}
        if not p6.get("changed"):
            self.emit("commit_skipped", {"reason": "nothing new or changed"})
            self.done("P7", {"beats_path": str(self.beats_path), "written": 0})
            return
        errors = model.validate(raw, chunks_root=chunks_root)
        held: dict[str, list[str]] = {}
        if errors:
            held = self._holdable_at_commit(raw, errors)
            if held:
                raw = [r for r in raw if r.get("beat_id") not in held]
                errors = model.validate(raw, chunks_root=chunks_root)
        if errors:
            raise RuntimeError(
                f"the validator refused the file ({len(errors)} error(s)); nothing reached "
                f"disk: " + "; ".join(errors[:5])
            )
        self.city_dir.mkdir(parents=True, exist_ok=True)
        log = (
            json.loads(self.log_path.read_text(encoding="utf-8"))
            if self.log_path.is_file()
            else {"city": self.job.city, "books_processed": []}
        )
        p0 = self.output("P0") or {}
        log["books_processed"].append(
            {
                "book_title": p0.get("book_title", ""),
                "author": p0.get("author", ""),
                "book_slug": Path(self.job.source.chunk_dir or "").name,
                "job_id": self.job.id,
                "as_of": self.job.as_of,
                "rights_basis": self.job.rights_basis,
                "chunks_processed": list(per_unit.values()),
            }
        )
        city_files.commit(self.city_dir, raw, log, chunks_root)
        records_by_id = {r.get("beat_id"): r for r in records}
        for beat_id, beat_errors in held.items():
            self._queue_held_at_commit(records_by_id[beat_id], beat_errors)
        self.done("P7", {"beats_path": str(self.beats_path), "written": len(raw)})

    def run(self, stop_after: str | None = None) -> bool:
        """Run every phase; True when it stopped early after `stop_after`."""
        units, publishers, chunks_root = self.p0()
        self.chunks_root = chunks_root
        # A resume runs every phase from the first without saved output again;
        # what those phases queued before is stale, and they queue it afresh.
        rerun_from = next((phase for phase in PHASES if self.output(phase) is None), None)
        if rerun_from is not None:
            self.store.withdraw(self.job.id, rerun_from)
        pois = load_pois(self.data_root, self.job.city)
        claims = self.p1(units)
        stories = self.p2(units, claims, pois)
        if stop_after == "P2":
            return True
        stories, judged = self.p3(units, claims, stories, pois)
        if stop_after == "P3":
            return True
        drafts = self.p4(units, stories, judged, publishers)
        narrations = self.p5(units, stories, judged, drafts, publishers)
        records, per_unit = self.p6(units, stories, judged, narrations, publishers)
        self.p7(records, per_unit, chunks_root)
        return False


def run_job(
    job_id: str,
    store: IngestJobStore,
    client: llm.ModelClient,
    *,
    data_root: Path | str | None = None,
    stop_after: str | None = None,
    defaults: bool = True,
) -> None:
    """Run (or resume) the job; see the module docstring. Never raises: a
    failure ends the job in `error` with the message on the job and an
    `error` event, the completed phases kept for a later resume.
    `stop_after="P3"` ends it after P3 with status `stopped`: nothing is
    written, P1-P3's output is kept. `defaults` applies ADR-0005's safe
    default to every hold inside the job; only tests of the hold machinery
    itself turn it off."""
    if stop_after not in (None, *STOP_AFTER_ROWS):
        raise ValueError(f"stop_after must be one of {sorted(STOP_AFTER_ROWS)}, got {stop_after!r}")
    job = store.get(job_id)
    if job is None:
        raise KeyError(job_id)
    root = Path(data_root) if data_root is not None else data_root_from_env()
    store.set_status(job_id, "running")
    try:
        stopped = _Run(job, store, client, root, defaults=defaults).run(stop_after)
    except Exception as exc:  # any failure MUST end the job cleanly
        store.append_event(job_id, "error", str(exc))
        store.set_status(job_id, "error", error=str(exc))
        return
    if stopped:
        store.append_event(job_id, "info", "stopped", data={"after": stop_after})
        store.set_status(job_id, "stopped")
        return
    store.set_status(job_id, "committed")
