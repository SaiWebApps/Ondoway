"""The story-richness test tool (scripts/ingest_richness.py) — pure, $0, no client.

It measures whether the pipeline's narration at a place can stand beside narration written
straight from the book passage (Docs/ingestion/2026-11-30-story-richness-plan.md). It is only
trustworthy if the pipeline side uses the REAL narrate prompt over the REAL P4 claim lines,
the book side differs from it ONLY in its source, and the blind key really decides the tally.

Mutation proofs (each must turn a test red):
- pipeline_prompt building its own claim lines instead of narrate.resolved_claim_texts ->
  test_pipeline_prompt_is_the_production_narrate_prompt.
- book_prompt keeping "using only the claims below" ->
  test_book_prompt_swaps_the_source_and_keeps_every_voice_rule.
- pick_story ignoring the windows (first story at the place) ->
  test_pick_story_takes_the_told_story_with_most_claims_in_the_windows.
- tally reading the label letter instead of the key ->
  test_tally_maps_blind_letters_through_the_key.
- pair_packet not shuffling with the seed -> test_pair_packet_is_blind_and_reproducible.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import ingest_richness as rich
from src.ingest import narrate, prompts
from src.ingest.decompose import ClaimDraft
from src.ingest.judge_claims import JudgedClaim
from src.ingest.model import Verdict
from src.ingest.unit import Unit

TEXT = (
    "Bowling Green opened in 1733. In 1776 a crowd pulled down the king's statue here. "
    "Its lead was supposedly melted into musket balls. Across the street stands the "
    "Custom House, finished in 1907. Customs duties once paid for the whole government."
)


def _unit() -> Unit:
    return Unit(city="new_york", source_id="big-onion-ten-historic-tours",
                chunk="chunk-01-test", text=TEXT, as_of=2002, rights_basis="owned_copy")


def _judged(unit: Unit, cid: str, span: str, text: str) -> JudgedClaim:
    return JudgedClaim(
        draft=ClaimDraft(claim_id=cid, text=text, kind="event", source=unit.source(span)),
        verdict=Verdict(judge_model="m", entailed=True, bound_to="x" * 64),
        judgments=("celebrated",) if cid == "c02" else (),
    )


def _job(tmp_path: Path) -> tuple[Path, Unit, dict]:
    u = _unit()
    claims = {
        "opened": [_judged(u, "c01", "Bowling Green opened in 1733.",
                           "Bowling Green opened in 1733."),
                   _judged(u, "c02", "In 1776 a crowd pulled down the king's statue here.",
                           "A crowd pulled down the statue of the king at Bowling Green in 1776.")],
        "lead": [_judged(u, "c03", "Its lead was supposedly melted into musket balls.",
                         "The statue's lead was supposedly melted into musket balls.")],
        "customs": [_judged(u, "c04", "Customs duties once paid for the whole government.",
                            "Customs duties once paid for the whole federal government."),
                    _judged(u, "c05", "Custom House, finished in 1907.",
                            "The Custom House was finished in 1907.")],
    }
    stories = [
        {"title": "A Green and a King", "story_slug": "opened", "place": "Bowling Green",
         "beat_type": "anecdote", "claim_ids": ["c01", "c02"]},
        {"title": "Musket Balls", "story_slug": "lead", "place": "Bowling Green",
         "beat_type": "sidebar", "claim_ids": ["c03"]},
        {"title": "Paying for a Country", "story_slug": "customs", "place": "Custom House",
         "beat_type": "anecdote", "claim_ids": ["c04", "c05"]},
    ]
    job = tmp_path / "job"
    job.mkdir()
    (job / "P0.json").write_text(json.dumps({"units": [u.model_dump(mode="json")]}))
    (job / "P3.json").write_text(json.dumps({
        "stories": {u.key: stories},
        "judged": {u.key: {k: [j.model_dump(mode="json") for j in v] for k, v in claims.items()}},
        "reasked_units": [],
    }))
    stop = {"stop": "t-01", "book": "t", "unit_key": u.key, "place": "Bowling Green",
            "windows": [[0, 160]]}
    return job, u, stop


def test_pipeline_prompt_is_the_production_narrate_prompt(tmp_path):
    job, _u, stop = _job(tmp_path)
    story, judged = rich.pick_story(rich.load_job(job), stop)
    expected = prompts.render_narrate(story["place"], story["title"],
                                      narrate.resolved_claim_texts(judged))
    assert "(Also called: celebrated)" in expected  # P4's judgment lines are really there
    assert rich.pipeline_prompt(story, judged) == expected


def test_pick_story_takes_the_told_story_with_most_claims_in_the_windows(tmp_path):
    job, _u, stop = _job(tmp_path)
    story, judged = rich.pick_story(rich.load_job(job), stop)
    assert story["title"] == "A Green and a King"
    assert [j.draft.claim_id for j in judged] == ["c01", "c02"]
    # Windows decide between two told stories at one place, not story order.
    loaded = rich.load_job(job)
    for s in loaded.stories[stop["unit_key"]]:
        s["place"] = "Bowling Green"
    late = {**stop, "windows": [[160, len(TEXT.encode())]]}
    assert rich.pick_story(loaded, late)[0]["title"] == "Paying for a Country"


def test_pick_story_refuses_a_place_with_no_story(tmp_path):
    job, _u, stop = _job(tmp_path)
    with pytest.raises(LookupError, match="Trinity Church"):
        rich.pick_story(rich.load_job(job), {**stop, "place": "Trinity Church"})


def test_passage_cuts_whole_sentences_from_the_windows():
    raw = TEXT.encode()
    out = rich.passage(raw, [[0, 40], [140, len(raw)]])
    assert out.endswith("paid for the whole government.")
    assert out.startswith("Bowling Green opened in 1733.")
    assert "\n\n[...]\n\n" in out
    assert "Custom House" not in out.split("[...]")[0]


def test_book_prompt_swaps_the_source_and_keeps_every_voice_rule():
    out = rich.book_prompt("Bowling Green", "The King Loses His Head", "A passage.")
    claims_side = prompts.render_narrate("Bowling Green", "The King Loses His Head", ["x"])
    assert "using only the claims below" not in out
    assert "using only what the book passage below says about Bowling Green" in out
    assert out.endswith("Book passage:\nA passage.")
    # Every voice rule the pipeline side gets, other than the source rule, is unchanged.
    for line in claims_side.splitlines():
        if line.startswith("- ") and "claims say" not in line and line != "- x":
            assert line in out, line


def test_pair_packet_is_blind_and_reproducible():
    sides = {"pipeline": {"t-01": "P1", "t-02": "P2", "t-03": "P3", "t-04": "P4"},
             "book": {"t-01": "B1", "t-02": "B2", "t-03": "B3", "t-04": "B4"}}
    places = {s: f"place {s}" for s in sides["book"]}
    packet, key = rich.pair_packet(sides, places, seed=7)
    again, key2 = rich.pair_packet(sides, places, seed=7)
    assert (packet, key) == (again, key2)
    assert all(set(item["versions"]) == {"X", "Y"} for item in packet)
    assert "pipeline" not in json.dumps(packet) and "book" not in json.dumps(packet)
    assert {tuple(k.values()) for k in key.values()} == {("pipeline", "book"),
                                                         ("book", "pipeline")}
    # Each side holds slot X at exactly half the stops, whatever the seed.
    for seed in range(20):
        _p, k = rich.pair_packet(sides, places, seed=seed)
        assert sum(v["X"] == "pipeline" for v in k.values()) == 2, seed
    for item in packet:
        for letter, text in item["versions"].items():
            assert sides[key[item["stop"]][letter]][item["stop"]] == text


def test_tally_maps_blind_letters_through_the_key():
    key = {"t-01": {"X": "book", "Y": "pipeline"}, "t-02": {"X": "pipeline", "Y": "book"}}
    rulings = {
        "opus": [{"stop": "t-01", "prefer": "X"}, {"stop": "t-02", "prefer": "X"}],
        "sonnet": [{"stop": "t-01", "prefer": "Y"}, {"stop": "t-02", "prefer": "tie"}],
    }
    out = rich.tally(key, rulings)
    assert out["votes"] == {"book": 1, "pipeline": 2, "tie": 1}
    assert out["per_stop"] == {"t-01": ["book", "pipeline"], "t-02": ["pipeline", "tie"]}
    assert out["majority"] == {"t-01": "split", "t-02": "split"}


def test_the_frozen_stop_list_names_twenty_places_and_no_book_text():
    stops = json.loads(rich.STOPS_PATH.read_text())
    assert len(stops) == 20
    assert {s["book"] for s in stops} == {"moon", "bigonion"}
    for s in stops:
        assert set(s) == {"stop", "book", "unit_key", "place", "windows"}
        assert all(isinstance(a, int) and isinstance(b, int) and a < b for a, b in s["windows"])


def test_build_gives_both_sides_the_picked_story_title_and_keeps_each_books_picks(tmp_path):
    """Step-1 judge (2026-11-30): the book side had round 1's title while the pipeline side
    had the picked story's, on 5 of 10 Big Onion stops; and a second book's build overwrote
    the first's picks file. [undo: pass stop["title"] to book_prompt -> RED; write one
    picked.json -> RED]"""
    job, _u, stop = _job(tmp_path)
    loaded = rich.load_job(job)
    out = tmp_path / "out"
    other = {**stop, "stop": "s-01", "book": "s", "place": "Custom House", "windows": [[0, 260]]}
    rich.build(loaded, [stop, other], "t", out)
    rich.build(loaded, [stop, other], "s", out)
    assert 'for the story "A Green and a King"' in (out / "pipeline" / "t-01.txt").read_text()
    assert 'for the story "A Green and a King"' in (out / "book" / "t-01.txt").read_text()
    picks_t = json.loads((out / "picked_t.json").read_text())
    assert picks_t["t-01"]["story"] == "A Green and a King"
    picks_s = json.loads((out / "picked_s.json").read_text())
    assert picks_s["s-01"]["story"] == "Paying for a Country"


def test_a_length_matched_book_prompt_asks_for_the_pipeline_length(tmp_path):
    job, _u, stop = _job(tmp_path)
    out = tmp_path / "out"
    rich.build(rich.load_job(job), [stop], "t", out, match_words={"t-01": "one two three four"})
    matched = (out / "book_matched" / "t-01.txt").read_text()
    assert "no headings, no lists. Use about 4 words." in matched
    assert not (out / "book").exists()  # the unmatched control is never overwritten
    plain = rich.book_prompt("Bowling Green", "A Green and a King", "x")
    assert matched.replace(" Use about 4 words.", "").endswith("Book passage:\n" + rich.passage(
        TEXT.encode(), stop["windows"]))
    assert "Use about" not in plain


def test_mean_words_reports_length_per_book():
    assert rich.mean_words({"moon-01": "a b", "moon-02": "a b c d", "bigonion-01": "a"}) == {
        "bigonion": 1, "moon": 3}
