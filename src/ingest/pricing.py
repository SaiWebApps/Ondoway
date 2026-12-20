"""What an ingest job is projected to cost, printed before any paid call.

Each stage has one plan: a row per kind of call, saying how many are made, what each one
reads and writes, how often it fires, and the most it may write. `estimate_book` prices a
book's facts stage from its chapters; `estimate_write` prices the city-wide matching and
writing stage from the facts already on disk. `spend` turns either into the figures the
front door prints.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from src.ingest import judge_narration, llm, prompts
from src.ingest.decompose import P1_MAX_TOKENS, P1_PLAN
from src.ingest.group import P2_MAX_TOKENS, P2_PLAN
from src.ingest.judge_claims import (
    OMISSIONS_PLAN,
    P3_MAX_TOKENS,
    P3_OMISSIONS_MAX_TOKENS,
    P3_PLAN,
    P3_RESTATE_MAX_TOKENS,
    JudgedClaim,
)
from src.ingest.judge_narration import P5_MAX_TOKENS, P5_PLAN
from src.ingest.match import MATCH_EXPECTED_OUTPUT_TOKENS_PER_FACT, MATCH_MAX_TOKENS
from src.ingest.narrate import P4_MAX_TOKENS, P4_PLAN
from src.ingest.still_true import TODAY_MAX_TOKENS, TODAY_PLAN
from src.ingest.unit import Unit


@dataclass(frozen=True)
class PlanRow:
    """One kind of call a stage makes."""

    call: llm.PhaseCall
    #: What the call is made once for: `unit` (a chapter), `claims`, `places`, `stories`.
    per: str
    #: The tokens one call reads beside its instructions: the chapter (`unit`), or the
    #: claims of a chapter, a place or a story.
    reads: str
    #: The most the call may write.
    cap: int
    #: How often the call fires: 1.0 for a first ask, the measured rate for a re-ask.
    rate: float = 1.0
    #: A step's first ask, as opposed to its re-asks.
    first: bool = True


def _rows(
    plan: Sequence[llm.PhaseCall], per: str, reads: str, caps: Sequence[int],
    rates: Sequence[float],
) -> tuple[PlanRow, ...]:
    return tuple(
        PlanRow(call, per, reads, cap, rate, first=index == 0)
        for index, (call, cap, rate) in enumerate(zip(plan, caps, rates, strict=True))
    )


#: A book's facts stage. Re-ask rates are measured: the omission re-ask and the grouping
#: redo fire on every chapter; about one claim in eleven is refused once.
BOOK_PLAN: tuple[PlanRow, ...] = (
    *_rows(P1_PLAN, "unit", "unit", (P1_MAX_TOKENS,) * 2, (1.0, 1.0)),
    *_rows(P2_PLAN, "unit", "chapter_claims", (P2_MAX_TOKENS,) * 2, (1.0, 1.0)),
    *_rows(
        P3_PLAN, "claims", "unit",
        (P3_MAX_TOKENS, P3_RESTATE_MAX_TOKENS, P3_MAX_TOKENS, P3_MAX_TOKENS),
        (1.0, 0.09, 0.09, 0.09),
    ),
    *_rows(OMISSIONS_PLAN, "unit", "unit", (P3_OMISSIONS_MAX_TOKENS,), (1.0,)),
)


def _match_call(prompt: str) -> llm.PhaseCall:
    # Written per fact, not per call: `estimate_write` scales it by the place's facts.
    return llm.PhaseCall(
        phase="MATCH",
        role="merge_judge",
        calls_per_unit=1,
        overhead_tokens=len(prompt) // 4,
        expected_output_tokens=MATCH_EXPECTED_OUTPUT_TOKENS_PER_FACT,
    )


#: The city-wide stage. Most places with a match are matched a second time. The rates are
#: measured over 247 stories: 155 calls to undo copying, 60 rewrites after the story check,
#: and 88 second checks.
WRITE_PLAN: tuple[PlanRow, ...] = (
    *_rows(TODAY_PLAN, "stories", "story_claims", (TODAY_MAX_TOKENS,), (1.0,)),
    *_rows(
        (_match_call(prompts.MATCH_PROMPT), _match_call(prompts.MATCH_PROMPT),
         _match_call(prompts.MATCH_REDO_PROMPT)),
        "places", "place_claims", (MATCH_MAX_TOKENS,) * 3, (1.0, 0.7, 0.1),
    ),
    *_rows(P4_PLAN, "stories", "story_claims", (P4_MAX_TOKENS,) * 2, (1.0, 0.63)),
    *_rows(
        P5_PLAN, "stories", "story_claims", (P5_MAX_TOKENS, P4_MAX_TOKENS, P5_MAX_TOKENS),
        (1.0, 0.25, 0.36),
    ),
)

#: A repair's stories were matched when they were first written.
REPAIR_PLAN: tuple[PlanRow, ...] = tuple(
    row for row in WRITE_PLAN if row.call.phase != "MATCH"
)

#: The rows a job stopping early runs, by the phase it stops after.
ROWS_THROUGH: dict[str, int] = {
    "P2": len(P1_PLAN) + len(P2_PLAN), "TODAY": len(TODAY_PLAN),
}

#: Measured on one guidebook chapter: claims per source sentence.
CLAIMS_PER_SENTENCE: float = 0.63
#: One claim as a later phase reads it, its book sentence beside it in the story check.
CLAIM_TOKENS: int = 70


def claims_expected(unit: Unit) -> int:
    """How many claims a chapter should give, from its sentence count: a projection."""
    sentences = max(1, len(judge_narration.sentences(unit.text)))
    return max(1, round(sentences * CLAIMS_PER_SENTENCE))


def _cost_row(
    model_id: str, row: PlanRow, calls: int, read_tokens: int, output_tokens: int
) -> llm.PhaseCost:
    price_in, price_out = llm.PRICES_USD_PER_MTOK[model_id]
    batch = row.call.phase in llm.BATCH_PHASES
    priced_in = read_tokens * llm.input_rate(model_id, row.call.cached_share)
    usd = (priced_in * price_in + output_tokens * price_out) / 1_000_000
    searched = calls * row.call.searches_per_unit * llm.WEB_SEARCH_USD
    return llm.PhaseCost(
        phase=row.call.phase, role=row.call.role, model_id=model_id, batch=batch, calls=calls,
        input_tokens=read_tokens, output_tokens=output_tokens,
        usd=usd * (llm.BATCH_DISCOUNT if batch else 1) + searched,
    )


def _estimate(units: int, rows: list[llm.PhaseCost]) -> llm.CostEstimate:
    return llm.CostEstimate(
        units=units,
        rows=rows,
        total_input_tokens=sum(r.input_tokens for r in rows),
        total_output_tokens=sum(r.output_tokens for r in rows),
        total_usd=sum(r.usd for r in rows),
        prices_cached_on=llm.PRICES_CACHED_ON,
    )


def estimate_book(client: llm.ModelClient, units: Sequence[Unit]) -> llm.CostEstimate:
    """Price a book's facts stage, every call counted once as if each re-ask fired.

    Arms the client, which refuses to run without an estimate."""
    armed = client.estimate([unit.text for unit in units], [row.call for row in BOOK_PLAN])
    rows = []
    for row, priced in zip(BOOK_PLAN, armed.rows, strict=True):
        calls = read = 0
        for unit in units:
            claims = claims_expected(unit)
            made = row.call.calls_per_unit * (claims if row.per == "claims" else 1)
            tokens = (
                client.count_tokens(priced.model_id, unit.text)
                if row.reads == "unit"
                else claims * CLAIM_TOKENS
            )
            calls += made
            read += made * (tokens + row.call.overhead_tokens)
        rows.append(
            _cost_row(priced.model_id, row, calls, read, calls * row.call.expected_output_tokens)
        )
    return _estimate(len(units), rows)


def estimate_write(
    client: llm.ModelClient, stories: Mapping[str, Sequence[Sequence[JudgedClaim]]],
    plan: Sequence[PlanRow] = WRITE_PLAN,
) -> llm.CostEstimate:
    """Price `plan` over the facts on disk: each place's stories, each story its claims.
    Every call counted once as if each re-ask fired. Arms the client."""
    facts_at = {place: sum(map(len, told)) for place, told in stories.items()}
    matched = {place: n for place, n in facts_at.items() if n > 1}
    told = [claims for at_place in stories.values() for claims in at_place]
    armed = client.estimate(
        ["\n".join(c.draft.text for c in claims) for claims in told],
        [row.call for row in plan],
    )
    rows = []
    for row, priced in zip(plan if told else (), armed.rows, strict=True):
        if row.per == "places":
            calls, facts = len(matched), sum(matched.values())
            written = facts * row.call.expected_output_tokens
        else:
            calls, facts = len(told), sum(facts_at.values())
            written = calls * row.call.expected_output_tokens
        read = facts * CLAIM_TOKENS + calls * row.call.overhead_tokens
        rows.append(_cost_row(priced.model_id, row, calls, read, written))
    return _estimate(len(told), rows)


def spend(plan: Sequence[PlanRow], estimate: llm.CostEstimate) -> dict[str, float]:
    """The figures printed for `estimate`, over its first `len(plan)` rows:
    `projected` (every re-ask fires), `first_pass` (none does), `expected` (each at its
    measured rate) and `cap_bound` (every call writes all it may)."""
    pairs = list(zip(plan, estimate.rows, strict=False))
    cap_bound = 0.0
    for row, cost in pairs:
        _price_in, price_out = llm.PRICES_USD_PER_MTOK[cost.model_id]
        extra = (cost.calls * row.cap - cost.output_tokens) / 1_000_000 * price_out
        cap_bound += cost.usd + extra * (llm.BATCH_DISCOUNT if cost.batch else 1)
    return {
        "projected": sum(cost.usd for _row, cost in pairs),
        "first_pass": sum(cost.usd for row, cost in pairs if row.first),
        "expected": sum(cost.usd * row.rate for row, cost in pairs),
        "cap_bound": cap_bound,
    }
