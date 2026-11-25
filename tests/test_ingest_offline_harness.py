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

from scripts.ingest_offline import render_prompt, score_answer
from src.ingest import prompts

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
