"""The book engine writes stories in the format every other tool reads.

Each engine story lands in `data/<city>/beats.json` as an ordinary story that
main's story checker accepts unchanged; the engine's full record (facts,
sources, verdicts) goes in `claims.json` beside it. Existing stories are never
touched, a held story never reaches `beats.json`, and a story edited by hand
is never rewritten. Hermetic: real book chunks, a temporary data tree, no
model and no database.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.beat_builder import hash_body
from scripts.extract_validators import source_grounding_gate
from src.ingest import city_files, model

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = REPO_ROOT / "fixtures" / "ingestion" / "guggenheim-example.json"
VALIDATOR = REPO_ROOT / "scripts" / "validate_beats.py"

#: The keys every story already in data/new_york/beats.json carries.
STORY_KEYS = {
    "beat_id", "poi_name", "lens", "script_body", "physical_cues", "key_claims",
    "source_passage", "source_attribution", "entities", "sensory_anchor",
    "narrative_function", "beat_type", "emotional_register", "subject_tag",
    "sub_location", "trigger_address", "beat_length_class", "inline_foreign_phrases",
    "pronunciation", "duration_sec", "kid_friendly", "topic_slug", "_meta", "city_name",
    "book_slug", "source_chunk_slug", "fact_check", "script_body_hash",
}


@pytest.fixture
def city(tmp_path: Path) -> tuple[Path, Path]:
    """`data/new_york` in a temporary tree whose `Books/new_york` is the
    repo's own, so the story checker grounds every passage for real."""
    (tmp_path / "Books").mkdir()
    (tmp_path / "Books" / "new_york").symlink_to(REPO_ROOT / "Books" / "new_york")
    city_dir = tmp_path / "data" / "new_york"
    city_dir.mkdir(parents=True)
    return city_dir, tmp_path / "Books" / "new_york"


def _records() -> list[dict]:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _log() -> dict:
    return {"city": "new_york", "books_processed": []}


def _rows(city_dir: Path) -> list[dict]:
    return json.loads((city_dir / "beats.json").read_text(encoding="utf-8"))


def test_an_engine_story_is_written_as_an_ordinary_story_the_checker_accepts(city):
    city_dir, books = city
    records = _records()
    city_files.commit(city_dir, records, _log(), books)

    rows = _rows(city_dir)
    assert len(rows) == len(records)
    for row, record in zip(rows, records, strict=True):
        assert set(row) >= STORY_KEYS, STORY_KEYS - set(row)
        assert row["script_body"] == record["narration"]["text"]
        assert row["key_claims"] == [
            c["text"] for c in record["claims"] if c["status"] == "resolved"
        ]
        assert row["lens"] == record["lenses"][0]
        assert row["fact_check"]["status"] == "unverified"
        chunk = books / row["book_slug"] / f"{row['source_chunk_slug']}.txt"
        _total, ungrounded = source_grounding_gate(
            row["source_passage"], chunk.read_text(encoding="utf-8")
        )
        assert row["source_passage"] and not ungrounded, ungrounded
    checked = subprocess.run(
        [sys.executable, str(VALIDATOR), str(city_dir / "beats.json")],
        capture_output=True, text=True, check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_the_engines_full_record_is_kept_beside_the_story_file(city):
    city_dir, books = city
    records = _records()
    city_files.commit(city_dir, records, _log(), books)

    stories = city_files.load(city_dir)
    assert stories.engine_records == records
    assert stories.owned_row_ids == {row["beat_id"] for row in _rows(city_dir)}
    for record in stories.engine_records:
        model.Beat.model_validate(record)


def test_stories_already_in_the_file_are_left_exactly_as_they_were(city):
    city_dir, books = city
    existing = json.loads((REPO_ROOT / "data" / "new_york" / "beats.json").read_text())[:3]
    (city_dir / "beats.json").write_text(json.dumps(existing), encoding="utf-8")

    city_files.commit(city_dir, _records(), _log(), books)
    city_files.commit(city_dir, _records()[:2], _log(), books)

    rows = _rows(city_dir)
    assert rows[: len(existing)] == existing
    assert len(rows) == len(existing) + 2


def test_a_held_story_never_reaches_the_story_file(city):
    city_dir, books = city
    records = _records()
    records[0]["review"] = {"held": True, "reason": "new_poi: Guggenheim Museum"}
    city_files.commit(city_dir, records, _log(), books)

    row_ids = {row["topic_slug"] for row in _rows(city_dir)}
    assert "finding_the_museum" not in row_ids
    assert records[0] in city_files.load(city_dir).engine_records


def test_a_story_edited_by_hand_is_never_rewritten(city):
    city_dir, books = city
    city_files.commit(city_dir, _records(), _log(), books)
    rows = _rows(city_dir)
    edited = copy.deepcopy(rows)
    edited[0]["script_body"] = "A sentence an editor wrote."
    edited[0]["script_body_hash"] = hash_body(edited[0]["script_body"])
    (city_dir / "beats.json").write_text(json.dumps(edited), encoding="utf-8")

    stories = city_files.load(city_dir)
    assert rows[0]["beat_id"] not in stories.owned_row_ids
    assert len(stories.engine_records) == len(rows) - 1

    city_files.commit(city_dir, stories.engine_records, _log(), books)
    assert edited[0] in _rows(city_dir)


def test_a_story_stamped_or_edited_without_touching_its_text_is_never_rewritten(city):
    """A fact-check stamp, an edit to the key points, or a text edit that left
    the stored text fingerprint alone: any change to the row hands it back."""
    city_dir, books = city
    city_files.commit(city_dir, _records(), _log(), books)
    rows = _rows(city_dir)
    edited = copy.deepcopy(rows)
    edited[0]["fact_check"] = {**edited[0]["fact_check"], "status": "verified",
                               "verified_body_hash": edited[0]["script_body_hash"]}
    edited[1]["key_claims"] = edited[1]["key_claims"][:1]
    edited[2]["script_body"] = edited[2]["script_body"] + " An editor's sentence."
    (city_dir / "beats.json").write_text(json.dumps(edited), encoding="utf-8")

    stories = city_files.load(city_dir)
    assert stories.owned_row_ids == {rows[3]["beat_id"]}

    city_files.commit(city_dir, stories.engine_records, _log(), books)
    after = _rows(city_dir)
    for row in edited[:3]:
        assert row in after


def test_rewriting_an_unchanged_story_keeps_its_first_written_date(city):
    city_dir, books = city
    city_files.commit(city_dir, _records(), _log(), books)
    first = {row["beat_id"]: row["_meta"]["generated_at"] for row in _rows(city_dir)}
    city_files.commit(city_dir, city_files.load(city_dir).engine_records, _log(), books)
    assert {row["beat_id"]: row["_meta"]["generated_at"] for row in _rows(city_dir)} == first
