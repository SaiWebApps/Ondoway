"""Tests for src/ingest/still_true.py: every checked fact looked up online before any story
is written, and told the way its look-up says. Mock client only."""

from __future__ import annotations

import json
import typing
from datetime import date
from pathlib import Path

from src.ingest import judge_claims, llm, model, prompts, still_true
from src.ingest.decompose import ClaimDraft
from src.ingest.judge_claims import JudgedClaim
from src.ingest.unit import Unit

JUDGE = "claude-opus-5-5-20260601"
TODAY = date(2026, 12, 15)
TEXT = "A famous singer lives upstairs. The hall opened in 1900. It is the oldest in town."
FACTS = ("A famous singer lives upstairs at the hall.", "The hall opened in 1900.",
         "The hall is the oldest in town.")
UNIT = Unit(city="new_york", source_id="book-a", chunk="ch1", text=TEXT, as_of=2002,
            rights_basis="owned_copy")
SOURCE = "https://example.org/hall"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "ingestion"


def claims() -> list[JudgedClaim]:
    source = UNIT.source("The hall opened in 1900.")
    return [
        JudgedClaim(
            draft=ClaimDraft(claim_id=f"c{n}", text=text, kind="state", source=source),
            verdict=model.Verdict(judge_model="j", entailed=True,
                                  bound_to=model.bind(text, source.span)),
        )
        for n, text in enumerate(FACTS, 1)
    ]


QUESTION = still_true.Question(
    "ch1:the-hall", "The Hall", "A Hall of Firsts", tuple((c, TEXT) for c in claims())
)


def ask(*answers: str):
    sent: list[tuple[str, dict | None, str]] = []

    class Recorder(llm.MockClient):
        def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
            sent.extend((text, schema, phase) for _id, text in prompts)
            return super().complete_batch(
                role, prompts, schema, phase=phase, max_tokens=max_tokens
            )

    client = Recorder(lambda _k, _p: None, batch_answers={
        still_true.custom_id(QUESTION, n): llm.MockAnswer(text, JUDGE)
        for n, text in enumerate(answers, 1)
    })
    client.estimate(["x"], list(still_true.TODAY_PLAN))
    return (*still_true.ask([QUESTION], TODAY, client), sent)


def entry(ref: str, label: str, tell: str, sources=(SOURCE,)) -> dict:
    return {"fact": ref, "label": label, "tell": tell, "sources": list(sources), "why": "w"}


def answer(*entries: dict, prose: str = "") -> str:
    return prose + json.dumps({"facts": list(entries)})


ALL_THREE = (
    entry("f01", "changed", "Until 1990 a famous singer lived upstairs at the hall."),
    entry("f02", "fact", FACTS[1], sources=()),
    entry("f03", "left_out", ""),
)


def test_the_checker_searches_with_todays_date_each_facts_year_and_its_books_words():
    _found, _unanswered, [(prompt, schema, phase)] = ask(answer(*ALL_THREE))
    assert "15 December 2026" in prompt and "The Hall" in prompt
    assert f"- f01 [2002]: {FACTS[0]}\n  book's words: {TEXT}" in prompt
    assert (schema, phase) == (None, "TODAY")
    assert "TODAY" in llm.PHASE_TOOLS


def test_the_checker_sees_what_is_already_settled_in_the_story_and_keeps_to_it():
    settled = ("The hall stands at 12 Quay Street.",)
    rendered = prompts.render_look_up("The Hall", "A Hall of Firsts", "15 December 2026",
                                      [("f01", 2002, FACTS[1], TEXT)], settled)
    assert "Already settled in this story" in rendered and settled[0] in rendered
    assert "Already settled" not in prompts.render_look_up("The Hall", "T", "d", [])
    plain = still_true.Question("k", "p", "t", QUESTION.facts)
    told = still_true.Question("k", "p", "t", QUESTION.facts, settled)
    assert still_true.custom_id(plain, 1) != still_true.custom_id(told, 1)


def test_every_fact_comes_back_with_its_label_its_telling_and_its_sources():
    found, unanswered, _sent = ask(answer(*ALL_THREE, prose="I searched three pages. "))
    assert unanswered == {}
    looked = found[QUESTION.key]
    assert {cid: (x.lookup.label, x.lookup.tell) for cid, x in looked.items()} == {
        "c1": ("changed", "Until 1990 a famous singer lived upstairs at the hall."),
        "c2": ("fact", FACTS[1]),
        "c3": ("left_out", None),
    }
    assert looked["c1"].lookup.source == (SOURCE,)
    assert looked["c1"].lookup.checked_on == "2026-12-15"
    assert looked["c1"].why == "w"


def test_an_answer_that_skips_a_fact_or_hides_a_finding_is_asked_again_then_reported():
    skips = answer(*ALL_THREE[:2])
    no_telling = answer(entry("f01", "fact", ""), *ALL_THREE[1:])
    unsourced_change = answer(entry("f01", "changed", "Until 1990.", sources=()),
                              *ALL_THREE[1:])
    for bad in (skips, no_telling, unsourced_change, answer(*ALL_THREE)[:-2], "no JSON"):
        found, unanswered, sent = ask(bad, answer(*ALL_THREE))
        assert (list(found), unanswered, len(sent)) == ([QUESTION.key], {}, 2), bad
    found, unanswered, _sent = ask(skips, skips)
    assert found == {} and list(unanswered) == [QUESTION.key]


def test_the_labels_offered_are_the_labels_a_fact_can_carry():
    offered = prompts.LOOK_UP_LABELS
    assert offered == (*typing.get_args(judge_claims.FactLabel), "left_out")


def test_the_checker_holds_one_page_claims_to_two_sources_and_looks_for_disagreement():
    # One wrong page must not carry a fact into a story: a detail the check adds, a "first"
    # claim, or a famous person's achievement on a place's own site needs two separate
    # sources; differing counts are disputed, not changed; and the check looks for a page
    # that disagrees before it keeps a detail.
    rendered = prompts.render_look_up("The Hall", "A Hall of Firsts", "15 December 2026", [])
    assert len(prompts.SOURCE_RULES) == 5
    for rule in prompts.SOURCE_RULES:
        assert rule in rendered
    assert "the place's own website or a public record, or two separate sources" not in rendered
    # The book cannot be one of the two: a guidebook's "first" is the claim being checked.
    first = next(rule for rule in prompts.SOURCE_RULES if "the first" in rule)
    assert "not counting the book" in first and "book's own claim included" not in first


def test_a_disputed_fact_is_told_one_way_from_look_up_to_writer_to_checker():
    # One rule for telling a fact sources disagree on, heard once: a range or a figure every
    # source agrees with, never talk of the sources, never one view alone.
    rule = prompts.DISPUTED_TELLING
    assert "never" in rule and "sources" in rule
    look_up = prompts.render_look_up("The Hall", "A Hall of Firsts", "15 December 2026", [])
    assert rule in look_up and prompts.SOURCE_TALK in look_up
    # The look-up has already said it the safe way; the writer keeps that, and the story
    # check passes it and flags only a sentence that narrows it or talks of sources.
    keep = prompts.DISPUTED_KEEP
    write = prompts.render_narrate("The Hall", "A Hall of Firsts", ["x"])
    check = prompts.render_check_story("The Hall", "A Hall of Firsts", [("x", ["y"])], "z")
    assert keep in write and keep in check
    assert prompts.SOURCE_TALK in check
    assert "told as plain fact, or with one view only" not in check
    assert "real sources disagree" not in prompts.LABEL_MARKS["disputed"]


def test_a_look_up_is_priced_with_its_searches_and_the_pages_it_reads():
    [call] = still_true.TODAY_PLAN
    assert call.searches_per_unit >= 1
    assert call.overhead_tokens > len(prompts.LOOK_UP_PROMPT) // 4
    # Its re-read steps come from the cache, so most of what it reads is priced as cached.
    assert 0 < call.cached_share < 1


def test_the_look_up_estimate_covers_what_real_look_ups_were_billed():
    # Each step of a look-up re-reads every page found so far, so the estimate must cover
    # the input real look-ups were billed, without pricing them far above it.
    billed = json.loads((FIXTURES / "look_up_usage.json").read_text())["look_ups"]
    paid = sum(b["input_tokens"] for b in billed) / len(billed)
    searched = sum(b["searches"] for b in billed) / len(billed)
    [call] = still_true.TODAY_PLAN
    assert paid <= call.overhead_tokens <= 1.3 * paid
    assert searched <= call.searches_per_unit <= 1.3 * searched
