"""P3 judge claims: a second model decides whether each claim is entailed.

Docs/ingestion/rebuild-spec.md §3 (P3) and CONTEXT.md pin the shapes below.

`judge_claims(story, claims, unit, client)` judges the story's own claims
in one Batch API round under the `claim_judge` role (never the author's
model — llm's judge-independence gate refuses that at both construction
and response time) and returns a `JudgedClaim` per surviving claim: the
`ClaimDraft` it judged plus a `model.Verdict` bound by SHA-256 to exactly
the text and span it judged (`model.bind(text, span)` — the same binding
the slice-1 validator recomputes as VERDICT_UNBOUND) and stamped with the
model id the RESPONSE reported, never the configured one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict

from src.ingest import llm, model, prompts
from src.ingest.decompose import ClaimDraft, UnitHeld, extract_json_object
from src.ingest.gates import (
    KIND_RESPONSE_VALUES,
    claim_gates,
    default_kind,
    ground_span,
    locate_span,
    span_in_unit,
)
from src.ingest.group import Story
from src.ingest.unit import Unit
from src.tour.claim_dedup import _signature

#: Output tokens requested for one P3 verdict — a boolean and a sentence.
P3_MAX_TOKENS: int = 400

#: Output tokens requested for the author's single restate of one claim.
P3_RESTATE_MAX_TOKENS: int = 8_000  # thinking-inclusive; tests/test_ingest_output_caps.py

#: What the estimate prices per restate — a projection: one claim plus
#: thinking at ~1x (Opus).
P3_RESTATE_EXPECTED_OUTPUT_TOKENS: int = 2_300  # measured: ~2,255 per restate on job 1

#: Output tokens requested for one unit's omission findings.
P3_OMISSIONS_MAX_TOKENS: int = 8_000  # a whole passage's uncarried facts; test_ingest_output_caps

#: What the estimate prices per omission check — a projection: a few
#: dozen findings with spans (Haiku, no thinking).
P3_OMISSIONS_EXPECTED_OUTPUT_TOKENS: int = 2_000

#: Characters of `Unit.key` kept in a P3 custom_id: the key prefix plus
#: `-{claim_id}-jN` must fit the Batch API's 64-character limit.
_CUSTOM_ID_KEY_CAP = 48

#: How sure a fact is, which decides how a story may say it: plainly; with its time, since
#: it was true once and is different now; as a tale that may not have happened; as a film's
#: or a book's story; or with both views, since real sources disagree.
FactLabel = Literal["fact", "changed", "legend", "fiction", "disputed"]


class JudgedClaim(BaseModel):
    """A claim that survived P3, with the verdict that let it through."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    draft: ClaimDraft
    verdict: model.Verdict
    #: The other books that say exactly the same thing, found when the facts of a place
    #: are matched (`match`). Empty for a claim fresh from P3.
    also_told_by: tuple[model.Source, ...] = ()
    #: The book's year, when the fact was true then and may be over now: it is told as of
    #: that year. Facts written before the look-up step carry it; a look-up clears it
    #: (`lookups.settled`). None for a fact that can be told as it stands.
    dated: int | None = None
    #: Where a correction came from and when it was looked up (`lookups`), for a fact its
    #: book gets wrong. Its text is then the correction, not what the book says.
    corrected_from: tuple[str, ...] = ()
    corrected_on: str | None = None
    #: How sure the fact is, set by its look-up (`lookups`); "fact" until one says otherwise.
    label: FactLabel = "fact"

    @property
    def sources(self) -> tuple[model.Source, ...]:
        """Every book that states the claim, its own first."""
        return (self.draft.source, *self.also_told_by)


#: The P3 cost-estimate plan, priced PER CLAIM (estimate it over the
#: claims' texts): the first judge call, the author's restate, the
#: re-judge, and the second look at a refused claim as written. The last
#: three rows are a CEILING — every claim is priced as if refused once;
#: the rates in `pricing.BOOK_PLAN` weigh them by the measured refusal rate.
P3_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="P3",
        role="claim_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.JUDGE_CLAIM_PROMPT) // 4),
        expected_output_tokens=P3_MAX_TOKENS,
    ),
    llm.PhaseCall(
        phase="P1",
        role="author",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.RESTATE_PROMPT) // 4),
        expected_output_tokens=P3_RESTATE_EXPECTED_OUTPUT_TOKENS,
    ),
    llm.PhaseCall(
        phase="P3",
        role="claim_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.JUDGE_CLAIM_PROMPT) // 4),
        expected_output_tokens=P3_MAX_TOKENS,
    ),
    # The second look at a refused claim AS WRITTEN, before any restate
    # (job B, 2026-09-21: 37 of 38 first refusals were SUPPORTED).
    llm.PhaseCall(
        phase="P3",
        role="claim_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.JUDGE_CLAIM_PROMPT) // 4),
        expected_output_tokens=P3_MAX_TOKENS,
    ),
)

#: The omission check's plan, priced PER UNIT (estimate it over unit texts).
OMISSIONS_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="P3",
        role="claim_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.OMISSIONS_PROMPT) // 4),
        expected_output_tokens=P3_OMISSIONS_EXPECTED_OUTPUT_TOKENS,
    ),
)


def judge_custom_id(unit: Unit, claim_id: str, attempt: int) -> str:
    """The Batch API custom_id for judging one claim on one attempt."""
    return f"{unit.key[:_CUSTOM_ID_KEY_CAP]}-{claim_id}-j{attempt}"


def rejudge_custom_id(unit: Unit, claim_id: str) -> str:
    """The Batch API custom_id for judging a refused claim a second time AS
    WRITTEN, before any restate — its own suffix, so batch recovery and a
    resume never confuse it with the restated claim's `-j2`."""
    return f"{unit.key[:_CUSTOM_ID_KEY_CAP]}-{claim_id}-k1"


def restate_custom_id(unit: Unit, claim_id: str) -> str:
    """The Batch API custom_id for the author's single restate of one claim."""
    return f"{unit.key[:_CUSTOM_ID_KEY_CAP]}-{claim_id}-r1"


def omissions_custom_id(unit: Unit) -> str:
    """The Batch API custom_id for the unit's one omission check."""
    return f"{unit.key[:_CUSTOM_ID_KEY_CAP]}-om1"


#: The kinds the judge may answer (CONTEXT.md); never `ambiguous` — the
#: judge is asked to decide, and the prompt tells it unclear means state.
VERDICT_KINDS: tuple[str, str, str] = ("event", "state", "belief")


def parse_verdict(text: str) -> dict | None:
    """Turn one raw P3 answer into `{'entailed': bool, 'reason': str,
    'kind': str}`, or None (a missing kind is not a verdict: the schema
    requires it, so an answer without one did not come from the schema)."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"entailed", "reason", "kind"}:
        return None
    if not isinstance(parsed["entailed"], bool) or not isinstance(parsed["reason"], str):
        return None
    if parsed["kind"] not in VERDICT_KINDS:
        return None
    return parsed


def parse_omissions(text: str) -> tuple[list[dict], list[dict]] | None:
    """Turn one raw coverage answer into `(omitted, compound)` — its
    `[{fact, span}, ...]` and `[{claim_id, facts}, ...]` lists — or None.

    Empty lists are valid answers. An answer without `compound` (the shape
    before slice 10) reads as nothing compound; a single malformed item in
    either list makes the whole answer unreadable.
    """
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) not in (
        {"omitted"},
        {"omitted", "compound"},
    ):
        return None
    omitted, compound = parsed["omitted"], parsed.get("compound", [])
    if not isinstance(omitted, list) or not isinstance(compound, list):
        return None
    for item in omitted:
        if not isinstance(item, dict) or set(item.keys()) != {"fact", "span"}:
            return None
        if not isinstance(item["fact"], str) or not isinstance(item["span"], str):
            return None
    for item in compound:
        if not isinstance(item, dict) or set(item.keys()) != {"claim_id", "facts"}:
            return None
        if not isinstance(item["claim_id"], str) or not isinstance(item["facts"], list):
            return None
        if not all(isinstance(fact, str) for fact in item["facts"]):
            return None
    return omitted, compound


def parse_restated(text: str) -> dict | None:
    """Turn one raw restate answer into a `{text, kind, span}` item, or None."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"text", "kind", "span"}:
        return None
    if not isinstance(parsed["text"], str) or not isinstance(parsed["span"], str):
        return None
    if parsed["kind"] not in KIND_RESPONSE_VALUES:
        return None
    return parsed


Emit = Callable[[str, dict], None]


def _hold(emit: Emit, unit: Unit, reason: str, cause: BaseException | None = None) -> NoReturn:
    """Emit `unit_held` and raise `UnitHeld` for phase P3."""
    emit("unit_held", {"unit_key": unit.key, "phase": "P3", "reason": reason})
    raise UnitHeld(unit.key, "P3", reason) from cause


def _batch(
    emit: Emit,
    unit: Unit,
    client: llm.ModelClient,
    *,
    role: str,
    prompts_: Sequence[tuple[str, str]],
    schema: dict,
    phase: str,
    max_tokens: int,
    failures: dict[str, str] | None = None,
) -> dict[str, llm.Completion]:
    """One batch round with the same failure contract as decompose(): an
    `llm.EmptyCompletion`/`llm.TruncatedCompletion`, a raw (non-LlmError)
    `ValueError`, or a `BatchFailure` for any unit holds the unit; any other
    `llm.LlmError` (EstimateNotPrinted, MockScriptExhausted, JudgeIsAuthor,
    ...) is a programming error and propagates as itself.

    When `failures` is given, a `BatchFailure` for ONE request is recorded
    there (custom_id -> reason) and left out of the result instead of holding
    the unit — the round now carries every story of the unit, so one dead
    request must not cost the other 42. A failure of the ROUND itself still
    holds the unit either way."""
    try:
        results = client.complete_batch(
            role=role, prompts=prompts_, schema=schema, phase=phase, max_tokens=max_tokens
        )
    except (llm.EmptyCompletion, llm.TruncatedCompletion) as exc:
        _hold(emit, unit, f"transport: {exc}", exc)
    except llm.LlmError:
        raise
    except ValueError as exc:
        _hold(emit, unit, f"transport: {exc}", exc)

    completions: dict[str, llm.Completion] = {}
    for custom_id, _prompt in prompts_:
        answer = results[custom_id]
        if isinstance(answer, llm.BatchFailure):
            detail = f": {answer.error_message}" if answer.error_message else ""
            reason = f"transport: batch unit {custom_id!r} {answer.result_type}{detail}"
            if failures is None:
                _hold(emit, unit, reason)  # NoReturn
            else:
                failures[custom_id] = reason
                continue
        completions[custom_id] = answer
    return completions


def _judge_round(
    emit: Emit,
    drafts: Sequence[ClaimDraft],
    unit: Unit,
    client: llm.ModelClient,
    attempt: int,
    failures: dict[str, str] | None = None,
    custom_id: Callable[[str], str] | None = None,
) -> dict[str, dict]:
    """One P3 batch round over `drafts`; returns each claim id's parsed
    verdict (plus the response's model id). An unreadable verdict holds
    the unit: a judge that cannot answer the schema is a broken judge, not
    a refused claim."""
    def id_of(claim_id: str) -> str:
        if custom_id is not None:
            return custom_id(claim_id)
        return judge_custom_id(unit, claim_id, attempt)

    completions = _batch(
        emit,
        unit,
        client,
        role="claim_judge",
        prompts_=[
            (
                id_of(draft.claim_id),
                prompts.render_judge_claim(draft.text, draft.source.span, unit.text),
            )
            for draft in drafts
        ],
        schema=prompts.P3_VERDICT_SCHEMA,
        phase="P3",
        max_tokens=P3_MAX_TOKENS,
        failures=failures,
    )
    verdicts: dict[str, dict] = {}
    for draft in drafts:
        answer = completions.get(id_of(draft.claim_id))
        if answer is None:  # its request failed and was isolated by `failures`
            continue
        parsed = parse_verdict(answer.text)
        if parsed is None:
            _hold(
                emit,
                unit,
                f"schema: the judge's answer for claim {draft.claim_id} was not valid "
                "JSON matching the P3 verdict schema",
            )
        verdicts[draft.claim_id] = {**parsed, "model_id": answer.model_id}
    return verdicts


def _restate_round(
    emit: Emit,
    refused: Sequence[tuple[ClaimDraft, str]],
    unit: Unit,
    client: llm.ModelClient,
    failures: dict[str, str] | None = None,
    others: Mapping[str, Sequence[str]] | None = None,
) -> list[ClaimDraft]:
    """The single author re-ask for every refused claim, in one P1 batch, each
    shown its story's other claims (`others`, by claim id) so the restate never
    states one of them again.
    An unreadable restate holds the unit, same as an unreadable P1 answer
    on its second attempt would. With `failures`, a per-request transport
    failure is isolated to its story by the caller instead (the round now
    carries every story of the unit)."""
    completions = _batch(
        emit,
        unit,
        client,
        role="author",
        prompts_=[
            (
                restate_custom_id(unit, draft.claim_id),
                prompts.render_restate(
                    draft.text, draft.source.span, reason, unit.text,
                    (others or {}).get(draft.claim_id, ()),
                ),
            )
            for draft, reason in refused
        ],
        schema=prompts.P3_RESTATE_SCHEMA,
        phase="P1",
        max_tokens=P3_RESTATE_MAX_TOKENS,
        failures=failures,
    )
    restated: list[ClaimDraft] = []
    for draft, _reason in refused:
        answer = completions.get(restate_custom_id(unit, draft.claim_id))
        if answer is None:  # its request failed and was isolated by `failures`
            continue
        item = parse_restated(answer.text)
        if item is None:
            _hold(
                emit,
                unit,
                f"schema: the author's restate of claim {draft.claim_id} was not valid "
                "JSON matching the restate schema",
            )
        restated.append(
            ClaimDraft(
                claim_id=draft.claim_id,
                text=item["text"],
                kind=default_kind(item["kind"]),
                source=unit.source(ground_span(item["span"], unit.text)),
            )
        )
    return restated


def _rekind(
    emit: Emit, unit: Unit, by_id: dict[str, ClaimDraft], verdicts: dict[str, dict]
) -> None:
    """Apply the judge's kind reading: a claim whose kind differs from the
    judge's is re-kinded in place (`claim_rekinded`), never refused."""
    for claim_id, verdict in verdicts.items():
        draft = by_id[claim_id]
        if verdict["kind"] == draft.kind:
            continue
        emit(
            "claim_rekinded",
            {"unit_key": unit.key, "claim_id": claim_id, "from": draft.kind, "to": verdict["kind"]},
        )
        by_id[claim_id] = draft.model_copy(update={"kind": verdict["kind"]})


def _judged(draft: ClaimDraft, verdict: dict) -> JudgedClaim:
    return JudgedClaim(
        draft=draft,
        verdict=model.Verdict(
            judge_model=verdict["model_id"],
            entailed=verdict["entailed"],
            bound_to=model.bind(draft.text, draft.source.span),
        ),
    )


def judge_unit(
    stories: Sequence[Story],
    claims: Sequence[ClaimDraft],
    unit: Unit,
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
) -> dict[str, list[JudgedClaim]]:
    """Judge EVERY story of a unit, in one round per stage, and return each
    story's judged claims by `story_slug`.

    The rounds and their semantics are exactly `judge_claims`'s — round 1,
    one restate of each refusal, round 2 of the survivors, a claim refused
    twice dropped — but the unit's stories share them. The runner used to
    call `judge_claims` per story, so a 43-story chunk bought 52 P3 rounds at
    a median 1.2 minutes each (job `32d5c8de…`, 2026-09-19: 2h12 of a 3h41
    run). Claim ids are unique within a unit (`gates.every_claim_once`), so
    the per-claim `custom_id`s never collide across stories and one round
    answers the whole unit. Same requests, same Batch API discount — only
    fewer round trips.

    A story whose claims are ALL dropped keeps its key with an empty list —
    the shape `judge_claims` returned for the same case — and P4 skips it.
    """
    return _judge_many(stories, claims, unit, client, events, isolate=True)


def judge_claims(
    story: Story,
    claims: Sequence[ClaimDraft],
    unit: Unit,
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
) -> list[JudgedClaim]:
    """Judge ONE story's claims; see the module docstring.

    Round 1 judges every claim of the story in one P3 batch. Each refused
    claim emits `claim_refused` and is restated ONCE by the author (one P1
    batch, the judge's reason quoted back via `prompts.render_restate`);
    each restated claim must pass `gates.claim_gates` (a failing one is
    dropped with the gate's reasons and never judged again); the survivors
    are judged in a second P3 batch and the round-two verdict is what comes
    out, bound to the restated text. A claim refused twice is dropped and
    logged (`claim_dropped`, the judge's second reason); a third call never
    happens. Surviving claims keep their ids — stories already reference
    them, so P3 never renumbers.

    One story is the degenerate case of `judge_unit`, which shares these
    rounds across every story of the unit; this signature is kept for
    calibration (`calibrate.py`'s `judge_claims` detector) and for callers
    that hold a single story.
    """
    # isolate=False: one story is the whole round, so a failed request IS a
    # failed unit — the contract this signature has always had.
    return _judge_many([story], claims, unit, client, events, isolate=False).get(
        story.story_slug, []
    )


def _judge_many(
    stories: Sequence[Story],
    claims: Sequence[ClaimDraft],
    unit: Unit,
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
    *,
    isolate: bool,
) -> dict[str, list[JudgedClaim]]:
    """The rounds themselves, over one story or every story of a unit.

    `isolate` decides what a per-request transport failure costs: the story
    that owns the claim (the unit round, where the alternative is losing every
    story) or the whole unit (one story, the historical contract)."""

    def emit(kind: str, payload: dict) -> None:
        if events is not None:
            events(kind, payload)

    ids_by_story: dict[str, list[str]] = {}
    by_id: dict[str, ClaimDraft] = {}
    drafts: list[ClaimDraft] = []
    for story in stories:
        own = [draft for draft in claims if draft.claim_id in story.claim_ids]
        ids_by_story[story.story_slug] = [draft.claim_id for draft in own]
        for draft in own:
            if draft.claim_id not in by_id:  # a claim belongs to exactly one story
                by_id[draft.claim_id] = draft
                drafts.append(draft)
    if not drafts:
        return {slug: [] for slug in ids_by_story}

    # Every round carries every story, so ONE dead request must not cost the
    # unit: isolate it to the story that owns the claim — the effect the
    # per-story loop had, where run._judge_stories caught UnitHeld per story.
    # EVERY round needs this, not just the first: the only P3 holds on record
    # (jobs e4572c53…, f3213d91…, five of them) are per-request transport
    # failures, and they can land in the restate or the re-judge just as well.
    story_of = {
        claim_id: slug for slug, claim_ids in ids_by_story.items() for claim_id in claim_ids
    }
    held: dict[str, str] = {}

    def absorb(failed: dict[str, str], claim_of: dict[str, str]) -> None:
        """Move this round's per-request failures onto their stories."""
        for custom_id, reason in failed.items():
            claim_id = claim_of.get(custom_id)
            if claim_id is None or story_of[claim_id] in held:
                continue
            slug = story_of[claim_id]
            held[slug] = reason
            emit("story_held", {"unit_key": unit.key, "story_slug": slug, "reason": reason})

    def surviving(items: Sequence[ClaimDraft]) -> list[ClaimDraft]:
        return [draft for draft in items if story_of[draft.claim_id] not in held]

    failures: dict[str, str] = {}
    isolated = failures if isolate else None
    verdicts = _judge_round(emit, drafts, unit, client, attempt=1, failures=isolated)
    absorb(failures, {judge_custom_id(unit, d.claim_id, 1): d.claim_id for d in drafts})
    drafts = surviving(drafts)
    _rekind(emit, unit, by_id, verdicts)

    judgeable = {draft.claim_id for draft in drafts}
    refused = [
        (by_id[claim_id], verdict["reason"])
        for claim_id, verdict in verdicts.items()
        if not verdict["entailed"] and claim_id in judgeable
    ]
    for draft, reason in refused:
        emit(
            "claim_refused",
            {
                "unit_key": unit.key,
                "claim_id": draft.claim_id,
                "attempt": 1,
                "reason": reason,
                "claim_text": draft.text,
                "span": draft.source.span,
            },
        )
    if refused:
        # Job B: 37 of 38 first refusals were SUPPORTED as written (blind
        # labels, Sonnet + fable). Judge the claim once more as written
        # before asking the author to rewrite it — the rewrite is where the
        # job lost facts and gained compounds.
        second_look_failures: dict[str, str] = {}
        second_look = _judge_round(
            emit,
            [draft for draft, _reason in refused],
            unit,
            client,
            attempt=1,
            failures=second_look_failures if isolate else None,
            custom_id=lambda claim_id: rejudge_custom_id(unit, claim_id),
        )
        absorb(
            second_look_failures,
            {rejudge_custom_id(unit, d.claim_id): d.claim_id for d, _reason in refused},
        )
        still_refused = []
        for draft, _reason in refused:
            verdict = second_look.get(draft.claim_id)
            if verdict is None:  # its request failed; its story is held
                continue
            emit(
                "claim_rejudged",
                {
                    "unit_key": unit.key,
                    "claim_id": draft.claim_id,
                    "entailed": verdict["entailed"],
                    "reason": verdict["reason"],
                },
            )
            if verdict["entailed"]:
                verdicts[draft.claim_id] = verdict
            else:
                still_refused.append((draft, verdict["reason"]))
        refused = [(d, r) for d, r in still_refused if story_of[d.claim_id] not in held]
    dropped: set[str] = set()
    if refused:
        restated = []
        restate_failures: dict[str, str] = {}
        restate_answers = _restate_round(
            emit, refused, unit, client, failures=restate_failures if isolate else None,
            others={
                draft.claim_id: [
                    by_id[other].text
                    for other in ids_by_story[story_of[draft.claim_id]]
                    if other != draft.claim_id
                ]
                for draft, _reason in refused
            },
        )
        absorb(
            restate_failures,
            {restate_custom_id(unit, d.claim_id): d.claim_id for d, _reason in refused},
        )
        original_of = {d.claim_id: d for d, _reason in refused}
        for draft in surviving(restate_answers):
            if span_in_unit(draft.source.span, unit.text) is not None:
                # Job B: five restates wrote literal escapes or garbage into a
                # span P1 had cited correctly. Keep the original's grounded
                # span; the round-two judge still decides the new text.
                emit(
                    "restate_span_replaced",
                    {
                        "unit_key": unit.key,
                        "claim_id": draft.claim_id,
                        "restated_span": draft.source.span,
                        "span": original_of[draft.claim_id].source.span,
                    },
                )
                draft = draft.model_copy(
                    update={"source": original_of[draft.claim_id].source}
                )
            by_id[draft.claim_id] = draft
            gate_reasons = claim_gates(draft.text, draft.source.span, unit.text)
            if gate_reasons:
                emit(
                    "claim_dropped",
                    {
                        "unit_key": unit.key,
                        "claim_id": draft.claim_id,
                        "claim_text": draft.text,
                        "reason": "; ".join(gate_reasons),
                    },
                )
                dropped.add(draft.claim_id)
                continue
            restated.append(draft)
        if restated:
            second_failures: dict[str, str] = {}
            second = _judge_round(
                emit,
                restated,
                unit,
                client,
                attempt=2,
                failures=second_failures if isolate else None,
            )
            absorb(
                second_failures,
                {judge_custom_id(unit, d.claim_id, 2): d.claim_id for d in restated},
            )
            restated = surviving(restated)
            verdicts.update(second)
            _rekind(emit, unit, by_id, second)
        for draft in restated:
            verdict = verdicts[draft.claim_id]
            if verdict["entailed"]:
                continue
            emit(
                "claim_refused",
                {
                    "unit_key": unit.key,
                    "claim_id": draft.claim_id,
                    "attempt": 2,
                    "reason": verdict["reason"],
                    "claim_text": draft.text,
                    "span": draft.source.span,
                },
            )
            emit(
                "claim_dropped",
                {
                    "unit_key": unit.key,
                    "claim_id": draft.claim_id,
                    "claim_text": draft.text,
                    "reason": verdict["reason"],
                },
            )
            dropped.add(draft.claim_id)

    return {
        slug: [
            _judged(by_id[claim_id], verdicts[claim_id])
            for claim_id in claim_ids
            if claim_id not in dropped and claim_id in verdicts
        ]
        if slug not in held
        else []
        for slug, claim_ids in ids_by_story.items()
    }


def omissions(
    unit: Unit,
    claims: Sequence[ClaimDraft],
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
) -> list[str]:
    """Facts the unit states that no claim carries, per the judge.

    One P3 batch call under `claim_judge` over the unit and its claims'
    texts. Every finding must cite a span the unit contains: located with
    `gates.locate_span`, which forgives a judge that straightened the
    passage's quotes or dashes and returns the passage's own text — so the
    span reported is verbatim even when the citation was not; a finding no
    fold locates (a paraphrase) is discarded and logged as
    `omission_ungrounded`, never returned — the judge may not invent an
    omission any more than the author may invent a claim. Grounded facts
    are returned and emitted once as `omissions_found` with their spans
    (only when there are any). Slice 10: the same answer names every claim
    that states more than one fact; each naming a claim id the unit has is
    emitted as `compound_found` (log-only — nothing re-asks on it yet).
    Transport failures and an unreadable answer hold the unit, exactly as
    `judge_claims` does. Re-asking P1 for the unit on a finding
    is the job runner's decision, not this function's.
    """

    def emit(kind: str, payload: dict) -> None:
        if events is not None:
            events(kind, payload)

    custom_id = omissions_custom_id(unit)
    completions = _batch(
        emit,
        unit,
        client,
        role="claim_judge",
        prompts_=[
            (custom_id, prompts.render_omissions([(c.claim_id, c.text) for c in claims], unit.text))
        ],
        schema=prompts.P3_OMISSIONS_SCHEMA,
        phase="P3",
        max_tokens=P3_OMISSIONS_MAX_TOKENS,
    )
    parsed = parse_omissions(completions[custom_id].text)
    if parsed is None:
        _hold(
            emit,
            unit,
            "schema: the judge's omission answer was not valid JSON matching the "
            "P3 omissions schema",
        )

    findings, compound = parsed
    texts = {c.claim_id: c.text for c in claims}
    bundled = []
    for item in compound:
        if item["claim_id"] not in texts:  # the judge may not invent a claim
            emit(
                "compound_unknown",
                {"unit_key": unit.key, "claim_id": item["claim_id"], "facts": item["facts"]},
            )
            continue
        bundled.append(
            {"claim_id": item["claim_id"], "text": texts[item["claim_id"]], "facts": item["facts"]}
        )
    if bundled:
        emit("compound_found", {"unit_key": unit.key, "claims": bundled})

    # A finding whose salient words are exactly a listed claim's is not an
    # omission (slice 10 job A: one such finding re-ran the whole unit).
    # Equality, never the overlap coefficient: a longer finding that adds a
    # fact contains a claim's words and must still come back.
    signatures = [(c.claim_id, _signature(c.text)) for c in claims]
    facts: list[str] = []
    spans: list[str] = []
    for finding in findings:
        fact_signature = _signature(finding["fact"])
        carrier = next(
            (cid for cid, sig in signatures if len(sig) >= 2 and sig == fact_signature), None
        )
        if carrier is not None:
            emit(
                "omission_already_carried",
                {"unit_key": unit.key, "fact": finding["fact"], "claim_id": carrier},
            )
            continue
        located = locate_span(finding["span"], unit.text)
        if located is None:
            reason = span_in_unit(finding["span"], unit.text) or (
                f"span_not_in_unit: {finding['span']!r} is not in the unit text"
            )
            emit(
                "omission_ungrounded",
                {"unit_key": unit.key, "fact": finding["fact"], "reason": reason},
            )
            continue
        facts.append(finding["fact"])
        spans.append(located)
    if facts:
        emit("omissions_found", {"unit_key": unit.key, "facts": list(facts), "spans": spans})
    return facts
