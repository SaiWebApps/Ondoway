"""Tests for src/ingest/match.py: the facts of one place matched across books, and what each
story keeps. The mock client answers for the judge; no network, no spend."""

from __future__ import annotations

import json

import pytest

from src.ingest import llm, match, model, prompts
from src.ingest.decompose import ClaimDraft
from src.ingest.judge_claims import JudgedClaim

PLACE = "Harbour Bridge Museum"
JUDGE = "claude-sonnet-5-20260601"


def claim(claim_id: str, text: str, *, book: str = "book-a", year: int = 2022) -> JudgedClaim:
    source = model.Source(
        source_id=book, chunk="ch1", span=f"{text} ({book})", as_of=year,
        rights_basis="owned_copy",
    )
    return JudgedClaim(
        draft=ClaimDraft(claim_id=claim_id, text=text, kind="state", source=source),
        verdict=model.Verdict(
            judge_model="j", entailed=True, bound_to=model.bind(text, source.span)
        ),
    )


def group(relation: str, keep: match.Fact, *members: match.Fact, values=()) -> match.Group:
    return match.Group(tuple(members), relation, keep, "they match", tuple(values))


def texts(claims) -> list[str]:
    return [c.draft.text for c in claims]


def ask(facts, *answers: dict | str):
    events: list[tuple[str, dict]] = []
    client = llm.MockClient(
        lambda kind, data: events.append((kind, data)),
        answers={"merge_judge": [
            llm.MockAnswer(a if isinstance(a, str) else json.dumps(a), JUDGE) for a in answers
        ]},
    )
    client.estimate(["x"], [llm.PhaseCall("MATCH", "merge_judge", 1, 1, 1)])
    groups, failure = match.match_place(
        PLACE, facts, client, lambda kind, data: events.append((kind, data))
    )
    return groups, failure, events, client


def answer(*groups: dict) -> dict:
    return {"groups": [
        {"why": "same thing", "values": [], "relation": "same", **g} for g in groups
    ]}


# ── What the judge is shown and what is accepted ───────────────────────────


def test_the_judge_sees_the_facts_and_never_the_books_words():
    facts = [("f01", "book-a", 2022, "The bridge opened in 1932.")]
    shown = prompts.render_match(PLACE, facts)
    assert "- f01 [book-a, 2022]: The bridge opened in 1932." in shown
    assert "{" not in shown.split("Place:")[1]


def test_a_good_answer_gives_its_groups():
    facts = [match.Fact("a:s", claim("c01", "The bridge is steel.")),
             match.Fact("b:s", claim("c01", "A steel bridge.", book="book-b"))]
    groups, failure, _events, _client = ask(facts, answer({"members": ["f01", "f02"],
                                                           "keep": "f01"}))
    assert failure is None
    assert [(g.relation, g.keep.ref) for g in groups] == [("same", ("a:s", "c01"))]


@pytest.mark.parametrize(("bad", "problem"), [
    ({"members": ["f01", "f09"], "keep": "f01"}, "not facts listed here"),
    ({"members": ["f01"], "keep": "f01"}, "two or more"),
    ({"members": ["f01", "f02"], "keep": "f03"}, "not one of its members"),
    ({"members": ["f01", "f02"], "keep": "f01", "relation": "conflict"}, "values"),
    ({"members": ["f01", "f02"], "keep": "f01", "relation": "conflict",
      "values": ["1932", "1932"]}, "two different values"),
])
def test_an_answer_that_cannot_be_used_is_asked_again_once(bad, problem):
    facts = [match.Fact("a:s", claim(f"c0{n}", f"Fact {n}.")) for n in (1, 2, 3)]
    groups, failure, events, client = ask(facts, answer(bad), answer())
    assert (groups, failure) == ([], None)
    assert len(client.calls) == 2
    assert problem in match._read(json.dumps(answer(bad)), {
        f"f0{n}": fact for n, fact in enumerate(facts, 1)})[1][0]
    assert [kind for kind, _ in events].count("match_answered") == 2


def test_a_place_that_cannot_be_matched_says_so_and_keeps_its_facts():
    facts = [match.Fact("a:s", claim(f"c0{n}", f"Fact {n}.")) for n in (1, 2)]
    groups, failure, events, _client = ask(facts, "not json", "still not json")
    assert groups == []
    assert "not JSON" in failure
    assert events[-1][0] == "match_failed"


def test_one_fact_needs_no_call():
    _groups, failure, _events, client = ask([match.Fact("a:s", claim("c01", "Alone."))])
    assert failure is None
    assert client.calls == []


# ── A hidden disagreement on a year ────────────────────────────────────────


@pytest.mark.parametrize(("one", "other", "relation"), [
    ("Built in 1901 for a banker.", "A handsome 1902 mansion built for a banker.", "conflict"),
    ("Founded in 1870.", "Founded in 1870, it moved in 1880.", "overlap"),
    ("Founded in 1870.", "Founded by a banker.", "overlap"),
    ("It holds more than 1700 canvases from 1870.", "Canvases from 1870.", "overlap"),
])
def test_a_dropped_year_that_contradicts_the_kept_one_becomes_a_conflict(one, other, relation):
    facts = [match.Fact("a:s", claim("c01", one)),
             match.Fact("b:s", claim("c01", other, book="book-b"))]
    groups, _failure, _events, _client = ask(facts, answer(
        {"members": ["f01", "f02"], "keep": "f01", "relation": "overlap"}))
    assert groups[0].relation == relation
    if relation == "conflict":
        assert groups[0].values == ("1901", "1902")


# ── Tellings that are more than a repeat ───────────────────────────────────


def _asked(*told: str, keep: str = "f01"):
    facts = [match.Fact("a:s", claim(f"c{n:02d}", t)) for n, t in enumerate(told, 1)]
    groups, *_ = ask(facts, answer({
        "members": [f"f{n:02d}" for n in range(1, len(told) + 1)], "keep": keep,
        "relation": "overlap",
    }))
    return [(texts(m.claim for m in g.members), g.keep.claim.draft.text) for g in groups]


def test_a_member_that_says_nothing_the_others_share_is_its_own_fact():
    """Let in through a third telling, it would replace or lose the fact the others share."""
    built = "The Harbour Bridge Museum is a house Ada Lovelace Byrne built."
    home = "The collection has long lived in the house of Ada Lovelace Byrne by the river."
    style = "The Harbour Bridge Museum is a lovely brick structure put up by Cole and Sons."
    assert _asked(built, style, home, keep="f02") == [([built, home], home)]


def test_a_headline_the_kept_wording_lacks_is_not_dropped():
    praise = "The Herald savaged the bridge, but others praised it."
    headline = 'Early critics dismissed the bridge, and one ran the headline "Bridge or Toaster?"'
    assert _asked(praise, headline) == []
    assert _asked(praise, headline, keep="f02") == [([praise, headline], headline)]


def test_a_quoted_title_is_not_a_headline():
    kept = "The show runs over two floors."
    titled = 'The two-floor show is "Ships and Sailors: A Long Voyage".'
    assert _asked(kept, titled) == [([kept, titled], kept)]


def test_a_capital_that_only_opens_a_sentence_is_not_a_shared_name():
    told = ["The Temple of Ana is sandstone.", "The gallery houses a real temple to Ana.",
            "The Cole Wing holds a temple from about 15 B.C.", "The Temple of Ana is hers."]
    assert _asked(*told) == [(told, told[0])]


def _found(facts: list[match.Fact], relation: str, keep: str = "f01", values=()):
    groups, *_ = ask(facts, answer({
        "members": [f"f{n:02d}" for n in range(1, len(facts) + 1)], "keep": keep,
        "relation": relation, "values": list(values),
    }))
    return groups


def test_two_facts_from_one_book_sentence_are_not_one_for_overlapping():
    sentence = "Guests included a president and a future king."
    guests = [match.Fact("a:s", claim("c01", "A president was a guest."), sentence=sentence),
              match.Fact("a:s", claim("c02", "A future king was a guest."),
                         sentence=f"{sentence} In 1891 the estate was sold.")]
    assert _found(guests, "overlap") == []
    # One that says all the other does, and more, still replaces it.
    assert len(_found(guests, "fuller")) == 1


def test_how_something_began_is_not_an_old_count():
    began = match.Fact("a:s", claim("c01", "It began in 1904 with 26 objects.", year=2020))
    now = match.Fact("b:s", claim("c01", "It holds 30,000 objects.", book="book-b", year=2022))
    old = match.Fact("c:s", claim("c01", "It holds 26,000 objects.", book="book-c", year=2016))
    assert _found([began, now], "updated", "f02", ["26", "30,000"]) == []
    [group_] = _found([began, now, old], "updated", "f02", ["26", "30,000", "26,000"])
    assert (group_.members, group_.values) == ((now, old), ("30,000", "26,000"))


def test_a_wording_that_stands_for_others_is_not_dropped_by_a_later_match():
    standing = match.Fact("a:s", claim("c01", "A temple to Ana from 15 B.C."),
                          stands_for_others=True)
    other = match.Fact("b:s", claim("c01", "The east wing holds an intact southern temple."))
    [group_] = _found([standing, other], "overlap", keep="f02")
    assert match.playing(group_) == standing
    # A real disagreement still goes to a person.
    [clash] = _found([standing, other], "conflict", "f02", ["15 B.C.", "20 B.C."])
    assert match.playing(clash) is None


def test_three_tellings_of_one_fact_stay_together():
    told = ["Work began in 2020.", "A renovation began in 2020 and added a hall.",
            "The 2020 renovation closed the museum."]
    assert _asked(*told, keep="f02") == [(told, told[1])]


# ── What each story keeps ──────────────────────────────────────────────────


def _two_stories():
    stories = {
        "a:bridge": [claim("c01", "The bridge is steel."), claim("c02", "It opened in 1932."),
                     claim("c03", "A ferry ran before it.")],
        "b:steel": [claim("c01", "The steel bridge weighs 52,000 tons.", book="book-b",
                          year=2024),
                    claim("c02", "It has four towers.", book="book-b", year=2024)],
    }
    return stories, {
        (name, c.draft.claim_id): match.Fact(name, c) for name, cs in stories.items() for c in cs
    }


def test_a_shared_fact_is_told_once_by_the_story_with_more_of_its_own():
    stories, fact = _two_stories()
    short, full = fact["a:bridge", "c01"], fact["b:steel", "c01"]
    kept = match.settle(stories, [group("fuller", full, short, full)])
    # The fuller wording is kept word for word, in the stronger story, in the place of
    # the telling it replaces; the other story no longer has the fact.
    assert texts(kept["a:bridge"]) == [
        "The steel bridge weighs 52,000 tons.", "It opened in 1932.", "A ferry ran before it."
    ]
    assert texts(kept["b:steel"]) == ["It has four towers."]


def test_on_a_tie_the_story_the_kept_wording_came_from_tells_it():
    stories, fact = _two_stories()
    stories["a:bridge"].pop()
    full = fact["b:steel", "c01"]
    kept = match.settle(stories, [group("overlap", full, fact["a:bridge", "c01"], full)])
    assert texts(kept["a:bridge"]) == ["It opened in 1932."]
    assert texts(kept["b:steel"])[0] == "The steel bridge weighs 52,000 tons."


def test_both_books_are_sources_only_when_they_say_exactly_the_same():
    stories, fact = _two_stories()
    one, other = fact["a:bridge", "c01"], fact["b:steel", "c01"]
    same = match.settle(stories, [group("same", one, one, other)])["a:bridge"][0]
    assert [s.source_id for s in same.sources] == ["book-a", "book-b"]
    assert same.verdict.bound_to == match.bound_over(same.draft.text, same.sources)
    overlap = match.settle(stories, [group("overlap", one, one, other)])["a:bridge"][0]
    assert [s.source_id for s in overlap.sources] == ["book-a"]


@pytest.mark.parametrize("relation", ["updated", "unclear_number"])
def test_the_newest_books_number_plays_whatever_the_judge_kept(relation):
    stories, fact = _two_stories()
    old, new = fact["a:bridge", "c01"], fact["b:steel", "c01"]
    found = group(relation, old, old, new, values=["2 million", "3 million"])
    assert match.playing(found) == new
    assert texts(match.settle(stories, [found])["a:bridge"])[0] == new.claim.draft.text


def test_a_fact_the_books_disagree_on_is_told_by_neither():
    stories, fact = _two_stories()
    one, other = fact["a:bridge", "c02"], fact["b:steel", "c01"]
    found = group("conflict", one, one, other, values=["1932", "1933"])
    kept = match.settle(stories, [found])
    assert match.playing(found) is None
    assert one.claim.draft.text not in texts(kept["a:bridge"])
    assert other.claim.draft.text not in texts(kept["b:steel"])


def test_a_book_that_repeats_itself_in_one_story_tells_it_once():
    stories, fact = _two_stories()
    first, again = fact["a:bridge", "c01"], fact["a:bridge", "c03"]
    kept = match.settle(stories, [group("overlap", first, first, again)])
    assert texts(kept["a:bridge"]) == ["The bridge is steel.", "It opened in 1932."]


def test_the_matching_examples_are_not_the_test_cases():
    """The saved cases measure the instructions, so their answers are not in them."""
    for word in ("Guggenheim", "Wright", "Carnegie", "Klimt", "Frick", "Cohen", "Isis"):
        assert word not in prompts.MATCH_PROMPT
        assert word not in prompts.CHECK_STORY_PROMPT


def test_the_end_of_a_range_of_years_is_a_year():
    assert match.years("Charles Clinton built it in 1877-80.") == {"1877", "1880"}
    assert match.years("It was built in 1848\u201351.") == {"1848", "1851"}
    assert match.years("Open 1931-1940, about 2000-30 visitors") >= {"1931", "1940"}


def test_a_decade_or_a_house_number_is_no_year():
    assert match.years("Built in the 1880s.") == set()
    assert match.years("She lived at 1040 Fifth Avenue until 1994.") == {"1994"}
    assert match.years("In 1931 the museum opened.") == {"1931"}
