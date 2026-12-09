"""Tests for scripts/ingest_match_check.py — the cross-book matching check.

Every test builds a small scratch folder by hand: two book chapters, a place list with
coordinates, the engine's fact list, and one finished job's phase files, events and review
queue, shaped the way the engine leaves them on disk. No model, no network, no spend.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.ingest_job as ingest_job
import scripts.ingest_match_check as check
from src.ingest import model

CITY = "new_york"
LP = "lonely-planet-new-york-city"
FROMMERS = "frommers-nyc-2024"
LP_CHUNK = "chunk-07-upper-east-side"
FR_CHUNK = "chunk-05-ch05-uptown"

LP_TEXT = (
    "Frank Lloyd Wright designed the Guggenheim, a spiral of white concrete. "
    "The museum opened in 1959, six months after Wright died. "
    "The Met holds more than two million works of art."
)
FR_TEXT = (
    "Wright's spiral museum finally opened its doors in 1959. "
    "Wright, the architect, designed the whole building as one ramp. "
    "A ticket cost fifty cents on opening day."
)

GUGG = "Solomon R. Guggenheim Museum"
MET = "Metropolitan Museum of Art"
FRICK = "Frick Collection"
POIS = [
    {"name": GUGG, "latitude": 40.7830, "longitude": -73.9590},
    {"name": MET, "name_variations": ["The Met"], "latitude": 40.7794, "longitude": -73.9632},
    {"name": FRICK, "latitude": 40.7712, "longitude": -73.9673},
]


def _source(book: str, chunk: str, text: str, span: str) -> dict:
    start = text.index(span)
    byte_span, sha = model.span_pointer(text, start, start + len(span))
    return {"source_id": book, "chunk": chunk, "byte_span": list(byte_span), "sha256": sha,
            "as_of": 2023, "rights_basis": "owned_copy", "stated_value": None, "judgments": []}


def _lp(span: str) -> dict:
    return _source(LP, LP_CHUNK, LP_TEXT, span)


def _fr(span: str) -> dict:
    return _source(FROMMERS, FR_CHUNK, FR_TEXT, span)


def _claim(claim_id: str, text: str, sources: list[dict], status: str = "resolved") -> dict:
    return {"claim_id": claim_id, "text": text, "kind": "event", "status": status,
            "sources": sources}


def _record(beat_id: str, place: str, title: str, claims: list[dict], held: bool = False):
    return {"beat_id": beat_id, "poi_name": place, "story_slug": beat_id.rsplit("/", 1)[-1],
            "title": title, "beat_type": "anecdote", "claims": claims,
            "narration": {"text": f"{title}."}, "review": {"held": held, "reason": None}}


ORIGINS = "new_york/solomon-r-guggenheim-museum/origins"
RAMP = "new_york/solomon-r-guggenheim-museum/ramp"
MET_ID = "new_york/metropolitan-museum-of-art/fr-met"
FRICK_ID = "new_york/frick-collection/held-one"


def _judged(claim_id: str, text: str, span: str) -> dict:
    return {"draft": {"claim_id": claim_id, "text": text, "kind": "event",
                      "source": {**_fr(span), "span": span}},
            "verdict": {"judge_model": "j", "entailed": True, "bound_to": "x"},
            "judgments": []}


@pytest.fixture
def sandbox(tmp_path) -> dict:
    """A scratch folder after a Lonely Planet job and then a Frommer's job."""
    books = tmp_path / "Books" / CITY
    for book, chunk, text in ((LP, LP_CHUNK, LP_TEXT), (FROMMERS, FR_CHUNK, FR_TEXT)):
        (books / book).mkdir(parents=True)
        (books / book / f"{chunk}.txt").write_text(text, encoding="utf-8")
        (books / book / "manifest.json").write_text(
            json.dumps({"chunks": [{"filename": f"{chunk}.txt"}]}), encoding="utf-8")
    root = tmp_path / "data-ingest"
    city_dir = root / CITY
    city_dir.mkdir(parents=True)
    (city_dir / "poi-raw.json").write_text(json.dumps(POIS), encoding="utf-8")
    records = [
        _record(ORIGINS, GUGG, "How the museum came to be", [
            _claim("c01", "Frank Lloyd Wright designed the Guggenheim.",
                   [_lp("Frank Lloyd Wright designed the Guggenheim")]),
            _claim("c02", "The Guggenheim opened in 1959.",
                   [_lp("The museum opened in 1959"), _fr("finally opened its doors in 1959")]),
            _claim("c03", "Wright died before the opening.", [_lp("six months after Wright died")],
                   status="superseded"),
        ]),
        _record(RAMP, GUGG, "The ramp", [
            _claim("c01", "The Guggenheim's doors opened in 1959.",
                   [_lp("The museum opened in 1959")]),
        ]),
        _record(MET_ID, MET, "The Met's collection", [
            _claim("c01", "The Met holds over two million works.",
                   [_lp("The Met holds more than two million works of art")]),
        ]),
        _record(FRICK_ID, FRICK, "Held at the Frick", [
            _claim("c01", "A ticket cost fifty cents.", [_fr("A ticket cost fifty cents")]),
        ], held=True),
    ]
    (city_dir / "beats.json").write_text("[]", encoding="utf-8")
    (city_dir / "claims.json").write_text(json.dumps(
        [{"row_id": None, "row_hash": None, "record": r} for r in records]), encoding="utf-8")

    store = ingest_job._PrintingStore(city_dir / "jobs")
    job = store.create(city=CITY, source={"kind": "book", "chunk_dir": str(books / FROMMERS),
                                          "chunks": [FR_CHUNK]},
                       as_of=2024, rights_basis="owned_copy")
    (store.job_dir(job.id)).mkdir(parents=True)
    (store.job_dir(job.id) / "job.json").write_text(json.dumps({
        "id": job.id, "city": CITY, "as_of": 2024, "rights_basis": "owned_copy",
        "source": {"kind": "book", "chunk_dir": str(books / FROMMERS), "chunks": [FR_CHUNK]},
        "created_at": None,
    }), encoding="utf-8")
    stories = [
        {"story_slug": "fr-gugg", "place": GUGG, "title": "Opening day", "beat_type": "anecdote"},
        {"story_slug": "fr-met", "place": MET, "title": "The Met's collection",
         "beat_type": "anecdote"},
        {"story_slug": "fr-ticket", "place": GUGG, "title": "Fifty cents",
         "beat_type": "anecdote"},
    ]
    judged = {
        "fr-gugg": [
            _judged("c01", "Wright's museum opened in 1959.", "finally opened its doors in 1959"),
            _judged("c02", "Wright designed the building as one ramp.",
                    "designed the whole building as one ramp"),
        ],
        "fr-met": [],
        "fr-ticket": [_judged("c01", "A ticket cost fifty cents.", "A ticket cost fifty cents")],
    }
    store.set_phase(job.id, "P3", {"stories": {"u1": stories}, "judged": {"u1": judged}})
    store.set_phase(job.id, "P6", {"new": [MET_ID]})
    store.set_phase(job.id, "P7", {"beats_path": str(city_dir / "beats.json"), "written": 1})
    for message, data in (
        ("merge_folded", {"story_slug": "fr-gugg", "claim_id": "c01",
                          "text": "Wright's museum opened in 1959.",
                          "span": "finally opened its doors in 1959", "outcome": "same",
                          "existing_beat_id": ORIGINS, "existing_claim_id": "c02",
                          "existing_text": "The Guggenheim opened in 1959."}),
        ("merge_covered", {"story_slug": "fr-gugg", "claim_id": "c02",
                           "text": "Wright designed the building as one ramp.",
                           "span": "designed the whole building as one ramp",
                           "covered_by": [{"beat_id": ORIGINS, "claim_id": "c01",
                                           "text": "Frank Lloyd Wright designed the Guggenheim."}
                                          ]}),
        ("merge_absorbed", {"story_slug": "fr-gugg", "place": GUGG}),
        ("beat_held", {"story_slug": "fr-ticket", "phase": "P4", "reason": "lift: copied"}),
    ):
        store.append_event(job.id, "info", message, data=data)
    held_dir = city_dir / "held"
    held_dir.mkdir()
    (held_dir / f"{job.id}.jsonl").write_text(json.dumps({
        "item_id": "item-1", "job_id": job.id, "city": CITY, "kind": "new_place",
        "story_slug": "held-one", "place": FRICK, "reason": "a place not on the list",
        "shown": {"claims": ["A ticket cost fifty cents."], "narration": "Fifty cents."},
        "held_back": {"claims": 1},
    }) + "\n", encoding="utf-8")
    return {"root": root, "books": tmp_path / "Books", "job": job.id}


def _load(sandbox) -> check.Sandbox:
    return check.load_sandbox(sandbox["root"], CITY, sandbox["books"])


# ── What the build step writes for the checker ─────────────────────────────


def test_every_fold_and_every_covered_claim_is_a_merge_item_with_both_books_passages(sandbox):
    items = {i["kind"]: i for i in check.merge_items(_load(sandbox))}

    same = items["same"]
    assert same["place"] == GUGG
    assert same["new"] == {"book": FROMMERS, "fact": "Wright's museum opened in 1959.",
                           "passage": "finally opened its doors in 1959"}
    assert same["existing"] == [{"book": LP, "fact": "The Guggenheim opened in 1959.",
                                 "passages": ["The museum opened in 1959"]}]

    covered = items["covered"]
    assert covered["new"]["fact"] == "Wright designed the building as one ramp."
    assert covered["existing"] == [{"book": LP, "fact": "Frank Lloyd Wright designed the "
                                    "Guggenheim.",
                                    "passages": ["Frank Lloyd Wright designed the Guggenheim"]}]
    assert len({i["id"] for i in check.merge_items(_load(sandbox))}) == 2


def _event(kind: str, message: str, **data):
    return SimpleNamespace(kind=kind, message=message, data=data)


def test_a_phase_run_again_on_resume_counts_only_its_last_run():
    """The first attempt's merge ran and its save was refused; the resume ran the merge
    again. Only the second run's fold counts; the first attempt's earlier phases stay."""
    events = [
        _event("info", "cost_estimate"),
        *(_event("phase", p) for p in ("P0", "P1", "P2", "P3")),
        _event("info", "beat_held", phase="P4"),
        _event("phase", "P4"), _event("phase", "P5"),
        _event("info", "merge_folded", claim_id="first-try"),
        _event("phase", "P6"),
        _event("error", "the validator refused the file"),
        _event("info", "cost_estimate"),
        _event("info", "merge_folded", claim_id="second-try"),
        _event("phase", "P6"), _event("phase", "P7"),
    ]

    kept = check.final_attempt_events(events)

    folds = [data["claim_id"] for message, data in kept if message == "merge_folded"]
    assert folds == ["second-try"]
    assert ("beat_held", {"phase": "P4"}) in kept


def test_every_story_that_is_not_playing_is_a_lost_item_and_written_ones_are_not(sandbox):
    items = {i["story_slug"]: i for i in check.lost_items(_load(sandbox))}

    assert set(items) == {"fr-gugg", "fr-ticket"}
    gugg = items["fr-gugg"]
    assert gugg["fate"] == "folded" and gugg["book"] == FROMMERS and gugg["place"] == GUGG
    assert [c["fact"] for c in gugg["facts"]] == [
        "Wright's museum opened in 1959.", "Wright designed the building as one ramp."]
    assert gugg["facts"][0]["passage"] == "finally opened its doors in 1959"
    assert gugg["facts"][0]["went_to"] == ["The Guggenheim opened in 1959."]
    assert gugg["facts"][1]["went_to"] == ["Frank Lloyd Wright designed the Guggenheim."]
    assert items["fr-ticket"]["fate"] == "left_out" and items["fr-ticket"]["why"] == "lift: copied"


def test_a_place_packet_lists_its_playing_facts_and_neighbours_within_the_radius(sandbox):
    packets = {p["place"]: p for p in check.place_packets(_load(sandbox), radius_m=800)}

    assert set(packets) == {GUGG, MET}  # the Frick's only story is held: nothing plays there
    gugg = packets[GUGG]
    facts = [f["fact"] for s in gugg["stories"] for f in s["facts"]]
    assert "Wright died before the opening." not in facts  # superseded: never told
    assert f"{ORIGINS}#c02" in [f["ref"] for s in gugg["stories"] for f in s["facts"]]
    assert [n["place"] for n in gugg["neighbours"]] == [MET]
    assert 400 < gugg["neighbours"][0]["metres"] < 800


def test_the_word_check_counts_same_place_repeats_the_way_the_engine_matches_facts(sandbox):
    found = check.word_repeats(check.place_packets(_load(sandbox), radius_m=800))

    pairs = {frozenset((r["a"], r["b"])) for r in found["same_place"]}
    assert frozenset((f"{ORIGINS}#c02", f"{RAMP}#c01")) in pairs
    assert found["nearby"] == []


def test_every_queued_item_is_a_review_item(sandbox):
    items = check.review_items(_load(sandbox))

    assert [(i["kind"], i["place"], i["facts"]) for i in items] == [
        ("new_place", FRICK, ["A ticket cost fifty cents."])]


def test_a_settled_item_is_not_in_the_review_pile(sandbox):
    """A story the job already settled (here left out) is counted as a lost story,
    not as review work."""
    held = sandbox["root"] / CITY / "held" / f"{sandbox['job']}.jsonl"
    with held.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "item_id": "item-2", "job_id": sandbox["job"], "city": CITY,
            "kind": "narration_held", "story_slug": "fr-ticket", "place": GUGG,
            "reason": "lift: copied", "shown": {"claims": ["A ticket cost fifty cents."]},
            "held_back": {"claims": 1}, "default": {"applied": "left_out"},
        }) + "\n")

    assert [i["id"] for i in check.review_items(_load(sandbox))] == ["item-1"]


def test_build_refuses_to_write_book_text_inside_the_repository_outside_data_ingest(sandbox):
    with pytest.raises(SystemExit, match="refusing"):
        check.build(_load(sandbox), check.REPO_ROOT / "scripts" / "match-out")


def test_build_writes_one_file_per_check_and_the_test_size(sandbox, tmp_path):
    out = tmp_path / "out"
    check.build(_load(sandbox), out)

    for name in ("merges", "lost", "places", "review", "word-repeats", "facts"):
        assert (out / f"{name}.json").is_file(), name
    facts = json.loads((out / "facts.json").read_text())
    assert facts["test_words"] == len(FR_TEXT.split())
    assert facts["stories_produced"] == 3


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


def test_repeats_fail_on_one_same_place_pair_or_more_than_two_nearby_and_count_each_pair_once():
    places = [{"place": GUGG, "stories": [{"facts": [{"ref": "g/a#c01"}, {"ref": "g/b#c01"}]}]},
              {"place": MET, "stories": [{"facts": [{"ref": "m/a#c01"}]}]}]
    nearby = {GUGG: [{"a": "g/a#c01", "b": "m/a#c01"}], MET: [{"a": "m/a#c01", "b": "g/a#c01"}]}
    assert check.repeat_bar(places, nearby).status == "pass"
    assert "nearby=1" in check.repeat_bar(places, nearby).detail

    same = {GUGG: [{"a": "g/a#c01", "b": "g/b#c01"}]}
    assert check.repeat_bar(places, same).status == "fail"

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
