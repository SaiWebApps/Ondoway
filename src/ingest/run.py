"""The job runner: one book's checked facts, or one city's stories.

A job reads one of two things (`IngestSource.kind`):

- `book` (`BookStage`): P0 intake, which cuts a long chapter into parts, P1 pull the
  claims out of each, P2 group them into stories, P3 check every claim against its
  chapter or part. It ends with the book's checked
  facts saved on the job, status `facts_ready`, and writes nothing to the city's files.
- `facts` (`write.CityStage`): the facts of every named book job, matched at each place
  across all the books, then each story written and checked once and committed.
- `repair` (`repair.RepairStage`): some stories of a finished stories job, written again.
- `add_book` (`add_book.AddBookStage`): one more book's facts added to a city's stories;
  only the places it touches are rebuilt.

The city's job can run again over the same saved facts. Facts an earlier run looked up are
not asked again, and a story whose facts did not change keeps its narration.

Each phase's output is saved to the job before the next starts, so a job that dies
resumes at its last completed phase. The cost estimate is the job's first event; the live
client refuses to run without one. Any exception ends the job in `error`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from src.ingest import judge_claims, llm, narrate, pricing
from src.ingest.add_book import AddBookStage
from src.ingest.decompose import ClaimDraft, UnitHeld, decompose
from src.ingest.group import Story, group
from src.ingest.jobs import IngestJob, IngestJobStore
from src.ingest.judge_claims import JudgedClaim
from src.ingest.repair import RepairStage
from src.ingest.stage import JobRefused, Stage, dump, load_pois
from src.ingest.unit import Unit, load_unit, split_unit
from src.ingest.write import CityStage

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = REPO_ROOT / "data"

#: The phase each kind of job can be asked to stop after, its output kept for a resume.
STOP_AFTER: dict[str, str] = {
    "book": "P2", "facts": "TODAY", "repair": "TODAY", "add_book": "TODAY",
}

#: Manifest fields P0 requires; as_of and rights basis come from the job.
MANIFEST_FIELDS: tuple[str, ...] = ("chunks", "publisher")


def data_root_from_env() -> Path:
    """`INGEST_DATA_ROOT` (a per-test or per-proof root) or the repo's data/."""
    value = os.getenv("INGEST_DATA_ROOT")
    return Path(value) if value else DEFAULT_DATA_ROOT


def client_from_env(events: llm.EventSink) -> llm.ModelClient:
    """The model client the front door runs jobs with, from `INGEST_PROVIDER`.

    `mock` needs `INGEST_MOCK_SCRIPT`, a JSON file of scripted answers
    (the mock never fabricates); `anthropic` is the live client. Unset or
    anything else fails closed — a job must never spend by default.
    """
    provider = os.getenv("INGEST_PROVIDER", "").strip().lower()
    if provider == "mock":
        script_path = os.getenv("INGEST_MOCK_SCRIPT", "")
        if not script_path:
            raise ValueError(
                "INGEST_PROVIDER=mock needs INGEST_MOCK_SCRIPT (a scripted answers file)"
            )
        return mock_client_from_script(Path(script_path), events)
    if provider == "anthropic":
        return llm.AnthropicClient(events)
    raise ValueError(
        f"INGEST_PROVIDER must be 'mock' or 'anthropic', got {provider!r}; "
        "an ingest job never spends by default"
    )


def mock_client_from_script(path: Path, events: llm.EventSink) -> llm.MockClient:
    """A MockClient scripted from a JSON file: `{"answers": {role: [...]},
    "batch_answers": {custom_id: {...}}}`, each answer `{text, model_id,
    stop_reason?}`."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))

    def answer(item: dict[str, Any]) -> llm.MockAnswer:
        return llm.MockAnswer(
            text=item["text"],
            model_id=item["model_id"],
            stop_reason=item.get("stop_reason", "end_turn"),
        )

    return llm.MockClient(
        events,
        answers={
            role: [answer(a) for a in items] for role, items in raw.get("answers", {}).items()
        },
        batch_answers={cid: answer(a) for cid, a in raw.get("batch_answers", {}).items()},
    )


# ── P0 intake ───────────────────────────────────────────────────────────────


def intake(job: IngestJob) -> tuple[list[Unit], dict[str, Any]]:
    """The job's units and its manifest (P0). Raises JobRefused."""
    if job.source.kind != "book":
        raise JobRefused(
            "url sources are not ingested yet: no pinned-revision reader exists; "
            "chunk the page as a book source for now"
        )
    chunk_dir = Path(job.source.chunk_dir or "")
    manifest_path = chunk_dir / "manifest.json"
    if not manifest_path.is_file():
        raise JobRefused(f"chunk dir {chunk_dir} has no manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    missing = [f for f in MANIFEST_FIELDS if not manifest.get(f)]
    if missing:
        raise JobRefused(f"manifest {manifest_path} lacks {missing}")
    filenames: list[str] = []
    for entry in manifest["chunks"]:
        filename = entry.get("filename") if isinstance(entry, dict) else None
        if not filename:
            raise JobRefused(f"manifest {manifest_path} names a chunk without a filename")
        filenames.append(filename)
    if job.source.chunks is not None:
        wanted = {Path(name).stem for name in job.source.chunks}
        known = {Path(name).stem for name in filenames}
        unknown = sorted(wanted - known)
        if unknown:
            raise JobRefused(
                f"manifest {manifest_path} does not name chunk(s) {unknown}; "
                f"it names {sorted(known)}"
            )
        filenames = [name for name in filenames if Path(name).stem in wanted]
    units: list[Unit] = []
    for filename in filenames:
        units.extend(
            split_unit(load_unit(
                chunk_dir.parent,
                city=job.city,
                source_id=chunk_dir.name,
                chunk=Path(filename).stem,
                as_of=job.as_of,
                rights_basis=job.rights_basis,
            ))
        )
    if not units:
        raise JobRefused(f"manifest {manifest_path} names no chunks")
    return units, manifest


def _unique_slug(story: Story, taken: set[str]) -> Story:
    """`story`, its slug suffixed `-2`, `-3`, ... if the unit already has it
    (an omission re-ask's story grouped apart from the first pass); `taken`
    gains the slug used."""
    slug, n = story.story_slug, 2
    while slug in taken:
        slug, n = f"{story.story_slug}-{n}", n + 1
    taken.add(slug)
    return story if slug == story.story_slug else story.model_copy(update={"story_slug": slug})


class BookStage(Stage):
    """P0 to P3: one book's chapters to checked facts."""

    def p0(self) -> tuple[list[Unit], Path]:
        saved = self.output("P0")
        if saved is not None:
            units = [Unit.model_validate(u) for u in saved["units"]]
            self._arm(units)  # a resumed run has a fresh client
            return units, Path(saved["chunks_root"])
        units, manifest = intake(self.job)
        chunks_root = Path(self.job.source.chunk_dir or "").parent
        self._arm(units)
        self.done(
            "P0",
            {
                "units": [dump(u) for u in units],
                "publishers": narrate.publishers_from_manifest(manifest),
                "chunks_root": str(chunks_root),
                "book_title": manifest.get("book_title", ""),
                "author": manifest.get("author", ""),
            },
        )
        return units, chunks_root

    def _arm(self, units: Sequence[Unit]) -> None:
        estimate = pricing.estimate_book(self.client, units)
        self.emit("cost_estimate", estimate.as_dict())

    def p1(self, units: Sequence[Unit]) -> dict[str, list[ClaimDraft]]:
        saved = self.output("P1")
        if saved is not None:
            return {
                key: [ClaimDraft.model_validate(c) for c in claims]
                for key, claims in saved["claims"].items()
            }
        claims = {
            key: [ClaimDraft.model_validate(c) for c in saved_claims]
            for key, saved_claims in self.so_far("P1").get("claims", {}).items()
        }
        lost: list[str] = []
        for unit in units:
            if unit.key in claims:
                continue
            try:
                claims[unit.key] = decompose(unit, self.client, events=self.emit)
            except UnitHeld as held:
                lost.append(f"{unit.key} ({held.reason})")
                continue
            self.progress("P1", {
                "claims": {k: [dump(c) for c in v] for k, v in claims.items()}
            })
        if lost:
            # Carrying on would leave out part of the book without anyone noticing.
            raise RuntimeError("no facts came back for " + "; ".join(lost))
        self.done("P1", {"claims": {k: [dump(c) for c in v] for k, v in claims.items()}})
        return claims

    def p2(
        self, units: Sequence[Unit], claims: dict[str, list[ClaimDraft]], pois: list[dict]
    ) -> dict[str, list[Story]]:
        saved = self.output("P2")
        if saved is not None:
            return {
                key: [Story.model_validate(s) for s in stories]
                for key, stories in saved["stories"].items()
            }
        stories: dict[str, list[Story]] = {}
        for unit in units:
            if unit.key not in claims:
                continue
            try:
                stories[unit.key] = group(
                    claims[unit.key], unit, pois, self.client, events=self.emit
                )
            except UnitHeld:
                continue
        self.done("P2", {"stories": {k: [dump(s) for s in v] for k, v in stories.items()}})
        return stories

    def _judge_stories(
        self, unit: Unit, claims: Sequence[ClaimDraft], stories: Sequence[Story]
    ) -> dict[str, list[JudgedClaim]]:
        # One round per stage for the whole chapter: a round costs about a minute
        # whatever it carries.
        try:
            return judge_claims.judge_unit(stories, claims, unit, self.client, events=self.emit)
        except UnitHeld:
            return {}

    def p3(
        self,
        units: Sequence[Unit],
        claims: dict[str, list[ClaimDraft]],
        stories: dict[str, list[Story]],
        pois: list[dict],
    ) -> None:
        """Check every claim, then ask once for the facts the claims left out: only those
        are extracted, grouped, checked and added; the first pass is never run again."""
        if self.output("P3") is not None:
            return
        output = {"stories": {}, "judged": {}, "reasked_units": [], **self.so_far("P3")}
        for unit in units:
            if unit.key not in stories or unit.key in output["stories"]:
                continue
            unit_claims, unit_stories = claims[unit.key], stories[unit.key]
            unit_judged = self._judge_stories(unit, unit_claims, unit_stories)
            try:
                found = judge_claims.omissions(unit, unit_claims, self.client, events=self.emit)
            except UnitHeld:
                found = []
            if found:
                output["reasked_units"].append(unit.key)
                added, added_stories = self._omitted(unit, unit_claims, found, pois)
                taken = {story.story_slug for story in unit_stories}
                added_stories = [_unique_slug(story, taken) for story in added_stories]
                if added_stories:
                    unit_judged |= self._judge_stories(unit, added, added_stories)
                    unit_stories = [*unit_stories, *added_stories]
            output["stories"][unit.key] = [dump(story) for story in unit_stories]
            output["judged"][unit.key] = {
                slug: [dump(claim) for claim in told] for slug, told in unit_judged.items()
            }
            self.progress("P3", output)
        self.done("P3", output)

    def _omitted(
        self, unit: Unit, existing: Sequence[ClaimDraft], found: list, pois: list[dict]
    ) -> tuple[list[ClaimDraft], list[Story]]:
        """The claims for the facts the first pass left out, grouped; nothing when the
        re-ask fails."""
        try:
            added = decompose(
                unit, self.client, events=self.emit, omitted=found, existing=existing
            )
            return added, (
                group(added, unit, pois, self.client, events=self.emit) if added else []
            )
        except UnitHeld:
            return [], []

    def run(self, stop_after: str | None = None) -> str:
        """Run every phase; returns the status the job ends with."""
        units, _chunks_root = self.p0()
        pois = load_pois(self.city_dir)
        claims = self.p1(units)
        stories = self.p2(units, claims, pois)
        if stop_after == "P2":
            return "stopped"
        self.p3(units, claims, stories, pois)
        return "facts_ready"


def run_job(
    job_id: str,
    store: IngestJobStore,
    client: llm.ModelClient,
    *,
    data_root: Path | str | None = None,
    stop_after: str | None = None,
) -> None:
    """Run (or resume) the job; see the module docstring. Never raises: a failure ends
    the job in `error` with the message on the job and an `error` event, the completed
    phases kept for a later resume."""
    job = store.get(job_id)
    if job is None:
        raise KeyError(job_id)
    if stop_after is not None and stop_after != STOP_AFTER.get(job.source.kind):
        raise ValueError(f"a {job.source.kind} job stops only after {STOP_AFTER}")
    root = Path(data_root) if data_root is not None else data_root_from_env()
    store.set_status(job_id, "running")
    try:
        stage = {
            "facts": CityStage, "repair": RepairStage, "add_book": AddBookStage,
        }.get(job.source.kind, BookStage)
        status = stage(job, store, client, root).run(stop_after)
    except Exception as exc:  # any failure MUST end the job cleanly
        store.append_event(job_id, "error", str(exc))
        store.set_status(job_id, "error", error=str(exc))
        return
    if status == "stopped":
        store.append_event(job_id, "info", "stopped", data={"after": stop_after})
    store.set_status(job_id, status)
