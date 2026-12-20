"""Ingest jobs and the review queue — Docs/ingestion/rebuild-spec.md §3, §5, D13.

`IngestJobStore` reuses `src.onboard.jobs.JobStore` for what it already
does well: a lock-guarded dict of jobs, gap-free per-job `seq` numbers on
appended events, copy-based snapshots the SSE streamer and the poller can
read while a worker appends. The onboard store assumes only three things
of a job — `.events` (a list of `OnboardEvent`), `.status` and `.error` —
so an `IngestJob` satisfies it without pretending to be an `OnboardJob`;
`create()` is the one method rebuilt, because the onboard signature
(`slug`, `modes`) is not an ingest job's. Events reuse `OnboardEvent`
verbatim: an engine event (`cost_estimate`, `claims_refused`,
`beat_held`, ...) is kind `info` with the engine's event name as the
message and its payload as `data`; a completed phase is kind `phase` with
the phase name as the message.

Phase outputs live on the job (`IngestJob.phases`, JSON-safe dicts) and
are written under the lock before the next phase starts, so a job that
dies mid-run resumes at its last completed phase (`src.ingest.run`).

The review queue (D13) is the same store: an item per unsettled fact, held
narration or new place, keyed by `item_id` = the SHA-256 of what the
reviewer is shown (`shown_hash`). A decision is recorded only against
that hash — a caller deciding on something other than what the queue
holds is refused — and only once. `undecided(city)` is what
`POST /ingest/publish` checks. Process-local like the onboard store: a
restart drops jobs, items and decisions together.
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, model_validator

from src.onboard.jobs import JobStore, _now_iso
from src.onboard.models import OnboardEvent

#: The phases of a book's job, in run order: it ends with the book's checked facts.
BOOK_PHASES: tuple[str, ...] = ("P0", "P1", "P2", "P3")

#: The phases of a city's job, in run order: it asks whether the facts of every named book
#: job still hold today, matches them at each place, then writes, checks and commits the
#: stories.
CITY_PHASES: tuple[str, ...] = ("TODAY", "MATCH", "P4", "P5", "P7")

#: Every phase; `IngestJob.phases` holds a key per completed one.
PHASES: tuple[str, ...] = (*BOOK_PHASES, *CITY_PHASES)

#: Lifecycle: created → running → facts_ready (a book's job) | committed (a city's job)
#: | stopped | error. A held item never stops a job: the rest still commits.
IngestStatus = Literal["created", "running", "facts_ready", "committed", "stopped", "error"]

#: What the queue holds: a place whose facts could not be matched, a narration still
#: refused after its one rewrite (or one that failed the code gate twice), a story at a
#: place the city's POI file does not name, a story the commit check held, a fact two
#: books state differently (`facts_disagree`: it plays nowhere until a person decides,
#: unless the item carries a default), or a fact to look up (`fact_doubted`: the book may
#: be wrong or out of date, or no sentence telling it passed the checks).
ReviewKind = Literal[
    "match_failed", "narration_held", "new_place", "commit_held", "facts_disagree",
    "fact_doubted",
]

Decision = Literal["accept", "reject"]


def shown_hash(shown: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON of what a reviewer is shown."""
    canonical = json.dumps(shown, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IngestSource(BaseModel):
    """What a job reads: a chunked book (a chunk dir with its manifest), one website
    page, the checked facts of finished book jobs, some stories of one finished stories
    job, to write again (`repair`), or one book added to a city's stories (`add_book`). A
    book source may name `chunks`,
    a subset of the manifest's filenames (stems accepted); absent, every manifest chunk
    is read."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["book", "url", "facts", "repair", "add_book"]
    chunk_dir: str | None = None
    chunks: list[str] | None = None
    url: str | None = None
    #: The book jobs whose checked facts a city's job matches and writes from; for a
    #: repair, the one stories job it repairs.
    jobs: list[str] | None = None
    #: The stories a repair writes again, by key.
    stories: list[str] | None = None
    #: For an add_book job: the book job being added; `jobs` lists every book of the city,
    #: this one last.
    adds: str | None = None

    @model_validator(mode="after")
    def _shape_matches_kind(self) -> IngestSource:
        if self.kind == "book" and not self.chunk_dir:
            raise ValueError("a book source needs chunk_dir")
        if self.kind == "url" and not self.url:
            raise ValueError("a url source needs url")
        if self.kind == "facts" and not self.jobs:
            raise ValueError("a facts source needs the book jobs to read")
        if self.kind == "repair" and (len(self.jobs or []) != 1 or not self.stories):
            raise ValueError("a repair needs one stories job and the stories to write again")
        if self.kind == "add_book" and (
            not self.jobs or self.adds is None or self.jobs[-1] != self.adds
        ):
            raise ValueError("an add_book job names the city's books, the added one last")
        return self


class IngestJob(BaseModel):
    """One ingest job: one book's facts, or one city's stories. Mutable by design (the
    store appends events, writes phase outputs and advances status). A city's job has no
    date or rights of its own: every fact carries its book's."""

    id: str
    city: str
    source: IngestSource
    as_of: int | str | None = None
    rights_basis: str | None = None
    status: IngestStatus = "created"
    events: list[OnboardEvent] = []
    phases: dict[str, Any] = {}
    #: What an unfinished phase has done so far, so a resume never pays for it twice.
    partial: dict[str, Any] = {}
    error: str | None = None
    created_at: str | None = None


class ReviewItem(BaseModel):
    """One D13 queue item. `shown` is exactly what the reviewer sees;
    `item_id` is its hash, so a decision binds to that content."""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    job_id: str
    city: str
    kind: ReviewKind
    story_slug: str
    place: str
    reason: str
    shown: dict[str, Any]
    held_back: dict[str, int]
    decision: dict[str, Any] | None = None
    queued_at: str | None = None
    #: The safe default the job applied (`{"applied": "left_out"}`, `{"applied":
    #: "newest_book_plays"}`), or None for an item that waits for a person. Not part of
    #: what the reviewer is shown, so not part of the item's hash.
    default: dict[str, Any] | None = None
    #: The job phase that queued it, so a resume that runs that phase again can
    #: withdraw it; None for an item queued before phases were recorded.
    phase: str | None = None


def needs_person(item: ReviewItem) -> bool:
    """An item a person still has to decide: no decision yet and no safe default
    applied. A settled item stays in the queue as the record of what was done."""
    return item.decision is None and item.default is None


def withdrawn_by(item_job_id: str, item_phase: str | None, job_id: str, from_phase: str) -> bool:
    """Whether a resume of `job_id` that runs `from_phase` again withdraws an item
    of `item_job_id` queued by `item_phase`: that phase and every later one."""
    return (
        item_job_id == job_id
        and item_phase in PHASES
        and PHASES.index(item_phase) >= PHASES.index(from_phase)
    )


def held_back_rank(item: ReviewItem) -> tuple[int, int]:
    """Content held back, most first: claims, then seconds of narration.

    `claims` is how many claims play nowhere because of the item."""
    return (item.held_back.get("claims", 0), item.held_back.get("duration_sec", 0))


class IngestJobStore(JobStore):
    """`JobStore` with ingest jobs, per-phase outputs and the review queue."""

    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, ReviewItem] = {}

    def create(  # type: ignore[override]  # the onboard signature is not ours
        self,
        *,
        city: str,
        source: dict[str, Any] | IngestSource,
        as_of: int | str | None = None,
        rights_basis: str | None = None,
    ) -> IngestJob:
        job = IngestJob(
            id=uuid4().hex,
            city=city,
            source=IngestSource.model_validate(source),
            as_of=as_of,
            rights_basis=rights_basis,
            created_at=_now_iso(),
        )
        with self._lock:
            self._jobs[job.id] = job  # type: ignore[assignment]  # duck-typed job
        return job

    def get(self, job_id: str) -> IngestJob | None:  # type: ignore[override]
        with self._lock:
            return self._jobs.get(job_id)  # type: ignore[return-value]

    def all_jobs(self) -> list[IngestJob]:
        """Every job, in creation order (a list copy; the jobs are live)."""
        with self._lock:
            return list(self._jobs.values())  # type: ignore[arg-type]

    def set_phase(self, job_id: str, phase: str, output: dict[str, Any]) -> None:
        """Record `phase`'s JSON-safe output on the job, under the lock,
        and append the `phase` event that says it landed."""
        if phase not in PHASES:
            raise ValueError(f"unknown phase {phase!r}")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            job.phases[phase] = output  # type: ignore[attr-defined]
            job.partial.pop(phase, None)  # type: ignore[attr-defined]
        self.append_event(job_id, "phase", phase, data={"status": "done"})

    def phase_output(self, job_id: str, phase: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            return job.phases.get(phase)  # type: ignore[attr-defined]

    def set_partial(self, job_id: str, phase: str, output: dict[str, Any]) -> None:
        """Record what `phase` has done so far; `set_phase` clears it."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            job.partial[phase] = output  # type: ignore[attr-defined]

    # ── The review queue (D13) ──────────────────────────────────────────

    def queue(
        self,
        *,
        job_id: str,
        city: str,
        kind: ReviewKind,
        story_slug: str,
        place: str,
        reason: str,
        shown: dict[str, Any],
        held_back: dict[str, int],
        default: dict[str, Any] | None = None,
        phase: str | None = None,
    ) -> ReviewItem:
        """Add an item keyed by the hash of `shown`; re-queueing identical
        content returns the item already held."""
        item_id = shown_hash(shown)
        with self._lock:
            existing = self._items.get(item_id)
            if existing is not None:
                return existing
            item = ReviewItem(
                item_id=item_id,
                job_id=job_id,
                city=city,
                kind=kind,
                story_slug=story_slug,
                place=place,
                reason=reason,
                shown=shown,
                held_back=held_back,
                queued_at=_now_iso(),
                default=default,
                phase=phase,
            )
            self._items[item_id] = item
            return item

    def item(self, item_id: str) -> ReviewItem | None:
        with self._lock:
            return self._items.get(item_id)

    def items(self, city: str | None = None) -> list[ReviewItem]:
        """Every item (optionally one city's), most content held back first."""
        with self._lock:
            found = [i for i in self._items.values() if city is None or i.city == city]
        return sorted(found, key=held_back_rank, reverse=True)

    def undecided(self, city: str | None = None) -> list[ReviewItem]:
        return [i for i in self.items(city) if i.decision is None]

    def for_review(self, city: str | None = None) -> list[ReviewItem]:
        """The items a person still has to decide (`needs_person`)."""
        return [i for i in self.items(city) if needs_person(i)]

    def withdraw(self, job_id: str, from_phase: str) -> list[ReviewItem]:
        """Remove and return the items `job_id` queued in `from_phase` or later:
        a resume runs those phases again, and they queue what still needs a person."""
        with self._lock:
            gone = [
                i for i in self._items.values()
                if withdrawn_by(i.job_id, i.phase, job_id, from_phase)
            ]
            for item in gone:
                del self._items[item.item_id]
        return gone

    def decide(
        self,
        item_id: str,
        *,
        decision: Decision,
        decided_by: str,
        shown_hash_seen: str,
    ) -> ReviewItem:
        """Record a decision bound to the hash of what was shown.

        Refuses (ValueError) a hash that is not the item's — the caller
        decided on something other than what the queue holds — and a
        second decision on an item already decided. KeyError for an
        unknown item.
        """
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                raise KeyError(item_id)
            if shown_hash_seen != item.item_id:
                raise ValueError(
                    f"decision for item {item_id!r} is bound to hash {shown_hash_seen!r}, "
                    f"not the hash of what the queue shows ({item.item_id!r})"
                )
            if item.decision is not None:
                raise ValueError(f"item {item_id!r} is already decided")
            item.decision = {
                "decision": decision,
                "decided_by": decided_by,
                "decided_at": _now_iso(),
                "bound_to": shown_hash_seen,
            }
            return item


# Process-local singleton, beside the onboard store's; same lifetime rules.
_STORE: IngestJobStore | None = None
_STORE_LOCK = threading.Lock()


def get_ingest_store() -> IngestJobStore:
    """Return the process-wide `IngestJobStore` singleton (lazily created)."""
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = IngestJobStore()
    return _STORE
