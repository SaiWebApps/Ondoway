"""Write some stories of a finished stories job again and leave every other one as it is.

A repair starts from the stories job's matched facts, so nothing is matched or read again.
The named stories go through the same steps as a new one: their facts are asked whether they
can still be told, with the city's look-ups outranking the answer, and then each is written
and checked. Every other record of the city is kept, byte for byte.

A named story that cannot be told any more leaves the city's files; one that was left out
the first time, and passes now, joins them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from src.ingest import city_files, pricing
from src.ingest.group import Story
from src.ingest.jobs import IngestJob, IngestJobStore
from src.ingest.judge_claims import JudgedClaim
from src.ingest.stage import JobRefused, dump, load_pois
from src.ingest.write import (
    BookFacts,
    CityStage,
    ToldStory,
    join_thin_stories,
    placed,
    produced_row,
    read_facts,
)


def repaired_job(job: IngestJob, store: IngestJobStore) -> IngestJob:
    """The finished stories job `job` repairs. Raises JobRefused."""
    [name] = job.source.jobs or []
    before = store.get(name)
    if before is None:
        raise JobRefused(f"unknown stories job {name!r}")
    if before.city != job.city:
        raise JobRefused(f"stories job {name} is for {before.city}, not {job.city}")
    if "MATCH" not in before.phases or "P7" not in before.phases:
        raise JobRefused(f"stories job {name} has not finished, so it cannot be repaired")
    return before


def named_stories(job: IngestJob, before: IngestJob) -> list[ToldStory]:
    """The stories to write again, with the facts they were matched to tell."""
    by_key = {raw["key"]: raw for raw in before.phases["MATCH"]["stories"]}
    unknown = sorted(set(job.source.stories or []) - set(by_key))
    if unknown:
        raise JobRefused(f"stories job {before.id} has no stories {unknown}")
    return [
        ToldStory(
            key, Story.model_validate(by_key[key]["story"]),
            [JudgedClaim.model_validate(claim) for claim in by_key[key]["claims"]],
        )
        for key in dict.fromkeys(job.source.stories or [])
    ]


def books_of(job: IngestJob, store: IngestJobStore) -> list[BookFacts]:
    return read_facts(repaired_job(job, store), store)


class RepairStage(CityStage):
    """TODAY, P4, P5 and P7 over the named stories; MATCH only carries their facts over."""

    plan = pricing.REPAIR_PLAN
    reuses_earlier_work = False

    def read_books(self) -> list[BookFacts]:
        return books_of(self.job, self.store)

    def read_stories(self) -> tuple[list[ToldStory], list[dict[str, Any]]]:
        before = repaired_job(self.job, self.store)
        stories = named_stories(self.job, before)
        written = before.phases["P7"]["written"]
        replaced = {written[told.key] for told in stories if told.key in written}
        records = city_files.load(self.city_dir).engine_records
        missing = sorted(replaced - {record["beat_id"] for record in records})
        if missing:
            raise JobRefused(
                f"these stories changed or went since they were written, so they are not the "
                f"engine's to write again: {missing}"
            )
        kept = [record for record in records if record["beat_id"] not in replaced]
        return placed(stories, load_pois(self.city_dir)), kept

    def match(
        self, stories: Sequence[ToldStory], produced: Sequence[ToldStory]
    ) -> list[ToldStory]:
        """The stories as they were matched; one that lost facts may now be a sidebar."""
        if self.output("MATCH") is None:
            kept, events = [], []
            for told in stories:
                tidied, settled = join_thin_stories([told])
                kept += tidied
                events += settled
            self.done("MATCH", {
                "produced": [produced_row(told) for told in produced],
                "settled": [{"event": kind, **payload} for kind, payload in events],
                "stories": [
                    {"key": t.key, "story": dump(t.story), "claims": [dump(c) for c in t.claims]}
                    for t in kept
                ],
            })
        return super().match(stories, produced)
