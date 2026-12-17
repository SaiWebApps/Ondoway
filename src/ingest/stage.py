"""What both kinds of ingest job share: the job's log, its saved phases and the review
queue, and the refusal a job ends with before any paid call."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.ingest import llm
from src.ingest.jobs import IngestJob, IngestJobStore


class JobRefused(Exception):  # noqa: N818 — a refusal, not an error class
    """The job cannot start; the message says why. Raised before any model call."""


class Stage:
    """One run of one job."""

    def __init__(
        self, job: IngestJob, store: IngestJobStore, client: llm.ModelClient, data_root: Path
    ) -> None:
        self.job = job
        self.store = store
        self.client = client
        self.city_dir = Path(data_root) / job.city

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        self.store.append_event(self.job.id, "info", kind, data=payload)

    def done(self, phase: str, output: dict[str, Any]) -> None:
        self.store.set_phase(self.job.id, phase, output)

    def so_far(self, phase: str) -> dict[str, Any]:
        """What an earlier run of an unfinished `phase` already did."""
        job = self.store.get(self.job.id)
        return dict(job.partial.get(phase) or {}) if job is not None else {}

    def progress(self, phase: str, output: dict[str, Any]) -> None:
        self.store.set_partial(self.job.id, phase, output)

    def output(self, phase: str) -> dict[str, Any] | None:
        return self.store.phase_output(self.job.id, phase)


def dump(obj: Any) -> Any:
    """A phase output as JSON-safe data."""
    return obj.model_dump(mode="json")


def load_pois(city_dir: Path) -> list[dict[str, Any]]:
    """The city's place list; [] when it has none."""
    path = city_dir / "poi-raw.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8"))
