"""The ingestion record: pydantic model, hashes, slug, shape detection.

Field names come from Docs/ingestion/rebuild-spec.md §2 and are final (no
version marker). This module is built incrementally, one record-model
capability at a time.

Step 1 gave `validate()` shape detection (a legacy-shape record — neither
'claims' nor 'narration' present — is refused with SHAPE_LEGACY, never
parsed further; a record with exactly one of the two keys, or a non-dict
record, is SHAPE_UNKNOWN) and pydantic schema/vocabulary checks on a
new-shape record (extra='forbid' on every model; `as_of` an int year
1000-2100 or an ISO date string; `rights_basis`, claim `kind` and claim
`status` each drawn from their fixed vocabulary).

Step 3 adds: identity (BEAT_ID_MISMATCH, BEAT_ID_COLLISION,
CLAIM_ID_COLLISION), CLAIM_NO_SOURCE, CC_BY_SA_FIELDS_MISSING, the
contested-values rule (CONTESTED_NEEDS_DIFFERING_VALUES), the arc rule
(ARC_TOO_FEW_CLAIMS, exempting STRUCTURAL_BEAT_TYPES), and the remaining
beat-level vocabularies (`beat_type`, `lenses`, `kid_friendly`,
`resolution.by`).

Step 4 adds span grounding: `validate()` takes an optional `chunks_root`
keyword. When omitted (None), grounding is skipped entirely — every prior
call site keeps working unchanged. When given, every source in every
schema-valid claim is checked against `chunks_root/{source_id}/{chunk}.txt`:
a missing chunk file is SPAN_CHUNK_MISSING (never a silent pass), and a
span that isn't a whitespace-normalized substring of the chunk text is
SPAN_NOT_VERBATIM (decisions.verbatim_means — only whitespace is
normalized, never case or punctuation).

Step 5 adds hash and verdict binding: NARRATION_HASH_STALE when a beat's
narration.claims_hash no longer matches a fresh `claims_hash()` over that
beat's own claims, and VERDICT_UNBOUND when a claim's or the narration's
verdict.bound_to no longer matches a fresh `bind()` over its current judged
text/spans (decisions.pinned_definitions). A claim whose span already
failed grounding (SPAN_CHUNK_MISSING/SPAN_NOT_VERBATIM) is not also checked
for VERDICT_UNBOUND — its bound_to is computed over the very span content
grounding just reported as unverified, so a second error over the same
unverified data would be noise on top of the actionable one.

Step 6 adds judge independence: JUDGE_IS_AUTHOR when a claim's or the
narration's own verdict.judge_model equals that beat's narration.author_model
(Docs/ingestion/rebuild-spec.md §2 — "every claim has a verdict whose
judge_model differs from narration.author_model" — extended to the
narration verdict too by decisions.spec_extensions).

Step 7 adds NARRATION_LIFT: `beat.narration.text` shares an 8+
consecutive-word run with one of the beat's own claim spans
(Docs/ingestion/rebuild-spec.md — "Lift = 8+ consecutive words shared with
a span").

Step 7.5 swaps the run measure for `scripts.verbatim.run_outside_quotation`
— the same longest-shared-run gate the legacy pipeline uses — so a run
sitting entirely inside a quotation that names who said it
(`scripts.verbatim.is_attributed`) is exempt: quoting a named speaker and
citing them is not copying the book that also quoted them. This inherits
that function's word contract as-is (case-folded, punctuation stripped),
including its known gap — `is_attributed` has no guidebook check
(decisions.disclosed_not_fixed) — rather than reimplementing a second,
narrower measure.

Slice 4 adds VERDICT_NOT_ENTAILED: a claim whose verdict.entailed is false
is refused — P3 (src/ingest/judge_claims.py) drops a refused claim, so one
on disk means a gate was bypassed.

ADR-0004 adds judgments: a source's `judgments` are its own judgment words
(CONTEXT.md "Judgment"), each a case-insensitive whole word of that
source's span (JUDGMENT_NOT_IN_SPAN). A resolved claim's narration line is
its text plus the words its sources judge it with that the text does not
carry (`claim_judgments`, `narration_line`), and `claims_hash` hashes those
lines: a claim with no judgments hashes as its bare text, as before.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from scripts.verbatim import run_outside_quotation
from src.ingest.llm import same_model
from src.schema.definitions import TAGGABLE_LENSES

CLAIM_KIND_VALUES = ("event", "state", "belief")
CLAIM_STATUS_VALUES = ("resolved", "contested", "superseded")
RIGHTS_BASIS_VALUES = ("owned_copy", "cc_by_sa", "public_domain", "own_work", "permission")
BEAT_TYPE_VALUES = (
    "anecdote",
    "event",
    "character_story",
    "architectural_detail",
    "factoid",
    "sensory_observation",
    "establishing",
    "stop_orientation",
    "transit",
    "sidebar",
    "practicalities",  # prices, hours, tickets, transport (owner ruling 2026-09-13)
)
# The structural beat_types the arc rule (ARC_TOO_FEW_CLAIMS) exempts from
# needing >=2 claims — spec's "structural" beats (decisions.pinned_definitions).
STRUCTURAL_BEAT_TYPES = ("stop_orientation", "transit", "sidebar", "practicalities")


def arc_too_short(beat_type: str, claims: int) -> bool:
    """ARC_TOO_FEW_CLAIMS: a non-structural beat needs at least two claims."""
    return beat_type not in STRUCTURAL_BEAT_TYPES and claims < 2


# Attribution fields a cc_by_sa source must carry (and every other
# rights_basis must NOT): CC_BY_SA_FIELDS_MISSING (decisions.vocabulary_enforced).
CC_BY_SA_ATTRIBUTION_FIELDS = ("article_title", "url", "revision_id", "section", "retrieved_at")
# A shared run of this many consecutive words is a lift: NARRATION_LIFT
# (Docs/ingestion/rebuild-spec.md — "Lift = 8+ consecutive words shared with
# a span").
NARRATION_LIFT_RUN_LENGTH = 8

#: Joining words a proper name may carry without breaking its capitalized
#: run: "Museum of Non-Objective Painting", "Sant Ambroeus and Irving Farm
#: Roasters", "Portrait of Adele Bloch-Bauer I".
PROPER_NAME_SMALL_WORDS: frozenset[str] = frozenset(
    {"a", "an", "the", "of", "and", "for", "on", "at", "in", "de", "du", "la",
     "le", "von", "der", "di", "y", "i", "ii", "iii", "iv", "v"}
)

#: Placeholder a measured run is replaced with: a non-word character, so the
#: masked words can never join a run on either side.
_MASK = "␀"

_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)?")


def _cased_run(run_text: str, text: str) -> re.Match[str] | None:
    """The run as it appears in `text`, case and punctuation intact."""
    words = run_text.split()
    if not words:
        return None
    pattern = r"\W*".join(re.escape(w) for w in words)
    return re.search(pattern, text, re.I)


#: A shared run with no more than this many ORDINARY words — names and
#: their small joining words set aside — is a name with its furniture, not the
#: source's phrasing (owner ruling 2026-10-11). Two passes "the seventh
#: regiment of the New York National Guard" and "in the heart of the Upper
#: East Side"; three still refuses "an eccentric German baroness named Hilla
#: Rebay" (owner ruling 2026-09-13) and "the most elegant hotels in New York
#: City".
NAME_RUN_ORDINARY_WORDS_MAX = 2
#: …and only up to this many words in all: a name with its furniture, not a
#: sentence built of names ("The Astors and the Vanderbilts and the Carnegies
#: built mansions on Fifth Avenue and Madison Avenue" has two ordinary words
#: and is the source's sentence). The pilot's exempt runs were 8 and 9 words.
NAME_RUN_WORDS_MAX = 12
#: A sentence that uses the name exemption may share no more than this many
#: ordinary words with the story's spans, every shared run of
#: `_SENTENCE_RUN_FLOOR`+ words counted (owner ruling 2026-10-12: five or more
#: is a lift). Measured on the whole Moon book's 33 such sentences, each
#: against all of its story's spans: 30 share four or fewer and stay; the
#: near-copies share five ("Grand Central Terminal is a Beaux Arts
#: masterpiece… the romanticism of train travel") and seven. Refusing at four
#: was measured and rejected: it took five more, among them a genre list, a
#: date range, and pieces of five or six words that the seven-word rule
#: allows on their own.
NAME_SENTENCE_ORDINARY_WORDS_MAX = 4
_SENTENCE_RUN_FLOOR = 3
#: How much of a long source counts as "the passage around the name": this many
#: characters either side of where the exempt run sits in it. The P4 gate hands
#: the measure a whole chapter (a cited span can stop mid-sentence), and three
#: stock words found pages away ("in the morning") are not the sentence
#: tracking its source. Measured on the whole Moon book at 150, 300 and 600:
#: the same six sentences refused each time.
LIFT_PASSAGE_CHARS = 300
_SENTENCE_END = re.compile(r"[.!?][\"'\u201d\u2019)]*\s+")


def ordinary_words(cased: str, *, opens_sentence: bool = False) -> int:
    """How many words of a shared run are ordinary words: neither part of a
    proper name nor one of the small joining words (`PROPER_NAME_SMALL_WORDS`).
    A number counts as ordinary.

    A capital that only opens a sentence is not a name unless a capitalized
    word follows it ("Everything at this market" is ordinary; "Sarah Delano
    Roosevelt gave" opens on a name)."""
    words = list(_WORD.finditer(cased))
    small = [w.group().lower() in PROPER_NAME_SMALL_WORDS for w in words]
    capital = [w.group()[0].isupper() and not small[i] for i, w in enumerate(words)]
    ordinary = 0
    for i, word in enumerate(words):
        if small[i]:
            continue
        gap = cased[words[i - 1].end() : word.start()] if i else ""
        opens = opens_sentence if i == 0 else any(mark in gap for mark in ".!?:")
        follows = i + 1 < len(words) and capital[i + 1]
        if not (capital[i] and (not opens or follows)):
            ordinary += 1
    return ordinary


def _sentence_at(text: str, start: int, end: int) -> tuple[int, int]:
    """The bounds of the sentence of `text` that holds [start, end), its
    closing quotation mark included — a slice that lost it would unpair the
    quotation and cost an attributed quote its exemption.

    A plain split on . ! ?: an abbreviation ("Mott St. near…") ends the
    sentence early, so the measure sees less of it. That errs toward passing,
    never toward a false refusal."""
    begin = 0
    for stop in _SENTENCE_END.finditer(text):
        if stop.end() <= start:
            begin = stop.end()
        elif stop.start() >= end - 1:
            return begin, stop.end()
    return begin, len(text)


def _passages_around(run_text: str, sources: Sequence[str]) -> list[str]:
    """Each of `sources` cut down to the passage around `run_text`: a source no
    longer than a passage is kept whole (a cited span); a longer one (a
    chapter) gives `LIFT_PASSAGE_CHARS` either side of every place the run
    sits in it. Where the run cannot be found in a long source as written (the
    book sets the name in _italics_, which the run measure reads through and
    this search does not), the whole source is kept: no passage must never
    mean nothing to measure against."""
    words = run_text.split()
    pattern = re.compile(r"\W*".join(re.escape(w) for w in words), re.I) if words else None
    passages: list[str] = []
    for source in dict.fromkeys(sources):
        if len(source) <= 2 * LIFT_PASSAGE_CHARS:
            passages.append(source)
            continue
        hits = list(pattern.finditer(source)) if pattern is not None else []
        if not hits:
            passages.append(source)
            continue
        for hit in hits:
            begin = max(0, hit.start() - LIFT_PASSAGE_CHARS)
            passages.append(source[begin : hit.end() + LIFT_PASSAGE_CHARS])
    return passages


def _sentence_shared(sentence: str, sources: Sequence[str]) -> tuple[int, list[str]]:
    """Everything `sentence` shares with `sources`: the ordinary words of every
    shared run of `_SENTENCE_RUN_FLOOR`+ words, each word counted once, and the
    runs themselves."""
    ordinary = 0
    runs: list[str] = []
    masked = sentence
    for source in dict.fromkeys(sources):
        for _ in range(16):
            found = run_outside_quotation(masked, source)
            if found["length"] < _SENTENCE_RUN_FLOOR:
                break
            cased = _cased_run(found["text"], masked)
            if cased is None:
                break
            before = masked[: cased.start()].rstrip(" \t\n\"'\u201c\u2018(")
            ordinary += ordinary_words(cased.group(0), opens_sentence=not before)
            runs.append(found["text"])
            masked = masked[: cased.start()] + _MASK * len(cased.group(0)) + masked[cased.end() :]
    return ordinary, runs


def lift_run(
    text: str, source: str, run_length: int, context: Sequence[str] = ()
) -> dict[str, Any] | None:
    """What makes `text` a lift against `source`, or None. Either the first
    run of `run_length`+ words they share, outside an attributed quotation
    (`scripts.verbatim.run_outside_quotation`), that is more than a name with
    its furniture (`length` and `text` are that run's), or a SENTENCE around
    an exempt name run that shares too much (`sentence` is True, `text` is its
    shared runs joined by " … ", `length` their words added up).

    A run is more than a name with its furniture when it has more than
    `NAME_RUN_ORDINARY_WORDS_MAX` ordinary words (`ordinary_words`), or longer
    than `NAME_RUN_WORDS_MAX` words; None when there is none. An exempt run is
    masked and the measure runs again, so a lift elsewhere in the text is
    still found (a text that keeps yielding exempt runs is refused, not
    passed).

    An exempt run does not launder its sentence: the sentence it sits in is
    measured against `source` and `context` (the story's other spans, or the
    same chapter) together — a long source only as the passage around the run
    (`_passages_around`) — and more than `NAME_SENTENCE_ORDINARY_WORDS_MAX`
    shared ordinary words is a lift, reported with every shared run so the
    author sees all of it.

    The ONE measure the P4 narration gate (`gates.lift`) and the commit
    validator (NARRATION_LIFT) share: the Moon pilot (2026-10-03) lost two
    stories to the validator refusing what the gate had passed."""
    masked = text
    found: dict[str, Any] | None = None
    for _ in range(16):
        found = run_outside_quotation(masked, source)
        if found["length"] < run_length:
            return None
        cased = _cased_run(found["text"], masked)
        if cased is None or found["length"] > NAME_RUN_WORDS_MAX:
            return found
        before = masked[: cased.start()].rstrip(" \t\n\"'\u201c\u2018(")
        opens = not before or before[-1] in ".!?:"
        if ordinary_words(cased.group(0), opens_sentence=opens) > NAME_RUN_ORDINARY_WORDS_MAX:
            return found
        begin, end = _sentence_at(text, cased.start(), cased.end())
        shared, runs = _sentence_shared(
            text[begin:end], _passages_around(found["text"], [source, *context])
        )
        if shared > NAME_SENTENCE_ORDINARY_WORDS_MAX:
            return {
                "length": sum(len(run.split()) for run in runs),
                "text": " … ".join(runs),
                "sentence": True,
            }
        masked = masked[: cased.start()] + _MASK * len(cased.group(0)) + masked[cased.end() :]
    return found


def sentence_bounds(text: str) -> list[tuple[int, int]]:
    """The (start, end) bounds of every sentence of `text`, in order, split the way
    `_sentence_at` splits; blank stretches are left out."""
    bounds, begin = [], 0
    for stop in _SENTENCE_END.finditer(text):
        bounds.append((begin, stop.end()))
        begin = stop.end()
    bounds.append((begin, len(text)))
    return [(b, e) for b, e in bounds if text[b:e].strip()]


def lift_runs(
    text: str, source: str, run_length: int, context: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """Every lift `lift_run` finds in `text` against `source`, not only the first:
    each found run is masked out of `text` and the measure runs again. Each entry is
    `lift_run`'s, plus `sentences`: the (start, end) bounds in `text` of every
    sentence the run sits in, so a caller can name or drop exactly those."""
    found_all: list[dict[str, Any]] = []
    masked = text
    for _ in range(16):
        found = lift_run(masked, source, run_length, context)
        if found is None:
            break
        bounds = []
        for piece in found["text"].split(" … "):
            cased = _cased_run(piece, masked)
            if cased is None:
                continue
            bounds.append(_sentence_at(text, cased.start(), cased.end()))
            masked = masked[: cased.start()] + _MASK * len(cased.group(0)) + masked[cased.end() :]
        if not bounds:
            break
        found_all.append({**found, "sentences": sorted(set(bounds))})
    return found_all


def slug(name: str) -> str:
    """NFKD-fold, lowercase, collapse every run of non-[a-z0-9] to one '-',
    strip leading/trailing '-'. Kebab-case.

    Deliberately NOT scripts/beat_builder.slugify
    (decisions.pinned_definitions in run-context.md).
    """
    folded = unicodedata.normalize("NFKD", name)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = folded.lower()
    folded = re.sub(r"[^a-z0-9]+", "-", folded)
    return folded.strip("-")


def bind(text: str, span: str = "") -> str:
    """SHA-256 binding of a judged text to the span(s) that grounded it.

    `bind(text)` (no span) == sha256(text). `bind(text, span)` ==
    sha256(text + NUL + span) — a NUL separator, not '\\n': a '\\n' join
    would let `bind('a\\nb')` collide with `bind('a', '\\nb')`
    (decisions.pinned_definitions).
    """
    payload = text if span == "" else f"{text}\x00{span}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def whole_word(word: str, text: str) -> bool:
    """`word` (any case) stands in `text` as a whole word or phrase. The one
    definition the validator, `claim_judgments` and the merge share
    (ADR-0004), so "carried" and "in its span" can never disagree."""
    stripped = word.strip()
    return bool(stripped) and re.search(
        rf"(?<!\w){re.escape(stripped)}(?!\w)", text, re.IGNORECASE
    ) is not None


def judgment_carried(word: str, text: str, judged: list[str]) -> bool:
    """THE rule for whether a claim already carries a judgment (ADR-0004),
    shared by `claim_judgments` (the narration line and its hash) and the
    merge (what reruns): a whole word of the claim's `text`, or the same
    judgment, case aside, as one its sources already make. The two must
    agree, or a beat's hash changes without a rerun and P7 refuses the
    file (skeptic panel 2026-09-27: "masterpiece" beside "1959 masterpiece")."""
    key = word.strip().lower()
    return whole_word(word, text) or key in {j.strip().lower() for j in judged}


def claim_judgments(claim: dict[str, Any]) -> list[str]:
    """The judgment words a claim's sources make that its text does not
    carry: source order, the first-seen spelling, deduplicated regardless
    of case (`judgment_carried`)."""
    words: list[str] = []
    for source in claim.get("sources", []):
        for word in source.get("judgments") or []:
            if not word.strip() or judgment_carried(word, claim["text"], words):
                continue
            words.append(word.strip())
    return words


def narration_line(text: str, judgments: list[str]) -> str:
    """What P4 and P5 read for one claim, and what `claims_hash` hashes:
    the bare text, or the text with its judgments beside it. No bullet —
    the prompt renderer adds that."""
    return f"{text} (Also called: {', '.join(judgments)})" if judgments else text


def claims_hash(claims: list[dict[str, Any]]) -> str:
    """SHA-256 of the resolved claims' narration lines, '\\n'-joined, in
    file order: each claim's text, plus the judgments its sources make
    that the text does not carry (`narration_line`). A claim with no
    judgments hashes as its bare text, so a beat without them hashes
    exactly as it always has. No resolved claims hashes the empty string.
    """
    lines = [
        narration_line(claim["text"], claim_judgments(claim))
        for claim in claims
        if claim.get("status") == "resolved"
    ]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _normalize_ws(text: str) -> str:
    """Whitespace-normalized: collapse and strip runs of whitespace,
    nothing else (decisions.verbatim_means — case and punctuation, en dash
    included, must match exactly)."""
    return " ".join(text.split())


def recovered_span(source: dict[str, Any], chunks_root: str | Path) -> str:
    """The whitespace-normalized verbatim span a committed source dict points
    at, recovered through its chunk under `chunks_root` — for the offline tools
    (claim_conflicts, lift_report, rejudge) and the run-time
    rerun that read beats.json back, where the span is no longer stored. A dict
    that still carries a non-empty `span` (an in-process record) is taken as-is.

    The value equals what the verdict was bound over at judge time
    (`unit.source` stores `normalize_ws` of the same bytes), so a tool re-binding
    a claim reproduces the exact hash."""
    if source.get("span"):
        return source["span"]
    chunk_text = (
        Path(chunks_root) / source["source_id"] / f"{source['chunk']}.txt"
    ).read_text(encoding="utf-8")
    return _normalize_ws(Source.model_validate(source).recover(chunk_text))


def _validate_as_of(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError("as_of must be an int year or an ISO date string")
    if isinstance(value, int):
        if not (1000 <= value <= 2100):
            raise ValueError("as_of year must be between 1000 and 2100")
        return value
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("as_of string must be an ISO date (YYYY-MM-DD)") from exc
    return value


def span_pointer(chunk_text: str, char_start: int, char_end: int) -> tuple[tuple[int, int], str]:
    """The `(byte_span, sha256)` pointer for `chunk_text[char_start:char_end]`.

    Byte offsets over the chunk's UTF-8 bytes, NOT char offsets: the corpus is
    full of multi-byte accents (Café, Sévigné) and the sha is over bytes, so a
    char slice would split an accent and corrupt the span. The sha is of those
    raw bytes.
    """
    region_bytes = chunk_text[char_start:char_end].encode("utf-8")
    byte_start = len(chunk_text[:char_start].encode("utf-8"))
    byte_span = (byte_start, byte_start + len(region_bytes))
    return byte_span, hashlib.sha256(region_bytes).hexdigest()


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    chunk: str
    #: Pointer into the chunk's UTF-8 bytes, `[start, end)`. The verbatim
    #: source text is NEVER committed to the corpus — `recover()` reconstructs
    #: it from the local chunk on demand and the sha proves the bytes are
    #: unchanged (the grounding gate's provenance check).
    byte_span: tuple[int, int] | None = None
    sha256: str | None = None
    #: The recovered span text, carried IN-PROCESS and in phase checkpoints
    #: only. `run.beat_record` excludes it from the committed record, so a
    #: Source read back from the corpus carries "" here until `validate()`
    #: recovers it from the chunk through the pointer.
    span: str = ""
    as_of: int | str
    rights_basis: Literal["owned_copy", "cc_by_sa", "public_domain", "own_work", "permission"]
    stated_value: str | int | float | None = None
    #: This source's own judgment words, verbatim (ADR-0004); each a
    #: whole word of its span (JUDGMENT_NOT_IN_SPAN).
    judgments: list[str] = []
    # cc_by_sa attribution fields (Rights and licensing in the spec); their
    # presence/absence rule (CC_BY_SA_FIELDS_MISSING) is a later step's check.
    article_title: str | None = None
    url: str | None = None
    revision_id: str | None = None
    section: str | None = None
    retrieved_at: str | None = None

    @field_validator("as_of")
    @classmethod
    def _check_as_of(cls, v: Any) -> Any:
        return _validate_as_of(v)

    @field_validator("byte_span")
    @classmethod
    def _check_byte_span(cls, v: tuple[int, int] | None) -> tuple[int, int] | None:
        if v is None:
            return v
        start, end = v
        if start < 0 or end <= start:
            raise ValueError(f"byte_span must be ordered and non-empty, got {v!r}")
        return v

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, v: str | None) -> str | None:
        if v is not None and re.fullmatch(r"[0-9a-f]{64}", v) is None:
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return v

    def recover(self, chunk_text: str) -> str:
        """The verbatim span this source points at, proven unchanged.

        Slices the chunk's UTF-8 bytes at `byte_span`, verifies the sha, and
        decodes. Raises ValueError when there is no pointer, the span runs past
        the chunk, or the bytes no longer hash to `sha256` (a drifted chunk or
        a tampered span)."""
        if self.byte_span is None or self.sha256 is None:
            raise ValueError("source has no byte_span/sha256 pointer to recover from")
        data = chunk_text.encode("utf-8")
        start, end = self.byte_span
        if end > len(data):
            raise ValueError(
                f"byte_span {self.byte_span} is out of bounds for a {len(data)}-byte chunk"
            )
        region = data[start:end]
        if hashlib.sha256(region).hexdigest() != self.sha256:
            raise ValueError("chunk span sha256 mismatch — the chunk drifted or the span is wrong")
        return region.decode("utf-8")


class Verdict(BaseModel):
    """A claim's judge verdict."""

    model_config = ConfigDict(extra="forbid")

    judge_model: str
    entailed: bool
    bound_to: str


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by: Literal["corroborated", "established", "decided"] | None = None
    decided_by: str | None = None
    decided_at: str | None = None


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    text: str
    kind: Literal["event", "state", "belief"]
    status: Literal["resolved", "contested", "superseded"]
    sources: list[Source] = Field(min_length=1)
    resolved_value: str | int | float | None = None
    resolution: Resolution | None = None
    verdict: Verdict


class NarrationVerdict(BaseModel):
    """The narration's judge verdict (per-sentence entailment)."""

    model_config = ConfigDict(extra="forbid")

    judge_model: str
    sentences_entailed: int
    sentences_total: int
    bound_to: str


class Narration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    claims_hash: str
    author_model: str
    verdict: NarrationVerdict
    flags: list[str] = []


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")

    held: bool = False
    reason: str | None = None


class Beat(BaseModel):
    """The new-shape ingestion record (Docs/ingestion/rebuild-spec.md §2)."""

    model_config = ConfigDict(extra="forbid")

    beat_id: str
    city_name: str
    poi_name: str
    story_slug: str
    title: str
    beat_type: Literal[
        "anecdote",
        "event",
        "character_story",
        "architectural_detail",
        "factoid",
        "sensory_observation",
        "establishing",
        "stop_orientation",
        "transit",
        "sidebar",
        "practicalities",
    ]
    lenses: list[str]
    sub_location: str | None = None
    trigger_address: str | None = None
    claims: list[Claim]
    narration: Narration
    physical_cues: list[str] = []
    entities: list[str] = []
    narrative_function: str | None = None
    emotional_register: str | None = None
    sensory_anchor: bool = False
    inline_foreign_phrases: list[str] = []
    pronunciation: str | None = None
    kid_friendly: Literal["yes", "no"] | None = None
    duration_sec: int = 0
    review: Review | None = None

    @field_validator("lenses")
    @classmethod
    def _check_lenses(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("lenses must include at least one value")
        if len(set(v)) != len(v):
            raise ValueError("lenses must not contain duplicates")
        invalid = [lens for lens in v if lens not in TAGGABLE_LENSES]
        if invalid:
            raise ValueError(f"lenses outside TAGGABLE_LENSES: {invalid}")
        return v


def _record_shape(record: Any) -> str:
    """Structural shape per decisions.shape_detection: both 'claims' and
    'narration' present -> 'new'; neither -> 'legacy'; exactly one, or a
    non-dict record -> 'unknown'. Never keys on script_body.
    """
    if not isinstance(record, dict):
        return "unknown"
    has_claims = "claims" in record
    has_narration = "narration" in record
    if has_claims and has_narration:
        return "new"
    if not has_claims and not has_narration:
        return "legacy"
    return "unknown"


# Pydantic error loc segments this step maps to a specific code. Checked
# against every segment of an error's `loc` (not just the last one) because
# a Union-typed field's error `loc` can end in a branch tag (e.g. 'int' /
# 'str' for `as_of: int | str`) rather than the field name itself.
_FIELD_CODES = {
    "as_of": "AS_OF_INVALID",
    "rights_basis": "RIGHTS_BASIS_INVALID",
    "kind": "CLAIM_KIND_INVALID",
    "status": "CLAIM_STATUS_INVALID",
    "sources": "CLAIM_NO_SOURCE",
    "beat_type": "BEAT_TYPE_INVALID",
    "lenses": "LENS_INVALID",
    "kid_friendly": "KID_FRIENDLY_INVALID",
    "by": "RESOLUTION_BY_INVALID",
}


def _error_code_for(err: dict[str, Any]) -> str:
    # Only the last two `loc` segments can name the actually-invalid field:
    # a plain field error's loc ends in (field_name,); a Union-typed field's
    # loc can end in (field_name, branch_tag) instead (the branch pydantic
    # tried, e.g. 'int'/'str' for `as_of: int | str`). Scanning every
    # segment (not just these two) would false-match a container field
    # name — e.g. an extra key nested under `sources` (loc ends in
    # (..., 'sources', 0, 'page')) must stay SCHEMA_INVALID, not
    # CLAIM_NO_SOURCE, even though 'sources' appears earlier in the path.
    loc = err.get("loc", ())
    for loc_part in loc[-2:][::-1]:
        if isinstance(loc_part, str) and loc_part in _FIELD_CODES:
            return _FIELD_CODES[loc_part]
    return "SCHEMA_INVALID"


def _record_label(record: Any, index: int) -> str:
    """'CODE beat_id: detail' when beat_id is present, else 'CODE #index: detail'
    (decisions.pinned_definitions)."""
    if isinstance(record, dict):
        beat_id = record.get("beat_id")
        if isinstance(beat_id, str) and beat_id:
            return beat_id
    return f"#{index}"


def _cc_by_sa_errors(label: str, claim_id: str, source: Source) -> list[str]:
    """CC_BY_SA_FIELDS_MISSING: a cc_by_sa source must carry all five
    attribution fields with a '?oldid=' url; every other rights_basis must
    carry none of them (decisions.vocabulary_enforced)."""
    present = [f for f in CC_BY_SA_ATTRIBUTION_FIELDS if getattr(source, f) is not None]

    if source.rights_basis == "cc_by_sa":
        missing = [f for f in CC_BY_SA_ATTRIBUTION_FIELDS if f not in present]
        bad_url = source.url is not None and "?oldid=" not in source.url
        if not missing and not bad_url:
            return []
        detail_parts = []
        if missing:
            detail_parts.append(f"missing {', '.join(missing)}")
        if bad_url:
            detail_parts.append("url missing '?oldid='")
        return [
            f"CC_BY_SA_FIELDS_MISSING {label}: claim {claim_id} source "
            f"{source.source_id}: {'; '.join(detail_parts)}"
        ]

    if present:
        return [
            f"CC_BY_SA_FIELDS_MISSING {label}: claim {claim_id} source "
            f"{source.source_id}: cc_by_sa attribution fields set on a "
            f"{source.rights_basis!r} source ({', '.join(present)})"
        ]
    return []


def _identity_and_arc_errors(
    label: str, beat: Beat, seen_beat_ids: dict[str, str]
) -> list[str]:
    """Post-schema checks on a schema-valid Beat: identity (BEAT_ID_MISMATCH,
    BEAT_ID_COLLISION, CLAIM_ID_COLLISION), the arc rule (ARC_TOO_FEW_CLAIMS,
    exempting STRUCTURAL_BEAT_TYPES), CONTESTED_NEEDS_DIFFERING_VALUES and
    CC_BY_SA_FIELDS_MISSING. `seen_beat_ids` accumulates across the whole
    `validate()` call so collisions are caught across records.
    """
    errors: list[str] = []

    expected_beat_id = f"{beat.city_name}/{slug(beat.poi_name)}/{beat.story_slug}"
    if beat.beat_id != expected_beat_id:
        errors.append(
            f"BEAT_ID_MISMATCH {label}: beat_id does not equal "
            f"city_name/slug(poi_name)/story_slug (expected {expected_beat_id!r})"
        )

    if beat.beat_id in seen_beat_ids:
        errors.append(
            f"BEAT_ID_COLLISION {label}: beat_id already used by "
            f"{seen_beat_ids[beat.beat_id]}"
        )
    else:
        seen_beat_ids[beat.beat_id] = label

    if arc_too_short(beat.beat_type, len(beat.claims)):
        errors.append(
            f"ARC_TOO_FEW_CLAIMS {label}: beat_type {beat.beat_type!r} "
            f"requires >=2 claims, has {len(beat.claims)}"
        )

    seen_claim_ids: set[str] = set()
    for claim in beat.claims:
        if claim.claim_id in seen_claim_ids:
            errors.append(
                f"CLAIM_ID_COLLISION {label}: claim_id {claim.claim_id!r} used more than once"
            )
        else:
            seen_claim_ids.add(claim.claim_id)

        if claim.status == "contested":
            distinct_values = {
                s.stated_value for s in claim.sources if s.stated_value is not None
            }
            if len(claim.sources) < 2 or len(distinct_values) < 2:
                errors.append(
                    f"CONTESTED_NEEDS_DIFFERING_VALUES {label}: claim {claim.claim_id} "
                    "is contested but its sources do not carry two differing stated_value"
                )

        for source in claim.sources:
            errors.extend(_cc_by_sa_errors(label, claim.claim_id, source))
            for word in source.judgments:
                # `source.span` is "" only when it could not be recovered (no
                # chunks_root, or a grounding failure already reported) — the
                # verbatim text is then unavailable, so this check is skipped
                # rather than run against an empty string.
                if source.span and not whole_word(word, source.span):
                    errors.append(
                        f"JUDGMENT_NOT_IN_SPAN {label}: claim {claim.claim_id} source "
                        f"{source.source_id}: judgment {word!r} is not a whole word of its span"
                    )

    return errors


def _judge_independence_errors(label: str, beat: Beat) -> list[str]:
    """JUDGE_IS_AUTHOR: a claim's or the narration's own verdict.judge_model
    must never equal that beat's narration.author_model — the judge may
    never include the author (decisions.spec_extensions extends the base
    per-claim rule to the narration verdict too).
    """
    errors: list[str] = []
    author_model = beat.narration.author_model

    for claim in beat.claims:
        if same_model(claim.verdict.judge_model, author_model):
            errors.append(
                f"JUDGE_IS_AUTHOR {label}: claim {claim.claim_id} verdict.judge_model "
                f"equals narration.author_model ({author_model!r})"
            )

    if same_model(beat.narration.verdict.judge_model, author_model):
        errors.append(
            f"JUDGE_IS_AUTHOR {label}: narration verdict.judge_model equals "
            f"narration.author_model ({author_model!r})"
        )

    return errors


def _verdict_entailed_errors(label: str, beat: Beat) -> list[str]:
    """VERDICT_NOT_ENTAILED: a claim whose own judge refused it
    (`verdict.entailed` false) must never reach disk — P3 drops such a
    claim after its one re-ask (src/ingest/judge_claims.py), so one on
    disk is a bypassed gate, not a record of a decision."""
    return [
        f"VERDICT_NOT_ENTAILED {label}: claim {claim.claim_id} verdict.entailed is false"
        for claim in beat.claims
        if not claim.verdict.entailed
    ]


def lift_sources(beat: Beat, chunks_root: Path | None) -> list[tuple[str, str]]:
    """What a beat's narration is measured against for a lift, as (what, text):
    the chunk each claim was cited from when `chunks_root` holds it — a cited
    span is a pointer and can stop mid-sentence, so the chunk is what the P4
    gate reads too — and otherwise the claim's own span."""
    sources: dict[tuple[str, str], str] = {}
    for claim in beat.claims:
        for source in claim.sources:
            chunk_path = (
                chunks_root / source.source_id / f"{source.chunk}.txt"
                if chunks_root is not None
                else None
            )
            if chunk_path is not None and chunk_path.is_file():
                sources.setdefault(
                    ("its source chunk", str(chunk_path)), chunk_path.read_text(encoding="utf-8")
                )
            else:
                sources.setdefault(("a source span", source.span), source.span)
    return [(what, text) for (what, _key), text in sources.items()]


def _narration_lift_errors(label: str, beat: Beat, chunks_root: Path | None) -> list[str]:
    """NARRATION_LIFT: `beat.narration.text` shares an 8+ word run, measured
    outside attributed quotation and a name with its furniture exempt
    (`lift_run`), with what its claims were cited from (`lift_sources`: the
    chunks when given, else the spans) — or a sentence of it around such a
    name shares too much with them together.
    Reports the first source (claim/source order) whose run clears the
    block; stops there rather than listing every one a narration lifts from.
    """
    sources = lift_sources(beat, chunks_root)
    texts = [text for _what, text in sources]
    for what, text in sources:
        found = lift_run(beat.narration.text, text, NARRATION_LIFT_RUN_LENGTH, context=texts)
        if found is None:
            continue
        if found.get("sentence"):
            return [
                f"NARRATION_LIFT {label}: a narration.text sentence shares "
                f"{found['length']} words with {what} around an exempt "
                f"name: {found['text']!r}"
            ]
        return [
            f"NARRATION_LIFT {label}: narration.text shares an "
            f"{found['length']}-word run with {what}: {found['text']!r}"
        ]
    return []


def _span_errors(chunks_root: Path, label: str, beat: Beat) -> tuple[list[str], set[str]]:
    """Span grounding for every source of every claim in a schema-valid beat,
    against `chunks_root/{source_id}/{chunk}.txt` (decisions.chunks_root —
    uniform lookup, no per-book directory mapping).

    The record commits no verbatim text, only a `{byte_span, sha256}` pointer
    into the chunk. Grounding slices the chunk's bytes at `byte_span`, hashes
    them, and compares to the stored `sha256` (`Source.recover`): equality IS
    grounding — stricter than the old whitespace-folded substring. A missing
    chunk file is SPAN_CHUNK_MISSING, never a silent pass; a missing pointer,
    an out-of-bounds span or a sha mismatch is SPAN_NOT_VERBATIM. Both name
    the beat, claim_id and source_id (AC-13).

    On a grounded source whose in-memory `span` is still empty (a record read
    back from the corpus), the recovered text is normalized and stored on the
    source, so the downstream JUDGMENT/VERDICT/lift checks read the verbatim
    passage the pointer proves — never an empty string.

    Returns `(errors, flagged_claim_ids)` — the claim_ids of every claim with
    at least one grounding failure, so `_hash_and_verdict_errors` can skip
    VERDICT_UNBOUND for a claim whose bound_to is computed over span content
    already reported as unverified.
    """
    errors: list[str] = []
    flagged_claim_ids: set[str] = set()
    for claim in beat.claims:
        for source in claim.sources:
            chunk_path = chunks_root / source.source_id / f"{source.chunk}.txt"
            if not chunk_path.exists():
                errors.append(
                    f"SPAN_CHUNK_MISSING {label}: claim {claim.claim_id} source "
                    f"{source.source_id}: chunk file not found at {chunk_path}"
                )
                flagged_claim_ids.add(claim.claim_id)
                continue
            chunk_text = chunk_path.read_text(encoding="utf-8")
            try:
                recovered = source.recover(chunk_text)
            except ValueError as exc:
                errors.append(
                    f"SPAN_NOT_VERBATIM {label}: claim {claim.claim_id} source "
                    f"{source.source_id}: {exc}"
                )
                flagged_claim_ids.add(claim.claim_id)
                continue
            if not source.span:
                source.span = _normalize_ws(recovered)
    return errors, flagged_claim_ids


def _hash_and_verdict_errors(
    label: str, beat: Beat, skip_claim_ids: set[str] | None = None
) -> list[str]:
    """NARRATION_HASH_STALE and VERDICT_UNBOUND (decisions.pinned_definitions).

    `skip_claim_ids` (claim_ids already flagged by `_span_errors`) excludes
    a claim's VERDICT_UNBOUND check — see the module docstring.
    """
    skip_claim_ids = skip_claim_ids or set()
    errors: list[str] = []

    expected_claims_hash = claims_hash([claim.model_dump() for claim in beat.claims])
    if beat.narration.claims_hash != expected_claims_hash:
        errors.append(
            f"NARRATION_HASH_STALE {label}: narration.claims_hash does not match "
            "a fresh recomputation over this beat's claims"
        )

    for claim in beat.claims:
        if claim.claim_id in skip_claim_ids:
            continue
        # The verdict binds `hash(text + spans)`. When a span could not be
        # recovered (no chunks_root, or a grounding failure already reported),
        # its text is unavailable, so the bind cannot be recomputed and this
        # check is skipped — never run against an empty span.
        if not all(source.span for source in claim.sources):
            continue
        expected_bound_to = bind(claim.text, "\n".join(source.span for source in claim.sources))
        if claim.verdict.bound_to != expected_bound_to:
            errors.append(
                f"VERDICT_UNBOUND {label}: claim {claim.claim_id} verdict.bound_to "
                "does not match bind(text, sources)"
            )

    expected_narration_bound_to = bind(beat.narration.text)
    if beat.narration.verdict.bound_to != expected_narration_bound_to:
        errors.append(
            f"VERDICT_UNBOUND {label}: narration verdict.bound_to does not match "
            "bind(narration.text)"
        )

    return errors


def validate(records: list[dict[str, Any]], chunks_root: str | Path | None = None) -> list[str]:
    """Validate a list of raw beat records (as read from beats.json).

    Returns a list of error strings, each 'CODE label: detail'. Never
    raises — a legacy or malformed record is reported, not thrown.

    This step enforces shape (new vs legacy vs unknown), pydantic
    schema/vocabulary rules on a new-shape record (extra='forbid', as_of,
    rights_basis, claim kind/status), the identity/arc/CC-BY-SA/contested
    rules, hash and verdict binding (NARRATION_HASH_STALE, VERDICT_UNBOUND),
    judge independence (JUDGE_IS_AUTHOR), narration lift (NARRATION_LIFT),
    and — when `chunks_root` is given — span grounding (see the module
    docstring). `chunks_root=None` (the default) skips span grounding
    entirely, so every pre-step-4 call site is unaffected. See the module
    docstring for what is deliberately not checked yet.
    """
    root = Path(chunks_root) if chunks_root is not None else None
    errors: list[str] = []
    seen_beat_ids: dict[str, str] = {}
    for index, record in enumerate(records):
        label = _record_label(record, index)
        shape = _record_shape(record)
        if shape == "legacy":
            errors.append(f"SHAPE_LEGACY {label}: legacy-shape record, refused")
            continue
        if shape == "unknown":
            errors.append(f"SHAPE_UNKNOWN {label}: record shape is neither new nor legacy")
            continue
        try:
            beat = Beat.model_validate(record)
        except ValidationError as exc:
            for err in exc.errors():
                code = _error_code_for(err)
                detail = err.get("msg", "invalid")
                errors.append(f"{code} {label}: {detail}")
            continue
        # Grounding runs first: it verifies each source's pointer against the
        # chunk and recovers the verbatim span onto the (otherwise empty)
        # Source, so the identity/lift/verdict checks below read real text.
        span_errs: list[str] = []
        span_flagged_claim_ids: set[str] = set()
        if root is not None:
            span_errs, span_flagged_claim_ids = _span_errors(root, label, beat)
        errors.extend(_identity_and_arc_errors(label, beat, seen_beat_ids))
        errors.extend(_judge_independence_errors(label, beat))
        errors.extend(_verdict_entailed_errors(label, beat))
        errors.extend(_narration_lift_errors(label, beat, root))
        errors.extend(_hash_and_verdict_errors(label, beat, skip_claim_ids=span_flagged_claim_ids))
        errors.extend(span_errs)
    return errors
