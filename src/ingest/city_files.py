"""A city's stories on disk: the story file every tool reads, plus the book
engine's fact list.

The tour engine and every other tool read `data/<city>/beats.json` and
nothing else. The book engine writes each story it makes into that file in
the same format as every other story, built by `scripts.beat_builder.make_beat`.
Its full record of the story — every fact, where each came from, how each was
judged, the narration's own checks — goes in `data/<city>/claims.json`, which
only the book engine reads.

Ownership: a `beats.json` row belongs to the book engine while `claims.json`
names it and the whole row is exactly as the engine wrote it. Any change to
the row — its text, its key points, a fact-check stamp — makes it an edited
story (`edited_rows`): the engine never rewrites it, and a run that would
rebuild its place stops and names it, since its facts would be told twice. A
held story gets no row at all: it lives in `claims.json` only, so no tour
plays it.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import beats_io
from scripts.beat_builder import BookContext, make_beat
from scripts.extract_validators import check_length_class, source_span_gate
from src.ingest import model

BEATS_FILE = "beats.json"
LOG_FILE = "book-log.json"
FACTS_FILE = "claims.json"

#: What each engine story was written from (`narrate.written_from`), by its record's id.
WRITTEN_FILE = "engine-written.json"

#: Written into every engine row's `_meta.prompt_version`, so a reader can tell
#: an engine story from a hand-extracted one.
PROMPT_VERSION = "book_engine"

#: Every engine row's fact-check note. Its status stays `unverified`: the
#: engine's judges check each fact against the book and each sentence against
#: the facts, but no person has checked it.
FACT_CHECK_NOTE = (
    "Written by the book engine: every fact was judged against its source "
    "passage and every sentence against the facts. Not checked by a person."
)

#: Between two separately quoted pieces of one chapter in `source_passage`.
PASSAGE_JOINER = "; … "

#: Shortest to longest, the order `beat_length_class` values rank in.
LENGTH_CLASSES: tuple[str, ...] = ("micro", "seasoning", "mid", "anchor")


@dataclass(frozen=True)
class CityStories:
    """A city's stories as read from disk."""

    #: Every `beats.json` row, as read.
    rows: list[dict[str, Any]]
    #: The engine's full records still in force, in `claims.json` order.
    engine_records: list[dict[str, Any]]
    #: The `beats.json` rows the engine wrote and may rewrite.
    owned_row_ids: frozenset[str]


def row_hash(row: dict[str, Any]) -> str:
    """A fingerprint of the whole row: every field, in a fixed key order."""
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_list(path: Path) -> list[Any]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path} is not a JSON list")
    return data


def load(city_dir: Path) -> CityStories:
    """Read a city's stories and the engine records still in force."""
    rows = _read_list(Path(city_dir) / BEATS_FILE)
    row_by_id = {row.get("beat_id"): row for row in rows}
    records: list[dict[str, Any]] = []
    owned: set[str] = set()
    for entry in _read_list(Path(city_dir) / FACTS_FILE):
        row_id = entry.get("row_id")
        if row_id is None:
            records.append(entry["record"])  # held: lives in the fact list only
            continue
        row = row_by_id.get(row_id)
        if row is not None and row_hash(row) == entry.get("row_hash"):
            records.append(entry["record"])
            owned.add(row_id)
    return CityStories(rows=rows, engine_records=records, owned_row_ids=frozenset(owned))


def _primary_source(beat: model.Beat) -> model.Source:
    for claim in beat.claims:
        if claim.status == "resolved" and claim.sources:
            return claim.sources[0]
    raise ValueError(f"beat {beat.beat_id} has no resolved claim with a source")


def _chunk_entry(manifest: dict[str, Any], chunk: str) -> dict[str, Any]:
    for entry in manifest.get("chunks", []):
        if isinstance(entry, dict) and Path(entry.get("filename", "")).stem == chunk:
            return entry
    return {}


def _source_passage(beat: model.Beat, primary: model.Source, chunks_root: Path) -> str:
    """The quoted book text behind the story: every resolved claim's span in
    the primary source's chapter, in order. Only that chapter, because the
    story checker grounds `source_passage` in the chunk the row names. Pieces
    are joined by "; …": the checker splits a passage into separately quoted
    pieces at a semicolon, and reads an ellipsis alone as a space."""
    spans: list[str] = []
    for claim in beat.claims:
        if claim.status != "resolved":
            continue
        for source in claim.sources:
            if (source.source_id, source.chunk) != (primary.source_id, primary.chunk):
                continue
            span = model.recovered_span(source.model_dump(mode="json"), chunks_root)
            if span and span not in spans:
                spans.append(span)
    return PASSAGE_JOINER.join(spans)


def _length_class(body: str, source_passage: str) -> str:
    """The class the body's word count falls in, never longer than the
    source passage supports."""
    fits, suggested = check_length_class(body, LENGTH_CLASSES[0])
    by_words = LENGTH_CLASSES[0] if fits else (suggested or LENGTH_CLASSES[-1])
    ceiling = source_span_gate(source_passage)
    return min(by_words, ceiling, key=LENGTH_CLASSES.index)


def story_row(record: dict[str, Any], chunks_root: Path) -> dict[str, Any]:
    """An engine record as a `beats.json` story, in the format every tool reads."""
    beat = model.Beat.model_validate(record)
    primary = _primary_source(beat)
    manifest_path = Path(chunks_root) / primary.source_id / "manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    chunk = _chunk_entry(manifest, primary.chunk)
    ctx = BookContext(
        book_title=manifest.get("book_title", ""),
        author=manifest.get("author", ""),
        book_slug=primary.source_id,
        chunk_slug=primary.chunk,
        chapter=str(chunk.get("section_title", "")),
        page=str(chunk.get("page_range", "")),
        city_name=beat.city_name,
        prompt_version=PROMPT_VERSION,
    )
    passage = _source_passage(beat, primary, Path(chunks_root))
    body = beat.narration.text
    return make_beat(
        ctx=ctx,
        poi_name=beat.poi_name,
        lens=beat.lenses[0],
        topic_slug=beat.story_slug,
        script_body=body,
        source_passage=passage,
        beat_length_class=_length_class(body, passage),
        beat_type=beat.beat_type,
        narrative_function=beat.narrative_function,
        emotional_register=beat.emotional_register,
        subject_tag=beat.title,
        entities=list(beat.entities),
        sensory_anchor=beat.sensory_anchor,
        sub_location=beat.sub_location,
        trigger_address=beat.trigger_address,
        physical_cues=[_dump(cue) for cue in beat.physical_cues],
        inline_foreign_phrases=[_dump(phrase) for phrase in beat.inline_foreign_phrases],
        pronunciation=beat.pronunciation,
        key_claims=[c.text for c in beat.claims if c.status == "resolved"],
        kid_friendly=beat.kid_friendly,
        fact_check_notes=FACT_CHECK_NOTE,
    )


def _dump(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _write_atomically(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, staging = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
        os.replace(staging, path)
    except BaseException:
        Path(staging).unlink(missing_ok=True)
        raise


def commit(
    city_dir: Path,
    engine_records: list[dict[str, Any]],
    log: dict[str, Any],
    chunks_root: Path,
) -> None:
    """Write the engine's records: every unheld one as its `beats.json` row
    (replacing the rows it owned before, leaving every other row as it was),
    the book log, and the full records in `claims.json`.

    `beats.json` goes first, through `beats_io.commit`, which runs the story
    checker and writes nothing if it refuses. The fact list follows; were that
    write to fail, the new rows would simply be ordinary stories the engine no
    longer rewrites."""
    city_dir = Path(city_dir)
    on_disk = load(city_dir)
    previous_meta = {
        row["beat_id"]: row.get("_meta", {})
        for row in on_disk.rows
        if row.get("beat_id") in on_disk.owned_row_ids
    }
    kept = [row for row in on_disk.rows if row.get("beat_id") not in on_disk.owned_row_ids]
    new_rows: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    for record in engine_records:
        if (record.get("review") or {}).get("held"):
            facts.append({"row_id": None, "row_hash": None, "record": record})
            continue
        row = story_row(record, chunks_root)
        # An unchanged story keeps the date it was first written.
        if row["beat_id"] in previous_meta and previous_meta[row["beat_id"]].get("generated_at"):
            row["_meta"]["generated_at"] = previous_meta[row["beat_id"]]["generated_at"]
        new_rows.append(row)
        facts.append(
            {"row_id": row["beat_id"], "row_hash": row_hash(row), "record": record}
        )
    beats_io.commit(
        [*kept, *new_rows],
        log,
        beats_path=city_dir / BEATS_FILE,
        log_path=city_dir / LOG_FILE,
    )
    _write_atomically(city_dir / FACTS_FILE, facts)


def edited_rows(city_dir: Path) -> list[dict[str, Any]]:
    """The `beats.json` rows the engine wrote that someone has changed since: the fact list
    still names them, but their fingerprint no longer matches."""
    rows = {row.get("beat_id"): row for row in _read_list(Path(city_dir) / BEATS_FILE)}
    return [
        rows[entry["row_id"]] for entry in _read_list(Path(city_dir) / FACTS_FILE)
        if entry.get("row_id") in rows
        and row_hash(rows[entry["row_id"]]) != entry.get("row_hash")
    ]


def load_written(city_dir: Path) -> dict[str, str]:
    """What each engine story on disk was written from, by its record's id; {} when none
    is known."""
    path = Path(city_dir) / WRITTEN_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_written(city_dir: Path, fingerprints: dict[str, str]) -> None:
    """Record what each engine story was written from. Written after the stories themselves:
    were it lost, the next run writes those stories again, never keeps a wrong one."""
    _write_atomically(Path(city_dir) / WRITTEN_FILE, fingerprints)
