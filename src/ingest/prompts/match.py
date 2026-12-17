"""Prompt copy and structured-output schema for matching the facts of one place.

The matcher sees every checked fact the books give about one place, each with its book
and year, and sorts the ones that tell the same fact into groups. It is shown the fact
texts only, never the book's words: a cited passage runs on into the next fact, and two
different facts then look alike.

Slots are substituted with plain `str.replace`, never `str.format`, for the same reason
prompts/decompose.py gives.
"""

from __future__ import annotations

from collections.abc import Sequence

#: What the members of a group are to each other.
RELATIONS: tuple[str, ...] = (
    "same", "fuller", "overlap", "updated", "rounding", "unclear_number", "conflict"
)

_MATCH_RULES = (
    "Put facts in one group only when they tell the same fact. Give each group a "
    "relation:\n"
    '- "same": they say the same thing, and neither says more.\n'
    '- "fuller": one says everything the others say, plus more ("a bridge by Roebling" and '
    '"a bridge by Roebling, finished in 1866"). keep = the fullest.\n'
    '- "overlap": they tell one fact, and each also adds something small the other does '
    "not. keep = the one that says more.\n"
    '- "updated": a number or a state that changes over time (how many objects a museum '
    "holds, how many people visit, how long a show runs or which room it is in), and both "
    "clearly measure the same thing.\n"
    '- "rounding": near numbers that are clearly the same thing rounded differently. '
    "keep = the one with the rounder number.\n"
    '- "unclear_number": different numbers where it is NOT clear they count the same thing '
    "(a count for one floor, and a count that may be for the whole collection).\n"
    '- "conflict": a fixed fact (the year something was built, who designed it) on which '
    "the books disagree.\n\n"
    "Rules:\n"
    "1. Different claims about the same subject are NOT one fact. \"The city's best-known "
    'bridge" and "a feat of engineering" are two facts.\n'
    '2. A guidebook writer\'s own praise word ("masterpiece", "beloved") does not make two '
    'facts different. "The 1866 masterpiece" and "finished in 1866" are the same fact.\n'
    "3. Two reports of the same reaction are one fact, even when the words differ or only "
    'one names who reacted ("some reviewers hated the opera house while others loved it" '
    'and "a leading newspaper mocked the opera house, but audiences adored it"). This '
    "holds when one of them also quotes a remark or a headline: that is something it "
    "adds. A remark or a headline told by itself is its own fact.\n"
    '4. Two names for one style or look ("beaux-arts" and "neoclassical") are not a '
    "conflict.\n"
    "5. Different counts of different things are not a conflict, and not one fact: how many "
    "maps a library holds and how many centuries they span are two facts.\n"
    "6. Before you call a group same, fuller or overlap, compare every date and number in "
    "its facts. Different values for the same thing make it conflict, updated, rounding or "
    "unclear_number.\n"
    "7. Compare every fact with every other fact, from the same book too: one book often "
    "tells a fact in two places.\n"
    "8. A work, a person or a building can go by its formal title in one fact and its "
    "popular name in another. Treat them as one thing. Two facts that each say the same "
    "work is what the place is proudest of are one fact.\n"
    "9. Two facts that share only a background detail, a name or a year mentioned in "
    'passing, while their main points differ, are two facts: "The bridge opened in 1932 '
    'with a parade" and "The bridge\'s steel was finished in 1932 by a crew of 400". So are a '
    'beginning and an end: "The poet moved in in 1920" and "The poet lived there until 1951". When '
    "the shared detail is the main point of both, they are one fact.\n"
    "10. A fact is in one group at most. List only groups of two or more; a fact that "
    "matches nothing is left out."
)

_GROUPS_SHAPE = (
    '{"groups": [{"members": ["f01", "f07"], "why": "...", "relation": "fuller", '
    '"keep": "f07", "values": []}]}'
)

_ANSWER = (
    "Answer as JSON only, matching this shape exactly, with an empty list when no facts "
    "match:\n"
    f"{_GROUPS_SHAPE}\n"
    "members and keep name facts by their ids. why is one plain sentence. values is empty "
    "except for updated, rounding, unclear_number and conflict: there it gives what each "
    "member states, one short string per member, in the order of members."
)

MATCH_PROMPT = (
    "You sort the facts that guidebooks give about ONE place into groups, one group per "
    "real fact, so a listener never hears the same fact twice.\n\n"
    f"{_MATCH_RULES}\n\n"
    f"{_ANSWER}\n\n"
    "Place: {place}\n\n"
    "Facts:\n{facts}"
)

MATCH_REDO_PROMPT = (
    "Your answer could not be used.\n\n"
    "Your answer:\n{answer}\n\n"
    "Problems:\n{problems}\n\n"
    "Answer again from the start, fixing every problem.\n\n"
    f"{_MATCH_RULES}\n\n"
    f"{_ANSWER}\n\n"
    "Place: {place}\n\n"
    "Facts:\n{facts}"
)

MATCH_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "members": {"type": "array", "items": {"type": "string"}},
                    "why": {"type": "string"},
                    "relation": {"type": "string", "enum": list(RELATIONS)},
                    "keep": {"type": "string"},
                    "values": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["members", "why", "relation", "keep", "values"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["groups"],
    "additionalProperties": False,
}


def render_match(place: str, facts: Sequence[tuple[str, str, int, str]]) -> str:
    """Render MATCH_PROMPT over the place's facts: `(id, book, year, text)` each."""
    return MATCH_PROMPT.replace("{place}", place).replace("{facts}", _fact_lines(facts))


def render_match_redo(
    place: str,
    facts: Sequence[tuple[str, str, int, str]],
    answer: str,
    problems: Sequence[str],
) -> str:
    """Render MATCH_REDO_PROMPT, quoting the refused answer and every problem back.

    Raises ValueError with no problems: a re-ask with nothing to fix is a caller bug."""
    if not problems:
        raise ValueError("render_match_redo requires at least one problem to quote back")
    rendered = MATCH_REDO_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{facts}", _fact_lines(facts))
    rendered = rendered.replace("{answer}", answer)
    return rendered.replace("{problems}", "\n".join(f"- {problem}" for problem in problems))


def _fact_lines(facts: Sequence[tuple[str, str, int, str]]) -> str:
    return "\n".join(f"- {ref} [{book}, {year}]: {text}" for ref, book, year, text in facts)
