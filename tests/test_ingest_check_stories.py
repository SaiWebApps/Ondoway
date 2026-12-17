"""Tests for src/ingest/judge_narration.py: each whole story checked against its claims and
the book's own sentences, rewritten once when a sentence is flagged. Mock client only."""

from __future__ import annotations

import json

import pytest

from src.ingest import gates, judge_narration, llm, model, narrate
from src.ingest.decompose import ClaimDraft
from src.ingest.group import Enrichment, Story
from src.ingest.judge_claims import JudgedClaim
from src.ingest.unit import Unit

AUTHOR, JUDGE = "claude-opus-5-20260601", "claude-opus-5-5-20260601"
PLACE = "Harbour Museum"
PASSAGE = (
    "Harbour Museum\n\nThe museum stands at 12 Quay Street. A shipping heiress paid for\n"
    "the whole building, which has\na light in its tower. Work on a new wing is under way."
)
CLAIMS = (
    ("The Harbour Museum stands at 12 Quay Street.", "stands at 12 Quay Street."),
    ("A shipping heiress paid for the building.", "A shipping heiress paid for\nthe whole"),
    ("The museum's tower has a light.", "a light in its tower."),
)
GOOD = "An heiress to a shipping fortune paid for all of it. A light stands in the tower."
WRONG = "An heiress built it in a year."
BAD = f"{WRONG} A light stands in the tower."
UNIT = Unit(city="new_york", source_id="book-a", chunk="ch1", text=PASSAGE, as_of=2022,
            rights_basis="owned_copy")


def claims(*picked: int) -> list[JudgedClaim]:
    out = []
    for n in picked or (1, 2):
        text, span = CLAIMS[n]
        source = UNIT.source(span)
        out.append(JudgedClaim(
            draft=ClaimDraft(claim_id=f"c{n:02d}", text=text, kind="state", source=source),
            verdict=model.Verdict(judge_model="j", entailed=True,
                                  bound_to=model.bind(text, source.span)),
        ))
    return out


def item(text: str, told=None, key: str = "ch1:heiress") -> judge_narration.StoryToCheck:
    told = told or claims()
    story = Story(
        title="The Heiress", story_slug=key.rsplit(":", 1)[-1], place=PLACE, new_poi=False,
        lenses=["hidden_history"], beat_type="anecdote", enrichment=Enrichment(),
        claim_ids=[c.draft.claim_id for c in told],
    )
    return judge_narration.StoryToCheck(
        key, story, narrate.draft_from(text, told, AUTHOR), told, [PASSAGE]
    )


def flags(*sentences: str, only_temporary: bool = False) -> llm.MockAnswer:
    return llm.MockAnswer(json.dumps({"only_temporary": only_temporary, "flags": [
        {"sentence": s, "why": "no claim says so", "kind": "unsupported"} for s in sentences
    ]}), JUDGE)


class Recorder(llm.MockClient):
    """The mock, keeping every prompt it is sent."""

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self.prompts = [*getattr(self, "prompts", []), prompt]
        return super().complete(role, prompt, schema, phase=phase, max_tokens=max_tokens)

    def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
        self.rounds = [*getattr(self, "rounds", []), [text for _id, text in prompts]]
        return super().complete_batch(role, prompts, schema, phase=phase, max_tokens=max_tokens)


def check(items, answers: dict, rewrites: list[str] = ()):
    """`answers` by `(story key, attempt)`."""
    by_key = {i.key: i for i in items}
    client = Recorder(
        lambda _k, _p: None,
        answers={"author": [llm.MockAnswer(json.dumps({"narration": t}), AUTHOR)
                            for t in rewrites]},
        batch_answers={
            judge_narration.check_custom_id(key, by_key[key].draft, attempt): answer
            for (key, attempt), answer in answers.items()
        },
    )
    client.estimate(["x"], list(judge_narration.P5_PLAN))
    events: list[tuple[str, dict]] = []
    judged, failed = judge_narration.check_stories(
        items, client, events=lambda kind, data: events.append((kind, data))
    )
    return judged, failed, events, client


def test_the_judge_reads_the_whole_story_beside_the_books_full_sentences():
    story = item(GOOD)
    judged, failed, events, client = check([story], {(story.key, 1): flags()})
    [[prompt]] = client.rounds
    assert prompt.endswith(f"Narration:\n{GOOD}")
    # The cited words stop mid-sentence; the judge sees the sentence they came from.
    assert ("book's words: A shipping heiress paid for the whole building, which has a light "
            "in its tower.") in prompt
    result = judged[story.key]
    assert result.narration.verdict.model_dump() == {
        "judge_model": JUDGE, "sentences_entailed": 2, "sentences_total": 2,
        "bound_to": model.bind(GOOD),
    }
    assert (result.review.held, failed, events) == (False, {}, [])


def test_a_flagged_sentence_is_quoted_back_once_and_the_rewrite_is_checked():
    story = item(BAD)
    judged, _failed, events, client = check(
        [story], {(story.key, 1): flags(WRONG), (story.key, 2): flags()}, [GOOD]
    )
    assert f'- "{WRONG}": unsupported: no claim says so' in client.prompts[0]
    assert judged[story.key].narration.text == GOOD
    assert not judged[story.key].review.held
    assert [(k, d["attempt"]) for k, d in events] == [("sentence_refused", 1)]


def test_a_story_flagged_twice_is_held_with_its_reasons():
    story = item(BAD)
    judged, failed, events, _client = check(
        [story], {(story.key, 1): flags(WRONG), (story.key, 2): flags(WRONG)}, [BAD]
    )
    result = judged[story.key]
    assert failed == {} and result.review.held
    assert result.narration.flags == [f"not_entailed: {WRONG!r}: unsupported: no claim says so"]
    assert result.narration.verdict.sentences_entailed == 1
    assert [k for k, _ in events][-1] == "beat_held"


def test_a_rewrite_the_code_refuses_is_held_with_the_text_the_judge_saw():
    story = item(BAD)
    judged, _failed, _events, client = check(
        [story], {(story.key, 1): flags(WRONG)}, ["Imagine an heiress paying for it."]
    )
    assert judged[story.key].review.held
    assert judged[story.key].narration.text == BAD
    assert any(f.startswith("gate: framing") for f in judged[story.key].narration.flags)
    assert len(client.rounds) == 1


def test_a_flag_on_words_the_story_does_not_hold_still_counts():
    story = item(BAD)
    judged, *_ = check(
        [story], {(story.key, 1): flags("Not a sentence of it."), (story.key, 2): flags()}, [GOOD]
    )
    assert judged[story.key].narration.text == GOOD


@pytest.mark.parametrize("bad", [
    llm.MockFailure("errored", "boom"), llm.MockAnswer("not json", JUDGE),
    llm.MockAnswer('{"flags": [{"sentence": "x"}]}', JUDGE),
])
def test_a_story_with_no_usable_answer_fails_alone(bad):
    one, other = item(GOOD), item(GOOD, claims(1, 2), key="ch1:other")
    judged, failed, _events, client = check(
        [one, other], {(one.key, 1): bad, (other.key, 1): flags()}
    )
    assert list(judged) == [other.key] and list(failed) == [one.key]
    # Asked once more on its own, since a check costs less than writing the story again.
    assert [len(sent) for sent in client.rounds] == [2, 1]


ADDRESSED = f"The museum stands at 12 Quay Street. {GOOD}"


def test_a_bare_street_address_is_refused_by_code_and_rewritten_out():
    story = item(ADDRESSED, claims(0, 1, 2))
    judged, _failed, events, _client = check(
        [story], {(story.key, 1): flags(), (story.key, 2): flags()}, [GOOD]
    )
    assert judged[story.key].narration.text == GOOD
    assert events[0][1]["reason"].startswith("street address")


@pytest.mark.parametrize(("rewrite", "second", "why"), [
    ("Imagine an heiress paying for it.", None, "gate"),
    (GOOD, flags(GOOD), "judge"),
    (GOOD, llm.MockFailure("errored", "boom"), "transport"),
])
def test_a_failed_address_rewrite_keeps_the_story(rewrite, second, why):
    """A bare location line is never worth a story."""
    story = item(ADDRESSED, claims(0, 1, 2))
    answers = {(story.key, 1): flags()} | ({(story.key, 2): second} if second else {})
    judged, failed, events, _client = check([story], answers, [rewrite])
    assert failed == {}
    assert judged[story.key].narration.text == ADDRESSED
    assert not judged[story.key].review.held
    assert events[-1] == ("address_kept", {"story_slug": "heiress", "why": why})


def test_book_sentences_are_whole_and_stop_at_a_blank_line():
    assert gates.book_sentences("stands at 12", PASSAGE) == "The museum stands at 12 Quay Street."
    assert gates.book_sentences("a new wing", PASSAGE) == "Work on a new wing is under way."
    assert gates.book_sentences("not in the book", PASSAGE) == "not in the book"


def test_a_story_only_about_something_temporary_is_set_aside_without_a_rewrite():
    story = item(BAD)
    judged, failed, _events, client = check(
        [story], {(story.key, 1): flags(WRONG, only_temporary=True)}
    )
    assert (judged, failed) == ({}, {story.key: judge_narration.OUT_OF_DATE})
    assert len(client.rounds) == 1 and not hasattr(client, "prompts")


def test_a_rewrite_that_copies_has_only_its_copying_sentence_written_again():
    story = item(BAD)
    copying = ("A shipping heiress paid for the whole building, which has a light in its tower. "
               "It is bright.")
    by_key = {story.key: story}
    client = Recorder(
        lambda _k, _p: None,
        answers={"author": [
            llm.MockAnswer(json.dumps({"narration": copying}), AUTHOR),
            llm.MockAnswer(json.dumps({"sentences": ["An heiress paid for it all."]}), AUTHOR),
        ]},
        batch_answers={
            judge_narration.check_custom_id(story.key, by_key[story.key].draft, n): answer
            for n, answer in ((1, flags(WRONG)), (2, flags()))
        },
    )
    client.estimate(["x"], list(judge_narration.P5_PLAN))
    judged, _failed = judge_narration.check_stories([story], client)
    assert judged[story.key].narration.text == "An heiress paid for it all. It is bright."
    assert not judged[story.key].review.held
