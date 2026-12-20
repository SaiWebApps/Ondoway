"""What a person, or a researcher working for one, found when looking a fact up.

`{city}/looked-up.json` lists every fact checked against sources other than its book, by the
fact's exact text:

    {"fact": "...", "label": "legend", "tell": "...", "source": ["https://..."],
     "checked_on": "2026-12-13"}

A person's look-up outranks both the book and the engine's own online check while it is fresh.
No look-up, a person's or the engine's, is trusted after `KEPT_DAYS`: the fact is asked again,
and the fresh answer replaces it. What the engine's online check found is kept in
`{city}/engine-looked-up.json`, in the same shape, so a later run asks only new facts.

A look-up's label says how sure the fact is (`judge_claims.FactLabel`), or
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
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from src.ingest import model
from src.ingest.judge_claims import FactLabel, JudgedClaim

LOOKUPS_FILE = "looked-up.json"

#: What the engine's own online checks found, by fact, so a later run asks only new facts.
REMEMBERED_FILE = "engine-looked-up.json"

#: How long a look-up is trusted before its fact is asked again.
KEPT_DAYS: int = 365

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


def _fresh(lookup: Lookup, today: date) -> bool:
    """Whether a look-up is young enough to trust: one older than KEPT_DAYS is asked again."""
    return (today - date.fromisoformat(lookup.checked_on)).days <= KEPT_DAYS


def load(city_dir: Path, today: date) -> dict[str, Lookup]:
    """The city's fresh look-ups by people, by fact; {} when it has none. Raises ValueError
    when one fact is listed twice, since the two could disagree."""
    path = Path(city_dir) / LOOKUPS_FILE
    if not path.is_file():
        return {}
    found: dict[str, Lookup] = {}
    for raw in json.loads(path.read_text(encoding="utf-8")):
        lookup = Lookup.model_validate(raw)
        if lookup.fact in found:
            raise ValueError(f"{path} lists a fact twice: {lookup.fact!r}")
        found[lookup.fact] = lookup
    return {fact: lookup for fact, lookup in found.items() if _fresh(lookup, today)}


def load_remembered(city_dir: Path, today: date) -> dict[str, Lookup]:
    """What the engine's online checks found, by fact, without answers older than
    KEPT_DAYS; {} when it has found nothing yet."""
    return {
        fact: lookup for fact, lookup in _remembered(city_dir).items() if _fresh(lookup, today)
    }


def remember(city_dir: Path, found: Iterable[Lookup]) -> None:
    """Add `found` to what the engine remembers; a newer answer for a fact replaces the older
    one. Written whole to a temporary name and renamed, so a crash leaves the old file."""
    kept = _remembered(city_dir) | {lookup.fact: lookup for lookup in found}
    path = Path(city_dir) / REMEMBERED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + ".tmp")
    staging.write_text(
        json.dumps([x.model_dump(mode="json") for x in kept.values()], ensure_ascii=False),
        encoding="utf-8",
    )
    staging.replace(path)


def _remembered(city_dir: Path) -> dict[str, Lookup]:
    path = Path(city_dir) / REMEMBERED_FILE
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {lookup.fact: lookup for lookup in (Lookup.model_validate(x) for x in raw)}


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
