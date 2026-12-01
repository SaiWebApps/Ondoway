"""Offline P1 prompt harness (scripts/ingest_offline.py) — pure, $0, no client.

The harness exists so extractor prompt work can iterate without the API. It is only
trustworthy if it renders the pipeline's REAL prompt and grades with the pipeline's REAL
gates, so these tests pin both against src/ingest directly.

Mutation proofs (each must turn a test red):
- render_prompt ignoring the template arg -> test_custom_template_substitutes_source.
- render_prompt building its own text instead of prompts.render_decompose ->
  test_default_template_is_the_production_prompt.
- score_answer keeping a claim whose claim_gates fail -> test_gate_failing_claim_is_dropped.
"""

from __future__ import annotations

import json

from scripts.ingest_offline import (
    load_job_unit,
    render_group_prompt,
    render_prompt,
    score_answer,
    score_group_answer,
)
from src.ingest import decompose, gates, prompts
from src.ingest import unit as unit_mod

UNIT = (
    "The Woolworth Building opened in 1913. Frank Woolworth paid for it in cash, "
    "and for seventeen years it was the tallest building in the world."
)


def test_default_template_is_the_production_prompt():
    assert render_prompt(UNIT) == prompts.render_decompose(UNIT)


def test_custom_template_substitutes_source():
    out = render_prompt(UNIT, template="Tightened rules.\n\nPassage:\n{source}")
    assert out == f"Tightened rules.\n\nPassage:\n{UNIT}"


def test_clean_claim_is_kept():
    answer = json.dumps(
        {
            "claims": [
                {
                    "text": "The Woolworth Building opened to the public in 1913.",
                    "kind": "event",
                    "span": "The Woolworth Building opened in 1913.",
                }
            ]
        }
    )
    result = score_answer(answer, UNIT)
    assert result["readable"] is True
    assert [c["text"] for c in result["kept"]] == [
        "The Woolworth Building opened to the public in 1913."
    ]
    assert result["dropped"] == []


def test_gate_failing_claim_is_dropped():
    answer = json.dumps(
        {
            "claims": [
                {
                    "text": "The Woolworth Building had a gold-leaf lobby ceiling.",
                    "kind": "state",
                    "span": "a gold-leaf lobby ceiling that is nowhere in the passage",
                }
            ]
        }
    )
    result = score_answer(answer, UNIT)
    assert result["readable"] is True
    assert result["kept"] == []
    assert len(result["dropped"]) == 1
    assert result["dropped"][0]["reasons"]


def test_unreadable_answer_is_reported_not_raised():
    result = score_answer("not json at all", UNIT)
    assert result == {"readable": False, "kept": [], "dropped": []}


# ── P2 mode (story-richness plan step 1, 2026-11-30) ─────────────────────────
#
# The P2 harness grades a stand-in's grouping answer with group() ITSELF, driven by a
# MockClient that returns the same answer to the first ask and the re-ask — so refusal,
# second-failure pruning and place resolution are the production code, never a copy.
#
# Mutation proofs (each must turn a test red):
# - render_group_prompt not passing candidate_places -> test_group_render_is_the_production_prompt.
# - render_group_prompt ignoring the template -> test_group_template_fills_every_slot.
# - score_group_answer skipping the re-ask/prune (one scripted answer) ->
#   test_group_score_prunes_a_story_under_its_floor_like_attempt_two.
# - place counts keyed on the raw place, not the resolved one ->
#   test_group_score_resolves_places_and_counts_stories_per_place.

GROUP_POIS = [
    {"name": "Woolworth Building", "name_variations": ["The Woolworth"], "parent_poi": None},
]
_ENRICH = {
    "physical_cues": [], "entities": [], "narrative_function": "establishing",
    "emotional_register": "", "sensory_anchor": False, "inline_foreign_phrases": [],
    "pronunciation": "", "kid_friendly": "unknown", "sub_location": "", "trigger_address": "",
}


def _group_unit() -> unit_mod.Unit:
    return unit_mod.Unit(
        city="new_york", source_id="big-onion-ten-historic-tours", chunk="chunk-01-test",
        text=UNIT, as_of=2002, rights_basis="owned_copy",
    )


def _group_claims(unit: unit_mod.Unit) -> list[decompose.ClaimDraft]:
    spans = ["The Woolworth Building opened in 1913.",
             "Frank Woolworth paid for it in cash",
             "for seventeen years it was the tallest building in the world."]
    texts = ["The Woolworth Building opened in 1913.",
             "Frank Woolworth paid for the Woolworth Building in cash.",
             "The Woolworth Building was the world's tallest building for seventeen years."]
    return [decompose.ClaimDraft(claim_id=f"c0{i}", text=t, kind="event", source=unit.source(s))
            for i, (t, s) in enumerate(zip(texts, spans, strict=True), 1)]


def _story(title, place, ids, beat_type="anecdote"):
    return {"title": title, "place": place, "beat_type": beat_type, "lenses": ["historic_arch"],
            "claim_ids": ids, "enrichment": _ENRICH}


def test_group_render_is_the_production_prompt():
    u = _group_unit()
    claims = _group_claims(u)
    expected = prompts.render_group([(c.claim_id, c.text) for c in claims],
                                    places=gates.candidate_places(GROUP_POIS, u.text))
    assert "Woolworth Building" in expected  # the places block is really there
    assert render_group_prompt(claims, u, GROUP_POIS) == expected


def test_group_template_fills_every_slot():
    u = _group_unit()
    out = render_group_prompt(_group_claims(u), u, GROUP_POIS,
                              template="R:{tie_break}\n{places}C:\n{claims}")
    assert out.startswith(f"R:{prompts.TIE_BREAK}\n")
    assert "- Woolworth Building" in out
    assert "c01: The Woolworth Building opened in 1913." in out
    assert "{" not in out


def test_group_score_resolves_places_and_counts_stories_per_place():
    u = _group_unit()
    answer = json.dumps({"stories": [
        _story("Paid in Cash", "The Woolworth", ["c01", "c02"]),
        _story("Tallest in the World", "Woolworth Building", ["c03"], "sidebar"),
    ]})
    result = score_group_answer(answer, _group_claims(u), u, GROUP_POIS)
    assert result["readable"] is True
    assert [s["place"] for s in result["stories"]] == ["Woolworth Building"] * 2
    assert result["stats"]["stories"] == 2
    assert result["stats"]["told_per_place"] == {"Woolworth Building": 1}
    assert result["stats"]["claims_kept"] == 3
    assert result["dropped_claims"] == []


def test_group_score_prunes_a_story_under_its_floor_like_attempt_two():
    u = _group_unit()
    answer = json.dumps({"stories": [
        _story("Paid in Cash", "Woolworth Building", ["c01", "c02"]),
        _story("Tallest", "Woolworth Building", ["c03"]),  # anecdote needs two claims
    ]})
    result = score_group_answer(answer, _group_claims(u), u, GROUP_POIS)
    assert result["readable"] is True
    assert result["first_ask_problems"]  # attempt 1 was refused, as production would
    assert [s["title"] for s in result["stories"]] == ["Paid in Cash"]
    assert [d["claim_id"] for d in result["dropped_claims"]] == ["c03"]


def test_group_score_reports_an_unreadable_answer():
    u = _group_unit()
    result = score_group_answer("not json", _group_claims(u), u, GROUP_POIS)
    assert result["readable"] is False
    assert result["stories"] == []


def test_load_job_unit_reads_p0_and_p1(tmp_path):
    u = _group_unit()
    claims = _group_claims(u)
    (tmp_path / "P0.json").write_text(json.dumps({"units": [u.model_dump(mode="json")]}))
    (tmp_path / "P1.json").write_text(json.dumps(
        {"claims": {u.key: [c.model_dump(mode="json") for c in claims]}}))
    got_unit, got_claims = load_job_unit(tmp_path, u.key)
    assert got_unit.key == u.key and got_unit.text == UNIT
    assert [c.claim_id for c in got_claims] == ["c01", "c02", "c03"]
