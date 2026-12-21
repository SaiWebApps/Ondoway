"""Prompt copy and structured-output schemas for P4 (narrate) and P5
(check the narration).

The author sees the story's claim TEXTS only, never a span and never the
chapter, so a narration cannot copy a source it has not read. The narration
judge reads the whole story against its claims and the book sentences they
came from, and only flags sentences; it never rewrites.

Slots are substituted with plain `str.replace`, never `str.format`, for
the same reason prompts/decompose.py gives: each prompt embeds a literal
JSON example whose braces `.format` would misparse as fields.
"""

from __future__ import annotations

from collections.abc import Sequence

#: The mark beside a claim whose look-up says it is not plain, settled fact: the writer
#: tells it that way, and the checker flags it told any other way.
LABEL_MARKS: dict[str, str] = {
    "changed": "[changed: true once, different now]",
    "legend": "[legend: a tale that may not have happened]",
    "fiction": "[fiction: a story from a film or a book]",
    "disputed": "[disputed: said here the way every source agrees with]",
}

#: Talk of sources that a listener cannot follow on one hearing. The look-up keeps it out
#: of the sentence it hands the writer, and the story check flags it as garbled.
SOURCE_TALK = (
    'talk of the sources ("one historian dates it to", "accounts put it at", "depending on '
    'the source", "the museum has given both numbers")'
)

#: How a fact that real sources disagree on is told, from look-up to written story: it is
#: heard once, so it is said the simplest way every source agrees with.
DISPUTED_TELLING = (
    "a range or a round figure that every source agrees with (\"begun in 1160 or 1163\", "
    "\"a little over two million dollars\"), or both views in one plain sentence; never "
    f"one of them alone, and never {SOURCE_TALK}. A figure the place itself gives today is "
    "not disputed: tell it plainly"
)

#: How the writer keeps, and the story check judges, a disputed claim: the look-up has already
#: said it the way every source agrees with (`DISPUTED_TELLING`), so it is told as it stands.
DISPUTED_KEEP = (
    "keep its range, its round figure or its two views exactly as the claim gives them; it "
    "needs no hedge and no word about sources. Never narrow it to one end of a range, one "
    "view, or a figure of your own"
)

_LABEL_RULE = (
    "- Some claims carry a mark saying how sure they are. Tell each one that way, and keep "
    "the words in it that say so:\n"
    f"  {LABEL_MARKS['changed']}: tell what was so with its time, never as true now.\n"
    f"  {LABEL_MARKS['legend']}: tell it as a tale (\"the story goes\", \"he liked to tell "
    "how\"), never as what happened.\n"
    f"  {LABEL_MARKS['fiction']}: tell it as the film's or the book's story, never as what "
    "happened here.\n"
    f"  {LABEL_MARKS['disputed']}: {DISPUTED_KEEP}.\n"
)

_VOICE_RULES = (
    "Rules:\n"
    "- Every sentence states something one of the claims says. Add nothing "
    "the claims do not say, however well known; drop nothing a claim says except a "
    "street address (below).\n"
    "- Keep each claim's exact meaning. Never trade a word for a stronger or a "
    "different one (\"few\" is not \"none\"; \"a home in 1850\" is not \"built in 1850\"), "
    "and never fill in a detail to make a sentence prettier.\n"
    "- Say a simple fact simply, in the plain words the claim already uses. Reword a "
    "phrase only when it is listed below as the book's own, and then change the words "
    "around the names and numbers, never what is said. A sentence nobody would say "
    "aloud is worse than a plain one.\n"
    # The listener is standing there: an address is navigation, not story, unless the
    # story turns on it.
    "- Never say a street address or a street-and-number location: the listener is "
    "standing there. Say one only when the story turns on the address itself - where "
    "something used to be, a move, a famous address: in London, \"221B Baker Street\" "
    "belongs in a Sherlock Holmes story. A claim that says only where the place stands "
    "may go untold.\n"
    # A story pinned to a neighbourhood or an avenue can be heard anywhere along it.
    "- The exception is a place that is a whole neighbourhood, street or avenue: the "
    "listener may be anywhere in it. There, when the story comes to one building or "
    "corner, name it and say where it stands, as its claim does, before telling the rest; "
    "never call it only \"here\", \"this house\" or \"across the way\".\n"
    "- Say it as someone standing at the place would: present tense for what "
    "is there now, past tense for what happened. Never mention a book, a "
    "guide, an author, a page, a route or a walk.\n"
    "- No framing, openers or transitions: never \"imagine\", \"picture\", "
    "\"envision\", \"welcome\", \"as you walk\", \"next\". A tour engine "
    "supplies those; a beat only tells.\n"
    "- A judgment keeps its source's word (\"a seminal work\", never a paraphrase that "
    "says more). Quote only words a named person said or wrote, and say who.\n"
    "- When several claims carry the same judgment, say it once over all of them "
    "(\"seminal works by Bellini, Holbein and Turner\"), never claim by claim.\n"
    "- Keep each claim's time: what a claim says was so, say was so. How people reacted "
    "at one time is told as that time, never as today's opinion.\n"
    "- A closure, a renovation, a temporary move or a temporary show is never told as "
    "current: it may be over by the time the listener stands here. Tell it in the past "
    "(\"the mansion closed for a long renovation\"), with its year when a claim gives one.\n"
    "- A claim marked [true in 2002, may be over now] was true in that year and may not be "
    "today. Tell it as of that year (\"In 2002 a famous singer still lived upstairs\") or "
    "plainly as the past, never as true now, and never say \"recently\" or \"still\" of "
    "today. Leave it out when it would mean nothing to someone hearing it now.\n"
    f"{_LABEL_RULE}"
    # A story lasts for years; the app itself says what is open.
    "- Never give opening hours, prices, or what is on show now.\n"
    "- Work a claim calls planned or under way is told as begun or planned, never as "
    "finished and never as what is there now: \"In 2015 work began on a new east wing\", "
    "not \"a new east wing was built\" and not \"the new east wing holds\".\n"
    "- Plain spoken English, one story, no headings, no lists."
)

_NARRATION_SHAPE = '{"narration": "..."}'

NARRATE_PROMPT = (
    "Write the narration a listener hears at {place} for the story "
    "\"{title}\", using only the claims below.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_NARRATION_SHAPE}\n\n"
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


def render_narrate(
    place: str,
    title: str,
    claim_texts: list[str],
    book_phrases: Sequence[str] = (),
) -> str:
    """Render NARRATE_PROMPT over the story's claim texts (str.replace), with the
    claims' phrases that are the book's own words, when there are any."""
    rendered = NARRATE_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{title}", title)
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
    rendered = rendered.replace("{book_phrases}", _book_phrase_lines(book_phrases))
    return rendered.replace("{claims}", _claim_lines(claim_texts))


REWORD_PROMPT = (
    "Some sentences of your narration for the story \"{title}\" at {place} still use the "
    "book's own phrases. The rest of it is right and stays as it is.\n\n"
    "Your narration:\n{narration}\n\n"
    "The sentences to write again, each with the phrases it copies:\n{sentences}\n\n"
    "Write only those sentences again, in the same order, one for one. Build each one "
    "differently: start from another part of it, split it in two, or change which fact "
    "leads. Keep every name, number and date, and the exact meaning, and fit it to the "
    "sentences around it.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly, with one entry per sentence "
    "listed:\n"
    '{"sentences": ["..."]}\n\n'
    "Claims:\n{claims}"
)

REWORD_SCHEMA: dict = {
    "type": "object",
    "properties": {"sentences": {"type": "array", "items": {"type": "string"}}},
    "required": ["sentences"],
    "additionalProperties": False,
}


def render_reword(
    place: str,
    title: str,
    claim_texts: list[str],
    narration: str,
    copied: Sequence[tuple[str, Sequence[str]]],
) -> str:
    """Render REWORD_PROMPT: `copied` is each sentence to write again with the phrases it
    takes from the book. Raises ValueError when there is none."""
    if not copied:
        raise ValueError("render_reword requires at least one sentence to write again")
    lines = "\n".join(
        f"{n}. {sentence}\n   copies: " + "; ".join(f'"{phrase}"' for phrase in phrases)
        for n, (sentence, phrases) in enumerate(copied, 1)
    )
    rendered = REWORD_PROMPT.replace("{place}", place)
    rendered = rendered.replace("{title}", title)
    rendered = rendered.replace("{narration}", narration)
    rendered = rendered.replace("{sentences}", lines)
    return rendered.replace("{claims}", _claim_lines(claim_texts))


#: What is wrong with a flagged sentence.
FLAG_KINDS: tuple[str, ...] = ("unsupported", "temporary_as_current", "unplaced", "garbled")

_CHECK_RULES = (
    "Read the narration sentence by sentence against the claims and the book's words. "
    "Flag a sentence when it is:\n"
    '- "unsupported": it says more than the claims do: it adds a date, a cause, a number, '
    "a name, a physical detail or a judgment, or turns one thing into a stronger or a "
    'different thing ("few" becoming "none", "founded" becoming "opened", "a home in '
    '1850" becoming "built in 1850"). So is a claim marked '
    f"{LABEL_MARKS['legend']} or {LABEL_MARKS['fiction']} told as plain fact. A claim "
    f"marked {LABEL_MARKS['disputed']} is right when the sentence does this: "
    f"{DISPUTED_KEEP}. Flag it only when the sentence narrows it.\n"
    '- "temporary_as_current": it tells something temporary, dated, planned or under way '
    "as if it were finished or true now (work under way told as done, a temporary home or "
    'display told as the permanent one, "will open" told as "opens"). So is a claim marked '
    "[true in 2002, may be over now], or one marked "
    f"{LABEL_MARKS['changed']}, that is told as true today; telling it as of its year, "
    "or as the past, is right.\n"
    '- "unplaced": the place is a whole neighbourhood, street or avenue, and the sentence '
    'points at one building or corner ("here", "this house", "across the way") that the '
    "narration has not yet said where to find, though a claim says where it stands.\n"
    '- "garbled": it reads badly, or makes no sense to someone hearing it once. So is '
    f"{SOURCE_TALK}.\n"
    "Do not flag ordinary paraphrase, joining words, the place's own name, or a judgment "
    "the claims give. Do not flag a fact the narration leaves out.\n\n"
    "Then say whether the whole story is out of date, in \"only_temporary\": true when "
    "every claim is about a closure, a renovation, planned works, a temporary home or a "
    "temporary show, so nothing in it would still be so once that ended. One claim about "
    "anything lasting makes it false, and so does history: a museum's first, temporary home "
    "in 1939 is part of its story, not a closure."
)

_FLAGS_SHAPE = (
    '{"flags": [{"sentence": "...", "why": "...", "kind": "unsupported"}], '
    '"only_temporary": false}'
)

#: What stands for the book's words beside a claim its book gets wrong.
CORRECTED_WORDS = "(none: the book is wrong here, and the claim was corrected from other sources)"

CHECK_STORY_PROMPT = (
    "You check one story from an audio walking tour. The listener hears the narration "
    "below. It must say only what its claims say. Each claim comes with the guidebook's "
    "own words it was taken from.\n\n"
    f"{_CHECK_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly, with an empty list when every "
    "sentence is fine:\n"
    f"{_FLAGS_SHAPE}\n"
    "sentence is the exact sentence of the narration; why is one plain sentence.\n\n"
    "{place_line}"
    "Title: {title}\n\n"
    "Claims:\n{claims}\n\n"
    "Narration:\n{narration}"
)

#: What stands for the place in a narration told there. Kept narrow, since the check
#: is a safety gate: "here", "this place", and "the <kind>" only when the place's name
#: ends in a kind of place. Never "it", which may be a painting.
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


P5_FLAGS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sentence": {"type": "string"},
                    "why": {"type": "string"},
                    "kind": {"type": "string", "enum": list(FLAG_KINDS)},
                },
                "required": ["sentence", "why", "kind"],
                "additionalProperties": False,
            },
        },
        "only_temporary": {"type": "boolean"},
    },
    "required": ["flags", "only_temporary"],
    "additionalProperties": False,
}


def render_check_story(
    place: str, title: str, claims: Sequence[tuple[str, Sequence[str]]], narration: str
) -> str:
    """Render CHECK_STORY_PROMPT (str.replace) over the story's claims, each with the
    book's words it was taken from, and the whole narration."""
    lines = "\n".join(
        f"- {text}\n  book's words: {' / '.join(words)}" for text, words in claims
    ) or "- (none)"
    place_line = _PLACE_LINE.replace("{aliases}", _place_aliases(place)).replace("{place}", place)
    rendered = CHECK_STORY_PROMPT.replace("{place_line}", place_line)
    rendered = rendered.replace("{title}", title)
    rendered = rendered.replace("{claims}", lines)
    return rendered.replace("{narration}", narration)


NARRATE_REVISE_PROMPT = (
    "A checker read your narration for the story \"{title}\" at {place} "
    "against the claims it was written from, and refused these sentences:\n\n"
    "{refusals}\n\n"
    "Your narration:\n{narration}\n\n"
    "Write it again from the start, from the same claims, so that every "
    "sentence states only what a claim says — drop or correct whatever no "
    "claim supports.\n\n"
    f"{_VOICE_RULES}\n\n"
    "Answer as JSON only, matching this shape exactly:\n"
    f"{_NARRATION_SHAPE}\n\n"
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
    rendered = rendered.replace("{book_phrases}", _book_phrase_lines(book_phrases))
    return rendered.replace("{claims}", _claim_lines(claim_texts))
