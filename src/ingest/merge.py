"""P6 merge: a new story meets the beats the corpus already holds at its place.

Docs/ingestion/rebuild-spec.md §3 (P6), §1 D7/D8/D9 and CONTEXT.md ("Stated
value", "Resolved value", "Contested claim", "Event/State/Belief claim",
"Supersedes") pin the rules below.

`merge(new_story, claims, existing, client)` asks the merge judge ONCE, sync,
under the `merge_judge` role (P6 is not one of `llm.BATCH_PHASES`; the role's
model may never be the author's — llm's JudgeIsAuthor gate refuses that at
construction and per response, and this module does not re-implement it),
with the new story's claim TEXTS and every candidate beat's claims — never a
span. Candidate beats are shown and answered by handle (`b1`, and their
claims `b1.c02`): the judge once retyped a beat id wrong, and two beats at
one place can both hold a `c01`. Each new claim may match a claim of ANY
beat at the place, whatever the story verdict — two books cut the same facts
into different stories (slice 10: job 2's contract forbade that and talked
the judge out of correct matches). Every raw answer is emitted as
`merge_answered` before it is checked.

Independently of the judge, `signature_hint` computes each new claim's best
signature match from `src.tour.claim_dedup`'s claim signatures (the same
"same fact" test the tour engine's dedup uses, imported, never copied). The
hint is a one-way tripwire (D7 as amended in slice 10):

- The signature matches a claim the judge called `new`, or a different claim
  than the one the judge named → the new story is HELD: `MergeOutcome.held`,
  a review-queue item (D13), `beat_held` emitted for phase P6, nothing
  applied. The hint is never shown to the judge and the judge is never
  re-asked toward it — that would make the hint the judge.
- The signature matches nothing → no evidence either way; the judge's answer
  applies. A lexical signature is blind to paraphrase (it matched one claim
  across job 2's 12 judged stories).

Whether a matched pair is `same`, `conflict` or `updated` is the judge's call
(the hint cannot read values): `updated` is a difference in something that
changes over time (a count, hours, who runs a place), `conflict` any other
difference. What either BECOMES is the code's, by claim kind (D9), never the
judge's:

- event vs event → both sides `contested`: one claim, the second source
  appended, every source carrying the value it states. A newer source is
  never right by default.
- event or state (new) vs belief (old) → the new claim supersedes: the old
  claim is re-kinded `belief`, status `superseded`, dated by its source's
  as_of; the new claim is appended, resolved.
- state vs state, or belief vs belief, judged `updated` → the newer as_of
  supersedes the older (the older is re-kinded `belief` and `superseded`); the
  same year → contested, there is no newer. Judged `conflict` → contested: two
  books that disagree about a fixed fact never let the newer one win.
- anything else (event vs state, belief against a fact) → contested.

A matched claim FOLDS into the claim that holds it, in whichever beat that
is: `same` → ONE claim with the second source appended (never a sibling
claim, never a sibling beat), `resolution.by = corroborated`; a conflict →
the kind rules above. Where the STORY lives is not the judge's to decide
(owner ruling 2026-09-22): its verdict is recorded as `judge_story`, and
the story's unmatched claims always become its own beat, so the same book
against the same corpus always gives the same shape. Unmatched claims are
not applied here: assembling its record needs
the narration the job runner holds (slice 7), and the runner narrates it
again over those claims alone. Every fold is emitted as `merge_folded` with
both texts and the new span, so a wrong `same` can be audited.

A judgment the new claim carries (CONTEXT.md "Judgment"; ADR-0003, ADR-0004)
is the judge's to LIST and the code's to keep, on its SOURCE. Every claim's
answer lists its judgment words verbatim, each a whole word of the new
claim's text (else a re-ask); the verdict is judged on the facts alone.
Every source the merge writes carries the listed words that are whole words
of its span (`judgments`); any other listed word of a claim whose source is
written is logged `judgment_not_in_span`. A claim that stays `new` or is
absorbed writes no source, so nothing of it is recorded or logged there. A
word is carried when the matched claim's text or one of its sources'
judgments has it in the same word (`covered`: any named claim's). A `same`
stays `same` — one claim per fact — and a word it brings that the match
does not carry (`new_judgments`) re-narrates the match's beat when the
match is resolved, since the beat's narration line gains it. A `covered`
with `new_judgments` stays `new` with its own story (`judgment_kept_new`):
absorbing it would lose the word, and attaching its source to a named
claim would say the source states that claim in full. `covered_leftovers`
leaves out the listed words, so such a claim is kept, not held.

Every re-kinded claim keeps its text, sources and verdict byte-for-byte —
kind and status are not in the binding. A claim that gained a source is
re-bound (`model.bind(text, joined spans)`, the binding the slice-1
validator recomputes) with its judge model and entailment unchanged. Any
change to a beat's RESOLVED texts is reported in `MergeOutcome.rerun`: that
beat's `narration.claims_hash` is stale by design and P4/P5 must run again —
the rerun itself is the job runner's (slice 7); nothing here narrates.

Refusal loop, shaped like judge_claims.py / narrate.py: a transport failure
or an unreadable answer holds the beat (`narrate.BeatHeld`, phase P6); an
answer that is JSON but names ids the record does not have, or reports a
conflict without both values, is re-asked ONCE with the problems quoted back
(`prompts.render_merge_redo`), then held; any other `llm.LlmError`
(EstimateNotPrinted, MockScriptExhausted, JudgeIsAuthor, ...) is a programming
error and propagates as itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from src.ingest import llm, model, prompts
from src.ingest.decompose import extract_json_object
from src.ingest.group import Story
from src.ingest.judge_claims import JudgedClaim
from src.ingest.narrate import Emit, emitter, hold
from src.tour.claim_dedup import (
    _STOPWORDS,
    CLAIM_DEDUP_THRESHOLD,
    MIN_SHARED_TOKENS,
    _signature,
)

#: Output tokens requested for one merge answer (a verdict per new claim).
P6_MAX_TOKENS: int = 16_000  # thinking-inclusive; tests/test_ingest_output_caps.py

#: What the estimate prices per merge verdict — a projection: a verdict
#: per claim plus thinking at ~1x (Sonnet).
P6_EXPECTED_OUTPUT_TOKENS: int = 4_000

#: An existing claim's signature matches a new claim's when it covers at
#: least this share of the NEW claim's tokens, sharing at least this many —
#: the tour engine's dedup thresholds (src/tour/claim_dedup.py), measured in
#: the merge contract's direction (`covered`), not by its overlap coefficient.
SIGNATURE_MATCH_MIN: float = CLAIM_DEDUP_THRESHOLD
SIGNATURE_MIN_SHARED: int = MIN_SHARED_TOKENS

StoryOutcome = Literal["same", "new", "supersedes"]
ClaimVerdict = Literal["new", "same", "conflict", "updated", "covered", "partly"]
ClaimOutcomeKind = Literal["new", "same", "contested", "supersedes", "superseded", "covered"]

_CLAIM_ID_RE = re.compile(r"^c(\d+)$")


class ClaimOutcome(BaseModel):
    """What happens to one new claim when the outcome is applied.

    `claim_id` is the new story's id; `existing_beat_id` + `existing_claim_id`
    name the matched claim at the place, in whichever beat holds it (None
    for `new`). `applied_claim_id` is the id the fact carries afterwards —
    the existing claim's for `same` and `contested`; a fresh id in the
    matched claim's beat for `supersedes` (the new claim) and `superseded`
    (the new claim, appended as a dated belief); for `new`, the story's own
    id — an unmatched claim stays with its story.

    `judgments` are the listed words the new source carries when it is
    written (whole words of its span, ADR-0004); `new_judgments` the listed
    words the matched claim(s) do not carry — for a `same`, what its beat's
    narration line gains; for a `covered` that stayed `new`, why it did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str
    verdict: ClaimVerdict
    existing_beat_id: str | None
    existing_claim_id: str | None
    outcome: ClaimOutcomeKind
    applied_claim_id: str
    new_value: str | None
    existing_value: str | None
    reason: str
    #: A `covered` answer only: every existing claim that TOGETHER states the
    #: new claim (the first is also `existing_*`, unless the claim stayed
    #: `new` for a judgment); empty for every other verdict.
    covered_by: tuple[tuple[str, str], ...] = ()
    judgments: tuple[str, ...] = ()
    new_judgments: tuple[str, ...] = ()
    #: A `partly` answer only: the claim at the place that states part of this one,
    #: (beat id, claim id). The claim stays `new` with its story, which is told
    #: without that part.
    told_at: tuple[str, str] | None = None


class MergeOutcome(BaseModel):
    """The decision P6 reached for one new story; `apply` materializes it.

    `rerun` lists the beat ids whose resolved claim texts change when this
    is applied: their `narration.claims_hash` is stale by design, so P4/P5
    must run again for them (the job runner's job).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    story_slug: str
    place: str
    judge_story: StoryOutcome | None
    judge_model: str | None
    story: StoryOutcome | None
    beat_id: str | None
    held: bool = False
    reason: str | None = None
    claims: list[ClaimOutcome] = []
    judged: list[JudgedClaim] = []
    rerun: list[str] = []
    #: A held outcome only: the judge's answer per claim, every named claim
    #: with its text, so the reviewer sees what was decided and on what.
    answered: list[dict] = []
    #: A held outcome only: each claim the signature matched to a claim already at
    #: the place, by claim id. Writing it with the story would tell the fact twice,
    #: or tell two values for it.
    matched_by_words: dict[str, tuple[str, str]] = {}


#: The P6 cost-estimate plan, priced PER NEW STORY (estimate it over the
#: story's claim texts): the first ask and the one re-ask — a CEILING, every
#: story priced as if re-asked once, until slice 9 measures live rates.
P6_PLAN: tuple[llm.PhaseCall, ...] = (
    llm.PhaseCall(
        phase="P6",
        role="merge_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.MERGE_PROMPT) // 4),
        expected_output_tokens=P6_EXPECTED_OUTPUT_TOKENS,
    ),
    llm.PhaseCall(
        phase="P6",
        role="merge_judge",
        calls_per_unit=1,
        overhead_tokens=max(1, len(prompts.MERGE_REDO_PROMPT) // 4),
        expected_output_tokens=P6_EXPECTED_OUTPUT_TOKENS,
    ),
)


# ── Parsing ─────────────────────────────────────────────────────────────────


_CLAIM_KEYS = frozenset(
    {"claim_id", "verdict", "existing_claim_id", "new_value", "existing_value", "judgments",
     "reason"}
)
_STRING_KEYS = _CLAIM_KEYS - {"verdict", "judgments"}


def parse_merge(text: str) -> dict | None:
    """Turn one raw P6 answer into `{story, beat_id, claims: [...]}`, or None."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"story", "beat_id", "claims"}:
        return None
    if parsed["story"] not in prompts.STORY_VERDICTS or not isinstance(parsed["beat_id"], str):
        return None
    if not isinstance(parsed["claims"], list):
        return None
    for item in parsed["claims"]:
        if not isinstance(item, dict) or set(item.keys()) != _CLAIM_KEYS:
            return None
        if item["verdict"] not in prompts.CLAIM_VERDICTS:
            return None
        if not all(isinstance(item[key], str) for key in _STRING_KEYS):
            return None
        judgments = item["judgments"]
        if not isinstance(judgments, list) or not all(isinstance(j, str) for j in judgments):
            return None
    return parsed


# ── The deterministic signature hint ────────────────────────────────────────

#: A claim at the place, named by the beat that holds it: claim ids repeat
#: across beats (every story numbers its own), so a bare id is ambiguous.
ClaimRef = tuple[str, str]


class Hint(BaseModel):
    """What the claim signatures say: for each new claim, the claim at the
    place it states the same fact as, (beat id, claim id), or None."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    matches: dict[str, ClaimRef | None]


def covered(new: frozenset[str], existing: frozenset[str]) -> float:
    """The share of the NEW claim's signature the existing claim's covers:
    |new & existing| / |new|, 0.0 for an empty new signature.

    The merge contract's own direction — `same` only when the existing
    claim states everything the new one states. The overlap coefficient
    (|a & b| / min) also fires when a SHORT existing claim sits inside a
    longer new one, which says more and is `new` by the contract: job B
    (75b8f292) held 8 stories on it, 7 of them against a correct judge,
    the Guggenheim's among them (owner ruling 2026-09-21, D7's measure)."""
    return len(new & existing) / len(new) if new else 0.0


def _best_match(text: str, existing: Sequence[model.Beat]) -> ClaimRef | None:
    signature = _signature(text)
    best: ClaimRef | None = None
    best_score = 0.0
    for beat in existing:
        for claim in beat.claims:
            other = _signature(claim.text)
            score = covered(signature, other)
            if (
                score >= SIGNATURE_MATCH_MIN
                and len(signature & other) >= SIGNATURE_MIN_SHARED
                and score > best_score
            ):
                best, best_score = (beat.beat_id, claim.claim_id), score
    return best


def signature_hint(claims: Sequence[JudgedClaim], existing: Sequence[model.Beat]) -> Hint:
    """The deterministic answer, claim by claim: each new claim's best
    signature match among every claim at the place (first wins a tie).

    There is no story-level vote. Slice 9 took a beat as the story's only
    when it matched at least half the story's claims, which threw away the
    one real match job 2's signatures found (Frank Lloyd Wright, 1 of 7)."""
    return Hint(matches={c.draft.claim_id: _best_match(c.draft.text, existing) for c in claims})


# ── Judgments ───────────────────────────────────────────────────────────────


def carried(word: str, texts: Sequence[str]) -> bool:
    """A listed judgment is carried when the SAME word is a case-insensitive
    whole word of one of `texts` — never a synonym (ADR-0003: "beloved" and
    "much-loved" are two judgments, and the cost is a redundant claim in one
    beat, never a lost word). The texts may include judgment words already
    on the matched claim's sources."""
    return any(model.whole_word(word, text) for text in texts)


#: How many salient words make up what a judgment describes, on the side it faces.
JUDGED_SUBJECT_WORDS_BEFORE = 3
JUDGED_SUBJECT_WORDS_AFTER = 2

_WORD = re.compile(r"[a-z0-9]+")


def _salient_words(text: str) -> list[str]:
    """`text`'s words in order, lowercased, without stopwords or words under 3 letters
    (the claim-signature tokenizer's rule, in order rather than as a set)."""
    return [w for w in _WORD.findall(text.lower()) if len(w) >= 3 and w not in _STOPWORDS]


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def judged_subject(word: str, text: str, place: str) -> set[str]:
    """The words of `text` the judgment `word` qualifies, the place's own name left out:
    the following words when it stands before them ("a seminal work by El Greco" ->
    work, greco), the preceding ones when it closes its phrase ("drawings … are racy,"
    -> drawings; "the building, a masterpiece," -> building). Empty when `word` is not a
    whole word of `text`."""
    match = re.search(rf"(?<!\w){re.escape(word.strip())}(?!\w)", text, re.IGNORECASE)
    if match is None or not word.strip():
        return set()
    place_words = set(_salient_words(place))
    after = text[match.end():]
    if re.match(r"\s*(?:[,.;:!?)]|$)", after):
        before = re.split(r"[;:]", text[: match.start()])[-1]
        words = [w for w in _salient_words(before) if w not in place_words]
        return set(words[-JUDGED_SUBJECT_WORDS_BEFORE:])
    phrase = re.split(r"[,.;:!?]", after)[0]
    words = [w for w in _salient_words(phrase) if w not in place_words]
    return set(words[:JUDGED_SUBJECT_WORDS_AFTER])


def judges_the_place(word: str, text: str, place: str) -> bool:
    """True when `word` stands before a noun and qualifies the place itself: the word
    right before it or right after it is the place's own name ("the museum's iconic
    building", "the celebrated Eiffel Tower", "Frick's ornate mansion"). Every claim at
    the place is about the place, so such a judgment rides onto any match. Never read
    from a word that closes its phrase: "drawings at the Neue Galerie … are racy"
    judges the drawings, not the gallery."""
    match = re.search(rf"(?<!\w){re.escape(word.strip())}(?!\w)", text, re.IGNORECASE)
    if match is None or not word.strip():
        return False
    after = text[match.end():]
    if re.match(r"\s*(?:[,.;:!?)]|$)", after):
        return False
    place_words = set(_salient_words(place))
    before_words = _salient_words(re.split(r"[,.;:!?]", text[: match.start()])[-1])
    after_words = _salient_words(re.split(r"[,.;:!?]", after)[0])
    return bool(
        (before_words and before_words[-1] in place_words)
        or (after_words and after_words[0] in place_words)
    )


def judgment_rides(word: str, new_text: str, matched_texts: Sequence[str], place: str) -> bool:
    """A judgment a `same` brings may ride onto the matched claim only when that claim
    names what the judgment describes (`judged_subject`, plural aside). Job-B replay r2:
    "Because some drawings … are racy, children 11 and under are barred" was judged
    `same` as the admission claim, and "racy" rode onto a claim that never names the
    drawings — the narration called the admission policy racy. No subject found, no
    ride: the claim stays `new` (a duplicate is preferred over a misplaced word).
    A word that qualifies the place itself always rides (`judges_the_place`)."""
    if judges_the_place(word, new_text, place):
        return True
    subject = {_stem(w) for w in judged_subject(word, new_text, place)}
    named = {_stem(w) for text in matched_texts for w in _salient_words(text)}
    return bool(subject & named)


# ── Judge answer checks ─────────────────────────────────────────────────────


def handles(existing: Sequence[model.Beat]) -> dict[str, model.Beat]:
    """The short handle each candidate beat is shown and answered under:
    `b1`, `b2`, ... in candidate order. Its claims are `b1.c02`."""
    return {f"b{i}": beat for i, beat in enumerate(existing, 1)}


def _claim_ref(ref: str, handled: dict[str, model.Beat]) -> ClaimRef | None:
    """(beat id, claim id) for a `b1.c02` handle the place has, else None."""
    beat_handle, _, claim_id = ref.partition(".")
    beat = handled.get(beat_handle)
    if beat is None or not any(c.claim_id == claim_id for c in beat.claims):
        return None
    return beat.beat_id, claim_id


def answer_problems(
    answer: dict, claims: Sequence[JudgedClaim], handled: dict[str, model.Beat]
) -> list[str]:
    """Why a schema-valid answer cannot be applied to THIS record: unknown
    beat or claim handles, a claim answered twice or not at all, a conflict
    without both values. These earn the one re-ask.

    A claim may match a claim of ANY beat at the place, whatever the story
    verdict: a new story can share a fact with a differently cut existing
    one (slice 9 forbade that, and job 2's re-asks talked the judge out of
    three correct matches)."""
    problems: list[str] = []
    if answer["story"] == "new":
        if answer["beat_id"]:
            problems.append('story "new" must leave beat_id empty')
    elif answer["beat_id"] not in handled:
        problems.append(f"beat_id {answer['beat_id']!r} is not a beat at this place")

    expected = [c.draft.claim_id for c in claims]
    answered = [item["claim_id"] for item in answer["claims"]]
    texts = {c.draft.claim_id: c.draft.text for c in claims}
    if sorted(answered) != sorted(expected):
        problems.append(
            f"claims must be answered exactly once each: expected {expected}, got {answered}"
        )
    for item in answer["claims"]:
        cid = item["claim_id"]
        for word in item["judgments"]:
            if cid in texts and not model.whole_word(word, texts[cid]):
                problems.append(
                    f"claim {cid}: judgment {word!r} is not a whole word of the new claim's text"
                )
        if item["verdict"] == "new":
            if item["existing_claim_id"]:
                problems.append(f'claim {cid}: verdict "new" must leave existing_claim_id empty')
            continue
        if item["verdict"] == "covered":
            problems.extend(_covered_problems(cid, item, handled))
            continue
        if _claim_ref(item["existing_claim_id"], handled) is None:
            problems.append(
                f"claim {cid}: existing_claim_id {item['existing_claim_id']!r} is not a "
                "claim at this place"
            )
        if item["verdict"] in ("conflict", "updated"):
            difference = "an update" if item["verdict"] == "updated" else "a conflict"
            if not item["new_value"] or not item["existing_value"]:
                problems.append(f"claim {cid}: {difference} must quote both values")
            elif item["new_value"] == item["existing_value"]:
                problems.append(
                    f"claim {cid}: {difference} must quote two DIFFERENT values, "
                    f"got {item['new_value']!r} twice"
                )
    return problems


def _covered_problems(cid: str, item: dict, handled: dict[str, model.Beat]) -> list[str]:
    """A `covered` answer names two or more distinct claims at the place,
    `+`-joined. Its values are not checked: live, the judge echoed the
    claims into them (14 of 19 attempts, 2026-09-21), so they carried no
    signal and the rule only held correct folds; they go to the
    `merge_covered` event for audit."""
    parts = item["existing_claim_id"].split("+")
    problems = [
        f"claim {cid}: {part!r} in existing_claim_id is not a claim at this place"
        for part in parts
        if _claim_ref(part, handled) is None
    ]
    for part in parts:
        ref = _claim_ref(part, handled)
        if ref is None:
            continue
        beat = handled[part.partition(".")[0]]
        named = next(c for c in beat.claims if c.claim_id == ref[1])
        if named.status != "resolved":
            # Absorbed, the new claim is written nowhere: a superseded
            # claim states what the corpus no longer holds and a contested
            # one's value is in dispute, so either would lose a live fact.
            problems.append(
                f"claim {cid}: {ref[1]} of {ref[0]} is {named.status}; "
                f'"covered" names only resolved claims'
            )
    if len(set(parts)) < 2:
        problems.append(
            f'claim {cid}: "covered" must name at least two different claims, joined by "+"'
        )
    return problems


def resolve_handles(answer: dict, handled: dict[str, model.Beat]) -> dict:
    """The answer with every handle replaced by real ids: `beat_id` the
    story's beat id, and per claim `existing_beat_id` + `existing_claim_id`.
    Call it only on an answer `answer_problems` passed."""
    beat = handled.get(answer["beat_id"])
    claims = []
    for item in answer["claims"]:
        parts = item["existing_claim_id"].split("+") if item["existing_claim_id"] else []
        refs = [_claim_ref(part, handled) for part in parts]
        ref = refs[0] if refs else None
        claims.append(
            {
                **item,
                "existing_beat_id": ref[0] if ref else "",
                "existing_claim_id": ref[1] if ref else "",
                "covered_by": refs if item["verdict"] == "covered" else [],
            }
        )
    return {**answer, "beat_id": beat.beat_id if beat else "", "claims": claims}


def _ref_text(ref: ClaimRef | None) -> str:
    return f"{ref[1]} of {ref[0]}" if ref else "nothing"


def disagreements(answer: dict, hint: Hint) -> list[str]:
    """Where the signature hint has POSITIVE evidence against the judge
    (handles resolved): a signature match on a claim the judge called
    `new`, or a match to a different claim than the judge named. Any entry
    holds the new story.

    A judge match the signature cannot see is not a disagreement: a lexical
    signature is blind to paraphrase — across job 2's 12 judged stories it
    matched one claim while the judge named four correct matches — so its
    silence is no evidence (D7 as amended in slice 10)."""
    found: list[str] = []
    for item in answer["claims"]:
        cid = item["claim_id"]
        hinted = hint.matches.get(cid)
        if item["verdict"] == "new":
            if hinted is not None:
                found.append(f"claim {cid}: judge says new; signature matches {_ref_text(hinted)}")
            continue
        if item["verdict"] == "covered":
            # A match to ANY claim the judge named together is agreement.
            if hinted is not None and hinted not in item["covered_by"]:
                found.append(
                    f"claim {cid}: judge says covered by "
                    f"{', '.join(_ref_text(r) for r in item['covered_by'])}; "
                    f"signature matches {_ref_text(hinted)}"
                )
            continue
        named = (item["existing_beat_id"], item["existing_claim_id"])
        if hinted is not None and hinted != named:
            found.append(
                f"claim {cid}: judge says {item['verdict']} with {_ref_text(named)}; "
                f"signature matches {_ref_text(hinted)}"
            )
    return found


def covered_leftovers(
    answer: dict, claims: Sequence[JudgedClaim], existing: Sequence[model.Beat], place: str
) -> list[str]:
    """Where a `covered` claim says something its named claims do not
    (handles resolved): the signature words of the new claim left once the
    place's own name and every named claim's words are taken away. A
    covered claim is stated in FULL by the named set, so any word left is
    positive evidence of an added fact ("his last major work", "sketched
    ... for cars") and holds the story, named for the reviewer.

    It replaces the value rule, which the judge's echoed values made blind
    (2026-09-21). Its blind spot: a claim that recombines words the named
    claims already hold into a different fact. Its false holds (queued,
    never a false fold): a word-form the named claims phrase differently
    ("design" / "designed"), and a name the place and the named claims
    lack — a longer official name, an alias ("the Met"); c148 folds only
    because P2's place is "Solomon R. Guggenheim Museum".

    The listed judgment words are left out (ADR-0003/0004): a judgment the
    named claims do not carry keeps the claim `new`, never absorbed, so it
    is no added fact. Only listed words, each verified a whole word of the new
    claim by `answer_problems`, are left out; any other word still holds."""
    texts = {c.draft.claim_id: c.draft.text for c in claims}
    claim_text = {(b.beat_id, c.claim_id): c.text for b in existing for c in b.claims}
    found: list[str] = []
    for item in answer["claims"]:
        if item["verdict"] != "covered":
            continue
        stated = _signature(place).union(
            *(_signature(claim_text[tuple(ref)]) for ref in item["covered_by"]),
            *(_signature(word) for word in item["judgments"]),
        )
        left = sorted(_signature(texts[item["claim_id"]]) - stated)
        if left:
            found.append(
                f"claim {item['claim_id']}: covered leaves words no named claim states: "
                + ", ".join(left)
            )
    return found


def _answered(answer: dict, existing: Sequence[model.Beat]) -> list[dict]:
    """The judge's resolved answer per claim, as a reviewer reads it."""
    claim_text = {(b.beat_id, c.claim_id): c.text for b in existing for c in b.claims}
    rows = []
    for item in answer["claims"]:
        refs = item["covered_by"] or (
            [(item["existing_beat_id"], item["existing_claim_id"])]
            if item["existing_claim_id"] else []
        )
        rows.append(
            {
                "claim_id": item["claim_id"],
                "verdict": item["verdict"],
                "named": [
                    {"beat_id": beat_id, "claim_id": claim_id,
                     "text": claim_text[(beat_id, claim_id)]}
                    for beat_id, claim_id in refs
                ],
                "new_value": item["new_value"],
                "existing_value": item["existing_value"],
                "judgments": list(item["judgments"]),
                "reason": item["reason"],
            }
        )
    return rows


# ── Kind rules (D9) ─────────────────────────────────────────────────────────


def as_of_year(as_of: int | str) -> int:
    """The year of an as-of value: an int year, or an ISO date's year."""
    return as_of if isinstance(as_of, int) else int(str(as_of)[:4])


def claim_year(claim: model.Claim) -> int:
    """A claim's as-of year: its newest source's."""
    return max(as_of_year(source.as_of) for source in claim.sources)


def conflict_outcome(
    new_kind: str, new_year: int, old_kind: str, old_year: int, *, updated: bool
) -> Literal["contested", "supersedes", "superseded"]:
    """What a judged difference becomes, by kind, date and whether the judge
    called it an update over time (see the module docstring). `supersedes`: the
    new claim supersedes the old; `superseded`: the old, newer claim supersedes
    the new one. Only an update lets the newer of two states or beliefs win."""
    if old_kind == "belief" and new_kind in ("event", "state"):
        return "supersedes"
    if updated and new_kind == old_kind and new_kind in ("state", "belief"):
        if new_year > old_year:
            return "supersedes"
        if old_year > new_year:
            return "superseded"
    return "contested"


# ── The merge itself ────────────────────────────────────────────────────────


def _prompt_claims(claims: Sequence[JudgedClaim]) -> list[dict]:
    return [
        {
            "claim_id": c.draft.claim_id,
            "text": c.draft.text,
            "kind": c.draft.kind,
            "as_of": as_of_year(c.draft.source.as_of),
        }
        for c in claims
    ]


def _prompt_existing(handled: dict[str, model.Beat]) -> list[dict]:
    return [
        {
            "handle": handle,
            "title": beat.title,
            "claims": [
                {
                    "claim_id": claim.claim_id,
                    "text": claim.text,
                    "kind": claim.kind,
                    "status": claim.status,
                    "as_of": sorted({as_of_year(s.as_of) for s in claim.sources}),
                    "stated_values": [
                        s.stated_value for s in claim.sources if s.stated_value is not None
                    ],
                }
                for claim in beat.claims
            ],
        }
        for handle, beat in handled.items()
    ]


def _ask_judge(
    emit: Emit, story: Story, client: llm.ModelClient, prompt: str, attempt: int
) -> tuple[dict, str, str]:
    """One sync P6 call; returns (parsed answer, raw text, response model id).

    The raw answer is emitted as `merge_answered` the moment it arrives,
    before it is parsed or checked, so every verdict the judge gave is in
    the job log whatever happens to it next.

    The same failure contract as narrate.ask_author: an
    `llm.EmptyCompletion`/`llm.TruncatedCompletion`, or a raw (non-LlmError)
    `ValueError` from a duck-typed transport, holds the beat in P6, as does
    an unreadable answer; any other `llm.LlmError` propagates as itself.
    """
    try:
        completion = client.complete(
            "merge_judge", prompt, prompts.P6_MERGE_SCHEMA, phase="P6", max_tokens=P6_MAX_TOKENS
        )
    except (llm.EmptyCompletion, llm.TruncatedCompletion) as exc:
        hold(emit, story, "P6", f"transport: {exc}", exc)
    except llm.LlmError:
        raise
    except ValueError as exc:
        hold(emit, story, "P6", f"transport: {exc}", exc)
    emit(
        "merge_answered",
        {"story_slug": story.story_slug, "attempt": attempt, "model": completion.model_id,
         "answer": completion.text},
    )
    parsed = parse_merge(completion.text)
    if parsed is None:
        hold(
            emit,
            story,
            "P6",
            "schema: the merge judge's answer was not valid JSON matching the P6 merge schema",
        )
    return parsed, completion.text, completion.model_id


def _fresh_ids(beat: model.Beat):
    """Claim ids not yet used by `beat`, c{n:02d} from its highest upward."""
    used = {c.claim_id for c in beat.claims}
    numbers = [int(m.group(1)) for c in beat.claims if (m := _CLAIM_ID_RE.match(c.claim_id))]
    n = max(numbers, default=0)
    while True:
        n += 1
        candidate = f"c{n:02d}"
        if candidate not in used:
            used.add(candidate)
            yield candidate


def _decide_claims(
    answer: dict,
    claims: Sequence[JudgedClaim],
    existing: Sequence[model.Beat],
    place: str = "",
) -> list[ClaimOutcome]:
    by_id = {c.draft.claim_id: c for c in claims}
    beats = {b.beat_id: b for b in existing}
    fresh: dict[str, Iterator[str]] = {}

    def fresh_id(beat_id: str) -> str:
        if beat_id not in fresh:
            fresh[beat_id] = _fresh_ids(beats[beat_id])
        return next(fresh[beat_id])

    def claim_of(ref) -> model.Claim:
        return next(c for c in beats[ref[0]].claims if c.claim_id == ref[1])

    outcomes: list[ClaimOutcome] = []
    for item in answer["claims"]:
        judged = by_id[item["claim_id"]]
        verdict = item["verdict"]
        beat_id = item["existing_beat_id"] or None
        existing_id = item["existing_claim_id"] or None
        new_value = item["new_value"] or None
        existing_value = item["existing_value"] or None
        covered_by = tuple(tuple(ref) for ref in item.get("covered_by", []))
        matched = [claim_of(ref) for ref in covered_by] or (
            [claim_of((beat_id, existing_id))] if existing_id else []
        )
        listed = tuple(item["judgments"])
        recorded = tuple(w for w in listed if model.whole_word(w, judged.draft.source.span))
        # Carried by the match, by the one rule the narration line uses.
        fresh_words = tuple(
            w for w in listed
            if not any(
                model.judgment_carried(
                    w, c.text, [j for source in c.sources for j in source.judgments]
                )
                for c in matched
            )
        )
        new_judgments = tuple(w for w in fresh_words if w in recorded)
        told_at = None
        if verdict in ("new", "partly"):
            # Nothing to compare, so no value: the judge's fields here are
            # prose (live 2026-09-21) and would be written as stated_value.
            new_value = existing_value = None
            outcome: ClaimOutcomeKind = "new"
            applied = judged.draft.claim_id
            if verdict == "partly":
                # Folding it would lose what it adds; it stays with its story.
                told_at = (beat_id, existing_id)
                beat_id = existing_id = None
        elif verdict == "same":
            if new_value != existing_value:
                # A paraphrase ('rejected' / 'derided by critics'), not a
                # value; not re-asked, since it is no evidence against same.
                new_value = existing_value = None
            outcome, applied = "same", item["existing_claim_id"]
            # A word the match lacks rides onto it only if the match names what the
            # word describes; else the claim keeps its own story (`judgment_rides`).
            if any(
                not judgment_rides(w, judged.draft.text, [c.text for c in matched], place)
                for w in new_judgments
            ):
                outcome, applied = "new", judged.draft.claim_id
                beat_id = existing_id = None
        elif verdict == "covered":
            outcome, applied = "covered", item["existing_claim_id"]
            # Its claim text keeps every listed word, so any it brings stays.
            new_judgments = fresh_words
            if new_judgments:
                outcome, applied = "new", judged.draft.claim_id
                beat_id = existing_id = None
        else:
            old = next(c for c in beats[beat_id].claims if c.claim_id == existing_id)
            outcome = conflict_outcome(
                judged.draft.kind,
                as_of_year(judged.draft.source.as_of),
                old.kind,
                claim_year(old),
                updated=verdict == "updated",
            )
            applied = existing_id if outcome == "contested" else fresh_id(beat_id)
        if verdict in ("new", "partly"):
            recorded = new_judgments = ()
        outcomes.append(
            ClaimOutcome(
                claim_id=item["claim_id"],
                verdict=verdict,
                existing_beat_id=beat_id,
                existing_claim_id=existing_id,
                outcome=outcome,
                applied_claim_id=applied,
                new_value=new_value,
                existing_value=existing_value,
                reason=item["reason"],
                covered_by=covered_by,
                judgments=recorded if outcome != "new" else (),
                new_judgments=new_judgments,
                told_at=told_at,
            )
        )
    return outcomes


#: Claim outcomes that change the beat's RESOLVED texts, and so its hash.
_RESOLVED_TEXTS_CHANGE: frozenset[str] = frozenset({"new", "contested", "supersedes"})


def merge(
    new_story: Story,
    claims: Sequence[JudgedClaim],
    existing: Sequence[model.Beat],
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
) -> MergeOutcome:
    """Decide how the new story joins the beats at its place; see the module
    docstring. `existing` is the candidate set — the beats already at
    `new_story.place` (D7: small candidate sets per place); the caller
    selects them. Pure: nothing is applied here."""
    emit = emitter(events)
    new_claims = _prompt_claims(claims)
    handled = handles(existing)
    candidates = _prompt_existing(handled)
    prompt = prompts.render_merge(new_story.place, new_story.title, new_claims, candidates)

    answer, raw, judge_model = _ask_judge(emit, new_story, client, prompt, 1)
    problems = answer_problems(answer, claims, handled)
    if problems:
        emit(
            "merge_reasked",
            {"story_slug": new_story.story_slug, "problems": list(problems)},
        )
        redo = prompts.render_merge_redo(
            new_story.place, new_story.title, new_claims, candidates, raw, problems
        )
        answer, raw, judge_model = _ask_judge(emit, new_story, client, redo, 2)
        problems = answer_problems(answer, claims, handled)
        if problems:
            hold(emit, new_story, "P6", "answer: " + "; ".join(problems))
    answer = resolve_handles(answer, handled)

    hint = signature_hint(claims, existing)
    disagreed = disagreements(answer, hint)
    leftovers = covered_leftovers(answer, claims, existing, new_story.place)
    if disagreed or leftovers:
        reason = "; ".join(
            ([("judge and signature disagree: " + "; ".join(disagreed))] if disagreed else [])
            + leftovers
        )
        emit(
            "beat_held",
            {"story_slug": new_story.story_slug, "phase": "P6", "reason": reason},
        )
        return MergeOutcome(
            story_slug=new_story.story_slug,
            place=new_story.place,
            judge_story=answer["story"],
            judge_model=judge_model,
            story=None,
            beat_id=None,
            held=True,
            reason=reason,
            judged=list(claims),
            answered=_answered(answer, existing),
            matched_by_words={
                cid: ref for cid, ref in hint.matches.items() if ref is not None
            },
        )

    # Where the story LIVES is ours, not the judge's (owner ruling
    # 2026-09-22): its unmatched claims always make its own beat, so the
    # same book against the same corpus always gives the same shape. Live,
    # the judge joined an existing beat in 4 of 10 replays of one story and
    # kept it separate in 6. Its verdict is kept as `judge_story`, and
    # claim-level folds are untouched — a repeated fact still merges.
    outcomes = _decide_claims(answer, claims, existing, new_story.place)
    story: StoryOutcome = "new"
    status_of = {(b.beat_id, c.claim_id): c.status for b in existing for c in b.claims}
    changed = {
        o.existing_beat_id
        for o in outcomes
        if (o.outcome in _RESOLVED_TEXTS_CHANGE and o.outcome != "new")
        # A judgment a resolved match lacks joins its narration line (ADR-0004).
        or (o.outcome == "same" and o.new_judgments
            and status_of[(o.existing_beat_id, o.existing_claim_id)] == "resolved")
    }
    rerun = [b.beat_id for b in existing if b.beat_id in changed]
    texts = {c.draft.claim_id: c for c in claims}
    listed = {item["claim_id"]: item["judgments"] for item in answer["claims"]}
    for o in outcomes:
        if o.outcome == "new" and o.new_judgments:
            emit(
                "judgment_kept_new",
                {
                    "story_slug": new_story.story_slug,
                    "claim_id": o.claim_id,
                    "new_judgments": list(o.new_judgments),
                    "covered_by": [list(ref) for ref in o.covered_by],
                },
            )
        unrecorded = [w for w in listed[o.claim_id] if w not in o.judgments]
        if o.outcome not in ("new", "covered") and unrecorded:
            emit(
                "judgment_not_in_span",
                {
                    "story_slug": new_story.story_slug,
                    "claim_id": o.claim_id,
                    "words": unrecorded,
                    "span": texts[o.claim_id].draft.source.span,
                },
            )
        if o.existing_beat_id is None:
            continue
        if o.outcome == "covered":
            emit(
                "merge_covered",
                {
                    "story_slug": new_story.story_slug,
                    "claim_id": o.claim_id,
                    "text": texts[o.claim_id].draft.text,
                    "span": texts[o.claim_id].draft.source.span,
                    "new_value": o.new_value,
                    "existing_value": o.existing_value,
                    "covered_by": [
                        {
                            "beat_id": beat_id,
                            "claim_id": claim_id,
                            "text": next(
                                c.text
                                for b in existing if b.beat_id == beat_id
                                for c in b.claims if c.claim_id == claim_id
                            ),
                        }
                        for beat_id, claim_id in o.covered_by
                    ],
                },
            )
            continue
        held_by = next(b for b in existing if b.beat_id == o.existing_beat_id)
        emit(
            "merge_folded",
            {
                "story_slug": new_story.story_slug,
                "claim_id": o.claim_id,
                "text": texts[o.claim_id].draft.text,
                "span": texts[o.claim_id].draft.source.span,
                "outcome": o.outcome,
                "existing_beat_id": o.existing_beat_id,
                "existing_claim_id": o.existing_claim_id,
                "existing_text": next(
                    c.text for c in held_by.claims if c.claim_id == o.existing_claim_id
                ),
                "judgments": list(o.judgments),
                "new_judgments": list(o.new_judgments),
            },
        )
    emit(
        "merge_decided",
        {
            "story_slug": new_story.story_slug,
            "story": story,
            "beat_id": None,
            "claims": [
                {
                    "claim_id": o.claim_id,
                    "outcome": o.outcome,
                    "existing_beat_id": o.existing_beat_id,
                    "existing_claim_id": o.existing_claim_id,
                }
                for o in outcomes
            ],
            "rerun": list(rerun),
        },
    )
    return MergeOutcome(
        story_slug=new_story.story_slug,
        place=new_story.place,
        judge_story=answer["story"],
        judge_model=judge_model,
        story=story,
        beat_id=None,
        claims=outcomes,
        judged=list(claims),
        rerun=rerun,
    )


# ── Applying an outcome ─────────────────────────────────────────────────────


def _rebound(claim: model.Claim) -> model.Verdict:
    """The claim's verdict re-bound over its current sources — judge model
    and entailment untouched."""
    return model.Verdict(
        judge_model=claim.verdict.judge_model,
        entailed=claim.verdict.entailed,
        bound_to=model.bind(claim.text, "\n".join(s.span for s in claim.sources)),
    )


def _new_claim(
    judged: JudgedClaim, claim_id: str, source: model.Source, *, superseded: bool = False
) -> model.Claim:
    return model.Claim(
        claim_id=claim_id,
        text=judged.draft.text,
        kind="belief" if superseded else judged.draft.kind,
        status="superseded" if superseded else "resolved",
        sources=[source],
        resolved_value=None,
        resolution=None,
        verdict=judged.verdict,
    )


def apply(outcome: MergeOutcome, beats: Sequence[model.Beat]) -> list[model.Beat]:
    """Materialize `outcome` over `beats`; see the module docstring.

    Returns a new list — the caller's beats are never mutated. A held
    outcome cannot be applied (ValueError: it is a queue item). Every
    matched claim lands in the beat that holds its match, whatever the
    story verdict; a `new` claim stays with the story, whose record is the
    runner's to assemble. Every beat the outcome names must be among
    `beats`.
    """
    if outcome.held:
        raise ValueError(f"held outcome for story {outcome.story_slug!r} cannot be applied")
    targets = {o.existing_beat_id for o in outcome.claims if o.existing_beat_id is not None}
    if outcome.beat_id is not None:
        # `merge` never sets beat_id now (the story is always its own beat);
        # kept because `apply` is public and may be handed a built outcome.
        targets.add(outcome.beat_id)
    for beat_id in sorted(targets - {b.beat_id for b in beats}):
        raise ValueError(f"beat {beat_id!r} is not among the beats given")

    judged = {c.draft.claim_id: c for c in outcome.judged}
    claims_of = {
        b.beat_id: [c.model_copy(deep=True) for c in b.claims]
        for b in beats
        if b.beat_id in targets
    }
    for item in outcome.claims:
        new = judged[item.claim_id]
        if item.outcome == "covered":
            # Absorbed, not written: the new claim sits inside the union of
            # the named claims, none of which its source states in full.
            continue
        if item.outcome == "new":
            # Nothing to write: an unmatched claim stays with its story,
            # whose record the runner assembles (owner ruling 2026-09-22).
            continue
        claims = claims_of[item.existing_beat_id]
        old = next(c for c in claims if c.claim_id == item.existing_claim_id)
        written = new.draft.source.model_copy(
            update={"stated_value": item.new_value, "judgments": list(item.judgments)}
        )
        if item.outcome == "same":
            old.sources.append(written)
            if old.resolution is None:
                old.resolution = model.Resolution(by="corroborated")
            old.verdict = _rebound(old)
        elif item.outcome == "contested":
            for source in old.sources:
                if source.stated_value is None:
                    source.stated_value = item.existing_value
            old.sources.append(written)
            old.status = "contested"
            old.resolved_value = None
            old.resolution = None
            old.verdict = _rebound(old)
        elif item.outcome == "supersedes":
            old.kind = "belief"
            old.status = "superseded"
            claims.append(_new_claim(new, item.applied_claim_id, written))
        elif item.outcome == "superseded":  # the new claim arrives as a dated belief
            claims.append(_new_claim(new, item.applied_claim_id, written, superseded=True))
        else:
            raise ValueError(f"no rule applies outcome {item.outcome!r}")
    return [
        b.model_copy(update={"claims": claims_of[b.beat_id]}) if b.beat_id in claims_of else b
        for b in beats
    ]
