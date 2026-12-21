"""Prompt copy for looking up one story's facts online before the story is written.

The checker sees one story's facts, each with its book's year and the book's own words, and
today's date, and searches the web. For every fact it answers how sure it is, the sentence to
tell, and the pages it used. The sentence is the only thing the writer sees, so everything the
look-up found that matters goes into it; the reason it gives is kept for the record only.

Web search always cites its sources, which the provider refuses beside a JSON answer schema,
so the answer is asked for as JSON at the end of the text and read from there.

Slots are substituted with plain `str.replace`, never `str.format`, for the same reason
prompts/decompose.py gives.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.ingest.prompts.narrate import DISPUTED_TELLING, SOURCE_TALK

#: The bars that keep one wrong page from carrying a fact into a story: guidebooks and even a
#: place's own site repeat errors, so a page that agrees is not enough on its own for these.
SOURCE_RULES: tuple[str, ...] = (
    "A detail you add that the book does not give (an age, a date, a winner, a number, "
    "\"the majority\") needs two separate sources that agree. With only one, leave it out "
    "and keep the sentence as simple as the book had it.",
    "A claim that something was the first, the only, the largest, the oldest or the biggest "
    "needs two separate sources that agree, the book's own claim included. With only one, "
    "leave the claim out and keep the rest of the fact.",
    "A place's own website settles facts about the place itself (when it opened, what it "
    "holds, its address). For what people achieved there (who won, who started out there), "
    "it counts as one source, not two.",
    "When sources give different numbers because they count differently (a collection "
    "counted by works or by objects, by one century range or another), the fact is "
    "\"disputed\", not \"changed\": \"changed\" needs a source saying the thing itself "
    "changed.",
    "Before you keep any detail, search once for a page that disagrees, not only for one "
    "that agrees. When a reliable page disagrees, the detail is disputed or left out.",
)

#: How a looked-up fact may be told; `left_out` when it may not be told at all.
LOOK_UP_LABELS: tuple[str, ...] = (
    "fact", "changed", "legend", "fiction", "disputed", "left_out",
)

LOOK_UP_PROMPT = (
    "You check the facts of one story for an audio walking tour, before it is written. The "
    "listener stands at {place}; the story is \"{title}\". Today is {today}. Each fact was "
    "taken from a guidebook of the year shown, with the book's own words beside it.\n\n"
    "Search the web and settle every fact. Never answer from memory alone.\n\n"
    "Sources:\n"
    "- To keep what the book says, one reliable page online must agree with it. Settled "
    "history that nothing online mentions (who built a house, and when) may still be kept "
    "in the book's words. A fact about the present (who lives or works there, what is shown, "
    "what is open) never may.\n"
    "- To change what the book says, you need a public record, the place's own website for a "
    "fact about the place itself, or two separate sources that agree. Pages that copy each "
    "other count as one; many copy Wikipedia. Without that, tell only what the book and your "
    "sources agree on.\n"
    + "".join(f"- {rule}\n" for rule in SOURCE_RULES) + "\n"
    "Labels:\n"
    '- "fact": settled and sourced. Told plainly.\n'
    '- "changed": true once, different now. Tell it with its time ("until 2020", "in 1981 '
    'it held"), never as true now.\n'
    '- "legend": a tale about a real place that may not have happened. Tell it as a tale '
    '("the story goes", "he liked to tell how"), with what is known when sources say so.\n'
    '- "fiction": a film, novel or character set here or inspired by this place. Tell it as '
    "the work's story. That the work used this place must itself be sourced.\n"
    f'- "disputed": real sources disagree. Tell it as {DISPUTED_TELLING}.\n'
    '- "left_out": nothing confirms it; sources show it is wrong and no correction holds; it '
    "is opinion no source shares; or it is short-lived.\n\n"
    "The sentence to tell:\n"
    "- It is what the listener hears from this fact, and the only thing the writer of the "
    "story sees. Everything you found that matters goes into it: a corrected number or name, "
    "a later owner, a building's real address. Your reason is never read by the writer.\n"
    "- The listener hears it once: no asides in brackets, and never "
    f"{SOURCE_TALK}. Your sources go in sources, not in the sentence.\n"
    "- Put in only what your sources confirm. When one detail cannot be confirmed (a price, "
    'a count, "six stories"), take that detail out and keep the rest.\n'
    "- Settled fact whose every detail holds: copy the fact exactly as given.\n"
    "- Say where a building stands so a listener can find it: a street and number, a corner "
    'or a landmark. Never "across the avenue", "next door" or "here" for a building that is '
    "not the place itself.\n"
    "- Never stamp the book's year on a fact that is still true.\n"
    "- Short-lived details never go in: opening hours, prices, what is on show now, which "
    "shop or tenant is in a building now. A fact that is only that is left out. What comes "
    'back every year is fine without its dates ("every winter the plaza becomes a skating '
    'rink").\n'
    "- Write it in your own words; never copy seven or more words in a row from a page.\n\n"
    "Across the story:\n"
    "- One detail, one answer: when you correct a detail in one fact, every fact that "
    "repeats it says the same.\n"
    "- Tell a legend once: when several facts tell the same tale, tell it in one of them and "
    "keep in the others only what they add, or leave them out.\n\n"
    "When you have finished searching, end with JSON only, one entry per fact, in this "
    "shape:\n"
    '{"facts": [{"fact": "f01", "label": "fact", "tell": "...", "sources": ["https://..."], '
    '"why": "..."}]}\n'
    'tell is "" for a fact left out. sources lists the pages you used; it is empty only for '
    "settled history kept in the book's words, or a fact left out. why is one plain "
    "sentence for the record.\n\n"
    "{settled}Facts:\n{facts}"
)


def render_look_up(
    place: str, title: str, today: str, facts: Sequence[tuple[str, int, str, str]],
    settled: Sequence[str] = (),
) -> str:
    """Render LOOK_UP_PROMPT over `(id, book's year, fact, book's words)` each, with the
    tellings already settled in the story, which every answer keeps to."""
    lines = "\n".join(
        f"- {ref} [{year}]: {text}\n  book's words: {words}" for ref, year, text, words in facts
    )
    block = (
        "Already settled in this story (do not answer these again; keep every detail you "
        "give the same as here):\n" + "\n".join(f"- {line}" for line in settled) + "\n\n"
        if settled else ""
    )
    rendered = LOOK_UP_PROMPT.replace("{place}", place).replace("{title}", title)
    rendered = rendered.replace("{today}", today).replace("{settled}", block)
    return rendered.replace("{facts}", lines)
