"""P4 narrate: the author writes a story's narration from its claim texts.

Docs/ingestion/rebuild-spec.md §3 (P4) and CONTEXT.md ("Narration") pin
the shapes below.

`narrate(story, claims, client)` renders `prompts.render_narrate` over
the story's judged claims' TEXTS — never a span, never the unit — and
makes one sync `client.complete()` call under the `author` role (P4 is
not one of `llm.BATCH_PHASES`). It returns a `NarrationDraft`: the text,
`model.claims_hash` over those texts, the author model id the RESPONSE reported, and the
spoken duration at `SPOKEN_WPM`.

A draft, not a `model.Narration`: that record requires a judge verdict,
which only P5 (`src/ingest/judge_narration.py`) can supply. Fabricating a
placeholder verdict here would be exactly the unbound verdict the slice-1
validator refuses.

The code gate (`narration_gates`) runs on every answer: no
`NARRATION_LIFT_GATE_RUN`-word (seven) run with ANY claim span outside an
attributed quotation or a proper name (owner ruling 2026-09-13; the validator's
floor is eight) (`model.lift_runs` per passage, every copied phrase reported at
once), no provenance leak
(`gates.provenance_leak`, with the publisher names the caller passes from
the source's manifest), no framing verb (`gates.framing`). A failing
answer emits `narration_refused` and buys exactly ONE re-ask
(`prompts.render_narrate_redo`, the refused text and every reason quoted
back). Both asks show the writer the claims' phrases that are the book's own
words (`book_phrases`). When only copying is left after that, the author writes just the
copying sentences again (`reword_copied`), twice at most. No sentence is ever cut: the
next one can depend on it. Any other failure, or copying that stays, emits `beat_held`
and raises `BeatHeld` with phase 'P4'.

`BeatHeld` subclasses `decompose.UnitHeld` so a runner that stops on a
held unit stops on a held beat too; its key is the story's slug, since a
narration is per beat, not per chunk.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NoReturn, TypeVar

from pydantic import BaseModel, ConfigDict

from src.ingest import gates, llm, model, prompts
from src.ingest.decompose import UnitHeld, extract_json_object
from src.ingest.group import Story
from src.ingest.judge_claims import JudgedClaim

#: Output tokens requested for one narration.
#: The narration lift run: OWNER RULINGS 2026-09-13 — seven words, not the
#: validator's eight-word floor, because on the first real job the book's own
#: seven-word phrase ("an eccentric German baroness named Hilla Rebay") reached
#: the listener under eight. Six was ruled first and refused 40% of job 1's
#: first-attempt narrations on ordinary phrasing; seven refused 20%.
NARRATION_LIFT_GATE_RUN: int = 7

P4_MAX_TOKENS: int = 16_000  # thinking-inclusive; tests/test_ingest_output_caps.py

#: What the estimate prices per narration: about 300 measured over 463 calls.
P4_EXPECTED_OUTPUT_TOKENS: int = 350

#: Words a minute of narrated speech. The same 150 the tour engine's
#: audio clock uses (`src.tour.routing.beat_spoken_seconds`'s fallback and
#: `src.tour.generation.SPOKEN_WPM`), spelled here rather than imported
#: because the corpus side never depends on the engine that consumes it.
SPOKEN_WPM: int = 150

class BeatHeld(UnitHeld):
    """A beat could not produce a usable narration after the single re-ask.

    `unit_key` (inherited) and `story_slug` are the same value: the beat is
    the item P4/P5 hold, and the story slug is its identity within a job.
    """

    def __init__(
        self, story_slug: str, phase: str, reason: str, failed_on: Sequence[str] = ()
    ) -> None:
        super().__init__(story_slug, phase, reason)
        self.story_slug = story_slug
        #: The phrases it failed on, when the reason is about what it said.
        self.failed_on = tuple(failed_on)


class NarrationDraft(BaseModel):
    """What P4 produced, before P5 has judged a sentence of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    claims_hash: str
    author_model: str
    duration_sec: int


#: The P4 cost-estimate plan, priced PER CLAIM TEXT (estimate it over the
#: story's claim texts): the first ask, and the one re-ask — a CEILING,
#: every story priced as if refused once, until slice 9 measures live
#: refusal rates.
P4_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="P4",
        role="author",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.NARRATE_PROMPT) // 4),
        expected_output_tokens=P4_EXPECTED_OUTPUT_TOKENS,
    ),
    llm.PhaseCall(
        phase="P4",
        role="author",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.NARRATE_REDO_PROMPT) // 4),
        expected_output_tokens=P4_EXPECTED_OUTPUT_TOKENS,
    ),
)


def duration_sec(text: str) -> int:
    """Spoken seconds of `text` at `SPOKEN_WPM` — the engine's own formula."""
    words = len(text.split())
    return round(words / SPOKEN_WPM * 60)


#: A JSON escape the author double-escaped ("Carr\\u00e8re"), which json.loads leaves as
#: six literal characters a voice reads out as code (job-B replays r1-r4, 2026-10-01).
_LITERAL_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def parse_narration(text: str) -> str | None:
    """Turn one raw P4 answer into its narration text, or None. A literal \\uXXXX
    escape left in the text is decoded to its character."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"narration"}:
        return None
    if not isinstance(parsed["narration"], str) or not parsed["narration"].strip():
        return None
    return _decoded(parsed["narration"])


def _decoded(text: str) -> str:
    """`text` with every literal \\uXXXX escape turned into its character."""
    return _LITERAL_UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


def claim_texts(claims: Sequence[JudgedClaim]) -> list[str]:
    """The claim texts P4 writes from and P5 checks against, in claim order.
    `draft_from` hashes these same texts, so the draft's hash is the one the commit
    check recomputes from the beat's claims."""
    return [claim.draft.text for claim in claims]


def told_line(claim: JudgedClaim) -> str:
    """The claim as the writer and the checker read it: one that may be over now says so,
    and so does one that is not plain, settled fact (`prompts.LABEL_MARKS`)."""
    marks = [f"[true in {claim.dated}, may be over now]"] if claim.dated else []
    if claim.label in prompts.LABEL_MARKS:
        marks.append(prompts.LABEL_MARKS[claim.label])
    return " ".join([claim.draft.text, *marks])


def told_lines(claims: Sequence[JudgedClaim]) -> list[str]:
    return [told_line(claim) for claim in claims]


def written_from(claims: Sequence[JudgedClaim]) -> str:
    """A fingerprint of everything a story's narration depends on: each fact as `told_line`
    gives it, marks included, and the rules the writer and the story check follow. A story
    with the same fingerprint would be written and checked the same way; a change to either
    rule makes every story due to be written again."""
    rules = prompts.NARRATE_PROMPT + prompts.CHECK_STORY_PROMPT
    lines = "\n".join([*told_lines(claims), rules])
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def claim_spans(claims: Sequence[JudgedClaim]) -> list[str]:
    """Every span the story's claims cite, in claim order."""
    return [claim.draft.source.span for claim in claims]


_PARENTHESISED_RE = re.compile(r"\s*\(([^)]*)\)\s*")


def publishers_from_manifest(manifest: Mapping[str, Any]) -> list[str]:
    """The publisher names a source's manifest gives, for the leak gate.

    Reads the `publisher` field; a parenthesised imprint ("Rough Guides
    (Penguin)") is split out as a name of its own. A manifest without the
    field yields [] — the fixed phrases still guard the narration.
    """
    raw = manifest.get("publisher")
    if not isinstance(raw, str) or not raw.strip():
        return []
    names = [part.strip() for part in _PARENTHESISED_RE.split(raw)]
    return [name for name in names if name]


def narration_gates(
    text: str, spans: Sequence[str], publishers: Sequence[str] = (),
    claims: Sequence[str] = (),
) -> list[str]:
    """The P4 code gate over one narration; never short-circuits.

    Returns the reasons in the fixed order lift (one per copied phrase, every one
    found, so a single rewrite can fix them all), provenance_leak (every match,
    quoted), framing (every match, quoted), stray (characters no voice can read). [] for
    a clean narration. `claims` are the story's claim texts: a story about a written work
    may say "the book" and "the author", though never a publisher's name.
    """
    reasons = [
        f"lift: {run['text']!r} copied verbatim from its source passage"
        for run in copied_runs(text, spans)
    ]
    leaks = gates.provenance_leak(text, publishers)
    if gates.tells_of_a_written_work(claims):
        about_the_work = {"the book", "this book", "the author"}
        leaks = [leak for leak in leaks if leak.lower() not in about_the_work]
    if leaks:
        quoted = ", ".join(repr(leak) for leak in leaks)
        reasons.append(f"provenance_leak: {quoted} reveals the narration was read from a book")
    framed = gates.framing(text)
    if framed:
        quoted = ", ".join(repr(verb) for verb in framed)
        reasons.append(f"framing: {quoted} frames the listener; a beat only tells")
    stray = gates.stray_characters(text)
    if stray:
        quoted = ", ".join(repr(mark) for mark in stray)
        reasons.append(f"stray: {quoted} cannot be read aloud; say it in plain sentences")
    return reasons


def copied_runs(text: str, spans: Sequence[str]) -> list[dict[str, Any]]:
    """Every phrase of `text` that copies one of `spans` (`model.lift_runs` at
    NARRATION_LIFT_GATE_RUN words), each once."""
    found: dict[str, dict[str, Any]] = {}
    for span in spans:
        for run in model.lift_runs(text, span, NARRATION_LIFT_GATE_RUN, context=spans):
            found.setdefault(run["text"], run)
    return list(found.values())


def book_phrases(claims: Sequence[JudgedClaim], passages: Sequence[str]) -> list[str]:
    """The phrases of the claims' own texts that are the book's words: shown to the
    writer before it writes, since a narration that reuses one is refused."""
    phrases: dict[str, None] = {}
    for claim in claims:
        for run in copied_runs(claim.draft.text, passages):
            phrases.setdefault(run["text"], None)
    return list(phrases)


Emit = Callable[[str, dict], None]


def emitter(events: llm.EventSink | None) -> Emit:
    """An Emit that forwards to `events` when there is one."""
    def emit(kind: str, payload: dict) -> None:
        if events is not None:
            events(kind, payload)

    return emit


def hold(
    emit: Emit, story: Story, phase: str, reason: str, cause: BaseException | None = None,
    failed_on: Sequence[str] = (),
) -> NoReturn:
    """Emit `beat_held` and raise `BeatHeld` for `phase`."""
    emit("beat_held", {"story_slug": story.story_slug, "phase": phase, "reason": reason})
    raise BeatHeld(story.story_slug, phase, reason, failed_on) from cause


Answer = TypeVar("Answer")


def _ask(
    emit: Emit, story: Story, client: llm.ModelClient, prompt: str, schema: dict,
    parse: Callable[[str], Answer | None], phase: str,
) -> tuple[Answer, str]:
    """One sync call to the author; returns (parsed answer, response model id).

    The same failure contract as decompose()/group(): an
    `llm.EmptyCompletion`/`llm.TruncatedCompletion`, or a raw
    (non-LlmError) `ValueError` from a duck-typed transport, holds the
    beat in `phase` — P4 for narrate's own asks, P5 when the ask is the
    narration judge's re-ask — as does an unreadable answer; any other
    `llm.LlmError` (EstimateNotPrinted, MockScriptExhausted, ...) is a
    programming error and propagates as itself.
    """
    try:
        completion = client.complete(
            "author", prompt, schema, phase="P4", max_tokens=P4_MAX_TOKENS
        )
    except (llm.EmptyCompletion, llm.TruncatedCompletion) as exc:
        hold(emit, story, phase, f"transport: {exc}", exc)
    except llm.LlmError:
        raise
    except ValueError as exc:
        hold(emit, story, phase, f"transport: {exc}", exc)
    answer = parse(completion.text)
    if answer is None:
        hold(
            emit,
            story,
            phase,
            "schema: the author's answer was not valid JSON matching the P4 narration schema",
        )
    return answer, completion.model_id


def ask_author(
    emit: Emit, story: Story, client: llm.ModelClient, prompt: str, *, phase: str = "P4"
) -> tuple[str, str]:
    """The author's whole narration for `prompt`; returns (text, response model id)."""
    return _ask(emit, story, client, prompt, prompts.P4_NARRATION_SCHEMA, parse_narration, phase)


#: How often the author is asked again for only the sentences that copy.
REWORD_TRIES: int = 2


def only_copying(reasons: Sequence[str]) -> bool:
    """Whether copying is all that `narration_gates` found wrong."""
    return bool(reasons) and all(reason.startswith("lift:") for reason in reasons)


def reword_copied(
    emit: Emit, story: Story, client: llm.ModelClient, text: str,
    claims: Sequence[JudgedClaim], spans: Sequence[str], publishers: Sequence[str],
    *, phase: str = "P4",
) -> tuple[str, list[str]]:
    """`text` with the sentences that copy `spans` written again by the author and every
    other sentence as it was; returns it with what the gate still finds wrong."""
    texts = claim_texts(claims)
    reasons = narration_gates(text, spans, publishers, texts)
    for _ in range(REWORD_TRIES):
        if not only_copying(reasons):
            break
        runs = copied_runs(text, spans)
        # By overlap: a run can end one sentence and open the next.
        copied = [
            ((begin, end), [
                run["text"] for run in runs
                if any(b < end and begin < e for b, e in run["sentences"])
            ])
            for begin, end in model.sentence_bounds(text)
        ]
        copied = [(bounds, phrases) for bounds, phrases in copied if phrases]
        rewrites, _model = _ask(
            emit, story, client,
            prompts.render_reword(
                story.place, story.title, told_lines(claims), text,
                [(text[begin:end].strip(), phrases) for (begin, end), phrases in copied],
            ),
            prompts.REWORD_SCHEMA,
            lambda raw, wanted=len(copied): _parse_rewrites(raw, wanted), phase,
        )
        for ((begin, end), _phrases), rewrite in reversed(list(zip(copied, rewrites, strict=True))):
            text = f"{text[:begin]}{rewrite.strip()} {text[end:]}".strip()
        emit("sentences_reworded", {
            "story_slug": story.story_slug, "sentences": [r.strip() for r in rewrites],
        })
        reasons = narration_gates(text, spans, publishers, texts)
    return text, reasons


def _parse_rewrites(raw: str, wanted: int) -> list[str] | None:
    """The author's rewritten sentences, or None unless there is one for each asked."""
    parsed = extract_json_object(raw)
    rewrites = parsed.get("sentences") if isinstance(parsed, dict) else None
    if not isinstance(rewrites, list) or len(rewrites) != wanted:
        return None
    if not all(isinstance(rewrite, str) and rewrite.strip() for rewrite in rewrites):
        return None
    return [_decoded(rewrite) for rewrite in rewrites]


def draft_from(text: str, claims: Sequence[JudgedClaim], author_model: str) -> NarrationDraft:
    """A NarrationDraft over `text`, hashed over the claims' texts."""
    texts = claim_texts(claims)
    return NarrationDraft(
        text=text,
        claims_hash=model.claims_hash([{"text": t, "status": "resolved"} for t in texts]),
        author_model=author_model,
        duration_sec=duration_sec(text),
    )


def narrate(
    story: Story,
    claims: Sequence[JudgedClaim],
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
    publishers: Sequence[str] = (),
    passages: Sequence[str] | None = None,
) -> NarrationDraft:
    """Write the story's narration from its claims; see the module docstring.

    `publishers` are the source's publisher names (from its manifest), so
    "Lonely Planet calls it" is a leak when the source is Lonely Planet.
    `passages` are the source chapters the claims come from: the lift gate
    reads them, since a cited span can stop mid-sentence while the claim
    carries the book's words past it (86% of spans did, 2026-09-29). Without
    them the gate falls back to the spans.
    """
    emit = emitter(events)
    texts = claim_texts(claims)
    spans = list(passages) if passages else claim_spans(claims)
    phrases = book_phrases(claims, spans)

    text, author_model = ask_author(
        emit, story, client,
        prompts.render_narrate(story.place, story.title, told_lines(claims), phrases),
    )
    reasons = narration_gates(text, spans, publishers, texts)
    if not reasons:
        return draft_from(text, claims, author_model)
    emit(
        "narration_refused",
        {"story_slug": story.story_slug, "attempt": 1, "reasons": list(reasons)},
    )

    text, author_model = ask_author(
        emit,
        story,
        client,
        prompts.render_narrate_redo(
            story.place, story.title, told_lines(claims), text, reasons, phrases
        ),
    )
    reasons = narration_gates(text, spans, publishers, texts)
    if not reasons:
        return draft_from(text, claims, author_model)
    emit(
        "narration_refused",
        {"story_slug": story.story_slug, "attempt": 2, "reasons": list(reasons)},
    )
    text, reasons = reword_copied(emit, story, client, text, claims, spans, publishers)
    if not reasons:
        return draft_from(text, claims, author_model)
    hold(
        emit, story, "P4", "; ".join(reasons),
        failed_on=[run["text"] for run in copied_runs(text, spans)],
    )
