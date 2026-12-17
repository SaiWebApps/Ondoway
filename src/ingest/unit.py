"""The unit of work an ingest phase operates on: one chunk of one source.

Docs/ingestion/rebuild-spec.md pins the shape below.

Step 1 landed `Unit` itself — frozen, extra='forbid', built from
a source_id/chunk/text triple plus the same as_of/rights_basis fields a
`model.Source` carries — its derived `.key` and `.custom_id()` (the Batch
API's `custom_id` contract, `^[a-zA-Z0-9_-]{1,64}$`, capped at 60 chars of
key plus a 3-char `-aN` suffix so it never exceeds 64), its `.source()`
factory (stamps a span with the unit's own source_id/chunk/as_of/
rights_basis), and `load_unit()` (reads a real chunk file from disk
byte-for-byte — no whitespace normalization — and raises FileNotFoundError,
never a silent empty unit, when the chunk is missing).

`Unit` deliberately does not re-derive `model.Source`'s own as_of/
rights_basis rules (that would be two places disagreeing eventually): a
`model_validator(mode="after")` builds a throwaway probe `model.Source`
from the unit's own fields and lets ITS validation run, so a bad as_of or
rights_basis surfaces as the same pydantic ValidationError a bad
`model.Source` would raise — through `model.Source`'s public constructor
only, never a private import of `model._validate_as_of`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from src.ingest import gates, model

_VALID_CUSTOM_ID_ATTEMPTS = (1, 2)
_CUSTOM_ID_KEY_CAP = 60

#: The most words one unit holds. The claims of a longer chapter do not fit in one answer,
#: and every claim check reads the whole unit again.
PART_WORDS_MAX: int = 4_200


class Unit(BaseModel):
    """One chunk of one source, ready for a decompose/group phase call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    city: str
    source_id: str
    chunk: str
    text: str
    as_of: int | str
    rights_basis: Literal[*model.RIGHTS_BASIS_VALUES]
    path: Path | None = None
    #: Which part of its chapter this is, from 1; 0 for a whole chapter.
    part: int = 0
    #: Where `text` starts in the chapter, in UTF-8 bytes.
    start_byte: int = 0

    @model_validator(mode="after")
    def _as_of_and_rights_basis_match_a_real_source(self) -> Unit:
        """Delegate to model.Source's own rules rather than re-deriving them."""
        model.Source(
            source_id=self.source_id,
            chunk=self.chunk,
            span="",
            as_of=self.as_of,
            rights_basis=self.rights_basis,
        )
        return self

    @property
    def key(self) -> str:
        """The unit's stable identity: slug(source_id-chunk), and its part."""
        key = model.slug(f"{self.source_id}-{self.chunk}")
        return f"{key}-part-{self.part}" if self.part else key

    def custom_id(self, attempt: int) -> str:
        """The Batch API custom_id for one attempt (1 = first ask, 2 = re-ask).

        Capped at `_CUSTOM_ID_KEY_CAP` characters of `.key` so the result
        always fits the API's 64-character limit regardless of source_id
        length.
        """
        if attempt not in _VALID_CUSTOM_ID_ATTEMPTS:
            raise ValueError(f"attempt must be one of {_VALID_CUSTOM_ID_ATTEMPTS}, got {attempt!r}")
        return f"{self.key[:_CUSTOM_ID_KEY_CAP]}-a{attempt}"

    def source(self, span: str) -> model.Source:
        """Build a model.Source over `span`, carrying the unit's own fields and
        a `{byte_span, sha256}` pointer into this unit's text.

        `span` is a grounded citation (`gates.ground_span`): it is located in
        the unit's raw text (`gates.locate_raw_span`) to mint the pointer, and
        the span stored is the located passage whitespace-normalized, so it
        matches what `recover()` yields through the pointer. The verbatim text
        is kept in-process only — `write.beat_record` strips it from the
        committed record, which carries just the pointer.

        A span that cannot be located — a restate that wrote literal escapes or
        garbage into the citation (judge_claims' restate fallback), a judge's
        paraphrase — gets a pointerless Source carrying the span unchanged: the
        span gate still refuses it in the unit, the restate fallback still swaps
        it for the original's grounded source, and the commit gate still refuses
        any pointerless source. A pointer is only ever minted onto real bytes."""
        raw = gates.locate_raw_span(span, self.text)
        if raw is None:
            return model.Source(
                source_id=self.source_id,
                chunk=self.chunk,
                span=span,
                as_of=self.as_of,
                rights_basis=self.rights_basis,
            )
        (begin, end), sha = model.span_pointer(self.text, raw[0], raw[1])
        byte_span = (self.start_byte + begin, self.start_byte + end)
        return model.Source(
            source_id=self.source_id,
            chunk=self.chunk,
            byte_span=byte_span,
            sha256=sha,
            span=gates.normalize_ws(self.text[raw[0] : raw[1]]),
            as_of=self.as_of,
            rights_basis=self.rights_basis,
        )


def load_unit(
    books_root: Path,
    *,
    city: str,
    source_id: str,
    chunk: str,
    as_of: int | str,
    rights_basis: str,
) -> Unit:
    """Load one chunk file verbatim into a Unit.

    `books_root` is a city's Books directory (e.g. `Books/new_york`); the
    chunk file is `books_root/source_id/chunk.txt`. Reads the file
    byte-for-byte (no whitespace normalization) and lets a missing file
    raise FileNotFoundError rather than returning a silent empty unit.
    """
    path = Path(books_root) / source_id / f"{chunk}.txt"
    text = path.read_text()
    return Unit(
        city=city,
        source_id=source_id,
        chunk=chunk,
        text=text,
        as_of=as_of,
        rights_basis=rights_basis,
        path=path,
    )


def split_unit(unit: Unit) -> list[Unit]:
    """`unit`, or its parts when it holds more than `PART_WORDS_MAX` words: as few as fit,
    of about equal length, each ending where a sentence does. The parts' texts joined are
    the unit's, and their spans point into the chapter."""
    words = len(unit.text.split())
    count = -(-words // PART_WORDS_MAX)
    if count < 2:
        return [unit]
    sentences = model.sentence_bounds(unit.text)
    parts, begin = [], 0
    for _start, end in sentences:
        enough = len(unit.text[begin:end].split()) >= words / count
        if enough and len(parts) < count - 1:
            parts.append((begin, end))
            begin = end
    parts.append((begin, len(unit.text)))
    return [
        unit.model_copy(update={
            "text": unit.text[start:end], "part": number,
            "start_byte": len(unit.text[:start].encode("utf-8")),
        })
        for number, (start, end) in enumerate(parts, 1)
    ]
