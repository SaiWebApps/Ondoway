"""P5 check the narration: a second model reads each whole story against its claims.

`check_stories(items, client)` checks every story it is given, one Batch API round per
stage under the `narration_judge` role (never the author's model: llm's
judge-independence gate refuses that at construction and response time). Each request
carries one story whole: its claims, the book's full sentences they came from, and the
narration. The judge names the sentences that say more than the claims, tell something
temporary or unfinished as settled, or read badly.

A story with a flagged sentence is rewritten once by its author, with every flagged
sentence and reason quoted back, and checked again. One flagged twice is held.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from src.ingest import gates, llm, model, prompts
from src.ingest.decompose import extract_json_object
from src.ingest.group import Story
from src.ingest.judge_claims import JudgedClaim
from src.ingest.narrate import (
    P4_EXPECTED_OUTPUT_TOKENS,
    BeatHeld,
    Emit,
    NarrationDraft,
    ask_author,
    book_phrases,
    claim_texts,
    copied_runs,
    draft_from,
    emitter,
    narration_gates,
    only_copying,
    reword_copied,
    told_line,
    told_lines,
)

#: Output tokens requested for one story's check: the flags, after the thinking the
#: judge does first (tests/test_ingest_output_caps.py).
P5_MAX_TOKENS: int = 16_000

#: What the estimate prices per story checked: most answers are an empty list.
P5_EXPECTED_OUTPUT_TOKENS: int = 150


class JudgedNarration(BaseModel):
    """What P5 produced: the record's narration, its duration, and whether
    the beat is held for review."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    narration: model.Narration
    duration_sec: int
    review: model.Review
    #: What a held narration failed on: the refused sentences and the copied phrases.
    failed_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class StoryToCheck:
    """One story as P5 reads it. `passages` are the chapters its claims cite."""

    key: str
    story: Story
    draft: NarrationDraft
    claims: Sequence[JudgedClaim]
    passages: Sequence[str]


#: The P5 cost-estimate plan, priced PER STORY: the check, the author's one rewrite,
#: and the second check. The rates in `pricing.WRITE_PLAN`
#: weigh the last two.
P5_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="P5",
        role="narration_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.CHECK_STORY_PROMPT) // 4),
        expected_output_tokens=P5_EXPECTED_OUTPUT_TOKENS,
    ),
    llm.PhaseCall(
        phase="P4",
        role="author",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.NARRATE_REVISE_PROMPT) // 4),
        expected_output_tokens=P4_EXPECTED_OUTPUT_TOKENS,
    ),
    llm.PhaseCall(
        phase="P5",
        role="narration_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.CHECK_STORY_PROMPT) // 4),
        expected_output_tokens=P5_EXPECTED_OUTPUT_TOKENS,
    ),
)

#: A refused sentence and why, quoted back to the author.
Refusal = tuple[str, str]


#: Why a story whose every claim is about something temporary does not play.
OUT_OF_DATE = "out_of_date: every fact is about a closure, a renovation or a temporary move"


def parse_check(text: str) -> tuple[list[Refusal], bool] | None:
    """Turn one raw P5 answer into its refused sentences and whether the story is only
    about something temporary, or None."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"flags", "only_temporary"}:
        return None
    if not isinstance(parsed["flags"], list) or not isinstance(parsed["only_temporary"], bool):
        return None
    refusals: list[Refusal] = []
    for flag in parsed["flags"]:
        if not isinstance(flag, dict) or set(flag.keys()) != {"sentence", "why", "kind"}:
            return None
        if flag["kind"] not in prompts.FLAG_KINDS:
            return None
        if not isinstance(flag["sentence"], str) or not isinstance(flag["why"], str):
            return None
        refusals.append((flag["sentence"], f"{flag['kind']}: {flag['why']}"))
    return refusals, parsed["only_temporary"]


def sentences(text: str) -> list[str]:
    """The narration's sentences, as a verdict counts them."""
    return [text[begin:end].strip() for begin, end in model.sentence_bounds(text)]


def check_custom_id(key: str, draft: NarrationDraft, attempt: int) -> str:
    """The Batch API custom_id for checking one story on one attempt: bound to the
    story and its claims, and well under the API's 64 characters."""
    digest = hashlib.sha256(f"{key}:{draft.claims_hash}".encode()).hexdigest()
    return f"n{digest[:24]}-j{attempt}"


def _prompt(item: StoryToCheck) -> str:
    claims = []
    for claim in item.claims:
        if claim.corrected_from:
            claims.append((told_line(claim), [prompts.CORRECTED_WORDS]))
            continue
        words = [
            next(
                (
                    gates.book_sentences(span, passage)
                    for passage in item.passages
                    if gates.locate_raw_span(span, passage) is not None
                ),
                " ".join(span.split()),
            )
            for span in (source.span for source in claim.sources)
        ]
        claims.append((told_line(claim), words))
    return prompts.render_check_story(
        item.story.place, item.story.title, claims, item.draft.text
    )


@dataclass(frozen=True)
class Checked:
    refusals: list[Refusal]
    model_id: str
    only_temporary: bool = False


def flag_sentences(
    items: Sequence[StoryToCheck], client: llm.ModelClient, attempt: int
) -> tuple[dict[str, Checked], dict[str, str]]:
    """One batch round over every item. Returns each story's refused sentences, and the
    stories this round could not answer with the reason: a dead request or an unreadable
    answer fails its own story, never the others."""
    if not items:
        return {}, {}
    try:
        completions = client.complete_batch(
            role="narration_judge",
            prompts=[(check_custom_id(i.key, i.draft, attempt), _prompt(i)) for i in items],
            schema=prompts.P5_FLAGS_SCHEMA,
            phase="P5",
            max_tokens=P5_MAX_TOKENS,
        )
    except llm.LlmError:
        raise
    except ValueError as exc:
        return {}, {item.key: f"transport: {exc}" for item in items}
    checked: dict[str, Checked] = {}
    failed: dict[str, str] = {}
    for item in items:
        custom_id = check_custom_id(item.key, item.draft, attempt)
        answer = completions[custom_id]
        if isinstance(answer, llm.BatchFailure):
            detail = f": {answer.error_message}" if answer.error_message else ""
            failed[item.key] = f"transport: batch unit {custom_id!r} {answer.result_type}{detail}"
            continue
        answered = parse_check(answer.text)
        if answered is None:
            failed[item.key] = (
                "schema: the judge's answer was not valid JSON matching the P5 flags schema"
            )
            continue
        refusals, only_temporary = answered
        checked[item.key] = Checked(refusals, answer.model_id, only_temporary)
    return checked, failed


def _flagged(
    items: Sequence[StoryToCheck], client: llm.ModelClient, attempt: int
) -> tuple[dict[str, Checked], dict[str, str]]:
    """`flag_sentences`, with a story that got no answer asked about once more: a check
    costs less than writing the story again."""
    checked, failed = flag_sentences(items, client, attempt)
    if failed:
        found, failed = flag_sentences([i for i in items if i.key in failed], client, attempt)
        checked |= found
    return checked, failed


def _with_address_refusals(item: StoryToCheck, refusals: list[Refusal]) -> list[Refusal]:
    """The judge's refusals plus, in code, every sentence voicing an address that an
    address-only claim gives (`gates.place_address_sentences`) that the judge did not
    already refuse."""
    already = {sentence for sentence, _reason in refusals}
    return refusals + [
        (sentence, reason)
        for sentence, reason in gates.place_address_sentences(
            sentences(item.draft.text), claim_texts(item.claims), item.story.place
        )
        if sentence not in already
    ]


def _judged(
    draft: NarrationDraft, checked: Checked, flags: list[str], failed_on: Sequence[str] = ()
) -> JudgedNarration:
    """The narration with its verdict. A flagged sentence that is not one of the
    narration's own still counts against it."""
    total = len(sentences(draft.text))
    refused = min(total, len({sentence for sentence, _reason in checked.refusals}))
    narration = model.Narration(
        text=draft.text,
        claims_hash=draft.claims_hash,
        author_model=draft.author_model,
        verdict=model.NarrationVerdict(
            judge_model=checked.model_id,
            sentences_entailed=total - refused,
            sentences_total=total,
            bound_to=model.bind(draft.text),
        ),
        flags=list(flags),
    )
    review = model.Review(held=bool(flags), reason="; ".join(flags) if flags else None)
    return JudgedNarration(
        narration=narration, duration_sec=draft.duration_sec, review=review,
        failed_on=tuple(failed_on),
    )


def _not_entailed(refusals: Sequence[Refusal]) -> list[str]:
    return [f"not_entailed: {sentence!r}: {reason}" for sentence, reason in refusals]


def check_stories(
    items: Sequence[StoryToCheck],
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
    publishers: Sequence[str] = (),
) -> tuple[dict[str, JudgedNarration], dict[str, str]]:
    """Check every story; see the module docstring. Returns `(judged by key, reason by
    key)`, the second holding the stories no answer came back for and the ones that are
    only about something temporary (`OUT_OF_DATE`).

    A story flagged twice comes back judged and held, with one `not_entailed` flag per
    refused sentence. A rewrite that fails the code gate is never checked: the story is
    held with the first text, the only one a judge saw. The claims are never touched.

    A rewrite only the address check asked for that then fails keeps the first text,
    unheld: a bare location line is never worth a story.
    """
    emit = emitter(events)
    judged: dict[str, JudgedNarration] = {}
    failed: dict[str, str] = {}

    def lose(item: StoryToCheck, reason: str) -> None:
        failed[item.key] = f"P5 {reason}"
        _emit_held(emit, item, failed[item.key])

    def hold_judged(item: StoryToCheck, result: JudgedNarration) -> None:
        judged[item.key] = result
        _emit_held(emit, item, result.review.reason)

    def keep_first(item: StoryToCheck, why: str) -> None:
        emit("address_kept", {"story_slug": item.story.story_slug, "why": why})
        judged[item.key] = _judged(item.draft, first[item.key], [])

    first, unanswered = _flagged(items, client, attempt=1)
    address_only: set[str] = set()
    rewritten: list[StoryToCheck] = []
    by_key = {item.key: item for item in items}
    for item in items:
        if item.key in unanswered:
            lose(item, unanswered[item.key])
            continue
        if first[item.key].only_temporary:
            failed[item.key] = OUT_OF_DATE
            continue
        refusals = _with_address_refusals(item, first[item.key].refusals)
        if not refusals:
            judged[item.key] = _judged(item.draft, first[item.key], [])
            continue
        if not first[item.key].refusals:
            address_only.add(item.key)
        _emit_refusals(emit, item, 1, refusals)
        try:
            rewrite = _rewrite(emit, item, refusals, client)
        except BeatHeld as held:
            if item.key in address_only:
                keep_first(item, "transport")
            else:
                failed[item.key] = held.reason
            continue
        gate_reasons = narration_gates(
            rewrite.text, item.passages, publishers, claim_texts(item.claims)
        )
        if only_copying(gate_reasons) and item.key not in address_only:
            try:
                text, gate_reasons = reword_copied(
                    emit, item.story, client, rewrite.text, item.claims, item.passages,
                    publishers, phase="P5",
                )
            except BeatHeld as held:
                failed[item.key] = held.reason
                continue
            rewrite = draft_from(text, item.claims, rewrite.author_model)
        if not gate_reasons:
            rewritten.append(
                StoryToCheck(item.key, item.story, rewrite, item.claims, item.passages)
            )
            continue
        emit("narration_refused", {
            "story_slug": item.story.story_slug, "attempt": 2, "reasons": list(gate_reasons),
        })
        if item.key in address_only:
            keep_first(item, "gate")
            continue
        flags = _not_entailed(refusals) + [f"gate: {reason}" for reason in gate_reasons]
        copied = [run["text"] for run in copied_runs(rewrite.text, item.passages)]
        hold_judged(item, _judged(
            item.draft, first[item.key], flags, copied or [s for s, _reason in refusals]
        ))

    second, unanswered = _flagged(rewritten, client, attempt=2)
    for item in rewritten:
        original = by_key[item.key]
        if item.key in unanswered:
            if item.key in address_only:
                keep_first(original, "transport")
            else:
                lose(item, unanswered[item.key])
            continue
        refusals = second[item.key].refusals
        if not refusals:
            judged[item.key] = _judged(item.draft, second[item.key], [])
            continue
        _emit_refusals(emit, item, 2, refusals)
        if item.key in address_only:
            keep_first(original, "judge")
            continue
        hold_judged(item, _judged(
            item.draft, second[item.key], _not_entailed(refusals), [s for s, _why in refusals]
        ))
    return judged, failed


def _emit_held(emit: Emit, item: StoryToCheck, reason: str | None) -> None:
    emit("beat_held", {"story_slug": item.story.story_slug, "phase": "P5", "reason": reason})


def _emit_refusals(
    emit: Emit, item: StoryToCheck, attempt: int, refusals: Sequence[Refusal]
) -> None:
    for sentence, reason in refusals:
        emit("sentence_refused", {
            "story_slug": item.story.story_slug, "attempt": attempt, "sentence": sentence,
            "reason": reason,
        })


def _rewrite(
    emit: Emit, item: StoryToCheck, refusals: list[Refusal], client: llm.ModelClient
) -> NarrationDraft:
    """The author's one rewrite, with every refused sentence quoted back."""
    text, author_model = ask_author(
        emit,
        item.story,
        client,
        prompts.render_narrate_revise(
            item.story.place, item.story.title, told_lines(item.claims), item.draft.text,
            refusals, book_phrases(item.claims, item.passages),
        ),
        phase="P5",
    )
    return draft_from(text, item.claims, author_model)
