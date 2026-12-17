"""Tests for src/ingest/narrate.py and src/ingest/judge_narration.py —
Docs/ingestion/rebuild-spec.md slice 5 (P4 narrate, P5 judge narration).

Every test runs against llm.MockClient over the real Lonely Planet
chunk-07 unit; no live client, no network, no spend
(test_no_live_client_in_this_file, same walker as the slice-3/4 files).
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

import src.ingest.judge_narration as judge_narration
import src.ingest.llm as llm
import src.ingest.narrate as narrate
from src.ingest import decompose, group, judge_claims, model
from src.ingest import unit as unit_mod

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOKS_ROOT = REPO_ROOT / "Books" / "new_york"
LP_SOURCE = "lonely-planet-new-york-city"
LP_CHUNK = "chunk-07-upper-east-side"

#: Model ids as the RESPONSE reports them — distinct from the configured
#: ROLE_MODEL entries so a test can tell a stamp from a config copy.
RESPONSE_AUTHOR_MODEL = "claude-opus-5-20260601"
RESPONSE_JUDGE_MODEL = "claude-haiku-4-5-20251001"

#: Clean P1 claims verified against the real chunk text (the same pins
#: tests/test_ingest_judge.py uses).
ADDRESS_CLAIM: dict = {
    "text": (
        "The Solomon R. Guggenheim Museum stands at 1071 Fifth Avenue "
        "on the corner of East 89th Street."
    ),
    "kind": "state",
    "span": "1071 Fifth Ave, at E 89th St",
}
COMPLETED_CLAIM: dict = {
    "text": (
        "The Guggenheim building was finished in 1959, by which time "
        "both Frank Lloyd Wright and Solomon Guggenheim were dead."
    ),
    "kind": "event",
    "span": (
        "Construction was finally completed in 1959 – after both "  # noqa: RUF001
        "Wright and Guggenheim had passed away."
    ),
}

#: A clean narration over the two claims: thirty words, no span run of
#: eight, no book furniture, no framing verb.
CLEAN_NARRATION = (
    "Solomon Guggenheim's museum stands at 1071 Fifth Avenue, on the corner "
    "of East 89th Street. The building was finished in 1959, by which time "
    "both Wright and Guggenheim had died."
)


def _real_unit() -> unit_mod.Unit:
    return unit_mod.load_unit(
        BOOKS_ROOT,
        city="new_york",
        source_id=LP_SOURCE,
        chunk=LP_CHUNK,
        as_of=2023,
        rights_basis="owned_copy",
    )


def _judged(unit: unit_mod.Unit, claim_id: str, item: dict) -> judge_claims.JudgedClaim:
    draft = decompose.ClaimDraft(
        claim_id=claim_id,
        text=item["text"],
        kind=item["kind"],
        source=unit.source(item["span"]),
    )
    return judge_claims.JudgedClaim(
        draft=draft,
        verdict=model.Verdict(
            judge_model=RESPONSE_JUDGE_MODEL,
            entailed=True,
            bound_to=model.bind(draft.text, draft.source.span),
        ),
    )


def _story(claim_ids: list[str]) -> group.Story:
    return group.Story(
        title="How the museum came to be",
        story_slug="how-the-museum-came-to-be",
        place="Guggenheim Museum",
        new_poi=False,
        lenses=["hidden_history"],
        beat_type="anecdote",
        enrichment=group.Enrichment(),
        claim_ids=claim_ids,
    )


def _sink_and_events():
    events: list[tuple[str, dict]] = []

    def sink(kind: str, payload: dict) -> None:
        events.append((kind, payload))

    return events, sink


def _authored(text: str) -> llm.MockAnswer:
    return llm.MockAnswer(text=json.dumps({"narration": text}), model_id=RESPONSE_AUTHOR_MODEL)


def _armed_author(answers: list[llm.MockAnswer], claims) -> llm.MockClient:
    """A MockClient scripted with the author's sync answers, its estimate
    gate armed against the claim texts and the real P4_PLAN."""
    _events, sink = _sink_and_events()
    mock = llm.MockClient(sink, answers={"author": answers})
    mock.estimate([c.draft.text for c in claims], list(narrate.P4_PLAN))
    return mock


class _RecordingClient:
    """Records every complete()/complete_batch() call's exact arguments."""

    def __init__(self, client) -> None:
        self._client = client
        self.sync_calls: list[dict] = []
        self.batch_calls: list[dict] = []

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self.sync_calls.append(
            {"role": role, "prompt": prompt, "schema": schema, "phase": phase,
             "max_tokens": max_tokens}
        )
        return self._client.complete(role, prompt, schema, phase=phase, max_tokens=max_tokens)

    def complete_batch(self, *, role, prompts, schema, phase, max_tokens):
        self.batch_calls.append(
            {"role": role, "prompts": list(prompts), "schema": schema, "phase": phase,
             "max_tokens": max_tokens}
        )
        return self._client.complete_batch(
            role=role, prompts=prompts, schema=schema, phase=phase, max_tokens=max_tokens
        )


def test_narration_never_sees_the_span():
    """The spec's proving node: the author writes from the resolved claim
    TEXTS alone. The P4 prompt carries every claim text and neither a
    span nor the unit; the draft's claims_hash is the hash of those texts
    in order, its author_model is what the RESPONSE reported, and
    duration_sec is the tour engine's clock (150 words a minute)."""
    import src.ingest.prompts as prompts

    unit = _real_unit()
    claims = [_judged(unit, "c01", ADDRESS_CLAIM), _judged(unit, "c02", COMPLETED_CLAIM)]
    recorder = _RecordingClient(_armed_author([_authored(CLEAN_NARRATION)], claims))

    draft = narrate.narrate(_story(["c01", "c02"]), claims, recorder)

    assert [(c["role"], c["phase"]) for c in recorder.sync_calls] == [("author", "P4")]
    assert recorder.batch_calls == []
    call = recorder.sync_calls[0]
    assert call["schema"] == prompts.P4_NARRATION_SCHEMA
    assert ADDRESS_CLAIM["text"] in call["prompt"]
    assert COMPLETED_CLAIM["text"] in call["prompt"]
    assert "Guggenheim Museum" in call["prompt"]
    assert ADDRESS_CLAIM["span"] not in call["prompt"]
    assert "passed away" not in call["prompt"]
    assert "Solomon R Guggenheim" not in call["prompt"]  # the unit's own opening line
    assert unit.text[:200] not in call["prompt"]

    assert isinstance(draft, narrate.NarrationDraft)
    assert draft.text == CLEAN_NARRATION
    # Independent literal: sha256 of the two texts '\n'-joined, the value
    # the slice-1 validator recomputes as NARRATION_HASH_STALE.
    expected_hash = hashlib.sha256(
        f"{ADDRESS_CLAIM['text']}\n{COMPLETED_CLAIM['text']}".encode()
    ).hexdigest()
    assert draft.claims_hash == expected_hash
    assert draft.author_model == RESPONSE_AUTHOR_MODEL
    assert draft.author_model != llm.ROLE_MODEL["author"]
    assert draft.duration_sec == 12  # thirty words at 150 wpm


LEAKING_NARRATION = (
    "The guide calls the museum the city's finest room. It stands at 1071 Fifth "
    "Avenue, on the corner of East 89th Street, and was finished in 1959, by "
    "which time both Wright and Guggenheim had died."
)


def test_leak_is_refused():
    """The spec's proving node: a narration that reveals it was read from
    a book is refused by the code gate, the author is re-asked ONCE with
    the leaked phrase and the refused text quoted back, and the clean
    rewrite is what comes out. A second leak holds the beat (`beat_held`,
    then narrate.BeatHeld with phase 'P4') with no third call."""
    import pytest

    unit = _real_unit()
    claims = [_judged(unit, "c01", ADDRESS_CLAIM), _judged(unit, "c02", COMPLETED_CLAIM)]
    story = _story(["c01", "c02"])
    recorder = _RecordingClient(
        _armed_author([_authored(LEAKING_NARRATION), _authored(CLEAN_NARRATION)], claims)
    )
    events, sink = _sink_and_events()

    draft = narrate.narrate(story, claims, recorder, events=sink)

    assert draft.text == CLEAN_NARRATION
    assert [(c["role"], c["phase"]) for c in recorder.sync_calls] == [
        ("author", "P4"),
        ("author", "P4"),
    ]
    redo_prompt = recorder.sync_calls[1]["prompt"]
    assert LEAKING_NARRATION in redo_prompt
    assert "The guide" in redo_prompt
    assert ADDRESS_CLAIM["span"] not in redo_prompt
    refused = [payload for kind, payload in events if kind == "narration_refused"]
    assert len(refused) == 1
    assert refused[0]["story_slug"] == story.story_slug
    assert refused[0]["attempt"] == 1
    assert refused[0]["reasons"] == [
        "provenance_leak: 'The guide' reveals the narration was read from a book"
    ]

    # Still leaking after the one re-ask: held, never a third call.
    still_leaking = LEAKING_NARRATION.replace("The guide calls", "The book calls")
    twice = _armed_author([_authored(LEAKING_NARRATION), _authored(still_leaking)], claims)
    events, sink = _sink_and_events()
    with pytest.raises(narrate.BeatHeld) as held:
        narrate.narrate(story, claims, twice, events=sink)
    assert held.value.phase == "P4"
    assert held.value.story_slug == story.story_slug
    assert "The book" in held.value.reason
    assert twice.calls == [("author", "P4"), ("author", "P4")]
    holds = [payload for kind, payload in events if kind == "beat_held"]
    assert len(holds) == 1
    assert holds[0] == {"story_slug": story.story_slug, "phase": "P4", "reason": held.value.reason}
    assert [kind for kind, _ in events if kind == "narration_refused"] == [
        "narration_refused",
        "narration_refused",
    ]


def test_narration_gates_name_lift_leak_and_framing_once_each():
    """The P4 code gate: no eight-word run with ANY claim span outside an
    attributed quotation, no provenance leak (publisher names included
    when passed), no framing verb — one reason per failing gate, in that
    order, never short-circuiting."""
    spans = [ADDRESS_CLAIM["span"], COMPLETED_CLAIM["span"]]
    lifted = (
        "Imagine it: construction was finally completed in 1959 after both Wright "
        "and Guggenheim had passed away, as Lonely Planet notes."
    )

    reasons = narrate.narration_gates(lifted, spans, publishers=("Lonely Planet",))

    assert [reason.split(":")[0] for reason in reasons] == ["lift", "provenance_leak", "framing"]
    assert "completed in 1959 after both wright and guggenheim had passed away" in reasons[0]
    assert "Lonely Planet" in reasons[1]
    assert "Imagine" in reasons[2]
    assert narrate.narration_gates(CLEAN_NARRATION, spans, publishers=("Lonely Planet",)) == []
    # The publisher is only a leak when the caller names it.
    assert narrate.narration_gates(lifted.replace("Imagine it: ", "").replace(
        "Construction", "construction"), spans)[1:] == []


CLEAN_SENTENCES = [
    "Solomon Guggenheim's museum stands at 1071 Fifth Avenue, on the corner of East 89th Street.",
    "The building was finished in 1959, by which time both Wright and Guggenheim had died.",
]


def _draft(text: str, claims) -> narrate.NarrationDraft:
    return narrate.NarrationDraft(
        text=text,
        claims_hash=model.claims_hash(
            [{"text": c.draft.text, "status": "resolved"} for c in claims]
        ),
        author_model=RESPONSE_AUTHOR_MODEL,
        duration_sec=narrate.duration_sec(text),
    )


#: The same story with one fact no claim states (a fifty-cent ticket).
EMBELLISHED_NARRATION = (
    "Solomon Guggenheim's museum stands at 1071 Fifth Avenue, on the corner of "
    "East 89th Street. The building was finished in 1959, when a ticket cost "
    "fifty cents."
)
EMBELLISHED_SECOND = "The building was finished in 1959, when a ticket cost fifty cents."


STILL_EMBELLISHED = (
    "Solomon Guggenheim's museum stands at 1071 Fifth Avenue, on the corner of "
    "East 89th Street. The building was finished in 1959, and its first ticket "
    "cost half a dollar."
)
STILL_EMBELLISHED_SECOND = (
    "The building was finished in 1959, and its first ticket cost half a dollar."
)


def test_p4_and_p5_plans_price_the_real_prompts():
    """P4_PLAN (per story: the ask and the one redo, a ceiling) and P5_PLAN
    (per story: the check, the author's rewrite, the second check)
    carry the real prompt lengths, never a made-up overhead number; P4
    rows price as sync calls, P5 rows as batch."""
    import src.ingest.prompts as prompts

    p4 = list(narrate.P4_PLAN)
    assert [(r.phase, r.role) for r in p4] == [("P4", "author"), ("P4", "author")]
    assert p4[0].overhead_tokens == max(1, len(prompts.NARRATE_PROMPT) // 4)
    assert p4[1].overhead_tokens == max(1, len(prompts.NARRATE_REDO_PROMPT) // 4)

    p5 = list(judge_narration.P5_PLAN)
    assert [(r.phase, r.role) for r in p5] == [
        ("P5", "narration_judge"),
        ("P4", "author"),
        ("P5", "narration_judge"),
    ]
    assert p5[0].overhead_tokens == max(1, len(prompts.CHECK_STORY_PROMPT) // 4)
    assert p5[1].overhead_tokens == max(1, len(prompts.NARRATE_REVISE_PROMPT) // 4)
    assert p5[2].overhead_tokens == p5[0].overhead_tokens
    assert all(r.calls_per_unit == 1 for r in [*p4, *p5])

    _events, sink = _sink_and_events()
    estimate = llm.MockClient(sink).estimate(["a sentence"], [*p4, *p5])
    assert [r.model_id for r in estimate.rows] == [
        "claude-opus-5",
        "claude-opus-5",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-opus-5-5",
    ]
    assert [r.batch for r in estimate.rows] == [False, False, True, False, True]


def test_publishers_come_from_the_manifest():
    """The leak gate's publisher names are read from a source's
    manifest: the `publisher` field, with a parenthesised imprint split
    out; a manifest without one yields no names (and the fixed phrases
    still guard the narration)."""
    assert narrate.publishers_from_manifest({"publisher": "Rough Guides (Penguin)"}) == [
        "Rough Guides",
        "Penguin",
    ]
    assert narrate.publishers_from_manifest({"publisher": "St. Martin's Griffin"}) == [
        "St. Martin's Griffin"
    ]
    assert narrate.publishers_from_manifest({"book_title": "Lonely Planet New York City"}) == []


def test_sentences_split_on_terminal_marks_and_keep_abbreviations():
    """P5 judges one spoken sentence at a time: a split after . ! ? (a
    closing quote or bracket may follow), never inside an abbreviation
    or a quotation, and never on a lowercase continuation."""
    text = (
        "Wright called it \u201ca temple of the spirit.\u201d St. Patrick's stands "
        "nearby! Was it finished? By 1959 (the year he died) it was. no. 6 is next."
    )
    assert judge_narration.sentences(text) == [
        "Wright called it \u201ca temple of the spirit.\u201d",
        "St. Patrick's stands nearby!",
        "Was it finished?",
        "By 1959 (the year he died) it was. no. 6 is next.",
    ]
    assert judge_narration.sentences("   ") == []


def test_no_live_client_in_this_file():
    """This $0-spend test file never names a live LLM client or reads its
    API key. Its own body is exempt from the walk below — this docstring
    and the assert messages name those things on purpose to describe the
    rule, which is not the violation the rule guards against.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    self_name = "test_no_live_client_in_this_file"
    forbidden_names = {"AnthropicClient", "anthropic"}
    forbidden_env_var = "ANTHROPIC_API_KEY"

    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == self_name:
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                assert sub.id not in forbidden_names, f"{sub.id!r} must not appear in this file"
            elif isinstance(sub, ast.Attribute):
                assert sub.attr not in forbidden_names, (
                    f"{sub.attr!r} must not appear in this file"
                )
            elif isinstance(sub, ast.ImportFrom) and sub.module:
                assert sub.module.split(".")[0] not in forbidden_names, (
                    f"from-import of {sub.module!r} must not appear in this file"
                )
            elif isinstance(sub, ast.alias):
                top_level_name = sub.name.split(".")[0]
                assert top_level_name not in forbidden_names, (
                    f"import of {sub.name!r} must not appear in this file"
                )
                assert sub.asname not in forbidden_names, (
                    f"import alias {sub.asname!r} must not appear in this file"
                )
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                assert forbidden_env_var not in sub.value, (
                    f"{forbidden_env_var!r} must not appear in this file"
                )


def test_every_book_manifest_names_its_publisher():
    """Owner ruling 2026-09-12: every Books/*/*/manifest.json carries a
    non-empty `publisher`, so the provenance-leak gate can catch "Lonely
    Planet calls it" for every source, not only the fixed phrases. Parsing
    each file also proves the manifests are still valid JSON."""
    manifests = sorted((REPO_ROOT / "Books").glob("*/*/manifest.json"))
    assert manifests, "no book manifests found under Books/"
    for path in manifests:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(manifest.get("publisher"), str) and manifest["publisher"].strip(), path
        assert narrate.publishers_from_manifest(manifest), path


def test_sentences_keep_a_single_initial_with_its_name():
    """Slice 9's proof chunk (2026-09-12): the Asia Society narration was
    held at P5 because "John D. Rockefeller III" was split at "D." into a
    'sentence' the judge rightly called a name fragment. A lone capital
    letter followed by a period is an initial, never a sentence end."""
    text = "The Asia Society was founded in 1956 by John D. Rockefeller III. It sits on Park Ave."
    assert judge_narration.sentences(text) == [
        "The Asia Society was founded in 1956 by John D. Rockefeller III.",
        "It sits on Park Ave.",
    ]
    # The accepted cost: a real one-letter word at a sentence end ("plan A.")
    # is read as an initial and merges with the next sentence. Narration
    # rarely ends a sentence on a lone capital; a lost split changes only the
    # granularity P5 judges at, never the narration text (judge, 2026-09-12).
    assert judge_narration.sentences("Wright chose plan A. Then he built it.") == [
        "Wright chose plan A. Then he built it.",
    ]


def test_the_narration_gate_refuses_seven_plain_words():
    """The narration gate refuses a run of NARRATION_LIFT_GATE_RUN = 7 shared
    words that are not part of a name; six plain words are ordinary phrasing.
    The validator's floor stays at eight."""
    span = "he was a man who gave away nearly everything he ever owned"
    assert narrate.NARRATION_LIFT_GATE_RUN == 7
    seven = "Guggenheim was a man who gave away nearly everything, people said."
    reasons = narrate.narration_gates(seven, [span])
    assert reasons and reasons[0].startswith("lift"), reasons
    six = "Guggenheim, a man who gave away nearly all he had, steered it."
    assert narrate.narration_gates(six, [span]) == []


def test_a_proper_name_shared_with_the_source_is_not_a_lift():
    """The judge measured the six-word rule over job 1's twenty narrations:
    ten would have tripped it, on runs like "Portrait of Adele Bloch-Bauer I",
    "Museum of Non-Objective Painting", "Sant Ambroeus and Irving Farm
    Roasters" — names and titles, which are facts and have one wording.
    A shared run whose words are a proper name (every word capitalized
    once the small joining words are set aside) is exempt from the
    narration lift, as an attributed quotation is. The book's own phrasing
    in plain words is still a lift at seven."""
    span = "the Museum of Non-Objective Painting on 54th St"
    named = "In 1939 Rebay ran the Museum of Non-Objective Painting for him."
    assert narrate.narration_gates(named, [span]) == []
    title_span = "Klimt's Portrait of Adele Bloch-Bauer I, bought for $135 million"
    titled = "Klimt's Portrait of Adele Bloch-Bauer I hangs upstairs."
    assert narrate.narration_gates(titled, [title_span]) == []
    phrasing_span = "a quiet man who collected far more than he could ever show"
    phrasing = "He was a quiet man who collected far more than he could show."
    reasons = narrate.narration_gates(phrasing, [phrasing_span])
    assert reasons and reasons[0].startswith("lift"), reasons


def test_the_narration_gate_measures_a_sentence_against_all_the_storys_spans():
    """Owner ruling 2026-10-12: a name run is exempt, but the sentence around
    it is added up across every span of the story — the other half of a copied
    sentence is usually another claim's span. One span at a time, this
    sentence passed (whole Moon book, 2026-10-12)."""
    name_span = "The world-famous Museum of Modern Art (MoMA) has an extensive"
    rest_span = "has an extensive and unique collection of contemporary and modern art"
    text = (
        "The world-famous Museum of Modern Art holds an extensive and unique collection "
        "of modern and contemporary art."
    )
    assert narrate.narration_gates(text, [name_span]) == []
    reasons = narrate.narration_gates(text, [name_span, rest_span])
    assert reasons and reasons[0].startswith("lift"), reasons
    assert "unique collection" in reasons[0]


# ── Judgments reach the narrator on their fact's line (ADR-0004) ────────────


# ── The lift gate reads the source passage, not the cited span (2026-09-29) ─
# 86% of cited spans stop mid-sentence while the claim text carries the book's
# words past them: "...savaged by the New York Times, but others quickly" as the
# span, "...but others quickly celebrated it as one of the country's most
# beautiful buildings" as the claim. A gate that reads only spans cannot see
# the 14-word lift that reached a narration (job-B replay, 2026-09-28).
PASSAGE = (
    "The structure was savaged by the New York Times, but others quickly celebrated it "
    "as one of the country's most beautiful buildings."
)
LIFTED = (
    "Critics were split, and others quickly celebrated it as one of the country's most "
    "beautiful buildings."
)


def _truncated_claim() -> judge_claims.JudgedClaim:
    unit = unit_mod.Unit(city="new_york", source_id="s", chunk="c", text=PASSAGE,
                         as_of=2023, rights_basis="owned_copy")
    return judge_claims.JudgedClaim(
        draft=decompose.ClaimDraft(
            claim_id="c01", kind="event",
            text="Others quickly celebrated the building as one of the country's most beautiful.",
            source=unit.source(
                "The structure was savaged by the New York Times, but others quickly"
            ),
        ),
        verdict=model.Verdict(judge_model="j", entailed=True, bound_to="b"),
    )


def test_the_lift_gate_catches_a_copy_past_the_cited_span_when_given_the_passage():
    """Given the passage, the gate sees the copy; given only the span, it
    cannot (the defect). The reason names the source passage. Mutant: the
    passage ignored in favour of the spans."""
    claim = _truncated_claim()
    spans = narrate.claim_spans([claim])
    assert [r for r in narrate.narration_gates(LIFTED, spans) if r.startswith("lift")] == []
    reasons = narrate.narration_gates(LIFTED, [PASSAGE])
    assert reasons and reasons[0].startswith("lift:")
    assert "from its source passage" in reasons[0]


def test_narrate_gates_against_the_passages_it_is_given():
    """narrate(..., passages=) refuses the lifted narration and asks again;
    without passages it falls back to the spans (and would pass it)."""
    claim = _truncated_claim()
    story = _story(["c01"])
    events: list = []
    clean = (
        "Not everyone disliked it: others soon praised it as among the nation's loveliest "
        "buildings."
    )
    mock = llm.MockClient(
        lambda k, p: events.append((k, p)),
        answers={"author": [
            llm.MockAnswer(text=json.dumps({"narration": LIFTED}), model_id=RESPONSE_AUTHOR_MODEL),
            llm.MockAnswer(text=json.dumps({"narration": clean}), model_id=RESPONSE_AUTHOR_MODEL),
        ]},
    )
    mock.estimate([claim.draft.text], list(narrate.P4_PLAN))

    draft = narrate.narrate(story, [claim], mock, events=lambda k, p: events.append((k, p)),
                            passages=[PASSAGE])

    assert draft.text == clean
    refused = [p for k, p in events if k == "narration_refused"]
    assert len(refused) == 1 and refused[0]["reasons"][0].startswith("lift:")


#: Two seven-word runs of the Lonely Planet chapter, in different sentences.
SPACESHIP = "to see a giant concrete spaceship land"
ICON = "welcomed it as a beloved architectural icon"
DERIDED: dict = {
    "text": "Some critics derided the Guggenheim, while others welcomed it as a beloved "
    "architectural icon.",
    "kind": "event",
    "span": "derided by some critics but hailed by others, who welcomed it as a beloved "
    "architectural icon",
}
NEIGHBORS: dict = {
    "text": "Outraged neighbors were not excited to see a giant concrete spaceship land in "
    "their midst.",
    "kind": "event",
    "span": "outraged neighbors who weren\u2019t all that excited to see a giant concrete "
    "spaceship land in their midst",
}
COPIES_BOTH = (
    f"Some critics {ICON}. Neighbors were not happy {SPACESHIP} on their street. "
    "It opened in 1959."
)


def test_every_copied_phrase_is_found_and_reported_at_once():
    """The copy check names every copied phrase, not only the first, so one rewrite
    can fix them all. Mutant: stop at the first run."""
    chapter = _real_unit().text

    runs = model.lift_runs(COPIES_BOTH, chapter, narrate.NARRATION_LIFT_GATE_RUN)
    reasons = narrate.narration_gates(COPIES_BOTH, [chapter])

    assert len(runs) == 2
    lifts = [r for r in reasons if r.startswith("lift:")]
    assert len(lifts) == 2
    assert any("spaceship" in r for r in lifts) and any("icon" in r for r in lifts)


def test_the_writer_is_shown_the_books_own_phrases_before_it_writes():
    """A fact written in the book's words leads the writer to copy them. Before it
    writes, the writer is told which seven-word phrases of its facts are the book's."""
    unit = _real_unit()
    claims = [_judged(unit, "c01", NEIGHBORS)]
    recorder = _RecordingClient(_armed_author([_authored("It opened in 1959.")], claims))

    narrate.narrate(_story(["c01"]), claims, recorder, passages=[unit.text])

    prompt = recorder.sync_calls[0]["prompt"]
    assert "are the book's own words" in prompt
    assert SPACESHIP in prompt.lower()


def _rewrites(*sentences: str) -> llm.MockAnswer:
    return llm.MockAnswer(
        text=json.dumps({"sentences": list(sentences)}), model_id=RESPONSE_AUTHOR_MODEL
    )


SECOND_TRY = (
    "Critics were split on the building. "
    f"Neighbors were not happy {SPACESHIP} nearby. "
    "It opened in 1959, after both men had died."
)


def _tell_both(*answers: llm.MockAnswer):
    unit = _real_unit()
    claims = [_judged(unit, "c01", DERIDED), _judged(unit, "c02", NEIGHBORS)]
    recorder = _RecordingClient(_armed_author(list(answers), claims))
    events, sink = _sink_and_events()
    return lambda: narrate.narrate(
        _story(["c01", "c02"]), claims, recorder, events=sink, passages=[unit.text]
    ), recorder, events


def test_only_the_sentence_that_still_copies_is_written_again_and_none_is_cut():
    reworded = "The people next door were furious about the odd new shape."
    tell, recorder, _events = _tell_both(
        _authored(COPIES_BOTH), _authored(SECOND_TRY), _rewrites(reworded)
    )

    draft = tell()

    assert draft.text == (
        f"Critics were split on the building. {reworded} "
        "It opened in 1959, after both men had died."
    )
    asked = recorder.sync_calls[2]["prompt"]
    assert f"1. Neighbors were not happy {SPACESHIP} nearby." in asked
    assert f'copies: "{SPACESHIP}' in asked and "2. " not in asked.split("Write only those")[0]


def test_a_phrase_copied_across_two_sentences_has_both_written_again():
    """The copied run ends one sentence and opens the next, so neither holds all of it."""
    book = "It was never loved by anyone at all. The people of the town wanted it gone at once."
    text = "Nobody cared. Never loved by anyone at all. The people of the town agreed. It stayed."
    unit = _real_unit()
    claims = [_judged(unit, "c01", DERIDED)]
    recorder = _RecordingClient(_armed_author(
        [_rewrites("It had no admirers.", "Townsfolk felt the same.")], claims))

    reworded, reasons = narrate.reword_copied(
        lambda _k, _p: None, _story(["c01"]), recorder, text, claims, [book], ()
    )

    assert reasons == []
    assert reworded == "Nobody cared. It had no admirers. Townsfolk felt the same. It stayed."


def test_a_story_that_goes_on_copying_is_held_whole():
    copying = f"Neighbors hated {SPACESHIP} there."
    tell, recorder, events = _tell_both(
        _authored(COPIES_BOTH), _authored(SECOND_TRY), _rewrites(copying), _rewrites(copying)
    )
    with pytest.raises(narrate.BeatHeld):
        tell()
    assert len(recorder.sync_calls) == 2 + narrate.REWORD_TRIES
    assert events[-1][0] == "beat_held"


def test_an_answer_without_one_sentence_for_each_asked_holds_the_story():
    tell, _recorder, _events = _tell_both(
        _authored(COPIES_BOTH), _authored(SECOND_TRY), _rewrites("One.", "Two.")
    )
    with pytest.raises(narrate.BeatHeld):
        tell()


@pytest.mark.parametrize(("text", "count"), [
    ("Mr. and Mrs. John D. Rockefeller 3rd gave it. It opened.", 2),
    ("Solomon R. Guggenheim built it.", 1),
    ("It dates from 15 B.C. The Nile rose.", 2),
    ("Was it plan A? Yes. \u201cIt was.\u201d Then he left.", 4),
])
def test_one_rule_says_where_a_sentence_ends(text, count):
    """The verdict, the copying check and the book's sentences all read the same rule."""
    assert len(model.sentence_bounds(text)) == count
    assert judge_narration.sentences(text) == [
        text[begin:end].strip() for begin, end in model.sentence_bounds(text)
    ]


#: CLEAN_NARRATION without its bare location line (OWNER RULING 2026-09-30).
NO_ADDRESS_NARRATION = (
    "The building was finished in 1959, by which time both Wright and Guggenheim had died."
)


def test_a_double_escaped_character_in_the_authors_answer_is_decoded():
    """Job-B replays r1-r4 (2026-10-01): the author wrote "Carr\\\\u00e8re" in its JSON, so
    json.loads left the literal six characters `\\u00e8` in the narration ("Carr\\u00e8re
    and Hastings"), which a voice reads out as code — 2 narrations a replay, 6 in the live
    ingest corpus, never in a claim. The parser decodes a literal \\uXXXX escape.
    [undo: return parsed["narration"] undecoded → RED]"""
    raw = json.dumps({"narration": "Carr\\u00e8re and Hastings built it."})
    assert "\\\\u00e8" in raw  # the double escape, as the author wrote it
    assert narrate.parse_narration(raw) == "Carrère and Hastings built it."
    # A real backslash-free narration is untouched, and so is a malformed escape.
    assert narrate.parse_narration(json.dumps({"narration": "Plain text."})) == "Plain text."
    assert narrate.parse_narration(json.dumps({"narration": "A \\u12 tail."})) == "A \\u12 tail."


def test_what_is_left_of_an_answers_json_is_refused():
    reasons = narrate.narration_gates('She founded a museum of her own."}', [])
    assert reasons and reasons[0].startswith("stray")
    assert narrate.narration_gates('It was called "the finest in town."', []) == []


def test_a_story_about_a_book_may_say_the_book():
    told = "He brought out a comic history in 1809, and the book became folklore."
    claims = ["Washington Irving published a comic history of New York in 1809."]
    assert narrate.narration_gates(told, [], (), claims) == []
    assert narrate.narration_gates(told, [], (), ["The club opened in 1871."])
    named = "He brought out a history, and Lonely Planet likes it."
    assert narrate.narration_gates(named, [], ("Lonely Planet",), claims)
