"""Tests for scripts/ingest_match_check.py: the cross-book matching check.

The build step reads a scratch folder a real stories job left behind: the two small books of
tests/test_ingest_write.py, matched and written on the mock client. No network, no spend.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.ingest_job as ingest_job
import scripts.ingest_match_check as check
from tests import test_ingest_write as city_tests

GUGG = "Solomon R. Guggenheim Museum"
MET = "Metropolitan Museum of Art"


@pytest.fixture
def sandbox(tmp_path) -> dict:
    """A scratch folder after two book jobs and the stories job over them. The books
    disagree on the opening, so it waits for a person and neither story tells it."""
    folder = tmp_path / "data" / city_tests.CITY
    city = city_tests.City(tmp_path, store=ingest_job._PrintingStore(folder / "jobs"))
    clash = {**city_tests.OPENING, "relation": "conflict", "values": ["1931", "1932"]}
    job = city.run(groups=[clash], told=[city_tests.A_ALONE, city_tests.B_TEXT], checks=[
        city_tests.PASSING[0],
        (city_tests.B_KEY, city_tests.B_TEXT, city_tests.B_FACTS[1:], 1, []),
    ])
    assert job.status == "committed", job.error
    for job_id in (*city.book_jobs, job.id):
        city.store.write_job_file(city.store.get(job_id), {}, folder)
    (folder / "poi-raw.json").write_text(json.dumps(
        [{"name": city_tests.PLACE, "latitude": 40.78, "longitude": -73.95}]), encoding="utf-8")
    return {"root": tmp_path / "data", "books": tmp_path / "Books", "job": job.id}


def _load(sandbox) -> check.Sandbox:
    return check.load_sandbox(sandbox["root"], city_tests.CITY, sandbox["books"])


# ── What the build step writes for the checker ─────────────────────────────


def test_every_matched_group_shows_both_books_passages_and_what_was_kept(sandbox):
    [item] = check.merge_items(_load(sandbox))
    assert (item["kind"], item["place"], item["kept"]) == ("conflict", city_tests.PLACE, None)
    assert [(t["book"], t["passage"]) for t in item["told"]] == [
        ("book-a", city_tests.A_SPANS[0]), ("book-b", city_tests.B_SPANS[0])]


def _event(kind: str, message: str, **data):
    return SimpleNamespace(kind=kind, message=message, data=data)


def test_a_phase_run_again_on_resume_counts_only_its_last_run():
    """The first attempt died in the story check; the resume ran the check again. Only the
    second run's refusal counts; the first attempt's earlier phases stay."""
    events = [
        _event("info", "cost_estimate"),
        _event("info", "facts_matched"), _event("phase", "MATCH"), _event("phase", "P4"),
        _event("info", "sentence_refused", sentence="first try"),
        _event("error", "the provider went away"),
        _event("info", "cost_estimate"),
        _event("info", "sentence_refused", sentence="second try"),
        _event("phase", "P5"), _event("phase", "P7"),
    ]

    kept = check.final_attempt_events(events)

    assert [d["sentence"] for m, d in kept if m == "sentence_refused"] == ["second try"]
    assert [m for m, _d in kept].count("facts_matched") == 1


def test_a_story_that_is_not_playing_is_a_lost_item_and_written_ones_are_not(sandbox):
    box = _load(sandbox)
    assert check.lost_items(box) == []
    written = box.job.snap.phases["P7"]["written"]
    del written[city_tests.A_KEY]
    box.job.snap.phases["MATCH"]["settled"].append(
        {"event": "story_joined", "key": city_tests.A_KEY, "into": "the-ship-models"})

    [item] = check.lost_items(box)

    assert (item["story_slug"], item["fate"], item["why"]) == (
        "the-heiress", "joined", "joined the-ship-models")
    assert [f["fact"] for f in item["facts"]] == city_tests.A_FACTS
    assert [f["went_to"] for f in item["facts"]] == ["the books disagree", "", ""]


def test_a_place_packet_lists_its_playing_facts_and_neighbours_within_the_radius(sandbox):
    box = _load(sandbox)
    box.pois.append({"name": "Ferry House", "latitude": 40.785, "longitude": -73.95})
    other = json.loads(json.dumps(box.records[0]))
    box.records.append({**other, "poi_name": "Ferry House", "beat_id": "new_york/f/s"})

    packets = {p["place"]: p for p in check.place_packets(box, radius_m=800)}

    here = packets[city_tests.PLACE]
    facts = [f["fact"] for s in here["stories"] for f in s["facts"]]
    assert sorted(facts) == sorted([*city_tests.A_FACTS[1:], *city_tests.B_FACTS[1:]])
    assert [n["place"] for n in here["neighbours"]] == ["Ferry House"]
    assert 400 < here["neighbours"][0]["metres"] < 800


def test_the_word_check_finds_a_fact_told_twice_at_one_place():
    packet = {"place": "P", "neighbours": [], "stories": [{"facts": [
        {"ref": "a#1", "fact": "The museum opened its doors to visitors in 1959."},
        {"ref": "b#1", "fact": "The museum opened its doors to visitors during 1959."},
        {"ref": "b#2", "fact": "A ticket cost fifty cents."},
    ]}]}
    found = check.word_repeats([packet])
    assert [(r["a"], r["b"]) for r in found["same_place"]] == [("a#1", "b#1")]


def test_only_an_item_that_needs_a_person_is_review_work(sandbox):
    held = sandbox["root"] / city_tests.CITY / "held" / f"{sandbox['job']}.jsonl"
    [item] = [json.loads(line) for line in held.read_text().splitlines()]
    with held.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**item, "item_id": "settled",
                             "default": {"applied": "left_out"}}) + "\n")

    assert [(i["id"], i["kind"]) for i in check.review_items(_load(sandbox))] == [
        (item["item_id"], "facts_disagree")]


def test_build_refuses_to_write_book_text_inside_the_repository_outside_data_ingest(sandbox):
    with pytest.raises(SystemExit, match="refusing"):
        check.build(_load(sandbox), check.REPO_ROOT / "scripts" / "match-out")


def test_build_writes_one_file_per_check_and_the_test_size(sandbox, tmp_path):
    out = tmp_path / "out"
    check.build(_load(sandbox), out)

    for name in ("merges", "lost", "places", "review", "word-repeats", "facts"):
        assert (out / f"{name}.json").is_file(), name
    facts = json.loads((out / "facts.json").read_text())
    assert facts["test_words"] == sum(len(text.split()) for _y, text in city_tests.BOOKS.values())
    assert facts["stories_produced"] == 2
    assert facts["books"] == ["book-a", "book-b"]


# ── What the tally reports ──────────────────────────────────────────────────


def _write(out: Path, name: str, data) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def _merges(n: int) -> list[dict]:
    return [{"id": f"m{i}", "kind": "same", "place": GUGG} for i in range(n)]


def test_the_owner_sees_every_wrong_or_unsure_merge_plus_five_random_fine_ones(tmp_path):
    items = _merges(30)
    labels = {f"m{i}": {"verdict": "fine", "why": ""} for i in range(30)}
    labels["m3"] = {"verdict": "wrong", "why": "different years"}
    labels["m7"] = {"verdict": "unsure", "why": ""}

    shown = check.owner_merge_list(items, labels, seed=1)

    ids = [i["id"] for i in shown]
    assert ids[:2] == ["m3", "m7"] and len(ids) == 7
    assert ids == [i["id"] for i in check.owner_merge_list(items, labels, seed=1)]


def test_the_owner_merge_list_never_runs_past_twenty(tmp_path):
    items = _merges(40)
    labels = {f"m{i}": {"verdict": "wrong", "why": ""} for i in range(40)}

    assert len(check.owner_merge_list(items, labels, seed=1)) == 20


def test_the_merge_bar_waits_for_the_owner_and_fails_on_any_wrong_merge_they_confirm():
    items = _merges(3)
    labels = {"m0": {"verdict": "fine"}, "m1": {"verdict": "wrong"}, "m2": {"verdict": "fine"}}

    assert check.merge_bar(items, labels, None).status == "waiting"
    assert check.merge_bar(items, labels, {"m1": "right", "m0": "right"}).status == "pass"
    assert check.merge_bar(items, labels, {"m1": "wrong"}).status == "fail"
    assert check.merge_bar(items, None, None).status == "not checked"


def test_the_lost_story_list_is_the_most_interesting_first_and_flags_a_lost_detail():
    items = [{"id": f"s{i}"} for i in range(15)]
    labels = {f"s{i}": {"interest": 1 + i % 5, "detail_lost": False} for i in range(15)}
    labels["s0"] = {"interest": 5, "detail_lost": True, "what": "the quote"}

    shown = check.owner_lost_list(items, labels)

    assert len(shown) == 10 and shown[0]["id"] == "s0"
    assert all(labels[s["id"]]["interest"] >= labels[shown[-1]["id"]]["interest"] for s in shown)
    bar = check.lost_bar(items, labels, None)
    assert bar.status == "waiting" and "1" in bar.detail
    assert check.lost_bar(items, labels, {"s0": "fine"}).status == "pass"
    assert check.lost_bar(items, labels, {"s0": "lost"}).status == "fail"


def test_a_few_repeats_at_one_place_pass_and_each_pair_counts_once():
    places = [{"place": GUGG, "stories": [{"facts": [{"ref": "g/a#c01"}, {"ref": "g/b#c01"}]}]},
              {"place": MET, "stories": [{"facts": [{"ref": "m/a#c01"}]}]}]
    nearby = {GUGG: [{"a": "g/a#c01", "b": "m/a#c01"}], MET: [{"a": "m/a#c01", "b": "g/a#c01"}]}
    assert check.repeat_bar(places, nearby).status == "pass"
    assert "nearby=1" in check.repeat_bar(places, nearby).detail

    facts = [{"ref": f"g/{i}#c01"} for i in range(7)]
    one_place = [{"place": GUGG, "stories": [{"facts": facts}]}]
    for pairs, status in ((check.SAME_PLACE_REPEATS_MAX, "pass"),
                          (check.SAME_PLACE_REPEATS_MAX + 1, "fail")):
        same = {GUGG: [{"a": "g/0#c01", "b": f"g/{i}#c01"} for i in range(1, pairs + 1)]}
        assert check.repeat_bar(one_place, same).status == status

    many = {GUGG: [{"a": "g/a#c01", "b": f"m/{i}#c01"} for i in range(3)]}
    assert check.repeat_bar(places, many).status == "fail"
    assert check.repeat_bar(places, None).status == "not checked"


def test_the_review_load_is_projected_to_the_full_run_by_book_size():
    items = [{"id": f"r{i}"} for i in range(10)]
    labels = {f"r{i}": {"needless": i < 3} for i in range(10)}

    ok = check.review_bar(items, labels, test_words=10_000, full_words=50_000)
    assert ok.status == "pass" and "projected=50" in ok.detail

    too_many = check.review_bar(items, labels, test_words=10_000, full_words=150_000)
    assert too_many.status == "fail"

    needless = {f"r{i}": {"needless": i < 6} for i in range(10)}
    assert check.review_bar(items, needless, test_words=10_000, full_words=50_000).status == "fail"


def test_the_whole_test_passes_only_when_every_bar_passes(tmp_path):
    bars = [check.Bar("a", "pass", ""), check.Bar("b", "waiting", "")]
    assert check.overall(bars) == "waiting"
    assert check.overall([check.Bar("a", "pass", ""), check.Bar("b", "fail", "")]) == "fail"
    assert check.overall([check.Bar("a", "pass", "")]) == "pass"
