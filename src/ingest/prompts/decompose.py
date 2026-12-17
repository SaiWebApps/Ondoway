"""Prompt copy and structured-output schema for the P1 decompose phase.

Docs/ingestion/rebuild-spec.md and CONTEXT.md pin the shapes below.

Step 4 landed `DECOMPOSE_PROMPT` (the first-ask prompt, carrying
every pinned extraction rule from the owner's Rule-A copy — self-
containment, no lifted runs, no book apparatus, the four `kind` values),
`REDO_PROMPT` (the re-ask prompt, quoting the prior attempt's refusal
reasons back and asking for a fresh answer "from the start" rather than a
patch), `P1_RESPONSE_SCHEMA` (Claude's structured-output subset of JSON
Schema — only `type`/`properties`/`required`/`additionalProperties`/
`items`/`enum`, every object node's `required` list equal to its own
property names), and the two render functions.

Both prompts carry a `{source}` (and, for the re-ask, a `{problems}`) slot
substituted with plain `str.replace`, never `str.format`: each prompt
embeds a literal JSON example — `{"claims": [...]}"` — whose own braces
`str.format` would misparse as fields. `str.replace` only ever touches the
exact `{source}` / `{problems}` substrings, so the JSON example's braces
survive untouched.
"""

from __future__ import annotations

#: Pinned rule sentences (Rule-A copy) — see AC-19. Kept as their own
#: constants so each survives string assembly as one contiguous phrase.
_STANDS_ALONE = "stands entirely on its own"
_NO_DANGLING_REFERENCE = 'never write "he", "it", "there", "the same year", "later" or "also"'
_NAMES_BOTH_SIDES = "belongs INSIDE a claim that names both sides"
_OWN_WORDING = "Use your own wording"
_EIGHT_WORD_RUN = "eight words of the passage in a row"
_NO_BOOK_CLAIMS = "Never write a claim about the book, its route, its pages or its author"
_KIND_SENTENCE = (
    'Set kind to "event", "state", "belief" or "ambiguous" for every claim '
    "— never anything else."
)
_SPAN_SENTENCE = (
    "The span must be copied exactly from the passage below, word for "
    "word, so it can be checked against the source."
)

#: Slice 10 step 2 — one fact per claim. P1 had emitted compound claims
#: (a relative clause stacking three facts, two facts joined by "and", a list
#: beside its own items) against CONTEXT.md's "one atomic factual
#: statement", and the matching could neither join nor keep them. The carve-out
#: is CONTEXT.md's own: a relation the source STATES is one claim naming
#: both sides — never two events that merely follow each other. The worked
#: example is from Rome, a place no calibration record or replay uses.
_ONE_FACT = (
    "Every claim states exactly one fact about one subject. Split \"X is A and "
    "B\", \"X, which did A, is B\" and \"X did A; Y did B\" into separate claims, "
    "each naming its subject. Split a list into one claim per item — and "
    "never also a claim that lists them together. A relation the passage itself "
    "states between two facts (one caused the other, one contrasts with the "
    f"other) is one fact: it {_NAMES_BOTH_SIDES} — never two events that merely "
    "follow each other, which are two claims.\n"
    "Worked example. Passage: \"The Pantheon, rebuilt by Hadrian around AD 125, "
    "has a dome with an open oculus, and Raphael and two Italian kings are "
    "buried inside; because it became a church in 609, it escaped the "
    "stripping of Rome's other temples.\" Claims: \"Hadrian rebuilt the Pantheon "
    "around AD 125.\" / \"The Pantheon's dome has an open oculus.\" / \"Raphael "
    "is buried in the Pantheon.\" / \"Two Italian kings are buried in the "
    "Pantheon.\" / \"Because the Pantheon became a church in 609, it escaped "
    "the stripping of Rome's other temples.\" (the last is a relation the "
    "passage states, so it stays one claim)."
)

#: Owner ruling 2026-09-24 (option a): a judgment the passage makes about
#: what a claim describes stays IN that claim — measured before the rule, 29
#: of job B's 164 kept claims dropped one ("beloved", "masterpiece") and the
#: narrator reads claim text only. A judgment is part of the fact it
#: qualifies, not a second fact, so the one-fact rule never splits it off.
#: Its examples are words the measurement did not find lost.
_KEEP_JUDGMENTS = (
    "Keep the passage's own judgments: when the passage judges what a claim "
    "describes — its importance, size, quality or reputation, as in "
    '"celebrated", "vast", "the finest", "much-loved" or "panned" — put that '
    "judgment in the same claim as the fact it qualifies, so the claim says how "
    "much the thing matters and what it is like, not only that it exists. A "
    "judgment is part of the fact it qualifies, not a second fact. Keep the "
    "passage's sense of it in your own wording, under the eight-word rule "
    "below, and never add a judgment the passage does not make."
)

#: The JSON shape both prompts ask for. A plain literal (never an f-string
#: or `.format` target) so its braces are inert until `str.replace` swaps
#: in the `{source}` / `{problems}` slots elsewhere in the prompt.
_ANSWER_SHAPE = '{"claims": [{"text": "...", "kind": "...", "span": "..."}]}'

#: What P1 never writes a claim for (owner rulings D1/D2/D3, 2026-11-23; measured in
#: Docs/ingestion/2026-11-23-extractor-tightening-scope.md). Shared verbatim with the P3
#: omission check (prompts/judge.py) so it never asks P1 for what P1 was told to skip.
_NOT_TOUR_MATERIAL = (
    "Write NO claim for visitor logistics — prices, admission, hours, opening days, "
    "tickets, booking, queues, payment, phone numbers, websites, event schedules or how "
    "to get there by subway, bus or taxi. Write NO claim for a shop, restaurant, bar, "
    "café, club or hotel described only by what it sells or serves, its prices, its "
    "ambience, its quality or its popularity; when the passage gives such a venue a "
    "history, an architecture or a story — when it opened, who founded it, what it "
    "replaced or how it changed its street — write claims for that and nothing else "
    "about it. What a dish, a food or a custom is and where it comes from is the culture "
    "of the place, and is tour material even when the passage mentions it while "
    "describing a restaurant or shop. This rule about venues covers commercial "
    "businesses only — never a square, park, street, church, museum or monument."
)

#: What a tour can say at the place. Public-space life and a place's meaning are
#: named explicitly: the first offline draft without them lost the buskers of Union
#: Square and "every New Yorker's backyard".
_TOUR_MATERIAL = (
    "Write claims only for what a narrated walking tour could tell a visitor at the "
    "place: its history, the people and events tied to it, its architecture and what "
    "can be seen there, what it has meant and what it means to the city, the life of "
    "its public spaces (who gathers in a square, park or street and what they do "
    "there), and where things are around the visitor (what they face, where an "
    "entrance is, what stands beside it). Always keep a date, a number or a scale the "
    "passage gives for a place's history. "
    f"{_NOT_TOUR_MATERIAL}"
)

#: Shared with the P3 omission check, so a bare contents list is never an omission.
_NO_INVENTORY = (
    "Never reduce a place to a list of what it holds, shows or sells; write a contents "
    "claim only when the passage presents the contents as remarkable, and then say "
    "what makes them so."
)

_STORY_OVER_INVENTORY = (
    "Prefer the story behind a fact to an inventory of it: when the passage says who "
    "made something, why, when, what it replaced or what happened there, put that in "
    f"the claim. {_NO_INVENTORY}"
)

#: Every extraction rule, shared verbatim by the first ask and the re-ask.
#: Slice 10 job A: the re-ask carried only the one-fact paragraph, and the
#: one omission re-ask regenerated the unit with none of these rules — 424
#: claims from 190, phone numbers and websites as claims, places renamed.
#: E1 (2026-11-30, Docs/ingestion/2026-11-30-story-richness-plan.md): P1 cut Washington's
#: farewell after its first sentence, and the rest was in no claim. The copying gate already
#: exempts a quotation that names its speaker (gates.py), so a whole quote is never refused for
#: length. Measured offline: kept whole in 2 of 2 stand-in runs with this sentence, 1 of 2 without.
_WHOLE_QUOTATION = (
    "When the passage quotes what a named person said or wrote, keep the whole "
    "quotation in one claim, word for word, with who said it: never cut it short, "
    "never split it across claims and never reduce it to a paraphrase."
)

#: A fact that loses these words reads as settled, and nothing after this step can tell.
_TIME_LIMITED = (
    "Keep what makes a fact temporary or unfinished. When the passage says something was "
    "planned, under way, not yet open, closed for now, moved for a while or on show for a "
    "time, the claim says so in plain words, with the year when the passage gives one: "
    '"Work on the library\'s new wing was still under way.", never "The library has a new '
    'wing."; "While its own building was closed, the gallery showed its paintings in a '
    'former bank.", never "The gallery shows its paintings in a former bank." A fact that '
    "is true only of a temporary home or show names that home or show as temporary in the "
    "same claim, even when the passage says it was temporary in another sentence."
)

_RULES = (
    f"Every claim {_STANDS_ALONE}: a reader who has never seen the passage "
    "must be able to understand it with no other claim beside it, so "
    f"{_NO_DANGLING_REFERENCE}. If a claim needs a pronoun, name the actual "
    "person or place instead.\n\n"
    f"{_ONE_FACT}\n\n"
    f"{_KEEP_JUDGMENTS}\n\n"
    f"{_TIME_LIMITED}\n\n"
    f"{_OWN_WORDING}: the claim's own sentence must never repeat "
    f"{_EIGHT_WORD_RUN} outside a quotation you attribute to a named "
    f"speaker. {_WHOLE_QUOTATION} {_SPAN_SENTENCE}\n\n"
    f"{_NO_BOOK_CLAIMS} — no page numbers, no walk directions, no "
    '"the guide recommends".\n\n'
    f"{_TOUR_MATERIAL}\n\n"
    f"{_STORY_OVER_INVENTORY}\n\n"
    f"{_KIND_SENTENCE}"
)

DECOMPOSE_PROMPT = (
    "You are extracting standalone factual claims from a guidebook passage "
    "about a place.\n\n"
    f"{_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_ANSWER_SHAPE}\n\n"
    "Passage:\n{source}"
)

REDO_PROMPT = (
    "Your previous answer had problems:\n{problems}\n\n"
    "Fix every one of them and answer again from the start — do not just "
    "patch the flagged claims — under the same rules as before:\n\n"
    f"{_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_ANSWER_SHAPE}\n\n"
    "Passage:\n{source}"
)

#: The omission re-ask (spec §3 P3, amended in slice 10 by owner ruling A):
#: claims for the omitted facts ONLY, the first pass's claims shown so none
#: is repeated — never a regeneration of the unit, which in job A threw a
#: good first pass away (424 claims from 190, places renamed).
SUPPLEMENT_PROMPT = (
    "These claims have already been extracted from the guidebook passage "
    "below:\n{existing}\n\n"
    "The passage also states these facts, which no claim carries:\n{facts}\n\n"
    "Write claims ONLY for those facts — never repeat or restate a claim listed "
    "above — under the same rules as before:\n\n"
    f"{_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_ANSWER_SHAPE}\n\n"
    "Passage:\n{source}"
)

#: Claude's structured-output subset of JSON Schema, restricted to
#: type/properties/required/additionalProperties/items/enum. Every object
#: node's `required` list equals its own `properties` keys.
P1_RESPONSE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["event", "state", "belief", "ambiguous"],
                    },
                    "span": {"type": "string"},
                },
                "required": ["text", "kind", "span"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["claims"],
    "additionalProperties": False,
}


def render_decompose(unit_text: str) -> str:
    """Render DECOMPOSE_PROMPT with the unit's own text substituted in.

    Uses `str.replace`, not `str.format` — the prompt's own JSON example
    carries literal braces `.format` would misparse as fields.
    """
    return DECOMPOSE_PROMPT.replace("{source}", unit_text)


def render_redo(unit_text: str, problems: list[str]) -> str:
    """Render REDO_PROMPT, quoting every refusal reason back verbatim.

    Raises ValueError when `problems` is empty: a re-ask with nothing to
    fix is a caller bug, not a case worth prompting the model around.
    """
    if not problems:
        raise ValueError("render_redo requires at least one problem to quote back")
    problem_lines = "\n".join(f"- {problem}" for problem in problems)
    rendered = REDO_PROMPT.replace("{problems}", problem_lines)
    return rendered.replace("{source}", unit_text)


def render_supplement(unit_text: str, existing: list[str], facts: list[str]) -> str:
    """Render SUPPLEMENT_PROMPT: the claims already extracted and the omitted
    facts, one per line. Raises ValueError with no fact: a supplement with
    nothing to add is a caller bug."""
    if not facts:
        raise ValueError("render_supplement requires at least one omitted fact")
    rendered = SUPPLEMENT_PROMPT.replace(
        "{existing}", "\n".join(f"- {text}" for text in existing) or "- (none)"
    )
    rendered = rendered.replace("{facts}", "\n".join(f"- {fact}" for fact in facts))
    return rendered.replace("{source}", unit_text)

