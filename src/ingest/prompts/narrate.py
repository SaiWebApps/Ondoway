"""Prompt copy and structured-output schemas for P4 (narrate) and P5
(judge narration).

Docs/ingestion/rebuild-spec.md §3 (P4, P5) and CONTEXT.md ("Narration",
"Provenance leak", "Lift") pin the shapes below. The author sees the
story's resolved claim TEXTS only (each with any judgments its sources
make, as "(Also called: ...)", ADR-0004) — never a span, never the unit — so a
narration cannot copy a source it has not read; the narration judge judges
one sentence against the claim texts, reading the rest of the narration only
for what its words refer to, and only decides.

Slots are substituted with plain `str.replace`, never `str.format`, for
the same reason prompts/decompose.py gives: each prompt embeds a literal
JSON example whose braces `.format` would misparse as fields.
"""

from __future__ import annotations

from collections.abc import Sequence

_VOICE_RULES = (
    "Rules:\n"
    "- Every sentence states something one of the claims says. Add nothing "
    "the claims do not say, however well known; drop nothing a claim says except a "
    "street address (below).\n"
    # OWNER RULING 2026-09-30: the listener is standing there; an address is navigation,
    # not story, unless the story turns on it (tests/test_ingest_prompts.py).
    "- Never say a street address or a street-and-number location: the listener is "
    "standing there. Say one only when the story turns on the address itself - where "
    "something used to be, a move, a famous address: in London, \"221B Baker Street\" "
    "belongs in a Sherlock Holmes story. A claim that says only where the place stands "
    "may go untold.\n"
    "- Say it as someone standing at the place would: present tense for what "
    "is there now, past tense for what happened. Never mention a book, a "
    "guide, an author, a page, a route or a walk.\n"
    "- No framing, openers or transitions: never \"imagine\", \"picture\", "
    "\"envision\", \"welcome\", \"as you walk\", \"next\". A tour engine "
    "supplies those; a beat only tells.\n"
    "- Your own wording throughout, except a judgment, which keeps its source's word; "
    "quote only words a named person said or wrote, and say who.\n"
    "- Keep each claim's time: what a claim says was so, say was so.\n"
    "- A closure, a renovation, a temporary move or a temporary show is never told as "
    "current: it may be over by the time the listener stands here. Tell it in the past "
    "(\"the mansion closed for a long renovation\"), with its year when a claim gives one.\n"
    "- Plain spoken English, one story, no headings, no lists.\n"
    '- A claim may end with "(Also called: ...)": those are judgments its sources make '
    "about it. Use each as the source's own word, in the sentence that tells that claim "
    '("a seminal work", never a paraphrase that says more), never saying who made them; '
    "when they truly oppose each other (praised against derided), say opinion is divided "
    "and never pick one; different words of praise are no disagreement: use one of them."
    ' Never write the words "also called": a judgment is not a name.\n'
    "- When a claim's own wording and its \"(Also called: ...)\" words truly oppose each "
    "other, that is a disagreement too.\n"
    # Job-B replays r2-r3: "a seminal work" said four times in a row (2026-10-01).
    "- When several claims carry the same word, say it once over all of them "
    '("seminal works by Bellini, Holbein and Turner"), never claim by claim - whether the '
    'word is in their own wording or in their "(Also called: ...)".'
)

_NARRATION_SHAPE = '{"narration": "..."}'

NARRATE_PROMPT = (
    "Write the narration a listener hears at {place} for the story "
    "\"{title}\", using only the claims below.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_NARRATION_SHAPE}\n\n"
    "{told}"
    "{book_phrases}"
    "Claims:\n{claims}"
)

#: Claude's structured-output subset of JSON Schema (type/properties/
#: required/additionalProperties only), every object node's `required`
#: equal to its own property names.
P4_NARRATION_SCHEMA: dict = {
    "type": "object",
    "properties": {"narration": {"type": "string"}},
    "required": ["narration"],
    "additionalProperties": False,
}


def _claim_lines(claim_texts: list[str]) -> str:
    return "\n".join(f"- {text}" for text in claim_texts) or "- (none)"


def _book_phrase_lines(book_phrases: Sequence[str]) -> str:
    """The claims' phrases that are the book's own words, for the writer to avoid; ""
    when there are none."""
    if not book_phrases:
        return ""
    lines = "\n".join(f'- "{phrase}"' for phrase in book_phrases)
    return (
        "These phrases in the claims below are the book's own words. Never reuse one: say "
        "that fact in other words, keeping every name and every judgment word as it is.\n"
        f"{lines}\n\n"
    )


def _told_lines(told: Sequence[str]) -> str:
    """Facts another story already tells at the place, for the writer not to retell;
    "" when there are none."""
    if not told:
        return ""
    lines = "\n".join(f"- {text}" for text in told)
    return (
        "Already told at this place by another story. Tell only what the claims below "
        f"add, and never tell these again:\n{lines}\n\n"
    )


def render_narrate(
    place: str,
    title: str,
    claim_texts: list[str],
    book_phrases: Sequence[str] = (),
    told: Sequence[str] = (),
) -> str:
    """Render NARRATE_PROMPT over the story's claim texts (str.replace), with the
    claims' phrases that are the book's own words and the facts already told at the
    place, when there are any."""
    rendered = NARRATE_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{title}", title)
    rendered = rendered.replace("{told}", _told_lines(told))
    rendered = rendered.replace("{book_phrases}", _book_phrase_lines(book_phrases))
    return rendered.replace("{claims}", _claim_lines(claim_texts))


NARRATE_REDO_PROMPT = (
    "Your narration for the story \"{title}\" at {place} was refused by a "
    "code check:\n\n"
    "Refused narration:\n{narration}\n\n"
    "Problems:\n{problems}\n\n"
    "Write it again from the start, from the same claims, fixing every "
    "problem listed. A lift problem means a claim's own wording is the book's: say that "
    "fact in other words, keeping every name and every judgment word as they are and "
    "changing the words around them.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_NARRATION_SHAPE}\n\n"
    "{told}"
    "{book_phrases}"
    "Claims:\n{claims}"
)


def render_narrate_redo(
    place: str,
    title: str,
    claim_texts: list[str],
    narration: str,
    problems: list[str],
    book_phrases: Sequence[str] = (),
    told: Sequence[str] = (),
) -> str:
    """Render NARRATE_REDO_PROMPT, quoting the refused text and every
    problem back verbatim.

    Raises ValueError with no problems: a re-ask with nothing to fix is a
    caller bug, not a case worth prompting the model around.
    """
    if not any(problem.strip() for problem in problems):
        raise ValueError("render_narrate_redo requires at least one problem to quote back")
    rendered = NARRATE_REDO_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{title}", title)
    rendered = rendered.replace("{narration}", narration)
    rendered = rendered.replace("{problems}", "\n".join(f"- {problem}" for problem in problems))
    rendered = rendered.replace("{told}", _told_lines(told))
    rendered = rendered.replace("{book_phrases}", _book_phrase_lines(book_phrases))
    return rendered.replace("{claims}", _claim_lines(claim_texts))


_SENTENCE_RULE = (
    "A sentence is entailed only when everything it states — every name, "
    "date, number, place and causal link — is stated by one of the claims, "
    "or by two claims read together. A sentence that adds a detail no claim "
    "gives, changes a value, or attaches a cause no claim states is not "
    "entailed, even if the detail is true in the world. Wording may differ "
    "freely; only the facts are judged. A claim's \"(Also called: ...)\" words are "
    "judgments its sources make about it: a sentence that uses one of them about that "
    "claim is entailed on that point, and so is a sentence saying opinion on it is divided "
    "when its judgments truly oppose each other (praised against derided). A sentence that "
    "turns what a claim says happened into something else (\"founded\" into \"opened\", "
    "\"planned\" into \"built\") is not entailed. A sentence that is garbled or does not read "
    "as plain English is not entailed. A sentence that praises, ranks or dramatizes "
    '("shaped everything that came after", "ever since", "the finest") beyond the words '
    'a claim or its "(Also called: ...)" list gives is not entailed: here a judgment is a '
    "fact, and a stronger one is a different fact."
)

_VERDICT_SHAPE = '{"entailed": true, "reason": "..."}'

JUDGE_SENTENCE_PROMPT = (
    "You are checking one sentence of a narration against the claims it "
    "was written from.\n\n"
    f"{_SENTENCE_RULE}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_VERDICT_SHAPE}\n"
    "The reason is one sentence naming which claim supports it, or what no "
    "claim supports.\n\n"
    "{place_line}"
    "{narration_block}"
    "Sentence:\n{sentence}\n\n"
    "Claims:\n{claims}"
)

#: Job-B replay r3: P5 refused "Here the museum has presented…" for not naming the
#: museum, because it never knew the place (2026-10-01). What stands for the place is kept
#: narrow — this is a safety gate: "here", "this place", and "the <kind>" only when the
#: place's name ends in a kind of place. Never "it", which may be a painting.
_PLACE_LINE = "The narration is told at {place}: {aliases} name {place}, and a sentence need "
_PLACE_LINE += "not name it again.\n\n"
_PLACE_KINDS: frozenset[str] = frozenset({
    "museum", "mansion", "collection", "gallery", "galerie", "church", "cathedral",
    "chapel", "synagogue", "temple", "library", "park", "garden", "gardens", "house",
    "hall", "center", "centre", "building", "tower", "bridge", "square", "society",
    "palace", "castle", "cemetery", "market", "station", "theater", "theatre",
})


def _place_aliases(place: str) -> str:
    """The quoted names a sentence may give `place` without naming it: "here" and "this
    place", plus "the <kind>" when its name ends in a kind of place ("the museum" at the
    American Folk Art Museum, "the mansion" at Gracie Mansion)."""
    aliases = ['"here"', '"this place"']
    words = place.split()
    if words and words[-1].lower() in _PLACE_KINDS:
        aliases.append(f'"the {words[-1].lower()}"')
    return ", ".join(aliases[:-1]) + " and " + aliases[-1]


#: The same verdict shape as P3's — a boolean and a sentence — declared
#: on its own because P5 is a different phase under a different judge.
P5_VERDICT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "entailed": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["entailed", "reason"],
    "additionalProperties": False,
}


#: The rest of the narration, shown so a word like "its" or "that collection" points
#: where the narration says it does; the judge still judges the one sentence.
_NARRATION_BLOCK = (
    "The whole narration, for context only: judge the sentence below, and read the rest "
    "only to tell what a word in it such as \"its\", \"that\" or \"they\" refers to.\n"
    "{narration}\n\n"
)


def render_judge_sentence(
    sentence: str, claim_texts: list[str], place: str = "", narration: str = ""
) -> str:
    """Render JUDGE_SENTENCE_PROMPT for one sentence (str.replace), with the place the
    narration is told at and the whole narration when given."""
    place_line = (
        _PLACE_LINE.replace("{aliases}", _place_aliases(place)).replace("{place}", place)
        if place
        else ""
    )
    narration_block = _NARRATION_BLOCK.replace("{narration}", narration) if narration else ""
    rendered = JUDGE_SENTENCE_PROMPT.replace("{place_line}", place_line)
    rendered = rendered.replace("{narration_block}", narration_block)
    rendered = rendered.replace("{sentence}", sentence)
    return rendered.replace("{claims}", _claim_lines(claim_texts))


NARRATE_REVISE_PROMPT = (
    "A checker read your narration for the story \"{title}\" at {place} "
    "sentence by sentence against the claims it was written from, and "
    "refused these sentences:\n\n"
    "{refusals}\n\n"
    "Your narration:\n{narration}\n\n"
    "Write it again from the start, from the same claims, so that every "
    "sentence states only what a claim says — drop or correct whatever no "
    "claim supports.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_NARRATION_SHAPE}\n\n"
    "{told}"
    "{book_phrases}"
    "Claims:\n{claims}"
)


def render_narrate_revise(
    place: str,
    title: str,
    claim_texts: list[str],
    narration: str,
    refusals: list[tuple[str, str]],
    book_phrases: Sequence[str] = (),
    told: Sequence[str] = (),
) -> str:
    """Render NARRATE_REVISE_PROMPT, quoting each refused sentence and the
    judge's reason back verbatim.

    Raises ValueError with no refusals: a re-ask with nothing to fix is a
    caller bug, not a case worth prompting the model around.
    """
    if not refusals:
        raise ValueError("render_narrate_revise requires at least one refused sentence")
    rendered = NARRATE_REVISE_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{title}", title)
    rendered = rendered.replace("{narration}", narration)
    lines = "\n".join(f'- "{sentence}": {reason}' for sentence, reason in refusals)
    rendered = rendered.replace("{refusals}", lines)
    rendered = rendered.replace("{told}", _told_lines(told))
    rendered = rendered.replace("{book_phrases}", _book_phrase_lines(book_phrases))
    return rendered.replace("{claims}", _claim_lines(claim_texts))
