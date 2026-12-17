"""Match the facts of one place across every book, before any story is written.

`match_place(place, facts, client)` asks the merge judge once which of a place's checked
facts tell the same fact, and returns the groups it found. `settle(stories, groups)` then
decides in code, asking no model, what each story keeps:

- A shared fact is kept word for word in one of its existing wordings, never rewritten,
  and every other telling is dropped with whatever small extras it had. A telling whose
  loss would be more than that, a quoted headline or a fact of its own, is not dropped.
- It is told in one story: the one with more facts of its own, and on a tie the story the
  kept wording came from.
- Both books are listed as its sources only when they say exactly the same thing.
- A number that changed over time, or one whose meaning is unclear, plays from the newest
  book. The unclear one is also put in front of a person.
- A fixed fact on which the books disagree plays nowhere until a person decides. Code
  enforces this for years whatever the judge answered.

A bad answer is re-asked once. A place whose second answer is also bad keeps its facts
unmatched and says so, since a repeat is a smaller fault than a lost story.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from src.ingest import gates, llm, model, prompts
from src.ingest.decompose import extract_json_object
from src.ingest.judge_claims import JudgedClaim
from src.ingest.narrate import emitter

#: Output tokens requested for one place's groups, after the judge's thinking
#: (tests/test_ingest_output_caps.py).
MATCH_MAX_TOKENS: int = 32_000

#: What the estimate prices per fact matched: the groups plus the thinking before them.
MATCH_EXPECTED_OUTPUT_TOKENS_PER_FACT: int = 130

Relation = Literal[
    "same", "fuller", "overlap", "updated", "rounding", "unclear_number", "conflict"
]
#: Relations that carry what each member states.
_VALUED: frozenset[str] = frozenset({"updated", "rounding", "unclear_number", "conflict"})

#: Relations in which the newest book's number plays.
_NEWEST_PLAYS: frozenset[str] = frozenset({"updated", "unclear_number"})

#: A count dated this many years before its book tells how things began, not an old total.
HISTORY_YEARS: int = 5

#: Relations that drop a telling without anyone seeing it, so a hidden disagreement on a
#: year has to be looked for.
_QUIET: frozenset[str] = frozenset({"same", "fuller", "overlap"})

#: A four-digit number a guidebook gives as a year. One after a counting word, or inside a
#: longer number, is a count ("more than 1700 canvases", "30,000", "$1800").
_YEAR_RE = re.compile(
    r"(?<![\d,.$])"
    r"(?<!\bthan )(?<!\bover )(?<!\bsome )(?<!\bnearly )(?<!\balmost )(?<!\bleast )(?<!\bup to )"
    r"(?:1\d{3}|20\d{2})(?![\d]|[,.]\d|['\u2019]?s\b)"
)

#: A range whose end gives only its last two figures: its century, then the end.
_YEAR_RANGE_RE = re.compile(r"(?<!\d)(1\d|20)\d{2}\s?[-\u2013]\s?(\d{2})(?!\d)")

#: A fact at a place, named by the story that tells it and its id there.
FactRef = tuple[str, str]


@dataclass(frozen=True)
class Fact:
    """One checked fact at a place: where it is told, and the claim."""

    story: str
    claim: JudgedClaim
    #: The book's own sentence the fact was taken from, when the chapter is at hand.
    sentence: str = ""
    #: An earlier matching kept this wording to stand for other tellings.
    stands_for_others: bool = False

    @property
    def ref(self) -> FactRef:
        return self.story, self.claim.draft.claim_id

    @property
    def year(self) -> int:
        return model.as_of_year(self.claim.draft.source.as_of)


@dataclass(frozen=True)
class Group:
    """Facts that tell one fact, and which wording is kept."""

    members: tuple[Fact, ...]
    relation: Relation
    keep: Fact
    why: str
    #: What each member states, in member order; empty when the relation has no values.
    values: tuple[str, ...] = ()


# ── Asking ──────────────────────────────────────────────────────────────────


def match_place(
    place: str,
    facts: Sequence[Fact],
    client: llm.ModelClient,
    events: llm.EventSink | None = None,
) -> tuple[list[Group], str | None]:
    """The groups among `facts`, and why the place could not be matched (None when it
    was). Pure: nothing is settled here."""
    if len(facts) < 2:
        return [], None
    emit = emitter(events)
    handled = {f"f{n:02d}": fact for n, fact in enumerate(facts, 1)}
    lines = [
        (ref, fact.claim.draft.source.source_id, fact.year, fact.claim.draft.text)
        for ref, fact in handled.items()
    ]
    prompt = prompts.render_match(place, lines)
    problems: list[str] = []
    for attempt in (1, 2):
        try:
            completion = client.complete(
                "merge_judge", prompt, prompts.MATCH_SCHEMA, phase="MATCH",
                max_tokens=MATCH_MAX_TOKENS,
            )
        except (llm.EmptyCompletion, llm.TruncatedCompletion, ValueError) as exc:
            if isinstance(exc, llm.LlmError) and not isinstance(
                exc, llm.EmptyCompletion | llm.TruncatedCompletion
            ):
                raise
            problems = [f"transport: {exc}"]
            continue
        emit("match_answered", {
            "place": place, "attempt": attempt, "model": completion.model_id,
            "answer": completion.text,
        })
        groups, problems = _read(completion.text, handled)
        if not problems:
            checked = [_without_other_facts(group, place) for group in groups]
            return [_with_hidden_conflict(group) for group in checked if group], None
        prompt = prompts.render_match_redo(place, lines, completion.text, problems)
    reason = "; ".join(problems)
    emit("match_failed", {"place": place, "facts": len(facts), "reason": reason})
    return [], reason


def _read(text: str, handled: dict[str, Fact]) -> tuple[list[Group], list[str]]:
    """The answer's groups, and every reason it cannot be used."""
    parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("groups"), list):
        return [], ["the answer was not JSON matching the schema"]
    groups: list[Group] = []
    problems: list[str] = []
    seen: set[str] = set()
    for number, raw in enumerate(parsed["groups"], 1):
        found = _group_problems(number, raw, handled, seen)
        if found:
            problems.extend(found)
            continue
        seen.update(raw["members"])
        groups.append(
            Group(
                members=tuple(handled[ref] for ref in raw["members"]),
                relation=raw["relation"],
                keep=handled[raw["keep"]],
                why=raw["why"],
                values=tuple(raw["values"]) if raw["relation"] in _VALUED else (),
            )
        )
    return groups, problems


def _group_problems(
    number: int, raw: object, handled: dict[str, Fact], seen: set[str]
) -> list[str]:
    shape = {"members": list, "why": str, "relation": str, "keep": str, "values": list}
    if not isinstance(raw, dict) or any(
        not isinstance(raw.get(key), kind) for key, kind in shape.items()
    ):
        return [f"group {number} does not match the schema"]
    members, problems = raw["members"], []
    unknown = [ref for ref in members if ref not in handled]
    if unknown:
        problems.append(f"group {number} names {unknown}, which are not facts listed here")
    if len(set(members)) != len(members) or len(members) < 2:
        problems.append(f"group {number} must name two or more different facts")
    taken = sorted(set(members) & seen)
    if taken:
        problems.append(f"group {number} uses {taken}, already in another group")
    if raw["keep"] not in members:
        problems.append(f"group {number}: keep {raw['keep']!r} is not one of its members")
    if raw["relation"] not in prompts.RELATIONS:
        problems.append(f"group {number}: unknown relation {raw['relation']!r}")
    elif raw["relation"] in _VALUED:
        values = raw["values"]
        if len(values) != len(members) or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            problems.append(f"group {number}: values must give what each member states")
        elif len(set(values)) < 2:
            problems.append(
                f"group {number}: a {raw['relation']} needs two different values"
            )
    return problems


def years(text: str) -> set[str]:
    """Every year `text` gives, the end of a range ("1877-80") written out in full. A
    decade ("the 1880s") is no one year, and a house number is none at all."""
    text = gates.STREET_ADDRESS_RE.sub(" ", text)
    ends = {f"{century}{end}" for century, end in _YEAR_RANGE_RE.findall(text)}
    return set(_YEAR_RE.findall(text)) | ends


#: Words a fact quotes: a headline, a remark.
_QUOTED_RE = re.compile(r"[\"\u201c]([^\"\u201c\u201d]{3,})[\"\u201d]")
#: What marks quoted words as something said or printed about the place, not a title.
_SAID_RE = re.compile(
    r"\b(?:headline[sd]?|headlined|said|says|wrote|writes|quipped|remark(?:ed)?|declared|"
    r"described|dubbed)\b", re.I
)
#: Two or more capitalized words in a row: a person, a street, a firm.
_NAME_RE = re.compile(r"[A-Z][\w\u2019'-]*(?:\s+[A-Z][\w\u2019'-]*)+")


def _marks(text: str, place: str) -> set[str]:
    """The years and names `text` gives, the place's own name aside."""
    own = {"the", *re.findall(r"\w+", place.lower())}
    names = set()
    for found in _NAME_RE.findall(text):
        # A capital that only opens the sentence is not part of the name.
        name = re.sub(r"^(?:The|A|An|In|At|On|Its|Both)\s+", "", found)
        names.add(name.removesuffix("'s").removesuffix("\u2019s"))
    return years(text) | {
        name for name in names
        if " " in name and not set(re.findall(r"\w+", name.lower())) <= own
    }


def _remarks(text: str) -> list[str]:
    """The headlines and remarks `text` quotes; a quoted title is not one."""
    return _QUOTED_RE.findall(text) if _SAID_RE.search(text) else []


def _without_other_facts(group: Group, place: str) -> Group | None:
    """`group` without the members whose fact would be lost by dropping them; None when
    fewer than two are left. They stay told, beside the group's fact.

    - A quoted headline or remark is kept like any fact, so a telling that carries one
      the kept wording lacks is not dropped.
    - In a group of three or more, what most of the others share is the fact; a member
      that says none of it was let in through another member, and is its own fact.
    - Two facts one sentence of a book gives are two because they say different things, so
      neither is dropped for overlapping the other.
    - A count dated to its own past ("began in 1904 with 26 objects") is history, never an
      old total a newer one replaces.

    A wording that already stands for other tellings stays the one kept: dropped now, it
    would take all of them with it."""
    if group.relation == "updated":
        current = tuple(member for member in group.members if not _is_history(member))
        if len(current) == len(group.members):
            return group
        if len(current) < 2:
            return None
        values = tuple(
            value for member, value in zip(group.members, group.values, strict=True)
            if member in current
        )
        keep = group.keep if group.keep in current else current[0]
        return replace(group, members=current, values=values, keep=keep)
    if group.relation not in _QUIET:
        return group

    def text(member: Fact) -> str:
        return member.claim.draft.text

    members = list(group.members)
    if len(members) > 2:
        marks = {member.ref: _marks(text(member), place) for member in members}
        given = [mark for found in marks.values() for mark in found]
        shared = {mark for mark in given if given.count(mark) > 1}
        if shared:
            members = [member for member in members if marks[member.ref] & shared]
    standing = [member for member in members if member.stands_for_others]
    best = standing or members
    keep = group.keep if group.keep in best else max(best, key=lambda m: len(text(m)))
    members = [
        member for member in members
        if member == keep or (
            all(quoted in text(keep) for quoted in _remarks(text(member)))
            and not (group.relation == "overlap" and _one_sentence(member, keep))
        )
    ]
    if len(members) < 2:
        return None
    return replace(group, members=tuple(members), keep=keep)


def _is_history(fact: Fact) -> bool:
    return any(int(y) < fact.year - HISTORY_YEARS for y in years(fact.claim.draft.text))


def _one_sentence(one: Fact, other: Fact) -> bool:
    """Whether one book sentence gave both. A citation can run into the next sentence, so
    one fact's text may hold the other's."""
    if not one.sentence or not other.sentence:
        return False
    return one.sentence in other.sentence or other.sentence in one.sentence


def _with_hidden_conflict(group: Group) -> Group:
    """`group`, turned into a conflict when a telling about to be dropped gives a year the
    kept one contradicts. A telling that only adds or lacks a year contradicts nothing."""
    if group.relation not in _QUIET:
        return group
    kept = years(group.keep.claim.draft.text)
    given = [years(member.claim.draft.text) for member in group.members]
    if not any(found - kept and kept - found for found in given):
        return group
    return Group(
        members=group.members,
        relation="conflict",
        keep=group.keep,
        why=f"the books give different years ({group.why})",
        values=tuple(
            ", ".join(sorted(found)) or "no year given" for found in given
        ),
    )


# ── Settling ────────────────────────────────────────────────────────────────


def with_own_ids(claims: Sequence[JudgedClaim]) -> list[JudgedClaim]:
    """One story's claims with ids unique in it: two books number their claims alike."""
    ids = [claim.draft.claim_id for claim in claims]
    if len(set(ids)) == len(ids):
        return list(claims)
    return [
        claim.model_copy(update={
            "draft": claim.draft.model_copy(update={"claim_id": f"c{n:02d}"})
        })
        for n, claim in enumerate(claims, 1)
    ]


def settle(
    stories: Mapping[str, Sequence[JudgedClaim]], groups: Sequence[Group]
) -> dict[str, list[JudgedClaim]]:
    """Every story's claims once each group's fact is told in one place only; a fact the
    books disagree on is told in none.

    `stories` are one place's stories, by name, each with its checked claims."""
    grouped = {member.ref for group in groups for member in group.members}
    own = {
        name: sum((name, claim.draft.claim_id) not in grouped for claim in claims)
        for name, claims in stories.items()
    }
    told = {
        _telling(group, own).ref: _kept(group, plays)
        for group in groups
        if (plays := playing(group)) is not None
    }
    settled: dict[str, list[JudgedClaim]] = {}
    for name, claims in stories.items():
        settled[name] = []
        for claim in claims:
            ref = (name, claim.draft.claim_id)
            if ref not in grouped:
                settled[name].append(claim)
            elif ref in told:
                settled[name].append(told[ref])
        settled[name] = with_own_ids(settled[name])
    return settled


def _telling(group: Group, own: dict[str, int]) -> Fact:
    """The member whose story tells the group's fact: the story with the most facts of
    its own, then the one the kept wording came from, then the first."""
    return max(
        group.members,
        key=lambda m: (own[m.story], m.story == group.keep.story, m == group.keep),
    )


def playing(group: Group) -> Fact | None:
    """The member whose wording plays: the newest book's for a number that changed or
    whose meaning is unclear, none for a fact the books disagree on."""
    if group.relation == "conflict":
        return None
    if group.relation not in _NEWEST_PLAYS:
        return group.keep
    newest = max(member.year for member in group.members)
    if group.keep.year == newest:
        return group.keep
    return next(member for member in group.members if member.year == newest)


def _kept(group: Group, plays: Fact) -> JudgedClaim:
    """The claim that plays, with every book that says exactly the same thing."""
    kept = plays.claim
    if group.relation != "same":
        return kept
    others = [
        source
        for member in group.members
        if member.claim is not kept
        for source in member.claim.sources
    ]
    sources = [*kept.sources]
    for source in others:
        if all((source.source_id, source.span) != (s.source_id, s.span) for s in sources):
            sources.append(source)
    # A book as new that says it without a doubt settles it for the others.
    newest_doubt = max((m.claim.dated or 0 for m in group.members), default=0)
    settled = any(m.claim.dated is None and m.year >= newest_doubt for m in group.members)
    return kept.model_copy(
        update={
            "also_told_by": tuple(sources[1:]),
            "dated": None if settled else newest_doubt,
            "verdict": kept.verdict.model_copy(
                update={"bound_to": bound_over(kept.draft.text, sources)}
            ),
        }
    )


def bound_over(text: str, sources: Sequence[model.Source]) -> str:
    """A claim's verdict binding over every source it cites, as the commit check
    recomputes it."""
    return model.bind(text, "\n".join(source.span for source in sources))
