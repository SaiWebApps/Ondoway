"""Tests for src/ingest/merge.py — Docs/ingestion/rebuild-spec.md slice 6
(P6 merge and the conflict report).

Every test runs against llm.MockClient over records built from the real
Lonely Planet chunk-07 and Frommer's chunk-05 Guggenheim passages; no live
client, no network, no spend (test_no_live_client_in_this_file, the same
walker as the slice-3/4/5 files). Spans are quoted verbatim from those
chunks so `model.validate(..., chunks_root=...)` can ground them.
"""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest

import src.ingest.llm as llm
import src.ingest.merge as merge
import src.ingest.narrate as narrate
import src.ingest.prompts as prompts
from src.ingest import decompose, gates, group, judge_claims, model
from src.ingest import unit as unit_mod

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOKS_ROOT = REPO_ROOT / "Books" / "new_york"
LP_SOURCE = "lonely-planet-new-york-city"
LP_CHUNK = "chunk-07-upper-east-side"
FR_SOURCE = "frommers-nyc-2024"
FR_CHUNK = "chunk-05-ch05-uptown"
PLACE = "Guggenheim Museum"
ORIGINS_ID = "new_york/guggenheim-museum/how-the-museum-came-to-be"
VISITING_ID = "new_york/guggenheim-museum/visiting-the-guggenheim"

#: Model ids as the RESPONSE reports them — distinct from the configured
#: ROLE_MODEL entries so a test can tell a stamp from a config copy.
RESPONSE_MERGE_MODEL = "claude-sonnet-5-20260601"
RESPONSE_CLAIM_JUDGE_MODEL = "claude-haiku-4-5-20251001"
AUTHOR_MODEL = "claude-opus-5"

# ── Lonely Planet (2023) claims, spans verbatim in chunk-07 ─────────────────
COLLECTING: dict = {
    "text": (
        "Solomon R. Guggenheim began collecting abstract art in his sixties, "
        "urged on by his adviser, the German baroness Hilla Rebay."
    ),
    "kind": "event",
    "span": (
        "a New York mining magnate who began acquiring abstract art in his 60s "
        "at the behest of his art adviser, an eccentric German baroness named Hilla Rebay"
    ),
}
COMPLETED: dict = {
    "text": (
        "The Guggenheim building was finished in 1959, by which time both "
        "Frank Lloyd Wright and Solomon Guggenheim were dead."
    ),
    "kind": "event",
    "span": (
        "Construction was finally completed in 1959 – after both "  # noqa: RUF001
        "Wright and Guggenheim had passed away."
    ),
}
ADDRESS: dict = {
    "text": (
        "The Solomon R. Guggenheim Museum stands at 1071 Fifth Avenue on the "
        "corner of East 89th Street."
    ),
    "kind": "state",
    "span": "1071 Fifth Ave, at E 89th St",
}
HOURS_2023: dict = {
    "text": "Pay-what-you-wish admission at the Guggenheim runs from 5pm to 8pm on Saturdays.",
    "kind": "state",
    "span": "pay-what-you-wish 5-8pm Sat",
}

# ── Frommer's (2024) claims, spans verbatim in chunk-05 ─────────────────────
COMPLETED_FR: dict = {
    "text": "The Guggenheim building was finished in 1959.",
    "kind": "event",
    "span": "Visiting this 1959 masterpiece",
}
MUSCHAMP: dict = {
    "text": "The architectural critic Herbert Muschamp praised the building's look.",
    "kind": "belief",
    "span": "Architectural critic Herbert Muschamp described the look best",
}
HOURS_2024: dict = {
    "text": "Pay-what-you-wish admission at the Guggenheim runs from 6pm to 8pm on Saturdays.",
    "kind": "state",
    "span": "pay-what-you-wish Sat 6–8pm",  # noqa: RUF001
}


def _source(item: dict, source_id: str, chunk: str, as_of: int, stated_value=None) -> dict:
    """A source dict as it sits on disk: a {byte_span, sha256} pointer into the
    real chunk, minted from the item's verbatim span. The span is kept here so
    the claim's verdict still binds over it, exactly as a fresh JudgedClaim's
    does; the committed corpus keeps only the pointer (`run.beat_record`)."""
    out: dict = {
        "source_id": source_id,
        "chunk": chunk,
        "span": item["span"],
        "as_of": as_of,
        "rights_basis": "owned_copy",
        "stated_value": stated_value,
    }
    # A real, verbatim span gets its pointer into the real chunk; a synthetic
    # span used only where the beat is never grounded stays span-only (no
    # pointer), exactly as a pre-pointer record would read back.
    chunk_path = BOOKS_ROOT / source_id / f"{chunk}.txt"
    if chunk_path.is_file():
        raw = gates.locate_raw_span(item["span"], chunk_path.read_text())
        if raw is not None:
            byte_span, sha = model.span_pointer(chunk_path.read_text(), raw[0], raw[1])
            out["byte_span"] = list(byte_span)
            out["sha256"] = sha
    return out


def _lp_claim(claim_id: str, item: dict) -> dict:
    """A resolved, single-source Lonely Planet claim as it sits on disk."""
    return {
        "claim_id": claim_id,
        "text": item["text"],
        "kind": item["kind"],
        "status": "resolved",
        "sources": [_source(item, LP_SOURCE, LP_CHUNK, 2023)],
        "resolved_value": None,
        "resolution": None,
        "verdict": {
            "judge_model": RESPONSE_CLAIM_JUDGE_MODEL,
            "entailed": True,
            "bound_to": model.bind(item["text"], item["span"]),
        },
    }


def _beat(beat_id: str, story_slug: str, title: str, beat_type: str, claims: list[dict],
          narration_text: str) -> dict:
    return {
        "beat_id": beat_id,
        "city_name": "new_york",
        "poi_name": PLACE,
        "story_slug": story_slug,
        "title": title,
        "beat_type": beat_type,
        "lenses": ["hidden_history"],
        "sub_location": None,
        "trigger_address": None,
        "claims": claims,
        "narration": {
            "text": narration_text,
            "claims_hash": model.claims_hash(claims),
            "author_model": AUTHOR_MODEL,
            "verdict": {
                "judge_model": RESPONSE_CLAIM_JUDGE_MODEL,
                "sentences_entailed": 2,
                "sentences_total": 2,
                "bound_to": model.bind(narration_text),
            },
            "flags": [],
        },
        "physical_cues": [],
        "entities": [],
        "narrative_function": None,
        "emotional_register": None,
        "sensory_anchor": False,
        "inline_foreign_phrases": [],
        "pronunciation": None,
        "kid_friendly": None,
        "duration_sec": 20,
        "review": {"held": False, "reason": None},
    }


def _existing() -> list[model.Beat]:
    """Two Lonely Planet beats at the place, both valid on disk."""
    origins = _beat(
        ORIGINS_ID,
        "how-the-museum-came-to-be",
        "How the museum came to be",
        "anecdote",
        [_lp_claim("c01", COLLECTING), _lp_claim("c02", COMPLETED)],
        "Solomon Guggenheim started buying abstract art late in life on the advice "
        "of Hilla Rebay. The building was finished in 1959, by which time both "
        "Wright and Guggenheim had died.",
    )
    visiting = _beat(
        VISITING_ID,
        "visiting-the-guggenheim",
        "Visiting the Guggenheim",
        "stop_orientation",
        [_lp_claim("c01", ADDRESS), _lp_claim("c02", HOURS_2023)],
        "The museum stands at 1071 Fifth Avenue, on the corner of East 89th Street. "
        "On Saturday evenings from five to eight you pay what you wish.",
    )
    records = [origins, visiting]
    assert model.validate(records) == []
    return [model.Beat.model_validate(record) for record in records]


def _fr_unit() -> unit_mod.Unit:
    return unit_mod.load_unit(
        BOOKS_ROOT,
        city="new_york",
        source_id=FR_SOURCE,
        chunk=FR_CHUNK,
        as_of=2024,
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
            judge_model=RESPONSE_CLAIM_JUDGE_MODEL,
            entailed=True,
            bound_to=model.bind(draft.text, draft.source.span),
        ),
    )


def _story(
    title: str, claim_ids: list[str], beat_type: str = "anecdote", place: str = PLACE
) -> group.Story:
    return group.Story(
        title=title,
        story_slug=model.slug(title),
        place=place,
        new_poi=False,
        lenses=["hidden_history"],
        beat_type=beat_type,
        enrichment=group.Enrichment(),
        claim_ids=claim_ids,
    )


def _sink_and_events(*, answers: bool = False):
    """A sink and the events it received; `merge_answered` (the raw judge
    answer, asserted by its own test) is kept only when `answers`."""
    events: list[tuple[str, dict]] = []

    def sink(kind: str, payload: dict) -> None:
        if answers or kind != "merge_answered":
            events.append((kind, payload))

    return events, sink


def _claim_verdict(
    claim_id: str,
    verdict: str,
    existing_claim_id: str = "",
    new_value: str = "",
    existing_value: str = "",
    reason: str = "the two state the same fact",
    judgments: list[str] | None = None,
) -> dict:
    return {
        "claim_id": claim_id,
        "verdict": verdict,
        "existing_claim_id": existing_claim_id,
        "new_value": new_value,
        "existing_value": existing_value,
        "judgments": list(judgments or []),
        "reason": reason,
    }


def _answer(story: str, beat_id: str, claims: list[dict]) -> llm.MockAnswer:
    return llm.MockAnswer(
        text=json.dumps({"story": story, "beat_id": beat_id, "claims": claims}),
        model_id=RESPONSE_MERGE_MODEL,
    )


def _armed_judge(answers: list[llm.MockAnswer], claims) -> llm.MockClient:
    """A MockClient scripted with the merge judge's sync answers, its
    estimate gate armed against the claim texts and the real P6_PLAN."""
    _events, sink = _sink_and_events()
    mock = llm.MockClient(sink, answers={"merge_judge": answers})
    mock.estimate([c.draft.text for c in claims], list(merge.P6_PLAN))
    return mock


class _RecordingClient:
    """Records every complete() call's exact arguments; refuses batch calls."""

    def __init__(self, client) -> None:
        self._client = client
        self.sync_calls: list[dict] = []

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self.sync_calls.append(
            {"role": role, "prompt": prompt, "schema": schema, "phase": phase,
             "max_tokens": max_tokens}
        )
        return self._client.complete(role, prompt, schema, phase=phase, max_tokens=max_tokens)

    def complete_batch(self, *, role, prompts, schema, phase, max_tokens):
        raise AssertionError("P6 is a sync phase; complete_batch must never be called")


def _chunks_root(tmp_path: Path) -> Path:
    """The two real chunks copied under one root, the shape validate() reads."""
    root = tmp_path / "chunks"
    for source_id, chunk in ((LP_SOURCE, LP_CHUNK), (FR_SOURCE, FR_CHUNK)):
        (root / source_id).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(BOOKS_ROOT / source_id / f"{chunk}.txt", root / source_id / f"{chunk}.txt")
    return root


def _records(beats: list[model.Beat]) -> list[dict]:
    return [beat.model_dump() for beat in beats]


def _decided(outcome: merge.MergeOutcome) -> list[tuple]:
    """(new claim id, outcome, matched existing id, id after apply) per claim."""
    return [
        (c.claim_id, c.outcome, c.existing_claim_id, c.applied_claim_id) for c in outcome.claims
    ]


def test_same_claim_appends_source_not_beat(tmp_path):
    """The spec's proving node: a second source telling a claim the corpus
    already holds becomes ONE claim with the second source appended — never
    a sibling beat, never a sibling claim. The merge judge runs once, sync,
    under merge_judge/P6 with the new claims and every candidate beat's
    claims in its prompt; the deterministic signature hint agrees, so the
    outcome applies. The merged claim keeps its text and kind, gains the
    Frommer's source with the value it states, becomes corroborated, and its
    verdict is re-bound over both spans (the binding the slice-1 validator
    recomputes). The beat's narration is untouched and nothing is marked
    for a rerun: the resolved texts did not change. The merged file
    validates end to end with its spans grounded in the real chunks."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    answer = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    recorder = _RecordingClient(_armed_judge([answer], claims))
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, recorder, events=sink)

    assert [(c["role"], c["phase"]) for c in recorder.sync_calls] == [("merge_judge", "P6")]
    call = recorder.sync_calls[0]
    assert call["schema"] == prompts.P6_MERGE_SCHEMA
    assert COMPLETED_FR["text"] in call["prompt"]
    assert COMPLETED["text"] in call["prompt"]
    assert HOURS_2023["text"] in call["prompt"]
    assert 'beat b1 "' in call["prompt"] and 'beat b2 "' in call["prompt"]  # by handle
    assert COMPLETED_FR["span"] not in call["prompt"]  # the judge reads claims, not spans

    assert outcome.held is False and outcome.reason is None
    assert (outcome.story, outcome.beat_id) == ("new", None)  # placement is ours
    assert outcome.judge_story == "same"
    assert outcome.judge_model == RESPONSE_MERGE_MODEL
    assert [(c.claim_id, c.outcome, c.existing_claim_id) for c in outcome.claims] == [
        ("c01", "same", "c02")
    ]
    assert outcome.rerun == []
    assert [kind for kind, _ in events] == ["merge_folded", "merge_decided"]
    assert events[1][1]["story_slug"] == story.story_slug
    assert events[1][1]["story"] == "new"

    merged = merge.apply(outcome, existing)

    assert [b.beat_id for b in merged] == [ORIGINS_ID, VISITING_ID]
    beat = merged[0]
    assert [c.claim_id for c in beat.claims] == ["c01", "c02"]
    claim = beat.claims[1]
    assert claim.text == COMPLETED["text"]
    assert claim.kind == "event"
    assert claim.status == "resolved"
    assert [(s.source_id, s.chunk, s.span, s.as_of, s.stated_value) for s in claim.sources] == [
        (LP_SOURCE, LP_CHUNK, COMPLETED["span"], 2023, None),
        (FR_SOURCE, FR_CHUNK, COMPLETED_FR["span"], 2024, "1959"),
    ]
    assert claim.resolution == model.Resolution(by="corroborated")
    assert claim.verdict.judge_model == RESPONSE_CLAIM_JUDGE_MODEL
    assert claim.verdict.entailed is True
    assert claim.verdict.bound_to == model.bind(
        COMPLETED["text"], COMPLETED["span"] + "\n" + COMPLETED_FR["span"]
    )
    assert beat.narration == existing[0].narration
    assert merged[1] == existing[1]
    # Pure: the caller's beats are not mutated.
    assert len(existing[0].claims[1].sources) == 1

    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


def test_judge_and_signature_disagree_holds_new_story():
    """The spec's proving node (D7, amended in slice 10): the signature hint
    is a one-way tripwire. It holds a story only on POSITIVE evidence
    against the judge — here the completion claim's signature matches LP's
    c02 while the judge calls it `new`. The story is held as a review queue
    item — `held`, the disagreement spelled out, `beat_held` emitted for P6,
    no second judge call (the judge is never re-asked toward the hint), and
    apply() refuses it. The corpus is untouched. A judge naming a DIFFERENT
    claim than the one the signature matches is held the same way."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    answer = _answer("new", "", [_claim_verdict("c01", "new", reason="nothing like it")])
    recorder = _RecordingClient(_armed_judge([answer], claims))
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, recorder, events=sink)

    assert len(recorder.sync_calls) == 1
    assert outcome.held is True
    assert outcome.story is None and outcome.beat_id is None
    assert outcome.judge_story == "new"
    assert outcome.claims == []
    assert outcome.rerun == []
    assert outcome.reason == (
        f"judge and signature disagree: claim c01: judge says new; signature matches c02 of "
        f"{ORIGINS_ID}"
    )
    assert events == [
        ("beat_held", {"story_slug": story.story_slug, "phase": "P6", "reason": outcome.reason})
    ]
    with pytest.raises(ValueError, match="held outcome"):
        merge.apply(outcome, existing)
    assert [len(b.claims) for b in existing] == [2, 2]

    answer = _answer(
        "same", "b2", [_claim_verdict("c01", "same", "b2.c02", "1959", "1959")]
    )
    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))
    assert outcome.held is True
    assert outcome.reason == (
        f"judge and signature disagree: claim c01: judge says same with c02 of {VISITING_ID}; "
        f"signature matches c02 of {ORIGINS_ID}"
    )


# Job B's (75b8f292) real pairs, 2026-09-21. LP's short claim sits INSIDE the
# longer Frommer's claims, so the overlap coefficient scored them 0.75 and 1.0
# and held the Guggenheim story, although each Frommer's claim says MORE —
# `new` by the merge contract; the blind panel sided with the judge (3-0, 2-1).
SPIRAL_RAMP: dict = {
    "text": "The Guggenheim Museum has a spiral ramp.",
    "kind": "state",
    "span": "the Guggenheim Museum has a spiral ramp",
}
AMONG_THE_TOWERS: dict = {
    "text": (
        "Frank Lloyd Wright's spiral-shaped Guggenheim Museum is located among the "
        "tower buildings of Fifth Avenue."
    ),
    "kind": "state",
    "span": "delirious spiral of a museum sits among the towers of Fifth Avenue",
}
ATRIUM: dict = {
    "text": "The Solomon R. Guggenheim Museum's atrium centers on a huge spiral ramp.",
    "kind": "state",
    "span": "an atrium with a huge spiral ramp",
}
# The run's one real catch (panel 2-1 same): the judge called it new.
SMITHSONIAN_LP: dict = {
    "text": (
        "The Cooper-Hewitt Smithsonian Design Museum is part of the Smithsonian "
        "Institution in Washington DC."
    ),
    "kind": "state",
    "span": "Part of the Smithsonian Institution in Washington DC",
}
SMITHSONIAN_FR: dict = {
    "text": "The Cooper Hewitt National Design Museum is the design division of the Smithsonian.",
    "kind": "state",
    "span": "the design division\nof the Smithsonian",
}


def _one_claim_beat(beat_id: str, slug: str, item: dict) -> model.Beat:
    return model.Beat.model_validate(
        _beat(beat_id, slug, slug.replace("-", " ").capitalize(), "sidebar",
              [_lp_claim("c01", item)], item["text"])
    )


def test_a_new_claim_that_says_more_than_a_short_existing_one_is_no_signature_match():
    """The tripwire measures the merge contract's own direction: the
    existing claim must state (nearly) everything the NEW claim states.
    A short existing claim contained in a longer new one is not evidence
    the judge's `new` is wrong — the new claim says more (owner ruling
    2026-09-21, D7's measure). Both of job B's Guggenheim hold pairs."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", AMONG_THE_TOWERS), _judged(unit, "c02", ATRIUM)]
    existing = [_one_claim_beat(f"new_york/guggenheim-museum/{slug}", slug, SPIRAL_RAMP)
                for slug in ("the-inverted-ziggurat",)]

    assert merge.signature_hint(claims, existing).matches == {"c01": None, "c02": None}


def test_an_existing_claim_that_states_what_the_new_one_states_still_trips():
    """What the tripwire is for, kept: job B's Cooper Hewitt pair, where
    LP's claim already says Cooper Hewitt is the Smithsonian's design
    museum and the judge called Frommer's restatement `new`."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", SMITHSONIAN_FR)]
    beat_id = "new_york/cooper-hewitt-national-design-museum/the-smithsonian-s-design-museum"
    existing = [_one_claim_beat(beat_id, "the-smithsonian-s-design-museum", SMITHSONIAN_LP)]

    assert merge.signature_hint(claims, existing).matches == {"c01": (beat_id, "c01")}


RECEPTION_ID = "new_york/guggenheim-museum/derided-and-hailed-the-ziggurat-debate"
# Job 2's real "critics rejected it" pair: LP c03 and Frommer's c148. The
# signatures share only "critics" and "museum" — invisible to the hint.
DERIDED: dict = {
    "text": (
        "Even before the Guggenheim Museum opened, its inverted ziggurat structure "
        "was derided by some critics but hailed by others."
    ),
    "kind": "event",
    "span": (
        "Even before it opened, the inverted ziggurat structure was derided by\n"
        "some critics but hailed by others"
    ),
}
SAVAGED: dict = {
    "text": "The Guggenheim Museum structure was savaged by the New York Times.",
    "kind": "event",
    "span": "The structure was savaged by the New York Times",
}
CRITICS_FR: dict = {
    "text": (
        "The museum's earliest critics rejected it, and Newsweek ran a review under "
        'the headline "Museum or Cupcake?"'
    ),
    "kind": "event",
    "span": (
        "Early critics dismissed the museum (Newsweek\u2019s insipid review was "
        "headlined \u201cMuseum or Cupcake?\u201d)"
    ),
}


def test_a_judge_match_the_signature_cannot_see_applies(tmp_path):
    """Slice 10, the merge trio's second and third defects: across job 2's
    12 judged stories the lexical signature matched ONE claim, while the
    judge named four correct matches — and hold-on-disagreement held or
    re-asked every one away. A signature finding nothing is not evidence
    against the judge (a paraphrase shares no tokens), so the judge's match
    applies: Frommer's "earliest critics rejected it" corroborates LP's
    "derided by some critics", one claim with both sources."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", CRITICS_FR)]
    story = _story("Museum or cupcake", ["c01"])
    reception = _beat(
        RECEPTION_ID,
        "derided-and-hailed-the-ziggurat-debate",
        "Derided and hailed: the ziggurat debate",
        "anecdote",
        [_lp_claim("c01", DERIDED), _lp_claim("c02", SAVAGED)],
        "Even before it opened, critics derided the ziggurat and others hailed it. "
        "The New York Times savaged it.",
    )
    assert model.validate([reception]) == []
    existing = [*_existing(), model.Beat.model_validate(reception)]
    answer = _answer(
        "same",
        "b3",
        [_claim_verdict("c01", "same", "b3.c01", "rejected by critics", "derided by critics")],
    )
    assert merge.signature_hint(claims, existing).matches == {"c01": None}

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.held is False
    assert (outcome.story, outcome.beat_id) == ("new", None)
    assert outcome.judge_story == "same"
    assert _decided(outcome) == [("c01", "same", "c01", "c01")]
    merged = merge.apply(outcome, existing)
    assert [s.source_id for s in merged[2].claims[0].sources] == [LP_SOURCE, FR_SOURCE]
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


SECOND_SOURCE = "second-source"
SECOND_CHUNK = "guggenheim-notes"
SECOND_TEXT = (
    "Notes on the Guggenheim. The critics were divided; the building was finished "
    "in 1960, a year after the architect's death, and opened that autumn.\n"
)
FINISHED_1960: dict = {
    "text": "The Guggenheim building was finished in 1960.",
    "kind": "event",
    "span": "the building was finished in 1960",
}


def _second_unit() -> unit_mod.Unit:
    """A synthetic second source stating a different completion year — the
    contest fixtures/ingestion/defects.json plants; no real book says 1960."""
    return unit_mod.Unit(
        city="new_york",
        source_id=SECOND_SOURCE,
        chunk=SECOND_CHUNK,
        text=SECOND_TEXT,
        as_of=2024,
        rights_basis="own_work",
    )


def _chunks_root_with_second(tmp_path: Path) -> Path:
    root = _chunks_root(tmp_path)
    (root / SECOND_SOURCE).mkdir()
    (root / SECOND_SOURCE / f"{SECOND_CHUNK}.txt").write_text(SECOND_TEXT, encoding="utf-8")
    return root


def test_conflict_between_event_claims_is_contested_never_superseded(tmp_path):
    """D9: two event claims that disagree are contested; a newer source is
    never right by default. The judge reports the conflict with both
    values; the code makes it ONE claim, status contested, kind untouched,
    the second source appended and every source carrying the value it
    states — the shape the validator's CONTESTED_NEEDS_DIFFERING_VALUES
    demands (proved both ways). The verdict is re-bound over both spans
    with its judge unchanged; the beat's resolved texts shrank, so it is
    named for a rerun. The full D9 table is pinned alongside."""
    unit = _second_unit()
    claims = [_judged(unit, "c01", FINISHED_1960)]
    story = _story("Finished in 1960", ["c01"])
    existing = _existing()
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "conflict", "b1.c02", "1960", "1959")]
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.held is False
    assert (outcome.story, outcome.judge_story) == ("new", "same")
    assert _decided(outcome) == [
        ("c01", "contested", "c02", "c02")
    ]
    assert outcome.rerun == [ORIGINS_ID]

    merged = merge.apply(outcome, existing)

    beat = merged[0]
    assert [c.claim_id for c in beat.claims] == ["c01", "c02"]  # no sibling claim
    claim = beat.claims[1]
    assert claim.text == COMPLETED["text"]
    assert claim.kind == "event"
    assert claim.status == "contested"
    assert claim.resolved_value is None and claim.resolution is None
    assert [(s.source_id, s.span, s.as_of, s.stated_value) for s in claim.sources] == [
        (LP_SOURCE, COMPLETED["span"], 2023, "1959"),
        (SECOND_SOURCE, FINISHED_1960["span"], 2024, "1960"),
    ]
    assert claim.verdict.judge_model == RESPONSE_CLAIM_JUDGE_MODEL
    assert claim.verdict.bound_to == model.bind(
        COMPLETED["text"], COMPLETED["span"] + "\n" + FINISHED_1960["span"]
    )

    root = _chunks_root_with_second(tmp_path)
    records = _records(merged)
    assert model.validate(records, chunks_root=root) == [
        f"NARRATION_HASH_STALE {ORIGINS_ID}: narration.claims_hash does not match "
        "a fresh recomputation over this beat's claims"
    ]
    # The validator really does demand the two values: strip one and it refuses.
    records[0]["claims"][1]["sources"][1]["stated_value"] = None
    assert any(
        err.startswith(f"CONTESTED_NEEDS_DIFFERING_VALUES {ORIGINS_ID}: claim c02")
        for err in model.validate(records, chunks_root=root)
    )

    # The D9 table the code applies to a judged difference, by kind, year and
    # whether the judge called it an update over time.
    def outcome(new_kind, new_year, old_kind, old_year, *, updated=True):
        return merge.conflict_outcome(new_kind, new_year, old_kind, old_year, updated=updated)

    assert outcome("event", 2024, "event", 2023) == "contested"
    assert outcome("event", 2024, "belief", 2023) == "supersedes"
    assert outcome("state", 2024, "belief", 2023) == "supersedes"
    assert outcome("state", 2024, "state", 2023) == "supersedes"
    assert outcome("state", 2023, "state", 2024) == "superseded"
    assert outcome("state", 2024, "state", 2024) == "contested"
    assert outcome("belief", 2024, "belief", 2023) == "supersedes"
    assert outcome("belief", 2024, "event", 2023) == "contested"
    assert outcome("state", 2024, "event", 2023) == "contested"
    assert outcome("event", 2024, "state", 2023) == "contested"
    # A disagreement that is not an update never lets the newer book win.
    assert outcome("state", 2024, "state", 2023, updated=False) == "contested"
    assert outcome("state", 2023, "state", 2024, updated=False) == "contested"
    assert outcome("belief", 2024, "belief", 2023, updated=False) == "contested"
    assert outcome("event", 2024, "belief", 2023, updated=False) == "supersedes"


def test_supersedes_rekinds_old_claim_as_dated_belief(tmp_path):
    """The spec's proving node: the two real guidebooks disagree on the
    Guggenheim's pay-what-you-wish hours — 5-8pm on Saturdays in Lonely
    Planet (2023), 6-8pm in Frommer's (2024). Two state claims: the newer
    as_of resolves it (D9). The old claim is re-kinded `belief`, status
    `superseded`, dated by its 2023 source, with its text, sources and
    verdict byte-for-byte unchanged; the new claim joins the beat resolved
    under a fresh id, carrying its own verdict; the story outcome is
    `supersedes`; the beat is named for a rerun. The other beat is
    untouched and the file validates with spans grounded in both chunks."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", HOURS_2024)]
    story = _story("Saturday hours", ["c01"], beat_type="stop_orientation")
    existing = _existing()
    answer = _answer(
        "supersedes",
        "b2",
        [_claim_verdict("c01", "updated", "b2.c02", "6pm to 8pm", "5pm to 8pm")],
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.held is False
    # The story is its own beat; the supersede is a CLAIM-level outcome.
    assert (outcome.story, outcome.beat_id) == ("new", None)
    assert outcome.judge_story == "supersedes"
    assert _decided(outcome) == [
        ("c01", "supersedes", "c02", "c03")
    ]
    assert outcome.rerun == [VISITING_ID]

    merged = merge.apply(outcome, existing)

    assert merged[0] == existing[0]
    beat = merged[1]
    assert [c.claim_id for c in beat.claims] == ["c01", "c02", "c03"]
    old = beat.claims[1]
    before = existing[1].claims[1]
    assert old.kind == "belief" and before.kind == "state"
    assert old.status == "superseded"
    assert old == before.model_copy(update={"kind": "belief", "status": "superseded"})
    assert old.verdict == before.verdict
    assert [s.as_of for s in old.sources] == [2023]
    new = beat.claims[2]
    assert new.text == HOURS_2024["text"]
    assert new.kind == "state" and new.status == "resolved"
    assert [(s.source_id, s.span, s.as_of, s.stated_value) for s in new.sources] == [
        (FR_SOURCE, HOURS_2024["span"], 2024, "6pm to 8pm")
    ]
    assert new.verdict == claims[0].verdict

    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == [
        f"NARRATION_HASH_STALE {VISITING_ID}: narration.claims_hash does not match "
        "a fresh recomputation over this beat's claims"
    ]


def test_a_newer_book_that_disagrees_without_an_update_never_replaces_the_older_fact():
    """A newer book wins only when the judge calls the difference an update over
    time (`updated`): hours, a count, who runs a place. Two books that simply
    disagree (`conflict`) leave the older fact standing, contested with both
    values, never silenced in favour of the newer one. The same two hour claims
    as the update test above, answered `conflict`."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", HOURS_2024)]
    story = _story("Saturday hours", ["c01"], beat_type="stop_orientation")
    existing = _existing()
    answer = _answer(
        "same", "b2",
        [_claim_verdict("c01", "conflict", "b2.c02", "6pm to 8pm", "5pm to 8pm")],
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert _decided(outcome) == [("c01", "contested", "c02", "c02")]
    merged = merge.apply(outcome, existing)
    old = merged[1].claims[1]
    assert old.kind == "state" and old.status == "contested"
    assert [s.stated_value for s in old.sources] == ["5pm to 8pm", "6pm to 8pm"]


def test_an_update_without_both_values_is_reasked_like_a_conflict():
    """`updated` names the older claim and quotes both values, as a conflict does."""
    claims = [_judged(_fr_unit(), "c01", HOURS_2024)]
    handled = merge.handles(_existing())
    answer = {"story": "same", "beat_id": "b2", "claims": [
        _claim_verdict("c01", "updated", "b2.c02", "6pm to 8pm", "")]}

    assert merge.answer_problems(answer, claims, handled) == [
        "claim c01: an update must quote both values"
    ]


def test_a_claim_that_repeats_part_of_an_existing_one_keeps_its_story_and_names_it():
    """`partly`: the existing claim states part of the new one, which says more. The
    new claim is not folded (that would lose what it adds); it stays with its story,
    and the outcome names the claim it repeats, so the story is told without that
    part. Nothing is applied to the existing beats."""
    claims = [_judged(_fr_unit(), "c01", COMPLETED_FR)]
    story = _story("A 1959 masterpiece", ["c01"], beat_type="sidebar")
    existing = _existing()
    answer = _answer("new", "", [_claim_verdict("c01", "partly", "b1.c02")])

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    [claim] = outcome.claims
    assert (claim.outcome, claim.existing_beat_id, claim.told_at) == (
        "new", None, (ORIGINS_ID, "c02")
    )
    assert outcome.rerun == []
    assert merge.apply(outcome, existing) == existing


def test_a_partly_answer_must_name_a_claim_at_the_place():
    claims = [_judged(_fr_unit(), "c01", COMPLETED_FR)]
    handled = merge.handles(_existing())
    answer = {"story": "new", "beat_id": "", "claims": [
        _claim_verdict("c01", "partly", "b9.c01")]}

    assert merge.answer_problems(answer, claims, handled) == [
        "claim c01: existing_claim_id 'b9.c01' is not a claim at this place"
    ]


def test_new_story_is_reported_not_applied():
    """A story no existing beat tells (judge and signature agree) is `new`:
    no claim is matched, the outcome names no beat and no rerun, and
    apply() returns the beats unchanged — assembling the new record needs
    the narration the job runner holds, so P6 only reports. With no beat at
    the place at all the prompt says so and the answer is the same."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MUSCHAMP)]
    story = _story("The critic", ["c01"])
    existing = _existing()
    answer = _answer("new", "", [_claim_verdict("c01", "new", reason="no claim mentions Muschamp")])
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims), events=sink)

    assert outcome.held is False
    assert outcome.story == "new" and outcome.judge_story == "new"
    assert outcome.beat_id is None
    assert _decided(outcome) == [("c01", "new", None, "c01")]
    assert outcome.rerun == []
    assert events == [
        (
            "merge_decided",
            {
                "story_slug": story.story_slug,
                "story": "new",
                "beat_id": None,
                "claims": [{"claim_id": "c01", "outcome": "new", "existing_beat_id": None,
                            "existing_claim_id": None}],
                "rerun": [],
            },
        )
    ]
    assert merge.apply(outcome, existing) == existing

    recorder = _RecordingClient(_armed_judge([answer], claims))
    outcome = merge.merge(story, claims, [], recorder)
    assert "holds no beat at this place" in recorder.sync_calls[0]["prompt"]
    assert outcome.story == "new"
    assert merge.apply(outcome, []) == []


def test_merge_judge_may_never_be_the_author():
    """llm's judge-independence gate covers the merge judge and this module
    does not re-implement it: a client configured with merge_judge on the
    author's model refuses at construction, and a merge_judge RESPONSE
    reporting the author's model id raises JudgeIsAuthor out of merge() —
    a programming error, never a held story."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    _events, sink = _sink_and_events()
    with pytest.raises(llm.JudgeIsAuthor):
        llm.MockClient(sink, roles={**llm.ROLE_MODEL, "merge_judge": llm.ROLE_MODEL["author"]})

    text = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")]).text
    authored = llm.MockAnswer(text=text, model_id="claude-opus-5-20260601")
    events, sink = _sink_and_events()
    with pytest.raises(llm.JudgeIsAuthor):
        merge.merge(story, claims, existing, _armed_judge([authored], claims), events=sink)
    assert events == []


def test_transport_failure_and_unreadable_answer_hold_the_beat():
    """The same failure contract as P3/P4: an empty or truncated completion,
    or an answer that is not the P6 JSON, holds the beat (`beat_held`, then
    narrate.BeatHeld for phase P6) after exactly one call — no re-ask, the
    judge or the transport is broken, not the story. Any other LlmError is a
    programming error and propagates."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    bad_answers = [
        llm.MockAnswer(text="   ", model_id=RESPONSE_MERGE_MODEL),
        llm.MockAnswer(
            text='{"story": "same"', model_id=RESPONSE_MERGE_MODEL, stop_reason="max_tokens"
        ),
        llm.MockAnswer(text="I cannot decide between these.", model_id=RESPONSE_MERGE_MODEL),
    ]
    reasons: list[str] = []
    for bad in bad_answers:
        events, sink = _sink_and_events()
        mock = _armed_judge([bad], claims)
        with pytest.raises(narrate.BeatHeld) as held:
            merge.merge(story, claims, existing, mock, events=sink)
        assert held.value.phase == "P6"
        assert held.value.story_slug == story.story_slug
        assert mock.calls == [("merge_judge", "P6")]
        payload = {"story_slug": story.story_slug, "phase": "P6", "reason": held.value.reason}
        assert events == [("beat_held", payload)]
        reasons.append(held.value.reason)
    assert reasons[0].startswith("transport: ") and "empty" in reasons[0]
    assert reasons[1].startswith("transport: ") and "truncated" in reasons[1]
    assert reasons[2] == (
        "schema: the merge judge's answer was not valid JSON matching the P6 merge schema"
    )

    good = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    _events, sink = _sink_and_events()
    unarmed = llm.MockClient(sink, answers={"merge_judge": [good]})
    with pytest.raises(llm.EstimateNotPrinted):
        merge.merge(story, claims, existing, unarmed)


def test_an_answer_naming_unknown_ids_is_reasked_once_then_held():
    """JSON that fits the schema but not the record — an existing_claim_id
    the beat does not have, a conflict missing a value — is re-asked ONCE
    with the answer and every problem quoted back (`merge_reasked`); a
    usable second answer is applied like a first; a second unusable one
    holds the beat with the problems named, and a third call never
    happens."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    bad = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c09", "1959", "1959")])
    good = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    recorder = _RecordingClient(_armed_judge([bad, good], claims))
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, recorder, events=sink)

    assert outcome.held is False
    assert _decided(outcome) == [("c01", "same", "c02", "c02")]
    assert len(recorder.sync_calls) == 2
    problem = "claim c01: existing_claim_id 'b1.c09' is not a claim at this place"
    redo = recorder.sync_calls[1]["prompt"]
    assert bad.text in redo
    assert f"- {problem}" in redo
    assert COMPLETED_FR["span"] not in redo
    assert [kind for kind, _ in events] == ["merge_reasked", "merge_folded", "merge_decided"]
    assert events[0][1] == {"story_slug": story.story_slug, "problems": [problem]}

    still_bad = _answer("same", "b1", [_claim_verdict("c01", "conflict", "b1.c02", "1960", "")])
    mock = _armed_judge([bad, still_bad], claims)
    events, sink = _sink_and_events()
    with pytest.raises(narrate.BeatHeld) as held:
        merge.merge(story, claims, existing, mock, events=sink)
    assert held.value.phase == "P6"
    assert held.value.reason == "answer: claim c01: a conflict must quote both values"
    assert mock.calls == [("merge_judge", "P6"), ("merge_judge", "P6")]
    assert [kind for kind, _ in events] == ["merge_reasked", "beat_held"]


def test_every_merge_judge_answer_is_logged_raw():
    """Slice 10: job 2 held or rewrote every match the judge found and no
    raw P6 answer reached the job log, so a false `new` could not be told
    apart from a prompt, id or model cause. Every answer the merge judge
    gives — first ask and re-ask, usable or not — is emitted verbatim as
    `merge_answered` the moment it arrives, before anything judges it."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    bad = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c09", "1959", "1959")])
    good = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    events, sink = _sink_and_events(answers=True)

    merge.merge(story, claims, existing, _armed_judge([bad, good], claims), events=sink)

    answered = [payload for kind, payload in events if kind == "merge_answered"]
    assert answered == [
        {"story_slug": story.story_slug, "attempt": 1, "model": RESPONSE_MERGE_MODEL,
         "answer": bad.text},
        {"story_slug": story.story_slug, "attempt": 2, "model": RESPONSE_MERGE_MODEL,
         "answer": good.text},
    ]

    unreadable = llm.MockAnswer(text="the same, I think", model_id=RESPONSE_MERGE_MODEL)
    events, sink = _sink_and_events(answers=True)
    with pytest.raises(narrate.BeatHeld):
        merge.merge(story, claims, existing, _armed_judge([unreadable], claims), events=sink)
    assert events[0] == (
        "merge_answered",
        {"story_slug": story.story_slug, "attempt": 1, "model": RESPONSE_MERGE_MODEL,
         "answer": "the same, I think"},
    )


def test_the_judge_names_beats_and_claims_by_handle():
    """Slice 10: the judge retyped `new-york/` for `new_york/` in a beat id
    (job 2's Met story), and two beats at one place both hold `c01`, so a
    bare claim id cannot say which beat's claim it means. The prompt shows
    each candidate beat as `b1`, `b2`, ... and each of its claims as
    `b1.c01` — never a beat id — and the answer names them the same way;
    the outcome carries the real ids back. A handle the place does not
    have is re-asked once, like any unknown id."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    bad = _answer("same", "b3", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    good = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    recorder = _RecordingClient(_armed_judge([bad, good], claims))
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, recorder, events=sink)

    prompt = recorder.sync_calls[0]["prompt"]
    assert 'beat b1 "How the museum came to be":' in prompt
    assert 'beat b2 "Visiting the Guggenheim":' in prompt
    assert f"- b1.c02 [event, resolved, 2023]: {COMPLETED['text']}" in prompt
    assert f"- b2.c01 [state, resolved, 2023]: {ADDRESS['text']}" in prompt
    assert ORIGINS_ID not in prompt and VISITING_ID not in prompt
    assert events[0] == (
        "merge_reasked",
        {"story_slug": story.story_slug, "problems": ["beat_id 'b3' is not a beat at this place"]},
    )
    assert outcome.held is False
    assert outcome.beat_id is None  # the handle resolved; placement is ours
    assert _decided(outcome) == [("c01", "same", "c02", "c02")]


BUILDING_ID = "new_york/guggenheim-museum/the-building-that-upstages-its-art"
# Job 2's real pair at the Guggenheim: LP's c01 and Frommer's c141.
WRIGHT: dict = {
    "text": "The Guggenheim Museum building was designed by architect Frank Lloyd Wright.",
    "kind": "state",
    "span": (
        "this building by architect Frank Lloyd Wright almost overshadows the "
        "collection of 20th-century art inside"
    ),
}
OVERSHADOWS: dict = {
    "text": (
        "The Guggenheim Museum building almost overshadows the collection of "
        "20th-century art inside it."
    ),
    "kind": "state",
    "span": "almost overshadows the collection of 20th-century art inside",
}
SPIRAL_FR: dict = {
    "text": (
        "The Guggenheim is a spiral-shaped building designed by Frank Lloyd Wright "
        "that stands amid the tall buildings lining Fifth Avenue."
    ),
    "kind": "state",
    "span": (
        "Until you get to the Guggenheim, that is. Frank Lloyd Wright\u2019s delirious "
        "spiral of a museum sits among the towers of Fifth Avenue"
    ),
}


def _existing_with_building() -> list[model.Beat]:
    """`_existing()` plus a third LP beat whose claim ids are ALSO `c01`, `c02`."""
    building = _beat(
        BUILDING_ID,
        "the-building-that-upstages-its-art",
        "The building that upstages its art",
        "establishing",
        [_lp_claim("c01", WRIGHT), _lp_claim("c02", OVERSHADOWS)],
        "Frank Lloyd Wright designed the Guggenheim Museum building, and it almost "
        "overshadows the art inside.",
    )
    assert model.validate([building]) == []
    return [*_existing(), model.Beat.model_validate(building)]


def test_a_new_storys_matched_claim_folds_into_the_beat_that_holds_it(tmp_path):
    """Slice 10, the merge trio's first defect: job 2's judge was only
    allowed a claim match inside the ONE beat the whole story matched, so a
    new story sharing a fact with a differently cut existing story came out
    all-`new` — the Guggenheim ended up voicing "designed by Frank Lloyd
    Wright" twice. Now each claim may match any claim at the place, whatever
    the story verdict: the story is `new` (its own beat, assembled by the
    runner from its unmatched claims), while its Wright claim FOLDS into the
    third beat's `c01` — one claim, both sources, corroborated — and the
    visiting beat's own `c01` is untouched. Every fold is logged with both
    texts and the new span so a wrong `same` can be audited."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", SPIRAL_FR), _judged(unit, "c02", MUSCHAMP)]
    story = _story("A spiral among the boxes", ["c01", "c02"])
    existing = _existing_with_building()
    answer = _answer(
        "new",
        "",
        [
            _claim_verdict("c01", "same", "b3.c01", "Frank Lloyd Wright", "Frank Lloyd Wright"),
            _claim_verdict("c02", "new", reason="no claim mentions Muschamp"),
        ],
    )
    recorder = _RecordingClient(_armed_judge([answer], claims))
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, recorder, events=sink)

    assert len(recorder.sync_calls) == 1  # no re-ask
    assert "a claim of ANY beat at this place" in recorder.sync_calls[0]["prompt"]
    assert "even when the story is new" in recorder.sync_calls[0]["prompt"]
    assert outcome.held is False
    assert outcome.story == "new" and outcome.beat_id is None
    assert [
        (c.claim_id, c.outcome, c.existing_beat_id, c.existing_claim_id, c.applied_claim_id)
        for c in outcome.claims
    ] == [("c01", "same", BUILDING_ID, "c01", "c01"), ("c02", "new", None, None, "c02")]
    assert outcome.rerun == []  # a corroboration changes no resolved text
    assert ("merge_folded", {
        "story_slug": story.story_slug,
        "claim_id": "c01",
        "text": SPIRAL_FR["text"],
        "span": SPIRAL_FR["span"],
        "outcome": "same",
        "existing_beat_id": BUILDING_ID,
        "existing_claim_id": "c01",
        "existing_text": WRIGHT["text"],
        "judgments": [],
        "new_judgments": [],
    }) in events

    merged = merge.apply(outcome, existing)

    assert merged[:2] == existing[:2]  # b2.c01 (the address) is not the c01 meant
    wright = merged[2].claims[0]
    assert [(s.source_id, s.span, s.stated_value) for s in wright.sources] == [
        (LP_SOURCE, WRIGHT["span"], None),
        (FR_SOURCE, SPIRAL_FR["span"], "Frank Lloyd Wright"),
    ]
    assert wright.resolution == model.Resolution(by="corroborated")
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


def _fr_claim(claim_id: str, item: dict) -> dict:
    """A resolved, single-source Frommer's (2024) claim as it sits on disk."""
    claim = _lp_claim(claim_id, item)
    claim["sources"] = [_source(item, FR_SOURCE, FR_CHUNK, 2024)]
    return claim


def _lp_unit() -> unit_mod.Unit:
    return unit_mod.load_unit(
        BOOKS_ROOT,
        city="new_york",
        source_id=LP_SOURCE,
        chunk=LP_CHUNK,
        as_of=2023,
        rights_basis="owned_copy",
    )


def test_an_older_source_arriving_second_is_appended_as_a_superseded_belief(tmp_path):
    """The mirror of supersession: the corpus already holds the 2024 hours
    and the 2023 book arrives second. The newer as_of still wins (D9): the
    existing claim is untouched and the new claim joins the beat as a dated
    belief, status superseded, under a fresh id, carrying its own verdict.
    The resolved texts did not change, so nothing is marked for a rerun and
    the file validates clean."""
    record = _beat(
        VISITING_ID,
        "visiting-the-guggenheim",
        "Visiting the Guggenheim",
        "stop_orientation",
        [_fr_claim("c01", HOURS_2024)],
        "On Saturday evenings from six to eight you pay what you wish.",
    )
    assert model.validate([record]) == []
    existing = [model.Beat.model_validate(record)]
    claims = [_judged(_lp_unit(), "c01", HOURS_2023)]
    story = _story("Saturday hours", ["c01"], beat_type="stop_orientation")
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "updated", "b1.c01", "5pm to 8pm", "6pm to 8pm")]
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert (outcome.story, outcome.judge_story) == ("new", "same")
    assert _decided(outcome) == [("c01", "superseded", "c01", "c02")]
    assert outcome.rerun == []

    merged = merge.apply(outcome, existing)

    beat = merged[0]
    assert [c.claim_id for c in beat.claims] == ["c01", "c02"]
    assert beat.claims[0] == existing[0].claims[0]
    added = beat.claims[1]
    assert added.text == HOURS_2023["text"]
    assert added.kind == "belief" and added.status == "superseded"
    assert [(s.source_id, s.span, s.as_of, s.stated_value) for s in added.sources] == [
        (LP_SOURCE, HOURS_2023["span"], 2023, "5pm to 8pm")
    ]
    assert added.verdict == claims[0].verdict
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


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


# ── `covered`: one new claim stated by several existing claims together ─────
# Owner-approved 2026-09-21 (design note Docs/ingestion/2026-09-21-covered-
# verdict-design.md). Job B's c148 against the LP beat's Wright and spiral
# claims: the judge answered `new` 11 of 12 times ("no single existing claim
# combines design authorship with the spiral shape (b1.c01 + b1.c03)").
SPIRAL_LP: dict = {
    "text": "The Guggenheim Museum has a spiral ramp.",
    "kind": "state",
    "span": "Walking the spiral ramp",
}
C148: dict = {
    "text": "Frank Lloyd Wright designed the spiral Solomon R. Guggenheim Museum.",
    "kind": "event",
    "span": "delirious spiral of a museum sits among the towers of Fifth Avenue",
}
ZIGGURAT_ID = "new_york/guggenheim-museum/the-inverted-ziggurat"
#: The place as job B's P2 resolved it (poi-raw's name), whose words the
#: covered guard discounts.
GUGG_PLACE = "Solomon R. Guggenheim Museum"


def _ziggurat() -> list[model.Beat]:
    record = _beat(
        ZIGGURAT_ID, "the-inverted-ziggurat", "The inverted ziggurat", "establishing",
        [_lp_claim("c01", WRIGHT), _lp_claim("c02", SPIRAL_LP)],
        "Frank Lloyd Wright designed this building, and a spiral ramp winds up inside it.",
    )
    assert model.validate([record]) == []
    return [model.Beat.model_validate(record)]


def test_a_claim_two_existing_claims_state_together_is_covered_not_held():
    """The judge answers `covered` naming both claims; the signature's match
    (c01, which covers most of c148's words) is inside the named set, so it
    is no disagreement: nothing is held, the outcome records both claims,
    and nothing is re-narrated — no existing text changes."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    existing = _ziggurat()
    answer = _answer(
        "new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02",
                                   reason="c01 states Wright designed it; c02 the spiral")],
    )
    assert merge.signature_hint(claims, existing).matches == {"c01": (ZIGGURAT_ID, "c01")}

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.held is False
    assert [(c.claim_id, c.outcome) for c in outcome.claims] == [("c01", "covered")]
    assert outcome.claims[0].covered_by == ((ZIGGURAT_ID, "c01"), (ZIGGURAT_ID, "c02"))
    assert outcome.rerun == []


def test_applying_a_covered_claim_changes_no_existing_claim(tmp_path):
    """Absorbed, not written: the named claims stay byte-identical — no
    source appended (c148's span states c01's fact but never c03's "ramp"),
    no status or resolution change — and the file still validates."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    existing = _ziggurat()
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])
    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    merged = merge.apply(outcome, existing)

    assert _records(merged) == _records(existing)
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


def test_a_signature_match_outside_the_covered_set_still_holds():
    """The tripwire keeps its one-way force: c148's signature matches c01,
    so a `covered` answer that names other claims (the spiral and the
    completion) and not c01 is positive evidence against the judge."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    existing = [*_ziggurat(), *_existing()]
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c02+b2.c02")])

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.held is True
    assert "judge says covered by" in outcome.reason
    assert f"signature matches c01 of {ZIGGURAT_ID}" in outcome.reason


@pytest.mark.parametrize(
    ("existing_claim_id", "problem"),
    [
        ("b1.c01", "at least two different claims"),
        ("b1.c01+b1.c01", "at least two different claims"),
        ("b1.c01+b1.c09", "'b1.c09' in existing_claim_id is not a claim at this place"),
    ],
)
def test_a_malformed_covered_answer_is_reasked_once_then_held(existing_claim_id, problem):
    import src.ingest.narrate as narrate_mod

    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    bad = _answer("new", "", [_claim_verdict("c01", "covered", existing_claim_id)])
    client = _armed_judge([bad, bad], claims)

    with pytest.raises(narrate_mod.BeatHeld) as held:
        merge.merge(story, claims, _ziggurat(), client)

    assert problem in held.value.reason
    assert len([c for c in client.calls if c[0] == "merge_judge"]) == 2


def test_a_covered_claim_is_logged_with_every_claim_that_covers_it():
    """The review trail: `merge_covered` carries the new claim's text and
    span and EVERY named claim with its text — never the single-claim
    `merge_folded`, which would show only the first and read as `same`."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])
    events, sink = _sink_and_events()

    merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims), events=sink)

    assert [kind for kind, _ in events if kind == "merge_folded"] == []
    covered = [payload for kind, payload in events if kind == "merge_covered"]
    assert covered == [
        {
            "story_slug": story.story_slug,
            "claim_id": "c01",
            "text": C148["text"],
            "span": C148["span"],
            "new_value": None,
            "existing_value": None,
            "covered_by": [
                {"beat_id": ZIGGURAT_ID, "claim_id": "c01", "text": WRIGHT["text"]},
                {"beat_id": ZIGGURAT_ID, "claim_id": "c02", "text": SPIRAL_LP["text"]},
            ],
        }
    ]


def test_a_new_claims_values_are_never_written_as_a_stated_value(tmp_path):
    """A `new` claim states no value to compare, so whatever the judge puts
    in its value fields is ignored — not re-asked (a harmless field must not
    hold a story) and never written. The live replays (2026-09-21, r5, r6,
    r8, r10) filled them with prose, e.g. c152 "seeing it involves trudging
    up ramps of curving halls"; written, that prose became the joined
    claim's `stated_value` and was shown as `(stated: ...)` in every later
    P6 prompt at the place."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR), _judged(unit, "c02", MUSCHAMP)]
    story = _story("The 1959 building and its critic", ["c01", "c02"])
    existing = _existing()
    answer = _answer(
        "same",
        "b1",
        [
            _claim_verdict("c01", "same", "b1.c02", "1959", "1959"),
            _claim_verdict("c02", "new", new_value="Herbert Muschamp praised the building's look",
                           reason="no claim mentions Muschamp"),
        ],
    )
    client = _armed_judge([answer], claims)

    outcome = merge.merge(story, claims, existing, client)

    assert outcome.held is False
    assert len([c for c in client.calls if c[0] == "merge_judge"]) == 1  # no re-ask
    [muschamp] = [c for c in outcome.claims if c.claim_id == "c02"]
    assert (muschamp.outcome, muschamp.new_value, muschamp.existing_value) == ("new", None, None)
    # The story's own beat is the runner's to assemble from the judged
    # claims, whose sources P3 wrote — the judge's prose reaches neither:
    # apply writes only the c01 fold's appended source.
    applied = json.dumps(_records(merge.apply(outcome, existing)))
    assert "Herbert Muschamp praised" not in applied
    assert MUSCHAMP["text"] not in applied


def test_a_same_answer_with_two_different_values_folds_but_writes_no_stated_value(tmp_path):
    """The judge paraphrases in the value fields: live, a panel-upheld fold
    quoted 'rejected by critics' against 'derided by critics', and r6
    (2026-09-21) quoted 'atrium centers on a huge spiral ramp' against 'has
    a spiral ramp'. Unequal values are no evidence against `same`, so the
    answer is not re-asked (that would hold correct folds, as the covered
    value rule did) — but prose is not a value: the appended source gets no
    stated_value. Equal values ("1959") are still written, see
    test_same_claim_appends_source_not_beat."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    answer = _answer(
        "same", "b1",
        [_claim_verdict("c01", "same", "b1.c02", "finished in 1959",
                        "finished in 1959 after both men died")],
    )
    client = _armed_judge([answer], claims)

    outcome = merge.merge(story, claims, existing, client)

    assert outcome.held is False
    assert len([c for c in client.calls if c[0] == "merge_judge"]) == 1  # no re-ask
    merged = merge.apply(outcome, existing)
    assert [(s.source_id, s.stated_value) for s in merged[0].claims[1].sources] == [
        (LP_SOURCE, None),
        (FR_SOURCE, None),
    ]
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


def test_a_same_answer_with_one_value_writes_no_stated_value():
    """A lone value on `same` has nothing to agree with, so it is not
    written: the path a prose value would otherwise slip through."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    existing = _existing()
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "same", "b1.c02", new_value="finished in 1959")]
    )

    outcome = merge.merge(
        _story("The 1959 building", ["c01"]), claims, existing, _armed_judge([answer], claims)
    )

    merged = merge.apply(outcome, existing)
    assert [s.stated_value for s in merged[0].claims[1].sources] == [None, None]


def test_a_covered_answer_that_quotes_values_is_applied_without_a_reask():
    """Live r2's FIRST answer (2026-09-21), values and all: the judge echoes
    the claims into the value fields (14 of 19 attempts), so the values are
    no signal and are no longer a reason to re-ask. The fold applies on the
    first answer and the values are kept on `merge_covered` for audit."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer(
        "new", "",
        [_claim_verdict("c01", "covered", "b1.c01+b1.c02",
                        "Frank Lloyd Wright designed the spiral Guggenheim Museum",
                        "designed by Frank Lloyd Wright; has a spiral ramp")],
    )
    client = _armed_judge([answer], claims)
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, _ziggurat(), client, events=sink)

    assert outcome.held is False
    assert [(c.claim_id, c.outcome) for c in outcome.claims] == [("c01", "covered")]
    assert len([c for c in client.calls if c[0] == "merge_judge"]) == 1
    [covered] = [payload for kind, payload in events if kind == "merge_covered"]
    assert (covered["new_value"], covered["existing_value"]) == (
        "Frank Lloyd Wright designed the spiral Guggenheim Museum",
        "designed by Frank Lloyd Wright; has a spiral ramp",
    )


def test_a_covered_claim_that_adds_a_fact_is_held_naming_the_words_left_over():
    """The precision guard that replaces the value rule. A `covered` claim
    must be fully stated by the named claims, so once the place's own name
    and every named claim's signature words are taken away, nothing should
    be left. Here the new claim adds "his last major work" and the judge
    quotes no values, which the old value rule could never see: the words
    left over hold the story, and the reason names them for the reviewer."""
    unit = _fr_unit()
    adds = {**C148, "text": (
        "Frank Lloyd Wright designed the spiral Solomon R. Guggenheim Museum "
        "as his last major work."
    )}
    claims = [_judged(unit, "c01", adds)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])

    outcome = merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims))

    assert outcome.held is True
    assert "covered leaves words no named claim states" in outcome.reason
    assert "last, major, work" in outcome.reason


def test_a_covered_claim_no_signature_sees_is_still_checked_for_an_added_fact():
    """The calibration's `shared_union` trap: the text shares words with
    both named claims but states another fact (a sketch for cars). No
    single claim matches its signature, so the tripwire has nothing to say
    and — before the leftover guard — a `covered` answer here had no
    deterministic check at all. The words left over hold it."""
    unit = _fr_unit()
    sketch = {**C148, "text": (
        "Frank Lloyd Wright first sketched the Guggenheim's spiral as a ramp for cars."
    )}
    claims = [_judged(unit, "c01", sketch)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])
    assert merge.signature_hint(claims, _ziggurat()).matches == {"c01": None}

    outcome = merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims))

    assert outcome.held is True
    assert outcome.reason == (
        "claim c01: covered leaves words no named claim states: cars, sketched"
    )


def test_a_covered_claim_naming_the_place_by_a_longer_name_than_p2s_is_held():
    """Characterization of the guard's known false hold (judge, 2026-09-22):
    the same correct c148 fold, but with the place given as the shorter
    "Guggenheim Museum", leaves "solomon" over and is held. A name the
    place string and the named claims lack is indistinguishable from an
    added fact; it queues for review, it never folds wrongly."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=PLACE)
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])

    outcome = merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims))

    assert outcome.held is True
    assert outcome.reason == "claim c01: covered leaves words no named claim states: solomon"


def test_a_held_covered_answer_lists_every_named_claim_for_the_reviewer():
    """The live dead end (2026-09-21): a held covered story showed neither
    the claims the judge named nor its values. The held outcome now carries
    them — both named claims with their texts, the values as quoted."""
    unit = _fr_unit()
    adds = {**C148, "text": (
        "Frank Lloyd Wright designed the spiral Solomon R. Guggenheim Museum "
        "as his last major work."
    )}
    claims = [_judged(unit, "c01", adds)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02", "x", "y",
                                                reason="c01 the design, c02 the spiral")])

    outcome = merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims))

    assert outcome.held is True
    assert outcome.answered == [
        {
            "claim_id": "c01", "verdict": "covered",
            "named": [
                {"beat_id": ZIGGURAT_ID, "claim_id": "c01", "text": WRIGHT["text"]},
                {"beat_id": ZIGGURAT_ID, "claim_id": "c02", "text": SPIRAL_LP["text"]},
            ],
            "new_value": "x", "existing_value": "y", "judgments": [],
            "reason": "c01 the design, c02 the spiral",
        }
    ]


def test_a_covered_answer_naming_a_superseded_claim_is_reasked_once_then_held():
    """`covered` absorbs the new claim: it is written nowhere, because the
    named claims already state it. A superseded claim states what the
    corpus no longer holds, and a contested one's value is in dispute, so
    absorbing a current claim into either loses a live fact. The answer
    earns the one re-ask (the judge may name a current claim instead),
    then holds."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    record = _beat(
        ZIGGURAT_ID, "the-inverted-ziggurat", "The inverted ziggurat", "establishing",
        [{**_lp_claim("c01", WRIGHT), "kind": "belief", "status": "superseded"},
         _lp_claim("c02", SPIRAL_LP)],
        "Frank Lloyd Wright designed this building, and a spiral ramp winds up inside it.",
    )
    assert model.validate([record]) == []
    existing = [model.Beat.model_validate(record)]
    bad = _answer("new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02")])
    client = _armed_judge([bad, bad], claims)

    with pytest.raises(narrate.BeatHeld) as held:
        merge.merge(story, claims, existing, client)

    assert "c01 of " in held.value.reason and "is superseded" in held.value.reason
    assert len([c for c in client.calls if c[0] == "merge_judge"]) == 2


def test_the_judges_story_verdict_never_moves_the_new_storys_claims(tmp_path):
    """Owner ruling 2026-09-22 (option B): where the incoming story LIVES is
    ours to decide, not the judge's. Live, the same book against the same
    corpus joined the existing beat in 4 of 10 runs and stayed its own beat
    in 6 — a coin flip over the corpus shape. Now the story is always its
    own beat: its unmatched claims never join the matched beat, which keeps
    its texts and needs no re-narration, while claim-level folds are
    untouched. The judge's verdict is still recorded as `judge_story`."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR), _judged(unit, "c02", MUSCHAMP)]
    story = _story("The 1959 building and its critic", ["c01", "c02"])
    existing = _existing()
    answer = _answer(
        "same", "b1",
        [
            _claim_verdict("c01", "same", "b1.c02", "1959", "1959"),
            _claim_verdict("c02", "new", reason="no claim mentions Muschamp"),
        ],
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert outcome.judge_story == "same"
    assert (outcome.story, outcome.beat_id) == ("new", None)
    assert _decided(outcome) == [("c01", "same", "c02", "c02"), ("c02", "new", None, "c02")]
    assert outcome.rerun == []

    merged = merge.apply(outcome, existing)

    assert [c.claim_id for c in merged[0].claims] == ["c01", "c02"]  # no claim joined
    assert merged[0].narration == existing[0].narration
    assert len(merged[0].claims[1].sources) == 2  # the fold still landed
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == []


# ── Judgments: the judge lists them, their source keeps them (ADR-0003/0004) ─
# The live calibration of b4a741d folded "…the museum's iconic building
# finished." `same` and dropped "iconic", with a prompt rule forbidding it.
# The judge now lists the new claim's judgment words and answers on the facts;
# code decides what an uncarried judgment changes.
MASTERPIECE_FR: dict = {
    "text": "The Guggenheim building, a masterpiece, was finished in 1959.",
    "kind": "event",
    "span": "Visiting this 1959 masterpiece",
}
BELOVED_C148: dict = {**C148, "text": (
    "Frank Lloyd Wright designed the beloved spiral Solomon R. Guggenheim Museum."
)}
ICONIC_1960: dict = {
    **FINISHED_1960, "text": "The iconic Guggenheim building was finished in 1960."
}


def test_the_merge_answer_must_list_judgments_for_every_claim():
    """`judgments` is required on every claim of the schema, and an answer
    without it, or with a non-list, is unreadable (held, never guessed)."""
    item = prompts.P6_MERGE_SCHEMA["properties"]["claims"]["items"]
    assert item["properties"]["judgments"] == {"type": "array", "items": {"type": "string"}}
    assert "judgments" in item["required"]
    def parsed(item: dict):
        return merge.parse_merge(json.dumps({"story": "new", "beat_id": "", "claims": [item]}))

    good = _claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])
    assert parsed(good)
    assert parsed({k: v for k, v in good.items() if k != "judgments"}) is None
    assert parsed({**good, "judgments": "masterpiece"}) is None
    assert parsed({**good, "judgments": ["masterpiece", 3]}) is None


@pytest.mark.parametrize("listed", ["iconic", "master", "a masterpiece!"])
def test_a_judgment_not_in_the_new_claim_is_reasked_once(listed):
    """A listed word must be a whole word of the new claim's text (any case):
    otherwise the answer is malformed and earns the one re-ask. "master" is
    inside "masterpiece" but is not a whole word of it."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MASTERPIECE_FR)]
    story = _story("The 1959 building", ["c01"])
    bad = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", judgments=[listed])])
    good = _answer(
        "same", "b1", [_claim_verdict("c01", "same", "b1.c02", judgments=["Masterpiece"])]
    )
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, _existing(), _armed_judge([bad, good], claims),
                          events=sink)

    reasked = [p for kind, p in events if kind == "merge_reasked"]
    assert len(reasked) == 1
    assert reasked[0]["problems"] == [
        f"claim c01: judgment {listed!r} is not a whole word of the new claim's text"
    ]
    assert (outcome.claims[0].outcome, outcome.claims[0].new_judgments) == (
        "same", ("Masterpiece",)
    )


def _with_judged_c02(existing: list[model.Beat], word: str) -> list[model.Beat]:
    """ORIGINS' c02 already carrying a second source that judges it `word`."""
    c02 = existing[0].claims[1]
    judged = c02.sources[0].model_copy(update={
        "source_id": "frommers-nyc-2024", "chunk": FR_CHUNK,
        "span": MASTERPIECE_FR["span"], "judgments": [word],
    })
    c02 = c02.model_copy(update={"sources": [*c02.sources, judged]})
    beat = existing[0].model_copy(update={"claims": [existing[0].claims[0], c02]})
    return [beat, *existing[1:]]


def test_a_same_that_brings_a_judgment_appends_its_source_carrying_it(tmp_path):
    """ADR-0004, the calibration's failure fixed at the root: ONE claim per
    fact. The judge answers `same` and lists "masterpiece"; the Frommer's
    source is appended to c02 as every `same` is, and carries the word.
    c02's text is untouched; its narration line gains the judgment, so the
    beat is re-narrated, and the merged file validates but for exactly that
    stale hash. Mutants: the appended source without its judgments; the
    rerun trigger removed."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MASTERPIECE_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])]
    )
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims), events=sink)

    assert outcome.held is False
    assert _decided(outcome) == [("c01", "same", "c02", "c02")]
    assert outcome.claims[0].judgments == ("masterpiece",)
    assert outcome.claims[0].new_judgments == ("masterpiece",)
    assert outcome.rerun == [ORIGINS_ID]
    folded = [p for kind, p in events if kind == "merge_folded"]
    assert (folded[0]["judgments"], folded[0]["new_judgments"]) == (
        ["masterpiece"], ["masterpiece"]
    )

    merged = merge.apply(outcome, existing)

    c02 = merged[0].claims[1]
    assert [c.claim_id for c in merged[0].claims] == ["c01", "c02"]  # no twin
    assert c02.text == COMPLETED["text"]
    assert [(s.source_id, s.judgments) for s in c02.sources] == [
        (LP_SOURCE, []), (FR_SOURCE, ["masterpiece"])
    ]
    assert model.claim_judgments(c02.model_dump()) == ["masterpiece"]
    assert model.validate(_records(merged), chunks_root=_chunks_root(tmp_path)) == [
        f"NARRATION_HASH_STALE {ORIGINS_ID}: narration.claims_hash does not match "
        "a fresh recomputation over this beat's claims"
    ]


def test_a_judgment_the_claim_already_carries_changes_nothing_narrated():
    """Carried in the claim text, or by an earlier source's judgments, in
    the same word: recorded on the new source, but no new line, no rerun."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MASTERPIECE_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _with_judged_c02(_existing(), "Masterpiece")
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])]
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert _decided(outcome) == [("c01", "same", "c02", "c02")]
    assert (outcome.claims[0].judgments, outcome.claims[0].new_judgments) == (
        ("masterpiece",), ()
    )
    assert outcome.rerun == []
    assert merge.carried("GUGGENHEIM", ["The Guggenheim building"]) is True
    assert merge.carried("gugg", ["The Guggenheim building"]) is False


def test_a_listed_word_its_span_lacks_is_logged_never_recorded():
    """A source's judgments are verbatim words of its span. "Guggenheim" is
    a whole word of the claim's text (P1's wording) but not of the span
    "Visiting this 1959 masterpiece": it is logged, not recorded."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MASTERPIECE_FR)]
    story = _story("The 1959 building", ["c01"])
    answer = _answer("same", "b1", [_claim_verdict(
        "c01", "same", "b1.c02", judgments=["Guggenheim", "masterpiece"])])
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, _existing(), _armed_judge([answer], claims),
                          events=sink)

    assert outcome.claims[0].judgments == ("masterpiece",)
    assert [p for kind, p in events if kind == "judgment_not_in_span"] == [{
        "story_slug": story.story_slug, "claim_id": "c01", "words": ["Guggenheim"],
        "span": MASTERPIECE_FR["span"],
    }]


def test_a_covered_claim_with_a_judgment_its_named_claims_lack_stays_new():
    """ADR-0004 decision 5: attaching the source to a named claim would say
    it states that claim in full, and absorbing the claim loses the word.
    It stays `new` with its own story; `judgment_kept_new` names the word.
    The leftovers carve-out keeps the listed word from holding it instead.
    Mutants: the carve-out removed (held), the new-judgment check removed
    (absorbed)."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", BELOVED_C148)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    existing = _ziggurat()
    answer = _answer(
        "new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02", judgments=["beloved"])]
    )
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims), events=sink)

    assert outcome.held is False
    assert _decided(outcome) == [("c01", "new", None, "c01")]
    assert outcome.claims[0].new_judgments == ("beloved",)
    assert outcome.rerun == []
    assert [p for kind, p in events if kind == "judgment_kept_new"] == [{
        "story_slug": story.story_slug, "claim_id": "c01", "new_judgments": ["beloved"],
        "covered_by": [[ZIGGURAT_ID, "c01"], [ZIGGURAT_ID, "c02"]],
    }]
    assert merge.apply(outcome, existing) == existing


NEUE_PLACE = "Neue Galerie New York"
NEUE_VISITING_ID = "new_york/neue-galerie-new-york/visiting-the-neue-galerie"
UNDER_12_LP: dict = {
    "text": "The Neue Galerie does not admit children younger than 12.",
    "kind": "state",
    "span": "under 12 are not admitted to the museum, though Family Mornings are",
}
RACY_FR: dict = {
    "text": (
        "Because some drawings at the Neue Galerie New York are racy, children 11 and "
        "under are barred from entry."
    ),
    "kind": "state",
    "span": (
        "Because some of these drawings are a bit racy, children 11 and\nunder are not admitted"
    ),
}


def _neue_visiting() -> list[model.Beat]:
    record = _beat(
        NEUE_VISITING_ID,
        "visiting-the-neue-galerie",
        "Visiting the Neue Galerie",
        "stop_orientation",
        [_lp_claim("c01", UNDER_12_LP)],
        "Children younger than twelve are not admitted here.",
    )
    record["poi_name"] = NEUE_PLACE
    assert model.validate([record]) == []
    return [model.Beat.model_validate(record)]


def test_a_judgment_whose_subject_the_match_never_names_stays_its_own_claim():
    """Job-B replay r2 (2026-09-29): the judge answered `same` for Frommer's "Because
    some drawings … are racy, children 11 and under are barred" against the admission
    claim, and "racy" rode onto a claim that never names the drawings — the narration
    then called the admission POLICY racy. A judgment rides onto a match only when what
    it describes is named there (`merge.judgment_rides`); else the claim stays `new`
    with its own story, as the first replay told it. [undo: drop the ride check from
    the `same` branch → c01 folds onto the admission claim → RED]"""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", RACY_FR)]
    story = _story("Too racy for children", ["c01"], place=NEUE_PLACE)
    existing = _neue_visiting()
    answer = _answer(
        "new", "", [_claim_verdict("c01", "same", "b1.c01", judgments=["racy"])]
    )
    events, sink = _sink_and_events()

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims), events=sink)

    assert _decided(outcome) == [("c01", "new", None, "c01")]
    assert outcome.claims[0].new_judgments == ("racy",)
    assert outcome.rerun == []
    assert merge.apply(outcome, existing) == existing
    kept = [p for kind, p in events if kind == "judgment_kept_new"]
    assert [(k["claim_id"], k["new_judgments"]) for k in kept] == [("c01", ["racy"])]


def test_what_a_judgment_describes_is_read_from_its_own_phrase():
    """The subject is the words the judgment qualifies, never the place's own name: the
    following words when it stands before them ("a seminal work by El Greco"), the
    preceding ones when it closes its phrase ("drawings … are racy,", "the building,
    a masterpiece,"). A judgment whose subject is not found never rides."""
    rides = merge.judgment_rides
    assert rides("seminal", "The Frick collection includes a seminal work by El Greco.",
                 ["The Frick Collection displays works by El Greco."], "Frick Collection")
    assert rides("masterpiece", MASTERPIECE_FR["text"], [COMPLETED["text"]], PLACE)
    assert rides("celebrated", "The celebrated Eiffel Tower was completed in 1889.",
                 ["The Eiffel Tower was completed in 1889."], "Eiffel Tower")
    # The calibration plant: the word qualifies the place itself, so it rides onto a
    # match that paraphrases "building" as "construction".
    assert rides("iconic", "Neither the architect nor the patron lived to see the museum's "
                 "iconic building finished.", ["Both Wright and Guggenheim had passed away "
                 "before the museum's construction was completed."], GUGG_PLACE)
    assert not rides("racy", RACY_FR["text"], [UNDER_12_LP["text"]], NEUE_PLACE)
    assert not rides("racy", "Nothing here says it.", [UNDER_12_LP["text"]], NEUE_PLACE)


def test_the_carve_out_never_lets_an_added_fact_through():
    """Only the listed judgment is carved out: a covered claim that also adds
    a fact is still held, naming the fact's words and not the judgment."""
    unit = _fr_unit()
    adds = {**BELOVED_C148, "text": BELOVED_C148["text"][:-1] + " as his last major work."}
    claims = [_judged(unit, "c01", adds)]
    story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    answer = _answer(
        "new", "", [_claim_verdict("c01", "covered", "b1.c01+b1.c02", judgments=["beloved"])]
    )

    outcome = merge.merge(story, claims, _ziggurat(), _armed_judge([answer], claims))

    assert outcome.held is True
    assert "last, major, work" in outcome.reason
    assert "beloved" not in outcome.reason.split("states: ")[1]


def test_a_contested_claim_keeps_the_new_sources_judgment_on_that_source(tmp_path):
    """A conflict that becomes `contested` appends the new source as before,
    and that source carries its word; nothing contested is narrated."""
    unit = _second_unit()
    claims = [_judged(unit, "c01", ICONIC_1960)]
    story = _story("Finished in 1960", ["c01"])
    existing = _existing()
    answer = _answer("same", "b1", [_claim_verdict(
        "c01", "conflict", "b1.c02", "1960", "1959", judgments=["iconic", "finished"])])

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert _decided(outcome) == [("c01", "contested", "c02", "c02")]
    merged = merge.apply(outcome, existing)
    c02 = merged[0].claims[1]
    assert [c.claim_id for c in merged[0].claims] == ["c01", "c02"]
    assert c02.status == "contested"
    # "finished" is a word of the second source's span; "iconic" is not.
    assert [s.judgments for s in c02.sources] == [[], ["finished"]]


@pytest.mark.parametrize("status", ["superseded", "contested"])
def test_a_same_onto_an_unresolved_claim_records_the_word_and_writes_nothing_resolved(status):
    """Skeptic panel 2026-09-25 (F1), now structural: there is no twin, so a
    `same` onto a superseded or contested claim appends its source, word
    included, to that unresolved claim — never narrated, never a rerun."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", MASTERPIECE_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    old = existing[0].claims[1]
    sources = old.sources
    if status == "contested":
        sources = [
            sources[0].model_copy(update={"stated_value": "1959"}),
            sources[0].model_copy(update={"stated_value": "1960", "as_of": 2024}),
        ]
    patched = old.model_copy(update={
        "status": status, "kind": "belief" if status == "superseded" else old.kind,
        "sources": sources,
    })
    existing[0] = existing[0].model_copy(update={"claims": [existing[0].claims[0], patched]})
    answer = _answer(
        "same", "b1", [_claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])]
    )

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))

    assert _decided(outcome) == [("c01", "same", "c02", "c02")]
    assert outcome.rerun == []
    merged = merge.apply(outcome, existing)
    assert [c.claim_id for c in merged[0].claims] == ["c01", "c02"]
    assert merged[0].claims[1].status == status
    assert merged[0].claims[1].sources[-1].judgments == ["masterpiece"]


def _rerun_cases():
    unit, second = _fr_unit(), _second_unit()
    story = _story("The 1959 building", ["c01"])
    cover_story = _story("A building brought back from a dream", ["c01"], place=GUGG_PLACE)
    return {
        "same, new judgment": (story, [_judged(unit, "c01", MASTERPIECE_FR)], _existing(),
                               _claim_verdict("c01", "same", "b1.c02",
                                              judgments=["masterpiece"])),
        "same, carried": (story, [_judged(unit, "c01", MASTERPIECE_FR)],
                          _with_judged_c02(_existing(), "masterpiece"),
                          _claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])),
        "same, not in span": (story, [_judged(unit, "c01", MASTERPIECE_FR)], _existing(),
                              _claim_verdict("c01", "same", "b1.c02",
                                             judgments=["Guggenheim"])),
        "same, carried inside a longer judgment": (
            story, [_judged(unit, "c01", MASTERPIECE_FR)],
            _with_judged_c02(_existing(), "1959 masterpiece"),
            _claim_verdict("c01", "same", "b1.c02", judgments=["masterpiece"])),
        "same, no judgment": (story, [_judged(unit, "c01", COMPLETED_FR)], _existing(),
                              _claim_verdict("c01", "same", "b1.c02", "1959", "1959")),
        "covered, new judgment": (cover_story, [_judged(unit, "c01", BELOVED_C148)],
                                  _ziggurat(),
                                  _claim_verdict("c01", "covered", "b1.c01+b1.c02",
                                                 judgments=["beloved"])),
        "covered, absorbed": (cover_story, [_judged(unit, "c01", C148)], _ziggurat(),
                              _claim_verdict("c01", "covered", "b1.c01+b1.c02")),
        "contested": (_story("Finished in 1960", ["c01"]),
                      [_judged(second, "c01", ICONIC_1960)], _existing(),
                      _claim_verdict("c01", "conflict", "b1.c02", "1960", "1959",
                                     judgments=["iconic"])),
    }


@pytest.mark.parametrize("case", list(_rerun_cases()))
def test_a_beat_is_rerun_exactly_when_the_merge_changes_its_narration_hash(case):
    """The judge's guard (ADR-0004 plan, amendment c): `rerun` must name
    every beat whose claims_hash `apply` changes and no other — a miss is a
    stale narration P7 refuses, an extra is a paid re-narration for
    nothing. Mutant: the judgment rerun trigger removed."""
    story, claims, existing, verdict = _rerun_cases()[case]
    answer = _answer("same", "b1", [verdict])

    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))
    merged = merge.apply(outcome, existing)

    def hashed(beat):
        return model.claims_hash([c.model_dump() for c in beat.claims])

    changed = [b.beat_id for b, a in zip(existing, merged, strict=True) if hashed(b) != hashed(a)]
    assert outcome.rerun == changed, (case, outcome.rerun, changed)


def test_apply_refuses_an_outcome_kind_it_has_no_rule_for():
    """The catch-all used to write ANY unknown kind as a superseded belief —
    silently unnarrated. It now raises; `adds_judgment` is one such kind."""
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    existing = _existing()
    answer = _answer("same", "b1", [_claim_verdict("c01", "same", "b1.c02", "1959", "1959")])
    outcome = merge.merge(story, claims, existing, _armed_judge([answer], claims))
    bogus = merge.ClaimOutcome.model_construct(
        **{**outcome.claims[0].model_dump(), "outcome": "adds_judgment"}
    )
    broken = outcome.model_copy(update={"claims": [bogus]})

    with pytest.raises(ValueError, match="no rule applies outcome 'adds_judgment'"):
        merge.apply(broken, existing)


def test_a_held_answer_shows_the_reviewer_the_listed_judgments():
    unit = _fr_unit()
    claims = [_judged(unit, "c01", COMPLETED_FR)]
    story = _story("The 1959 building", ["c01"])
    answer = _answer("new", "", [_claim_verdict("c01", "new", judgments=[])])

    outcome = merge.merge(story, claims, _existing(), _armed_judge([answer], claims))

    assert outcome.held is True  # the signature matches c02
    assert outcome.answered[0]["judgments"] == []
