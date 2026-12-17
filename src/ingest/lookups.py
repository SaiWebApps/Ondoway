"""What a person, or a researcher working for one, found when looking a fact up.

`{city}/looked-up.json` lists every fact checked against sources other than its book, by the
fact's exact text:

    {"fact": "...", "label": "legend", "tell": "...", "source": ["https://..."],
     "checked_on": "2026-12-13"}

A look-up outranks both the book and the "can it still be told today" judge, whose answers
come from memory. Its label says how sure the fact is (`judge_claims.FactLabel`), or
`left_out` when it cannot be told at all. Every fact that is told has its `tell`: the
sentence to tell, worded the way the label needs and holding only what was confirmed. When
that is the book's own sentence the fact is told as its book gives it. Nothing a look-up
found may sit anywhere the writer does not read it.

Keeping a fact its book states needs one source online that agrees, except settled history
nothing online mentions, which needs none. Changing what a book says needs the place's own
website, a public record, or two separate sources. The researcher applies those rules; the
file records what was found.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from src.ingest import model
from src.ingest.judge_claims import FactLabel, JudgedClaim

LOOKUPS_FILE = "looked-up.json"

#: The judge named on a fact told in a look-up's words: no model said its book supports it.
LOOKED_UP = "looked-up"


class Lookup(BaseModel):
    """One fact looked up."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact: str
    label: FactLabel | Literal["left_out"]
    tell: str | None = None
    source: tuple[str, ...] = ()
    checked_on: str

    @model_validator(mode="after")
    def _a_told_fact_says_what_to_tell(self) -> Lookup:
        if (self.label == "left_out") != (self.tell is None):
            raise ValueError(f"a told fact has a telling, a fact left out has none: {self.fact!r}")
        if self.tell is not None and not self.tell.strip():
            raise ValueError(f"a telling is a sentence: {self.fact!r}")
        # Only leaving a fact out, or telling settled fact in its book's own words, may
        # stand on the book alone.
        on_the_book = self.label == "left_out" or (self.label == "fact" and self.in_book_words)
        if not self.source and not on_the_book:
            raise ValueError(f"a look-up names its source: {self.fact!r}")
        return self

    @property
    def in_book_words(self) -> bool:
        """Whether the fact is told exactly as its book gives it."""
        return self.tell is not None and self.tell.strip() == self.fact.strip()


def load(city_dir: Path) -> dict[str, Lookup]:
    """The city's look-ups by fact; {} when it has none. Raises ValueError when one fact is
    listed twice, since the two could disagree."""
    path = Path(city_dir) / LOOKUPS_FILE
    if not path.is_file():
        return {}
    found: dict[str, Lookup] = {}
    for raw in json.loads(path.read_text(encoding="utf-8")):
        lookup = Lookup.model_validate(raw)
        if lookup.fact in found:
            raise ValueError(f"{path} lists a fact twice: {lookup.fact!r}")
        found[lookup.fact] = lookup
    return found


def settled(claim: JudgedClaim, lookup: Lookup) -> JudgedClaim | None:
    """The claim as its look-up says to tell it; None when it is left out. A looked-up fact
    never carries its book's year: the look-up says what is true today. One told in the
    look-up's words keeps the book passage it started from, and says where they came from."""
    if lookup.tell is None:
        return None
    if lookup.in_book_words:
        return claim.model_copy(update={"label": lookup.label, "dated": None})
    text = lookup.tell.strip()
    return claim.model_copy(update={
        "draft": claim.draft.model_copy(update={"text": text}),
        "verdict": model.Verdict(
            judge_model=LOOKED_UP, entailed=True,
            bound_to=model.bind(text, claim.draft.source.span),
        ),
        "corrected_from": lookup.source,
        "corrected_on": lookup.checked_on,
        "also_told_by": (),
        "dated": None,
        "label": lookup.label,
    })
