"""Add one book to a city whose stories earlier books wrote.

The run reads every book of the city but works only at the places the added book's stories
are about: there, the earlier books' facts and the new ones are matched together and the
stories written, and every other story of the city is kept as it is. What earlier runs found
online is not asked again, and a story whose facts did not change keeps its narration.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from src.ingest import city_files
from src.ingest.jobs import IngestJob
from src.ingest.stage import JobRefused, load_pois
from src.ingest.write import (
    BookFacts,
    CityStage,
    ToldStory,
    placed,
    records_left_alone,
    refuse_edited,
)


def touched_stories(
    job: IngestJob, books: Sequence[BookFacts], pois: list[dict[str, Any]]
) -> list[ToldStory]:
    """Every book's stories at the places the added book's stories are about. Raises
    JobRefused when the city has no earlier book."""
    if len(books) < 2:
        raise JobRefused(
            "the city has no stories from the engine yet: write its first book with "
            "--facts-from"
        )
    every = placed([told for book in books for told in book.stories], pois)
    added = {unit.key for book in books if book.job.id == job.source.adds for unit in book.units}
    touched = {told.story.place for told in every if told.chapter in added}
    return [told for told in every if told.story.place in touched]


class AddBookStage(CityStage):
    """The city stage at the places one added book touches."""

    def read_stories(self) -> tuple[list[ToldStory], list[dict[str, Any]]]:
        stories = touched_stories(self.job, self.books, load_pois(self.city_dir))
        places = {told.story.place for told in stories}
        refuse_edited(self.city_dir, places)
        chapters = {(u.source_id, u.chunk) for book in self.books for u in book.units}
        records = city_files.load(self.city_dir).engine_records
        elsewhere = [r for r in records if r["poi_name"] not in places]
        here = [r for r in records if r["poi_name"] in places]
        return stories, [*elsewhere, *records_left_alone(here, chapters, places)]
