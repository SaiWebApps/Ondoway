"""The city-wide stage: match the facts of every book at each place, then write once.

`CityStage` reads the checked facts of the book jobs its job names, and runs:

- TODAY: every fact is looked up online (`still_true`) and told the way its look-up says:
  in the look-up's own sentence, which holds only what was confirmed, or not at all. A
  person's fresh look-up (`lookups`) outranks the engine's. A fact an earlier run looked up
  less than a year ago is not asked again. A story none of whose facts can be
  confirmed, or whose look-up never came back, is left out: nothing is told unchecked.
- MATCH: the facts of each place are matched across all the books (`match`), so each fact
  is told in one story. A fact is in one group at most, so what is left is matched once
  more. A story left too thin joins one on its subject. A fact the books disagree on plays
  nowhere and goes to a person.
- P4 write and P5 check every story whose facts changed. A story whose facts the writer
  would read exactly as an engine story at its place was written from keeps that story's
  checked narration. A story held by either gets one fresh try, then one
  without the facts it keeps failing on; one held again is left out of tours and recorded,
  and so is one that is only about a closure, a renovation or a temporary move that may be
  long over.
- P7 commit: the engine's records are checked by its own validator and written beside the
  city's stories. The job replaces every engine story that came from the chapters it
  read; every other story in the city's files is left as it is.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from src.ingest import (
    city_files,
    gates,
    judge_narration,
    lookups,
    match,
    model,
    narrate,
    pricing,
    still_true,
)
from src.ingest.group import Story
from src.ingest.jobs import CITY_PHASES, IngestJob, IngestJobStore
from src.ingest.judge_claims import JudgedClaim
from src.ingest.judge_narration import JudgedNarration, StoryToCheck
from src.ingest.narrate import BeatHeld, NarrationDraft
from src.ingest.stage import JobRefused, Stage, dump, load_pois
from src.ingest.unit import Unit
from src.tour.claim_dedup import _signature

#: How often a place's facts are matched.
MATCH_PASSES: int = 2

#: How many telling words two stories share at least to be on one subject.
SAME_SUBJECT_WORDS: int = 2

#: The fewest facts worth telling once the ones a story keeps failing on are taken out.
FACTS_LEFT_MIN: int = 2

#: Validator codes P7 holds per story instead of refusing the whole file.
HOLDABLE_AT_COMMIT: tuple[str, ...] = ("ARC_TOO_FEW_CLAIMS", "NARRATION_LIFT")


@dataclass(frozen=True)
class ToldStory:
    """One story with the claims it tells. `key` names it across every book: the chapter
    that sorted it, then its slug there."""

    key: str
    story: Story
    claims: list[JudgedClaim]

    @property
    def chapter(self) -> str:
        return self.key.rsplit(":", 1)[0]


@dataclass(frozen=True)
class BookFacts:
    """What one finished book job gives the city's stage."""

    job: IngestJob
    units: list[Unit]
    stories: list[ToldStory]
    publishers: list[str]
    chunks_root: Path
    title: str
    author: str


# ── Reading the facts ───────────────────────────────────────────────────────


def read_facts(job: IngestJob, store: IngestJobStore) -> list[BookFacts]:
    """The checked facts of every book job `job` names. Raises JobRefused."""
    books = [_book_facts(job, store, job_id) for job_id in job.source.jobs or []]
    chapters = [unit.key for book in books for unit in book.units]
    twice = sorted({key for key in chapters if chapters.count(key) > 1})
    if twice:
        raise JobRefused(f"two of the named jobs read the same chapter: {twice}")
    roots = {book.chunks_root for book in books}
    if len(roots) > 1:
        raise JobRefused(f"the named jobs read books under different folders: {sorted(roots)}")
    return books


def _book_facts(job: IngestJob, store: IngestJobStore, job_id: str) -> BookFacts:
    book = store.get(job_id)
    if book is None:
        raise JobRefused(f"unknown book job {job_id!r}")
    if book.city != job.city:
        raise JobRefused(f"book job {job_id} is for {book.city}, not {job.city}")
    intake, facts = book.phases.get("P0"), book.phases.get("P3")
    if intake is None or facts is None:
        raise JobRefused(f"book job {job_id} has no checked facts yet")
    stories = []
    for chapter, listed in facts["stories"].items():
        for raw in listed:
            story = Story.model_validate(raw)
            claims = facts["judged"].get(chapter, {}).get(story.story_slug, [])
            if claims:  # every claim refused: the story has nothing to tell
                stories.append(ToldStory(
                    key=f"{chapter}:{story.story_slug}", story=story,
                    claims=[JudgedClaim.model_validate(c) for c in claims],
                ))
    return BookFacts(
        job=book, units=[Unit.model_validate(u) for u in intake["units"]], stories=stories,
        publishers=list(intake["publishers"]), chunks_root=Path(intake["chunks_root"]),
        title=intake["book_title"], author=intake["author"],
    )


def placed(stories: Sequence[ToldStory], pois: Sequence[dict[str, Any]]) -> list[ToldStory]:
    """The stories with every place their book could not name looked up again in the list
    as it is now, so a place added since needs no book read again."""
    found = []
    for told in stories:
        if told.story.new_poi:
            name, unknown = gates.resolve_place(told.story.place, pois)
            story = told.story.model_copy(update={"place": name, "new_poi": unknown})
            told = ToldStory(told.key, story, told.claims)
        found.append(told)
    return found


def without_facts(stories: Sequence[ToldStory], skipped: dict[str, list[str]]) -> list[ToldStory]:
    """The stories without the claims `skipped` names by story key. One left too thin for
    its kind is a sidebar."""
    left = []
    for told in stories:
        gone = set(skipped.get(told.key, []))
        if gone:
            claims = [c for c in told.claims if c.draft.claim_id not in gone]
            update: dict[str, Any] = {"claim_ids": [c.draft.claim_id for c in claims]}
            if model.arc_too_short(told.story.beat_type, len(claims)):
                update["beat_type"] = "sidebar"
            told = ToldStory(told.key, told.story.model_copy(update=update), claims)
        left.append(told)
    return left


def facts_failed_on(told: ToldStory, texts: Sequence[str]) -> list[str]:
    """The claim each of `texts` tells, by the words they share: the ids of the facts a
    story keeps failing on. [] when leaving them out would leave too little to tell."""
    failing = {
        max(
            told.claims,
            # On a tie, the claim more of which is in the text.
            key=lambda c: (
                len(shared := _signature(c.draft.text) & _signature(text)),
                len(shared) / max(1, len(_signature(c.draft.text))),
            ),
        ).draft.claim_id
        for text in texts
    }
    if len(told.claims) - len(failing) < FACTS_LEFT_MIN:
        return []
    return sorted(failing)


def by_place(stories: Sequence[ToldStory]) -> dict[str, list[ToldStory]]:
    """The stories at each place, places and stories in the order they come."""
    places: dict[str, list[ToldStory]] = {}
    for told in stories:
        places.setdefault(told.story.place, []).append(told)
    return places


# ── Tidying one place's stories ─────────────────────────────────────────────


def join_thin_stories(
    stories: Sequence[ToldStory],
) -> tuple[list[ToldStory], list[tuple[str, dict[str, Any]]]]:
    """One place's stories with every one left too thin for its kind
    (`model.arc_too_short`) joined to the story there closest to its subject, and one
    event per story settled. One no other story is close to plays on its own as a sidebar,
    the kind a single fact may be. A story with no claims left has had every fact told
    elsewhere."""
    events: list[tuple[str, dict[str, Any]]] = []
    kept = []
    for told in stories:
        if told.claims:
            kept.append(told)
        else:
            events.append(("story_told_elsewhere", _settled(told)))
    for thin in [t for t in kept if model.arc_too_short(t.story.beat_type, len(t.claims))]:
        if thin not in kept:
            continue  # another thin story has joined it
        others = [told for told in kept if told is not thin]
        common = _common_words(kept)
        closeness = {t.key: len(_subject(t, common) & _subject(thin, common)) for t in others}
        host = max(others, key=lambda t: closeness[t.key], default=None)
        if host is None or closeness[host.key] < SAME_SUBJECT_WORDS:
            alone = thin.story.model_copy(update={"beat_type": "sidebar"})
            kept[kept.index(thin)] = ToldStory(thin.key, alone, thin.claims)
            events.append(("story_stands_alone", _settled(thin)))
            continue
        kept[kept.index(host)] = ToldStory(host.key, host.story, [*host.claims, *thin.claims])
        kept.remove(thin)
        events.append(("story_joined", {**_settled(thin), "into": host.story.story_slug}))
    return kept, events


def _words(told: ToldStory) -> frozenset[str]:
    """The telling words of a story's title and claims."""
    return _signature(" ".join([told.story.title, *(c.draft.text for c in told.claims)]))


def _common_words(stories: Sequence[ToldStory]) -> frozenset[str]:
    """Words that say nothing about a story's subject at this place: the place's own name
    and, where there are enough stories to tell, words most of them use."""
    counts = Counter(word for told in stories for word in _words(told))
    usual = {w for w, n in counts.items() if len(stories) > 3 and 2 * n > len(stories)}
    return _signature(stories[0].story.place) | usual


def _subject(told: ToldStory, common: frozenset[str]) -> frozenset[str]:
    return _words(told) - common


def produced_row(told: ToldStory) -> dict[str, Any]:
    """A story as its book gave it, before matching: what every later count starts from."""
    return {
        **_settled(told), "title": told.story.title,
        "facts": [
            {
                "claim_id": claim.draft.claim_id, "text": claim.draft.text,
                "book": claim.draft.source.source_id, "span": claim.draft.source.span,
            }
            for claim in told.claims
        ],
    }


def _settled(told: ToldStory) -> dict[str, Any]:
    return {
        "key": told.key, "story_slug": told.story.story_slug, "place": told.story.place,
        "claims": len(told.claims), "beat_type": told.story.beat_type,
    }


def with_own_names(stories: Sequence[ToldStory]) -> list[ToldStory]:
    """One place's stories with slugs unique at the place and claim ids unique in each
    story: two books number their claims alike and can name a story alike."""
    taken: set[str] = set()
    named = []
    for told in stories:
        slug, n = told.story.story_slug, 2
        while slug in taken:
            slug, n = f"{told.story.story_slug}-{n}", n + 1
        taken.add(slug)
        claims = match.with_own_ids(told.claims)
        story = told.story.model_copy(update={
            "story_slug": slug, "claim_ids": [claim.draft.claim_id for claim in claims],
        })
        named.append(ToldStory(told.key, story, claims))
    return named


# ── Records ─────────────────────────────────────────────────────────────────


def _resolution(judged: JudgedClaim) -> dict[str, Any] | None:
    """How a fact was settled beyond its own book: a look-up, or a second book."""
    if judged.corrected_from:
        return {"by": "decided", "decided_by": " ".join(judged.corrected_from),
                "decided_at": judged.corrected_on}
    return {"by": "corroborated"} if judged.also_told_by else None


def claim_record(judged: JudgedClaim) -> dict[str, Any]:
    return {
        "claim_id": judged.draft.claim_id,
        "text": judged.draft.text,
        "kind": judged.draft.kind,
        "status": "resolved",
        "sources": [source.model_dump(mode="json") for source in judged.sources],
        "resolved_value": None,
        "resolution": _resolution(judged),
        "verdict": judged.verdict.model_dump(mode="json"),
    }


#: What a committed record leaves out: every source's book text. The record carries only
#: the pointer; the text is recovered from the local chapter on demand.
_COMMIT_EXCLUDE = {"claims": {"__all__": {"sources": {"__all__": {"span"}}}}}


def beat_record(beat: model.Beat) -> dict[str, Any]:
    """A beat as it is written to the city's files, without its sources' book text."""
    return beat.model_dump(mode="json", exclude=_COMMIT_EXCLUDE)


def assemble_record(city: str, told: ToldStory, narration: JudgedNarration) -> model.Beat:
    """A story's record. One at a place the city's POI file does not name is held until
    a person places it."""
    story = told.story
    review = (
        model.Review(held=True, reason=f"new_poi: {story.place}")
        if story.new_poi
        else narration.review
    )
    return model.Beat(
        beat_id=f"{city}/{model.slug(story.place)}/{story.story_slug}",
        city_name=city,
        poi_name=story.place,
        story_slug=story.story_slug,
        title=story.title,
        beat_type=story.beat_type,
        lenses=list(story.lenses),
        claims=[claim_record(claim) for claim in told.claims],
        narration=narration.narration,
        duration_sec=narration.duration_sec,
        review=review,
        **story.enrichment.model_dump(),
    )


def refuse_edited(city_dir: Path, places: set[str]) -> None:
    """Raise JobRefused when a story at one of `places` was changed by hand since the engine
    wrote it: rebuilding the place would tell its facts twice, and a fix belongs in a
    look-up, which every run respects."""
    edited = sorted(
        row["beat_id"] for row in city_files.edited_rows(city_dir)
        if row.get("poi_name") in places
    )
    if edited:
        raise JobRefused(
            f"these stories were changed by hand since the engine wrote them: {edited}; fix a "
            "story through a look-up, then put the engine's version back or remove it"
        )


def records_left_alone(
    records: Sequence[dict[str, Any]], chapters: set[tuple[str, str]], places: set[str]
) -> list[dict[str, Any]]:
    """The engine's records on disk this job does not replace: those citing none of its
    chapters. Raises JobRefused when one of them is at a place this job writes, since its
    facts were not matched and would be told twice."""
    kept = [
        record for record in records
        if not any(
            (source["source_id"], source["chunk"]) in chapters
            for claim in record["claims"] for source in claim["sources"]
        )
    ]
    clash = sorted({record["poi_name"] for record in kept} & places)
    if clash:
        raise JobRefused(
            "the city already has engine stories from other chapters at "
            f"{clash}; name their book jobs too, so the facts are matched together"
        )
    return kept


# ── The stage ───────────────────────────────────────────────────────────────


class CityStage(Stage):
    """TODAY, MATCH, P4, P5 and P7 over every named book's facts."""

    #: What the job can call, priced before it starts.
    plan = pricing.WRITE_PLAN

    #: Whether a run trusts the look-ups and narrations earlier runs made. A repair redoes
    #: its stories on purpose, so it does not.
    reuses_earlier_work: bool = True

    def read_books(self) -> list[BookFacts]:
        return read_facts(self.job, self.store)

    def open_books(self, books: list[BookFacts]) -> None:
        self.books = books
        self.publishers = sorted({name for book in books for name in book.publishers})
        self.chunks_root = books[0].chunks_root
        self.looked_up = lookups.load(self.city_dir, date.today())
        self.remembered = (
            lookups.load_remembered(self.city_dir, date.today())
            if self.reuses_earlier_work else {}
        )

    def read_stories(self) -> tuple[list[ToldStory], list[dict[str, Any]]]:
        """The stories to write, and the engine's records to leave as they are."""
        stories = placed(
            [told for book in self.books for told in book.stories], load_pois(self.city_dir)
        )
        chapters = {(u.source_id, u.chunk) for book in self.books for u in book.units}
        refuse_edited(self.city_dir, set(by_place(stories)))
        return stories, records_left_alone(
            city_files.load(self.city_dir).engine_records, chapters, set(by_place(stories))
        )

    def run(self, stop_after: str | None = None) -> str:
        """Run every phase, or stop after TODAY; returns the status the job ends with."""
        self.open_books(self.read_books())
        stories, left_alone = self.read_stories()
        self.emit("cost_estimate", estimate(self.client, stories, self.plan).as_dict())
        # A resume runs every phase from the first without saved output again; what those
        # phases queued before is stale, and they queue it afresh.
        rerun_from = next((p for p in CITY_PHASES if self.output(p) is None), None)
        # A phase that had got part of the way keeps what it queued with what it did.
        if rerun_from is not None and not self.so_far(rerun_from):
            self.store.withdraw(self.job.id, rerun_from)
        tellable = self.today(stories)
        if stop_after == "TODAY":
            return "stopped"
        matched = self.match(tellable, stories)
        drafts, matched = self.p4(matched)
        narrations, matched = self.p5(matched, drafts)
        self.p7(matched, narrations, left_alone)
        return "committed"

    # -- TODAY --
    def today(self, stories: Sequence[ToldStory]) -> list[ToldStory]:
        """The stories with each fact told the way its look-up says; see `still_true`."""
        saved = self.output("TODAY")
        if saved is None:
            saved = self._look_up(stories)
        left = []
        for told in stories:
            if told.key in saved["left_out"]:
                continue
            found = {
                claim_id: lookups.Lookup.model_validate(raw)
                for claim_id, raw in saved["found"][told.key].items()
            }
            left.append(ToldStory(told.key, told.story, self._tellable(told, found)))
        return left

    def _tellable(
        self, told: ToldStory, found: dict[str, lookups.Lookup]
    ) -> list[JudgedClaim]:
        """The story's facts as their look-ups say to tell them. A person's look-up outranks
        this run's, which outranks one the engine remembers; a fact none settles is never
        told."""
        kept = []
        for claim in told.claims:
            text, claim_id = claim.draft.text, claim.draft.claim_id
            lookup = (
                self.looked_up.get(text) or found.get(claim_id) or self.remembered.get(text)
            )
            if lookup is not None and (told_as := lookups.settled(claim, lookup)) is not None:
                kept.append(told_as)
        return kept

    def _look_up(self, stories: Sequence[ToldStory]) -> dict[str, Any]:
        """Look up every story's facts, one round per chapter, so a failed round costs at
        most one chapter's answers. A fact a person has looked up, or the engine remembers, is
        not asked again; what this run finds is remembered for the next."""
        output: dict[str, Any] = {
            "asked_on": date.today().isoformat(), "found": {}, "why": {}, "left_out": [],
            **self.so_far("TODAY"),
        }
        asked_on = date.fromisoformat(output["asked_on"])
        for chapter in dict.fromkeys(told.chapter for told in stories):
            batch = [
                told for told in stories
                if told.chapter == chapter and told.key not in output["found"]
                and told.key not in output["left_out"]
            ]
            known = self.remembered | self.looked_up
            questions = {
                told.key: still_true.Question(
                    told.key, told.story.place, told.story.title,
                    tuple(
                        (claim, self._book_sentence(claim)) for claim in told.claims
                        if claim.draft.text not in known
                    ),
                    tuple(
                        tell for claim in told.claims
                        if claim.draft.text in known
                        and (tell := known[claim.draft.text].tell) is not None
                    ),
                )
                for told in batch
            }
            found, unanswered = still_true.ask(
                [q for q in questions.values() if q.facts], asked_on, self.client
            )
            for told in batch:
                if told.key in unanswered:
                    output["left_out"].append(told.key)
                    self._queue_left_out(
                        told, f"not looked up: {unanswered[told.key]}", phase="TODAY",
                        rule="unchecked",
                    )
                    continue
                looked = found.get(told.key, {})
                output["found"][told.key] = {k: dump(x.lookup) for k, x in looked.items()}
                output["why"][told.key] = {k: x.why for k, x in looked.items()}
                for claim in told.claims:
                    if claim.draft.claim_id in looked:
                        self._record_look_up(told, claim, looked[claim.draft.claim_id])
                if not self._tellable(told, {k: x.lookup for k, x in looked.items()}):
                    output["left_out"].append(told.key)
                    self._queue_left_out(
                        told, "no fact in it could be confirmed today", phase="TODAY",
                        rule="nothing_confirmed",
                    )
            self.progress("TODAY", output)
        self.done("TODAY", output)
        lookups.remember(self.city_dir, [
            lookups.Lookup.model_validate(raw)
            for looked in output["found"].values() for raw in looked.values()
        ])
        return output

    def _record_look_up(
        self, told: ToldStory, claim: JudgedClaim, looked: still_true.LookedUp
    ) -> None:
        """Log what a fact's look-up found, for the record: nothing here reaches a story."""
        self.emit("fact_looked_up", {
            "story_slug": told.story.story_slug, "place": told.story.place,
            "claim_id": claim.draft.claim_id, "text": claim.draft.text,
            "label": looked.lookup.label, "tell": looked.lookup.tell,
            "sources": list(looked.lookup.source), "why": looked.why,
        })

    def _queue_fact(
        self, told: ToldStory, claim: JudgedClaim, *, phase: str, reason: str, applied: str
    ) -> None:
        source = claim.draft.source
        self.store.queue(
            phase=phase, job_id=self.job.id, city=self.job.city, kind="fact_doubted",
            story_slug=told.story.story_slug, place=told.story.place, reason=reason,
            shown={
                "place": told.story.place, "story": told.key, "fact": claim.draft.text,
                "book": source.source_id, "as_of": source.as_of, "reason": reason,
            },
            held_back={"claims": int(applied == "left_out"), "duration_sec": 0},
            default={"applied": applied},
        )

    # -- MATCH --
    def match(
        self, stories: Sequence[ToldStory], produced: Sequence[ToldStory]
    ) -> list[ToldStory]:
        """`stories` with each fact told once. `produced` is every story the books gave,
        which is what a later count of them starts from."""
        saved = self.output("MATCH")
        if saved is not None:
            return [
                ToldStory(
                    key=raw["key"], story=Story.model_validate(raw["story"]),
                    claims=[JudgedClaim.model_validate(c) for c in raw["claims"]],
                )
                for raw in saved["stories"]
            ]
        places: dict[str, Any] = self.so_far("MATCH").get("places", {})
        for place, at_place in by_place(stories).items():
            if place not in places:
                places[place] = self._match_place(place, at_place)
                self.progress("MATCH", {"places": places})
        self.done("MATCH", {
            "produced": [produced_row(told) for told in produced],
            "settled": [row for found in places.values() for row in found["settled"]],
            "stories": [row for found in places.values() for row in found["stories"]],
        })
        return self.match(stories, produced)

    def _match_place(self, place: str, at_place: Sequence[ToldStory]) -> dict[str, Any]:
        """One place's stories with each fact told once, and what became of each story."""
        claims = {told.key: told.claims for told in at_place}
        standing: set[str] = set()
        found: list[match.Group] = []
        failures: list[tuple[list[match.Fact], str]] = []
        for _ in range(MATCH_PASSES):
            claims, groups, failure = self._match_once(place, claims, standing)
            found += groups
            if failure is not None:
                failures.append(failure)
            kept_wordings = {
                plays.claim.draft.text for group in groups
                if (plays := match.playing(group)) is not None
            }
            if not kept_wordings:
                break
            standing |= kept_wordings
        disputed = {
            member.ref for group in found if match.playing(group) is None
            for member in group.members
        }
        stories, events = [], []
        for told in at_place:
            if told.claims and not claims[told.key] and all(
                (told.key, claim.draft.claim_id) in disputed for claim in told.claims
            ):
                events.append(("story_left_out", {
                    **_settled(told), "rule": "facts_disagree",
                    "reason": "the books disagree on every fact in it",
                }))
            else:
                stories.append(ToldStory(told.key, told.story, claims[told.key]))
        kept, settled = join_thin_stories(stories)
        events += settled
        # Logged and queued once the place is done, so a stop part-way records nothing twice.
        for facts, reason in failures:
            self._queue_unmatched(place, facts, reason)
        for group in found:
            self._record_group(place, group)
        for kind, payload in events:
            self.emit(kind, payload)
        return {
            "settled": [{"event": kind, **payload} for kind, payload in events],
            "stories": [
                {"key": t.key, "story": dump(t.story), "claims": [dump(c) for c in t.claims]}
                for t in with_own_names(kept)
            ],
        }

    def _match_once(
        self, place: str, claims: dict[str, list[JudgedClaim]], standing: set[str]
    ) -> tuple[
        dict[str, list[JudgedClaim]], list[match.Group], tuple[list[match.Fact], str] | None
    ]:
        """The place's stories after one matching of their facts, the groups found, and the
        facts with the reason when they could not be matched. `standing` are the wordings an
        earlier matching kept to stand for other tellings."""
        facts = [
            match.Fact(
                key, claim, sentence=self._book_sentence(claim),
                stands_for_others=claim.draft.text in standing,
            )
            for key, told in claims.items() for claim in told
        ]
        groups, failure = match.match_place(place, facts, self.client, events=self.emit)
        return (
            match.settle(claims, groups), groups, None if failure is None else (facts, failure)
        )

    def _book_sentence(self, claim: JudgedClaim) -> str:
        """The sentence of its chapter the claim was taken from."""
        source = claim.draft.source
        return next(
            (
                gates.book_sentences(source.span, unit.text)
                for book in self.books for unit in book.units
                if (unit.source_id, unit.chunk) == (source.source_id, source.chunk)
                and gates.locate_raw_span(source.span, unit.text) is not None
            ),
            "",
        )

    def _record_group(self, place: str, found: match.Group) -> None:
        """Log what was matched, every telling with its book, and queue what a person
        has to see."""
        plays = match.playing(found)
        told = [
            {
                "story": member.story, "claim_id": member.claim.draft.claim_id,
                "book": member.claim.draft.source.source_id, "year": member.year,
                "text": member.claim.draft.text, "span": member.claim.draft.source.span,
                "value": value,
            }
            for member, value in zip(
                found.members, found.values or [None] * len(found.members), strict=True
            )
        ]
        shown = {
            "place": place, "relation": found.relation, "why": found.why, "told": told,
            "plays": None if plays is None else plays.claim.draft.text,
        }
        self.emit("facts_matched", shown)
        if found.relation not in ("conflict", "unclear_number"):
            return
        default = None if plays is None else {"applied": "newest_book_plays"}
        self.store.queue(
            phase="MATCH", job_id=self.job.id, city=self.job.city, kind="facts_disagree",
            story_slug=found.keep.story.rsplit(":", 1)[-1], place=place,
            reason="the books disagree: " + " vs ".join(found.values),
            shown=shown, held_back={"claims": 0 if default else 1, "duration_sec": 0},
            default=default,
        )

    def _queue_unmatched(self, place: str, facts: Sequence[match.Fact], reason: str) -> None:
        self.store.queue(
            phase="MATCH", job_id=self.job.id, city=self.job.city, kind="match_failed",
            story_slug="", place=place, reason=reason,
            shown={"place": place, "reason": reason,
                   "facts": [fact.claim.draft.text for fact in facts]},
            held_back={"claims": 0, "duration_sec": 0},
        )

    # -- P4 --
    def p4(
        self, stories: Sequence[ToldStory]
    ) -> tuple[dict[str, NarrationDraft], list[ToldStory]]:
        """Every story's narration, and the stories as they were written: without the facts
        one keeps failing on."""
        saved = self.output("P4")
        if saved is None:
            saved = self._write_all(stories)
        self.reused = {
            key: JudgedNarration.model_validate(raw)
            for key, raw in saved.get("reused", {}).items()
        }
        drafts = {k: NarrationDraft.model_validate(d) for k, d in saved["drafts"].items()}
        return drafts, without_facts(stories, saved["skipped"])

    def _carried_over(self, stories: Sequence[ToldStory]) -> dict[str, Any]:
        """The checked narration of every story whose facts the writer would read exactly as
        an engine story on disk at its place was written from, by story key."""
        if not self.reuses_earlier_work:
            return {}
        written = city_files.load_written(self.city_dir)
        by_print = {
            (record["poi_name"], written[record["beat_id"]]): record
            for record in city_files.load(self.city_dir).engine_records
            if record["beat_id"] in written and not (record.get("review") or {}).get("held")
        }
        carried = {}
        for told in stories:
            record = by_print.get((told.story.place, narrate.written_from(told.claims)))
            if record is None:
                continue
            carried[told.key] = dump(JudgedNarration(
                narration=model.Narration.model_validate(record["narration"]),
                duration_sec=record["duration_sec"], review=model.Review(),
            ))
            self.emit("story_reused", {
                "story_slug": told.story.story_slug, "place": told.story.place,
                "beat_id": record["beat_id"],
            })
        return carried

    def _write_all(self, stories: Sequence[ToldStory]) -> dict[str, Any]:
        output: dict[str, Any] = {
            "drafts": {}, "skipped": {}, "left_out": [], **self.so_far("P4")
        }
        if "reused" not in output:
            output["reused"] = self._carried_over(stories)
        for told in stories:
            if (told.key in output["drafts"] or told.key in output["left_out"]
                    or told.key in output["reused"]):
                continue
            draft, held = self._write(told)
            if draft is None:
                draft, held = self._write(told)
            if draft is None and (failing := facts_failed_on(told, held.failed_on)):
                [shorter] = without_facts([told], {told.key: failing})
                draft, _ = self._write(shorter)
                if draft is not None:
                    output["skipped"][told.key] = failing
                    self._record_skipped(told, failing, held.reason, phase="P4")
            if draft is None:
                self._queue_left_out(told, held.reason, phase="P4")
                output["left_out"].append(told.key)
            else:
                output["drafts"][told.key] = dump(draft)
            self.progress("P4", output)
        self.done("P4", output)
        return output

    def _write(self, told: ToldStory) -> tuple[NarrationDraft | None, BeatHeld | None]:
        """The story's narration, or what held it."""
        try:
            return narrate.narrate(
                told.story, told.claims, self.client, events=self.emit,
                publishers=self.publishers, passages=self._passages(told),
            ), None
        except BeatHeld as held:
            return None, held

    def _record_skipped(
        self, told: ToldStory, failing: Sequence[str], reason: str, *, phase: str
    ) -> None:
        for claim in told.claims:
            if claim.draft.claim_id in failing:
                self.emit("fact_skipped", {
                    "story_slug": told.story.story_slug, "claim_id": claim.draft.claim_id,
                    "text": claim.draft.text, "reason": reason,
                })
                self._queue_fact(
                    told, claim, phase=phase, applied="left_out",
                    reason=f"no sentence telling it passed the checks: {reason}",
                )

    def _passages(self, told: ToldStory) -> list[str]:
        """Every chapter the story's claims cite, once each."""
        cited = {(s.source_id, s.chunk) for claim in told.claims for s in claim.sources}
        return [
            unit.text for book in self.books for unit in book.units
            if (unit.source_id, unit.chunk) in cited
        ]

    # -- P5 --
    def p5(
        self, stories: Sequence[ToldStory], drafts: dict[str, NarrationDraft]
    ) -> tuple[dict[str, JudgedNarration], list[ToldStory]]:
        """Every story's checked narration, and the stories as they are told: without the
        facts one keeps failing on."""
        saved = self.output("P5")
        if saved is None:
            saved = self._check_all(stories, drafts)
        narrations = {
            k: JudgedNarration.model_validate(n) for k, n in saved["narrations"].items()
        }
        return narrations | self.reused, without_facts(stories, saved["skipped"])

    def _check_all(
        self, stories: Sequence[ToldStory], drafts: dict[str, NarrationDraft]
    ) -> dict[str, Any]:
        output: dict[str, Any] = {
            "narrations": {}, "skipped": {}, "chapters": [], "first_check": None,
            **self.so_far("P5"),
        }
        written = [
            told for told in stories
            if told.key in drafts and told.chapter not in output["chapters"]
        ]
        # One round per chapter, so a failed round costs at most one chapter's stories.
        for chapter in dict.fromkeys(told.chapter for told in written):
            self._check_chapter([t for t in written if t.chapter == chapter], drafts, output)
            output["chapters"].append(chapter)
            output["first_check"] = None
            self.progress("P5", output)
        self.done("P5", output)
        return output

    def _check_chapter(
        self, batch: Sequence[ToldStory], drafts: dict[str, NarrationDraft],
        output: dict[str, Any],
    ) -> None:
        """Check one chapter's stories into `output`. A held one is written afresh and
        checked again, then once more without the facts it failed on."""
        if output["first_check"] is None:
            judged, failed = self._check(batch, drafts)
            output["first_check"] = {
                "judged": {key: dump(found) for key, found in judged.items()}, "failed": failed,
            }
            self.progress("P5", output)
        judged = {
            key: JudgedNarration.model_validate(raw)
            for key, raw in output["first_check"]["judged"].items()
        }
        failed = output["first_check"]["failed"]
        again = []
        for told in batch:
            if failed.get(told.key) == judge_narration.OUT_OF_DATE:
                self._queue_left_out(told, failed[told.key], phase="P5", rule="out_of_date")
            elif told.key in failed or judged[told.key].review.held:
                again.append(told)
            else:
                output["narrations"][told.key] = dump(judged[told.key])
        fresh, held = self._write_and_check(again)
        shorter, skipping = [], {}
        for told in again:
            if told.key in fresh:
                output["narrations"][told.key] = dump(fresh[told.key])
                self.emit("story_rewritten", {"story_slug": told.story.story_slug})
                continue
            before = judged.get(told.key)
            failing = facts_failed_on(
                told, held[told.key] or (before.failed_on if before else ())
            )
            if failing:
                skipping[told.key] = failing
                shorter += without_facts([told], skipping)
        passed, _held = self._write_and_check(shorter)
        for told in again:
            if told.key in fresh:
                continue
            before = judged.get(told.key)
            reason = failed.get(told.key) or (before.review.reason if before else "") or ""
            if told.key in passed:
                output["narrations"][told.key] = dump(passed[told.key])
                output["skipped"][told.key] = skipping[told.key]
                self._record_skipped(told, skipping[told.key], reason, phase="P5")
            else:
                self._queue_left_out(told, reason, phase="P5", narration=before)

    def _write_and_check(
        self, stories: Sequence[ToldStory]
    ) -> tuple[dict[str, JudgedNarration], dict[str, tuple[str, ...]]]:
        """The stories that pass when written from the start, and what each other one
        failed on, as far as it is known."""
        drafts: dict[str, NarrationDraft] = {}
        held: dict[str, tuple[str, ...]] = {}
        for told in stories:
            draft, stopped = self._write(told)
            if draft is None:
                held[told.key] = stopped.failed_on
            else:
                drafts[told.key] = draft
        judged, _failed = self._check([t for t in stories if t.key in drafts], drafts)
        passed = {key: result for key, result in judged.items() if not result.review.held}
        for key in drafts:
            if key not in passed:
                held[key] = judged[key].failed_on if key in judged else ()
        return passed, held

    def _check(
        self, stories: Sequence[ToldStory], drafts: dict[str, NarrationDraft]
    ) -> tuple[dict[str, JudgedNarration], dict[str, str]]:
        return judge_narration.check_stories(
            [
                StoryToCheck(t.key, t.story, drafts[t.key], t.claims, self._passages(t))
                for t in stories
            ],
            self.client, events=self.emit, publishers=self.publishers,
        )

    def _queue_left_out(
        self, told: ToldStory, reason: str, *, phase: str, rule: str = "narration",
        narration: JudgedNarration | None = None,
    ) -> None:
        """Record a story that could not be told, whole, so it can be written again."""
        self.emit("story_left_out", {**_settled(told), "rule": rule, "reason": reason})
        self.store.queue(
            phase=phase, job_id=self.job.id, city=self.job.city, kind="narration_held",
            story_slug=told.story.story_slug, place=told.story.place, reason=reason,
            shown={
                "story": dump(told.story),
                "claims": [claim.draft.text for claim in told.claims],
                "judged_claims": [dump(claim) for claim in told.claims],
                "narration": narration.narration.text if narration else None,
                "phase": phase,
                "reason": reason,
            },
            held_back={
                "claims": len(told.claims),
                "duration_sec": narration.duration_sec if narration else 0,
            },
            default={"applied": "left_out"},
        )

    # -- P7 --
    def p7(
        self, stories: Sequence[ToldStory], narrations: dict[str, JudgedNarration],
        left_alone: list[dict[str, Any]],
    ) -> None:
        """Check every record and write the city's files; nothing reaches disk unless the
        whole file passes."""
        if self.output("P7") is not None:
            return
        beats: dict[str, model.Beat] = {}
        for told in stories:
            if told.key not in narrations:
                continue
            beats[told.key] = beat = assemble_record(self.job.city, told, narrations[told.key])
            if told.story.new_poi:
                self._queue_story(
                    "new_place", beat, f"new_poi: {told.story.place}", {"beat": dump(beat)}
                )
        records = {beat.beat_id: beat_record(beat) for beat in beats.values()}
        everything = [*left_alone, *records.values()]
        held = held_at_commit(
            model.validate(everything, chunks_root=self.chunks_root), set(records)
        )
        writing = [r for r in everything if r["beat_id"] not in held]
        errors = model.validate(writing, chunks_root=self.chunks_root)
        if errors:
            raise RuntimeError(
                f"the validator refused the file ({len(errors)} error(s)); nothing reached "
                "disk: " + "; ".join(errors[:5])
            )
        self.city_dir.mkdir(parents=True, exist_ok=True)
        city_files.commit(self.city_dir, writing, self._book_log(beats), self.chunks_root)
        kept = {record["beat_id"] for record in writing}
        city_files.save_written(self.city_dir, {
            **{
                beat_id: fingerprint
                for beat_id, fingerprint in city_files.load_written(self.city_dir).items()
                if beat_id in kept
            },
            **{
                beat.beat_id: narrate.written_from(told.claims)
                for told in stories
                if (beat := beats.get(told.key)) is not None and beat.beat_id not in held
            },
        })
        for key, beat in beats.items():
            if beat.beat_id in held:
                found = held[beat.beat_id]
                self._queue_story(
                    "commit_held", beat, "; ".join(found),
                    {"beat": records[beat.beat_id], "errors": found},
                )
                self.emit("story_left_out", {
                    "key": key, "story_slug": beat.story_slug, "place": beat.poi_name,
                    "rule": "commit_check", "reason": "; ".join(found),
                })
        self.done("P7", {
            "beats_path": str(self.city_dir / city_files.BEATS_FILE),
            "written": {key: b.beat_id for key, b in beats.items() if b.beat_id not in held},
            "waiting": [key for key, b in beats.items() if b.review and b.review.held],
        })

    def _book_log(self, beats: dict[str, model.Beat]) -> dict[str, Any]:
        """The city's book log with one entry per book this job wrote from."""
        path = self.city_dir / city_files.LOG_FILE
        log = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.is_file()
            else {"city": self.job.city, "books_processed": []}
        )
        # A book written again replaces its entry, so each book is listed once.
        logged = {book.job.id for book in self.books}
        log["books_processed"] = [
            entry for entry in log["books_processed"]
            if entry.get("facts_job_id") not in logged
        ]
        for book in self.books:
            log["books_processed"].append({
                "book_title": book.title,
                "author": book.author,
                "book_slug": Path(book.job.source.chunk_dir or "").name,
                "job_id": self.job.id,
                "facts_job_id": book.job.id,
                "as_of": book.job.as_of,
                "rights_basis": book.job.rights_basis,
                "chunks_processed": [
                    self._chapter_entry(book, chunk, beats)
                    for chunk in dict.fromkeys(unit.chunk for unit in book.units)
                ],
            })
        return log

    @staticmethod
    def _chapter_entry(
        book: BookFacts, chunk: str, beats: dict[str, model.Beat]
    ) -> dict[str, Any]:
        parts = {unit.key for unit in book.units if unit.chunk == chunk}
        written = [beat for key, beat in beats.items() if key.rsplit(":", 1)[0] in parts]
        return {
            "chunk": chunk,
            "beats_extracted": len(written),
            "pois_touched": sorted({beat.poi_name for beat in written}),
        }

    def _queue_story(
        self, kind: Any, beat: model.Beat, reason: str, shown: dict[str, Any]
    ) -> None:
        self.store.queue(
            phase="P7", job_id=self.job.id, city=self.job.city, kind=kind,
            story_slug=beat.story_slug, place=beat.poi_name, reason=reason,
            shown={**shown, "reason": reason},
            held_back={"claims": len(beat.claims), "duration_sec": beat.duration_sec},
        )


def estimate(
    client: Any, stories: Sequence[ToldStory],
    plan: Sequence[pricing.PlanRow] = pricing.WRITE_PLAN,
) -> Any:
    """The projected cost of `plan` over `stories`; arms the client."""
    return pricing.estimate_write(
        client,
        {place: [t.claims for t in told] for place, told in by_place(stories).items()},
        plan,
    )


def held_at_commit(errors: Sequence[str], mine: set[str]) -> dict[str, list[str]]:
    """The stories among `mine` that fail only checks in HOLDABLE_AT_COMMIT, by beat id
    with their errors; {} when anything else is wrong, so the whole file is refused."""
    failing: dict[str, list[str]] = {}
    for error in errors:
        code, _, rest = error.partition(" ")
        label = rest.split(":", 1)[0]
        if code not in HOLDABLE_AT_COMMIT or label not in mine:
            return {}
        failing.setdefault(label, []).append(error)
    return failing
