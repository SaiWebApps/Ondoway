"""Look every checked fact up online before any story is written, and say how to tell it.

Every other check compares a text with its book, so a fact the book gets wrong, or one that
has stopped being true since it was printed, passes them all. `ask(questions, today, client)`
gives each story's facts to the checker, with every book's year and today's date, and the
checker searches the web. For every fact it answers with a look-up (`lookups.Lookup`): how
sure the fact is, the sentence to tell, holding only what was confirmed, and the pages used.
The sentence is all the writer sees, so what the look-up found always reaches the story.

A story's facts are looked up together, so one correction reaches every fact that repeats
the detail. A request that fails, or whose answer leaves a fact unsettled, is asked once more;
a story with no usable answer after that is returned as unanswered, and the caller must not
tell it unchecked.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from src.ingest import llm, model, prompts
from src.ingest.decompose import extract_json_object
from src.ingest.judge_claims import JudgedClaim
from src.ingest.lookups import Lookup

#: Output tokens requested for one story's look-ups, after the checker's thinking
#: (tests/test_ingest_output_caps.py).
TODAY_MAX_TOKENS: int = 16_000

#: What the estimate prices per story: a telling, its sources and a reason for each fact.
TODAY_EXPECTED_OUTPUT_TOKENS: int = 3_000

#: What the estimate prices per story in searches.
TODAY_EXPECTED_SEARCHES: int = 5

#: A look-up runs the checker again after each round of searches, and every run re-reads the
#: whole look-up so far. The estimate prices the runs of one story's look-up, ...
TODAY_EXPECTED_PASSES: int = 4

#: ... what each run reads besides the pages (the instructions and its own earlier writing),
TODAY_PASS_TOKENS: int = 3_900

#: ... the pages one search brings back,
TODAY_PAGE_TOKENS: int = 8_200

#: ... and how many times, across all the runs, a search's pages are read.
TODAY_EXPECTED_PAGE_READS: int = 12

#: The share of a look-up's input its later runs read back from the cache, as measured on a
#: look-up with the cache on; the rest is written to the cache.
TODAY_CACHED_SHARE: float = 0.7

TODAY_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="TODAY",
        role="narration_judge",
        calls_per_unit=1,
        overhead_tokens=TODAY_EXPECTED_PASSES * TODAY_PASS_TOKENS
        + TODAY_EXPECTED_PAGE_READS * TODAY_PAGE_TOKENS,
        expected_output_tokens=TODAY_EXPECTED_OUTPUT_TOKENS,
        searches_per_unit=TODAY_EXPECTED_SEARCHES,
        cached_share=TODAY_CACHED_SHARE,
    ),
)


@dataclass(frozen=True)
class Question:
    """One story's facts, each with the sentence of its book it came from."""

    key: str
    place: str
    title: str
    facts: tuple[tuple[JudgedClaim, str], ...]
    #: The tellings already settled in this story, by a person or an earlier check.
    settled: tuple[str, ...] = ()


@dataclass(frozen=True)
class LookedUp:
    """One fact's look-up, and the checker's reason, kept for the record only."""

    lookup: Lookup
    why: str


#: One story's look-ups, by claim id.
Found = dict[str, LookedUp]


def custom_id(question: Question, attempt: int) -> str:
    """The Batch API custom_id of one story's facts on one attempt."""
    told = "\n".join(
        [*(claim.draft.text for claim, _words in question.facts), *question.settled]
    )
    digest = hashlib.sha256(f"{question.key}:{told}".encode()).hexdigest()
    return f"t{digest[:24]}-j{attempt}"


def _handles(question: Question) -> dict[str, tuple[JudgedClaim, str]]:
    return {f"f{n:02d}": fact for n, fact in enumerate(question.facts, 1)}


def _prompt(question: Question, today: date) -> str:
    return prompts.render_look_up(question.place, question.title, f"{today.day} {today:%B %Y}", [
        (ref, model.as_of_year(claim.draft.source.as_of), claim.draft.text, words)
        for ref, (claim, words) in _handles(question).items()
    ], question.settled)


def _read(text: str, question: Question, today: date) -> Found | None:
    """Every fact's look-up, or None unless the answer settles each fact exactly once."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("facts"), list):
        return None
    handles, found = _handles(question), {}
    for raw in parsed["facts"]:
        if not isinstance(raw, dict) or raw.get("fact") not in handles:
            return None
        if raw.get("label") not in prompts.LOOK_UP_LABELS or not isinstance(raw.get("why"), str):
            return None
        sources, tell = raw.get("sources"), raw.get("tell")
        if not isinstance(tell, str) or not isinstance(sources, list):
            return None
        claim, _words = handles[raw["fact"]]
        try:
            lookup = Lookup(
                fact=claim.draft.text, label=raw["label"], tell=tell.strip() or None,
                source=tuple(str(url) for url in sources), checked_on=today.isoformat(),
            )
        except ValidationError:
            return None
        if claim.draft.claim_id in found:
            return None
        found[claim.draft.claim_id] = LookedUp(lookup, raw["why"])
    return found if len(found) == len(handles) else None


def ask(
    questions: Sequence[Question], today: date, client: llm.ModelClient
) -> tuple[dict[str, Found], dict[str, str]]:
    """Every story's look-ups, and why each unanswered story has none."""
    found: dict[str, Found] = {}
    waiting, unanswered = list(questions), {}
    for attempt in (1, 2):
        if not waiting:
            break
        answered, unanswered = _ask_round(waiting, today, client, attempt)
        found |= answered
        waiting = [question for question in waiting if question.key in unanswered]
    return found, unanswered


def _ask_round(
    questions: Sequence[Question], today: date, client: llm.ModelClient, attempt: int
) -> tuple[dict[str, Found], dict[str, str]]:
    try:
        answers = client.complete_batch(
            role="narration_judge",
            prompts=[(custom_id(q, attempt), _prompt(q, today)) for q in questions],
            schema=None,
            phase="TODAY",
            max_tokens=TODAY_MAX_TOKENS,
        )
    except llm.LlmError:
        raise
    except ValueError as exc:
        return {}, {question.key: f"transport: {exc}" for question in questions}
    found: dict[str, Found] = {}
    failed: dict[str, str] = {}
    for question in questions:
        answer = answers[custom_id(question, attempt)]
        if isinstance(answer, llm.BatchFailure):
            failed[question.key] = f"transport: {answer.result_type} {answer.error_message or ''}"
            continue
        read = _read(answer.text, question, today)
        if read is None:
            failed[question.key] = "the look-up did not settle every fact"
        else:
            found[question.key] = read
    return found, failed
