"""Tests for src/ingest/write.py: a city's stories written once from two books' facts.

Two small made-up books give facts about one museum. Their finished book jobs are set up
by hand and the city's job runs end to end on the mock client into a per-test folder; no
network, no spend."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.ingest_job as ingest_job
from src.ingest import (
    city_files,
    jobs,
    judge_narration,
    llm,
    lookups,
    model,
    narrate,
    prompts,
    run,
    still_true,
    write,
)
from src.ingest.decompose import ClaimDraft
from src.ingest.group import Enrichment, Story
from src.ingest.judge_claims import JudgedClaim
from src.ingest.unit import load_unit

CITY = "new_york"
PLACE = "Harbour Museum"
AUTHOR = llm.ROLE_MODEL["author"]
CHECKER = "claude-opus-5-5-20260601"
MATCHER = "claude-sonnet-5-20260601"

BOOKS = {
    "book-a": (2022, "The museum opened its doors in 1931. A shipping heiress paid for the "
                     "whole building. Its tower once held a working harbour light."),
    "book-b": (2024, "Opened in 1931 beside the old ferry slip, the museum keeps forty ship "
                     "models. Sailors carved most of them during long voyages."),
}
A_FACTS = ["The museum opened in 1931.", "A shipping heiress paid for the building.",
           "The tower once held a working harbour light."]
A_SPANS = ["The museum opened its doors in 1931.", "A shipping heiress paid for the whole "
           "building.", "Its tower once held a working harbour light."]
B_FACTS = ["The museum opened in 1931 beside the old ferry slip.",
           "The museum keeps forty ship models.", "Sailors carved most of the ship models."]
B_SPANS = ["Opened in 1931 beside the old ferry slip", "the museum keeps forty ship models.",
           "Sailors carved most of them during long voyages."]

A_KEY, B_KEY = "book-a-ch1:the-heiress", "book-b-ch1:the-ship-models"
A_TEXT = ("It welcomed its first visitors beside the old ferry slip in 1931. "
          "An heiress to a shipping fortune paid. The tower had a harbour light once.")
B_TEXT = "Forty model ships are kept here. Most were carved by sailors."


class City:
    """Two finished book jobs and everything a city job over them needs."""

    def __init__(
        self, tmp_path: Path, *, new_place: bool = False, store: jobs.IngestJobStore | None = None,
        places: dict[str, str] | None = None,
    ) -> None:
        self.books, self.data = tmp_path / "Books" / CITY, tmp_path / "data"
        self.store = store or jobs.IngestJobStore()
        self.units, self.claims, self.book_jobs = {}, {}, []
        for book, title, slug, facts, spans in (
            ("book-a", "The Heiress", "the-heiress", A_FACTS, A_SPANS),
            ("book-b", "The Ship Models", "the-ship-models", B_FACTS, B_SPANS),
        ):
            as_of, text = BOOKS[book]
            (self.books / book).mkdir(parents=True)
            (self.books / book / "ch1.txt").write_text(text, encoding="utf-8")
            (self.books / book / "manifest.json").write_text(json.dumps({
                "book_title": book, "author": "A. Writer", "publisher": "Quay Press",
                "chunks": [{"filename": "ch1.txt", "section_title": "Harbour"}],
            }), encoding="utf-8")
            unit = load_unit(self.books, city=CITY, source_id=book, chunk="ch1", as_of=as_of,
                             rights_basis="owned_copy")
            claims = [self._claim(unit, n, *pair)
                      for n, pair in enumerate(zip(facts, spans, strict=True), 1)]
            story = Story(
                title=title, story_slug=slug, place=(places or {}).get(book, PLACE),
                new_poi=new_place,
                lenses=["hidden_history"], beat_type="anecdote", enrichment=Enrichment(),
                claim_ids=[c.draft.claim_id for c in claims],
            )
            job = self.store.create(
                city=CITY, source={"kind": "book", "chunk_dir": str(self.books / book)},
                as_of=as_of, rights_basis="owned_copy",
            )
            self.store.set_phase(job.id, "P0", {
                "units": [unit.model_dump(mode="json")], "publishers": ["Quay Press"],
                "chunks_root": str(self.books), "book_title": book, "author": "A. Writer",
            })
            self.store.set_phase(job.id, "P3", {
                "stories": {unit.key: [story.model_dump(mode="json")]},
                "judged": {unit.key: {slug: [c.model_dump(mode="json") for c in claims]}},
            })
            self.units[book], self.claims[book] = unit, claims
            self.book_jobs.append(job.id)

    @staticmethod
    def _claim(unit, n: int, text: str, span: str) -> JudgedClaim:
        source = unit.source(span)
        return JudgedClaim(
            draft=ClaimDraft(claim_id=f"c{n:02d}", text=text, kind="state", source=source),
            verdict=model.Verdict(judge_model="claude-haiku-4-5", entailed=True,
                                  bound_to=model.bind(text, source.span)),
        )

    def run(
        self, *, groups: list[dict], told: list[str], checks: list[tuple], again: list[dict] = (),
        temporary: tuple[str, ...] = (), looked: dict[str, dict[str, dict]] | None = None,
        books: list[str] | None = None,
    ) -> jobs.IngestJob:
        """A city job: the matcher's groups in its two looks, the author's narrations in
        call order, and one `(key, narration, claim texts, attempt, flags)` per story check.
        `looked` gives, by story key and fact handle, what the look-up says of a fact; every
        other fact is confirmed in its book's words.
        `temporary` names the stories the check finds are only about something temporary.
        `books` are the book jobs it writes from; every book when None."""
        self.client = self._client(groups, again, told, checks, temporary, looked or {})
        job = self.store.create(
            city=CITY, source={"kind": "facts", "jobs": books or self.book_jobs}
        )
        self.job_id = job.id
        run.run_job(job.id, self.store, self.client, data_root=self.data)
        return job

    def add_book(
        self, book: str, *, groups: list[dict], told: list[str], checks: list[tuple],
    ) -> jobs.IngestJob:
        """Add one of the two books to the city's stories, the way `--add-book` does."""
        added = self.book_jobs[["book-a", "book-b"].index(book)]
        self.client = self._client(groups, [], told, checks, (), {})
        earlier = ingest_job.earlier_books(self.data / CITY)
        job = self.store.create(city=CITY, source={
            "kind": "add_book", "jobs": [*earlier, added], "adds": added,
        })
        self.job_id = job.id
        run.run_job(job.id, self.store, self.client, data_root=self.data)
        return job

    def _client(self, groups, again, told, checks, temporary, looked) -> llm.MockClient:
        return llm.MockClient(
            lambda _k, _p: None,
            answers={
                "merge_judge": [
                    llm.MockAnswer(json.dumps({"groups": g}), MATCHER) for g in (groups, again)
                ],
                "author": [llm.MockAnswer(json.dumps({"narration": t}), AUTHOR) for t in told],
            },
            batch_answers=self.today_answers(looked) | {
                judge_narration.check_custom_id(
                    key, self._draft(text, facts), attempt
                ): llm.MockAnswer(json.dumps(
                    {"flags": flags, "only_temporary": key in temporary}), CHECKER)
                for key, text, facts, attempt, flags in checks
            },
        )

    def today_answers(self, looked: dict[str, dict[str, dict]]) -> dict[str, llm.MockAnswer]:
        """The look-up's answer for each story, over the facts nobody has settled: no person
        and no earlier run of the engine."""
        known = lookups.load(self.data / CITY, date.today()) | lookups.load_remembered(
            self.data / CITY, date.today()
        )
        answers = {}
        for key, book in ((A_KEY, "book-a"), (B_KEY, "book-b")):
            asked = [c for c in self.claims[book] if c.draft.text not in known]
            settled = tuple(known[c.draft.text].tell for c in self.claims[book]
                            if c.draft.text in known and known[c.draft.text].tell is not None)
            answers[still_true.custom_id(question(key, asked, settled), 1)] = look_up_answer(
                asked, looked.get(key, {})
            )
        return answers

    def phases(self) -> dict:
        return self.store.get(self.job_id).phases

    @staticmethod
    def _draft(text: str, facts: list[str]) -> narrate.NarrationDraft:
        return narrate.NarrationDraft(
            text=text, author_model=AUTHOR, duration_sec=0,
            claims_hash=model.claims_hash([{"text": t, "status": "resolved"} for t in facts]),
        )

    def records(self) -> list[dict]:
        return city_files.load(self.data / CITY).engine_records


def question(
    key: str, claims: list[JudgedClaim], settled: tuple[str, ...] = ()
) -> still_true.Question:
    """The look-up question a story's facts make; its id depends on the key, the facts and
    what is already settled in the story."""
    return still_true.Question(key, PLACE, "", tuple((c, "") for c in claims), settled)


def look_up_answer(claims: list[JudgedClaim], looked: dict[str, dict]) -> llm.MockAnswer:
    """The checker's answer: each fact confirmed in its book's words unless `looked` says
    otherwise for its handle (`f01`, ...)."""
    entries = [
        {"fact": f"f{n:02d}", "label": "fact", "tell": claim.draft.text,
         "sources": [HARBOUR], "why": "w", **looked.get(f"f{n:02d}", {})}
        for n, claim in enumerate(claims, 1)
    ]
    return llm.MockAnswer(json.dumps({"facts": entries}), CHECKER, web_searches=2)


def gone() -> dict:
    return {"label": "left_out", "tell": "", "sources": []}


HARBOUR = "https://example.org/harbour"

#: Both books give the opening; book B says more. Each story has two facts of its own, so
#: the story the kept wording came from would tell it on a tie.
OPENING = {"members": ["f01", "f04"], "why": "both give the opening", "relation": "fuller",
           "keep": "f04", "values": []}
A_LEFT, B_ALL = A_FACTS[1:], B_FACTS
A_ALONE = "An heiress to a shipping fortune paid. The tower had a harbour light once."
B_FULL = ("It welcomed its first visitors beside the old ferry slip in 1931. "
          "Forty model ships are kept here. Most were carved by sailors.")
PASSING = [(A_KEY, A_ALONE, A_LEFT, 1, []), (B_KEY, B_FULL, B_ALL, 1, [])]


def flag(sentence: str) -> dict:
    return {"sentence": sentence, "why": "no fact says so", "kind": "unsupported"}


def test_a_fact_two_books_give_is_told_once_and_every_story_is_written_once(tmp_path):
    city = City(tmp_path)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    records = {r["story_slug"]: r for r in city.records()}
    assert [c["text"] for c in records["the-heiress"]["claims"]] == A_LEFT
    assert [c["text"] for c in records["the-ship-models"]["claims"]] == B_ALL
    # Two looks at the place's facts, one write per story, one round of checks per book.
    assert [phase for _role, phase in city.client.calls] == [
        "TODAY", "TODAY", "MATCH", "MATCH", "P4", "P4", "P5", "P5"
    ]
    assert records["the-ship-models"]["narration"]["verdict"]["judge_model"] == CHECKER
    assert city.store.items() == []
    log = json.loads((city.data / CITY / "book-log.json").read_text())
    assert [b["book_slug"] for b in log["books_processed"]] == ["book-a", "book-b"]
    assert [b["as_of"] for b in log["books_processed"]] == [2022, 2024]


def test_two_books_saying_exactly_the_same_are_both_listed(tmp_path):
    city = City(tmp_path)
    same = {**OPENING, "relation": "same"}
    job = city.run(groups=[same], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    opening = next(r for r in city.records() if r["story_slug"] == "the-ship-models")["claims"][0]
    assert [s["source_id"] for s in opening["sources"]] == ["book-b", "book-a"]
    assert opening["resolution"]["by"] == "corroborated"


def test_a_fixed_fact_the_books_disagree_on_waits_for_a_person_and_plays_nowhere(tmp_path):
    city = City(tmp_path)
    clash = {**OPENING, "relation": "conflict", "values": ["1931", "1932"]}
    job = city.run(groups=[clash], told=[A_ALONE, B_TEXT], checks=[
        PASSING[0], (B_KEY, B_TEXT, B_FACTS[1:], 1, []),
    ])
    assert job.status == "committed", job.error
    told = [c["text"] for r in city.records() for c in r["claims"]]
    assert A_FACTS[0] not in told and B_FACTS[0] not in told
    [item] = city.store.for_review(CITY)
    assert (item.kind, item.reason) == ("facts_disagree", "the books disagree: 1931 vs 1932")
    assert [t["book"] for t in item.shown["told"]] == ["book-a", "book-b"]


def test_an_unclear_number_plays_from_the_newest_book_and_needs_nobody(tmp_path):
    city = City(tmp_path)
    unclear = {**OPENING, "relation": "unclear_number", "keep": "f01", "values": ["1", "2"]}
    city.run(groups=[unclear], told=[A_ALONE, B_FULL], checks=[])
    # The keep named book A, but book B is newer; on the tie the story of the judge's
    # keep tells it, in book B's words.
    stories = {s["key"]: s for s in city.phases()["MATCH"]["stories"]}
    assert stories[A_KEY]["claims"][0]["draft"]["text"] == B_FACTS[0]
    [item] = city.store.items(CITY)
    assert item.default == {"applied": "newest_book_plays"}
    assert city.store.for_review(CITY) == []


def test_a_story_flagged_once_is_rewritten_and_checked_again(tmp_path):
    city = City(tmp_path)
    wrong = "An heiress built it in a year. The tower had a harbour light once."
    job = city.run(groups=[OPENING], told=[wrong, B_FULL, A_ALONE], checks=[
        (A_KEY, wrong, A_LEFT, 1, [flag("An heiress built it in a year.")]),
        (A_KEY, A_ALONE, A_LEFT, 2, []), PASSING[1],
    ])
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert heiress["narration"]["text"] == A_ALONE
    refused = [e.data["sentence"] for e in job.events if e.message == "sentence_refused"]
    assert refused == ["An heiress built it in a year."]


def test_a_story_flagged_again_and_again_is_left_out_and_recorded_whole(tmp_path):
    city = City(tmp_path)
    wrong = "An heiress built it in a year. The tower had a harbour light once."
    bad = [flag("An heiress built it in a year.")]
    job = city.run(
        groups=[OPENING], told=[wrong, B_FULL, wrong, wrong, wrong],
        checks=[(A_KEY, wrong, A_LEFT, 1, bad), (A_KEY, wrong, A_LEFT, 2, bad), PASSING[1]],
    )
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city.records()] == ["the-ship-models"]
    [item] = city.store.items(CITY)
    assert (item.kind, item.default) == ("narration_held", {"applied": "left_out"})
    assert item.shown["claims"] == A_LEFT
    assert item.shown["narration"] == wrong


def test_a_story_at_an_unknown_place_is_written_but_held(tmp_path):
    city = City(tmp_path, new_place=True)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    assert all(r["review"]["held"] for r in city.records())
    assert json.loads((city.data / CITY / "beats.json").read_text()) == []
    assert {i.kind for i in city.store.for_review(CITY)} == {"new_place"}


def test_a_place_added_since_the_book_was_read_lets_its_stories_play(tmp_path):
    city = City(tmp_path, new_place=True)
    (city.data / CITY).mkdir(parents=True)
    (city.data / CITY / "poi-raw.json").write_text(json.dumps(
        [{"name": "Museum of the Harbour", "name_variations": [PLACE]}]), encoding="utf-8")
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    assert {r["poi_name"] for r in city.records()} == {"Museum of the Harbour"}
    assert not any(r["review"]["held"] for r in city.records())
    assert city.store.for_review(CITY) == []


def test_a_second_run_over_the_same_books_replaces_its_stories(tmp_path):
    city = City(tmp_path)
    for _ in range(2):
        job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
        assert job.status == "committed", job.error
    assert sorted(r["story_slug"] for r in city.records()) == ["the-heiress", "the-ship-models"]
    assert len(json.loads((city.data / CITY / "beats.json").read_text())) == 2


def test_writing_one_book_over_anothers_place_is_refused(tmp_path):
    """Its facts would not be matched with the stories already there."""
    city = City(tmp_path)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    city.book_jobs = city.book_jobs[:1]
    # Book B's own story cites only book B; book A alone may not write beside it.
    job = city.run(groups=[], told=[], checks=[])
    assert job.status == "error"
    assert "name their book jobs too" in job.error
    assert len(city.records()) == 2


def test_a_job_that_dies_resumes_after_its_last_finished_phase(tmp_path):
    city = City(tmp_path)
    job = city.run(groups=[OPENING], told=[A_ALONE], checks=PASSING)  # no second narration
    assert job.status == "error"
    assert list(city.phases()) == ["TODAY", "MATCH"]
    city.client = llm.MockClient(
        lambda _k, _p: None,
        answers={"author": [llm.MockAnswer(json.dumps({"narration": B_FULL}), AUTHOR)]},
        batch_answers={
            judge_narration.check_custom_id(key, city._draft(text, facts), n):
                llm.MockAnswer(json.dumps(
                    {"flags": [], "only_temporary": False}), CHECKER)
            for key, text, facts, n, _flags in PASSING
        },
    )
    run.run_job(job.id, city.store, city.client, data_root=city.data)
    assert job.status == "committed", job.error
    assert ("merge_judge", "MATCH") not in city.client.calls


def test_a_phase_that_dies_part_way_never_repeats_what_it_finished(tmp_path):
    """The second book's check has no answer, so the job dies there. The resume writes no
    story again and checks only that book."""
    folder = tmp_path / "data" / CITY / "jobs"
    city = City(tmp_path, store=ingest_job._PrintingStore(folder))
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING[:1])
    assert job.status == "error"
    for job_id in (*city.book_jobs, job.id):
        city.store.write_job_file(city.store.get(job_id), {}, folder.parent)

    fresh = ingest_job._PrintingStore(folder)
    for job_id in (*city.book_jobs, job.id):
        fresh.restore(job_id)
    key, text, facts, attempt, _flags = PASSING[1]
    client = llm.MockClient(lambda _k, _p: None, batch_answers={
        judge_narration.check_custom_id(key, city._draft(text, facts), attempt):
            llm.MockAnswer(json.dumps({"flags": [], "only_temporary": False}), CHECKER)
    })
    run.run_job(job.id, fresh, client, data_root=city.data)

    assert fresh.get(job.id).status == "committed", fresh.get(job.id).error
    assert [phase for _role, phase in client.calls] == ["P5"]
    assert len(city.records()) == 2
    assert not list((folder / job.id / "partial").glob("*.json"))


@pytest.mark.parametrize(("change", "why"), [
    (lambda c: c.book_jobs.append("nope"), "unknown book job"),
    (lambda c: c.book_jobs.append(c.book_jobs[0]), "read the same chapter"),
    (lambda c: c.store.get(c.book_jobs[0]).phases.pop("P3"), "no checked facts yet"),
])
def test_books_that_cannot_be_matched_stop_the_job_before_any_call(tmp_path, change, why):
    city = City(tmp_path)
    change(city)
    job = city.run(groups=[], told=[], checks=[])
    assert job.status == "error" and why in job.error
    assert city.client.calls == []


def _errors_for(slug: str, error: str):
    """`model.validate` with one more error while a story named `slug` is in the file."""
    real = model.validate

    def validate(records, chunks_root=None):
        found = [f"{error} {r['beat_id']}: planted" for r in records
                 if r["story_slug"] == slug]
        return [*real(records, chunks_root=chunks_root), *found]

    return validate


def test_a_story_the_commit_check_holds_is_queued_and_the_rest_is_written(tmp_path, monkeypatch):
    city = City(tmp_path)
    monkeypatch.setattr(model, "validate", _errors_for("the-heiress", "NARRATION_LIFT"))
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city.records()] == ["the-ship-models"]
    assert [i.kind for i in city.store.for_review(CITY)] == ["commit_held"]
    assert list(city.phases()["P7"]["written"]) == [B_KEY]


def test_any_other_commit_error_refuses_the_whole_file(tmp_path, monkeypatch):
    city = City(tmp_path)
    monkeypatch.setattr(model, "validate", _errors_for("the-heiress", "VERDICT_UNBOUND"))
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "error" and "nothing reached disk" in job.error
    assert city.records() == []


# ── Thin stories and names ─────────────────────────────────────────────────


def test_a_second_look_catches_what_the_first_groups_hid(tmp_path):
    """A fact is in one group at most, so one that also repeats a third is only caught once
    the first match is settled."""
    city = City(tmp_path)
    # After the first look: the heiress, the light, then book B's three facts.
    again = [{"members": ["f01", "f04"], "why": "w", "relation": "overlap", "keep": "f04",
              "values": []}]
    city.run(groups=[OPENING], told=[], checks=[], again=again)
    stories = {s["key"]: [c["draft"]["text"] for c in s["claims"]]
               for s in city.phases()["MATCH"]["stories"]}
    assert A_FACTS[1] not in [text for told in stories.values() for text in told]
    assert [e.message for e in city.store.get(city.job_id).events].count("facts_matched") == 2


def test_a_story_only_about_something_temporary_does_not_play(tmp_path):
    city = City(tmp_path)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING, temporary=(A_KEY,))
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city.records()] == ["the-ship-models"]
    [item] = city.store.items(CITY)
    assert item.reason.startswith("out_of_date") and item.default == {"applied": "left_out"}


def _about(slug: str, *texts: str) -> write.ToldStory:
    base = _judged_claim()
    claims = [
        base.model_copy(update={"draft": base.draft.model_copy(
            update={"claim_id": f"c{n:02d}", "text": text})})
        for n, text in enumerate(texts, 1)
    ]
    return write.ToldStory(slug, Story(
        title=slug.replace("-", " "), story_slug=slug, place=PLACE, new_poi=False,
        lenses=["hidden_history"], beat_type="anecdote", enrichment=Enrichment(), claim_ids=[],
    ), claims)


def _judged_claim() -> JudgedClaim:
    source = model.Source(source_id="book-a", chunk="ch1", span="s", as_of=2022,
                          rights_basis="owned_copy")
    return JudgedClaim(
        draft=ClaimDraft(claim_id="c01", text="t", kind="state", source=source),
        verdict=model.Verdict(judge_model="j", entailed=True, bound_to="b"),
    )


TEMPLE = _about("the-temple", "Workers moved the sandstone temple of Isis stone by stone.",
                "The sandstone temple honours Isis.")
PAINTINGS = _about("the-paintings", "Seven hundred paintings hang upstairs.",
                   "Rembrandt painted several of the portraits.",
                   "One portrait shows an enslaved assistant.")


def test_a_thin_story_joins_the_one_on_its_subject_not_the_longest():
    thin = _about("sunny-atrium", "The sandstone temple of Isis stands in a sunny atrium.")
    kept, events = write.join_thin_stories([PAINTINGS, thin, TEMPLE])
    assert {t.key: len(t.claims) for t in kept} == {"the-paintings": 3, "the-temple": 3}
    assert [(kind, p.get("into")) for kind, p in events] == [("story_joined", "the-temple")]


def test_a_thin_story_on_a_subject_of_its_own_plays_alone():
    thin = _about("the-armour", "Knights' armour fills a long gallery.")
    for others in ([PAINTINGS, TEMPLE], []):
        kept, events = write.join_thin_stories([*others, thin])
        assert kept[-1].story.beat_type == "sidebar"
        assert not model.arc_too_short("sidebar", 1)
        assert [kind for kind, _ in events] == ["story_stands_alone"]


def test_a_story_whose_facts_are_all_told_elsewhere_is_gone():
    kept, events = write.join_thin_stories([TEMPLE, _about("empty")])
    assert kept == [TEMPLE]
    assert [kind for kind, _ in events] == ["story_told_elsewhere"]


def _told(tmp_path, *sizes: int) -> list[write.ToldStory]:
    claims = City(tmp_path).claims["book-a"]
    return [
        write.ToldStory(f"ch:{n}", Story(
            title=f"S{n}", story_slug="same-name", place=PLACE, new_poi=False,
            lenses=["hidden_history"], beat_type="anecdote", enrichment=Enrichment(),
            claim_ids=[],
        ), claims[:size])
        for n, size in enumerate(sizes)
    ]


def test_stories_of_two_books_never_share_a_name_or_a_fact_id(tmp_path):
    one, other = _told(tmp_path, 2, 2)
    named = write.with_own_names([
        write.ToldStory(one.key, one.story, [*one.claims, *other.claims]), other,
    ])
    assert [told.story.story_slug for told in named] == ["same-name", "same-name-2"]
    assert named[0].story.claim_ids == ["c01", "c02", "c03", "c04"]


def test_a_fact_the_look_up_cannot_confirm_is_not_told(tmp_path):
    city = City(tmp_path)
    job = city.run(groups=[], told=[A_ALONE, B_FULL], checks=PASSING,
                   looked={A_KEY: {"f01": gone()}})
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert [c["text"] for c in heiress["claims"]] == A_LEFT
    # Nothing waits for a person: the look-up settled it.
    assert city.store.items(CITY) == []
    [looked] = [e.data for e in job.events if e.message == "fact_looked_up"
                and e.data["text"] == A_FACTS[0]]
    assert (looked["label"], looked["tell"]) == ("left_out", None)


def test_a_fact_the_look_up_corrects_is_told_in_its_words_with_its_sources(tmp_path):
    city = City(tmp_path)
    right = "A shipping heir paid for the building."
    told = "An heir to a shipping fortune paid. The tower had a harbour light once."
    job = city.run(
        groups=[OPENING], told=[told, B_FULL],
        checks=[(A_KEY, told, [right, A_FACTS[2]], 1, []), PASSING[1]],
        looked={A_KEY: {"f02": {"tell": right}}},
    )
    assert job.status == "committed", job.error
    claim = next(r for r in city.records() if r["story_slug"] == "the-heiress")["claims"][0]
    assert claim["text"] == right
    assert claim["resolution"]["decided_by"] == HARBOUR


def test_a_legend_reaches_the_writer_marked_as_a_legend(tmp_path):
    city = City(tmp_path)
    tale = "The story goes that the keeper slept in the tower."
    told = "An heiress to a shipping fortune paid. The story goes that the keeper slept there."
    job = city.run(
        groups=[OPENING], told=[told, B_FULL],
        checks=[(A_KEY, told, [A_FACTS[1], tale], 1, []), PASSING[1]],
        looked={A_KEY: {"f03": {"label": "legend", "tell": tale}}},
    )
    assert job.status == "committed", job.error
    stories = {s["key"]: s for s in city.phases()["MATCH"]["stories"]}
    assert [c["label"] for c in stories[A_KEY]["claims"]] == ["fact", "legend"]


def test_a_story_none_of_whose_facts_can_be_confirmed_is_left_out_and_still_counted(tmp_path):
    city = City(tmp_path)
    job = city.run(
        groups=[], told=[B_FULL], checks=[PASSING[1]],
        looked={A_KEY: {f"f0{n}": gone() for n in (1, 2, 3)}},
    )
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city.records()] == ["the-ship-models"]
    fates = {r["key"]: (r["fate"], r["rule"]) for r in ingest_job.story_fate_rows(job)}
    assert fates == {A_KEY: ("left_out", "nothing_confirmed"), B_KEY: ("written", None)}


def test_a_story_the_look_up_cannot_answer_is_never_told_unchecked(tmp_path):
    city = City(tmp_path)
    unreadable = llm.MockAnswer("no answer", CHECKER)
    city2 = city
    client = llm.MockClient(
        lambda _k, _p: None,
        answers={
            "author": [llm.MockAnswer(json.dumps({"narration": B_FULL}), AUTHOR)],
            "merge_judge": [llm.MockAnswer(json.dumps({"groups": []}), MATCHER)] * 2,
        },
        batch_answers={
            still_true.custom_id(question(A_KEY, city2.claims["book-a"]), n): unreadable
            for n in (1, 2)
        } | {
            still_true.custom_id(question(B_KEY, city2.claims["book-b"]), 1):
                look_up_answer(city2.claims["book-b"], {}),
            judge_narration.check_custom_id(B_KEY, city2._draft(B_FULL, B_ALL), 1):
                llm.MockAnswer(json.dumps({"flags": [], "only_temporary": False}), CHECKER),
        },
    )
    job = city2.store.create(city=CITY, source={"kind": "facts", "jobs": city2.book_jobs})
    run.run_job(job.id, city2.store, client, data_root=city2.data)
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city2.records()] == ["the-ship-models"]
    fates = {r["key"]: r["rule"] for r in ingest_job.story_fate_rows(job)}
    assert fates[A_KEY] == "unchecked"


def test_a_story_is_told_without_the_one_fact_it_keeps_failing_on(tmp_path):
    city = City(tmp_path)
    sailors = "Every single one was carved by sailors on voyages."
    wrong = f"It welcomed its first visitors beside the old ferry slip in 1931. {sailors}"
    short = ("It welcomed its first visitors beside the old ferry slip in 1931. "
             "Forty model ships are kept here.")
    bad = [flag(sailors)]
    job = city.run(
        groups=[OPENING], told=[A_ALONE, wrong, wrong, wrong, wrong, short],
        checks=[PASSING[0], (B_KEY, wrong, B_ALL, 1, bad), (B_KEY, wrong, B_ALL, 2, bad),
                (B_KEY, short, B_ALL[:2], 1, [])],
    )
    assert job.status == "committed", job.error
    ships = next(r for r in city.records() if r["story_slug"] == "the-ship-models")
    assert ships["narration"]["text"] == short
    assert [c["text"] for c in ships["claims"]] == B_ALL[:2]
    [item] = city.store.items(CITY)
    assert (item.kind, item.shown["fact"]) == ("fact_doubted", B_ALL[2])


def test_a_story_of_two_facts_is_never_cut_to_one():
    claims = [SimpleNamespace(draft=SimpleNamespace(claim_id=f"c{n}", text=t))
              for n, t in enumerate(A_LEFT)]
    assert write.facts_failed_on(SimpleNamespace(claims=claims), [A_LEFT[0]]) == []


def test_a_job_can_stop_once_it_knows_which_facts_still_hold(tmp_path):
    city = City(tmp_path)
    client = llm.MockClient(lambda _k, _p: None, batch_answers=city.today_answers({}))
    job = city.store.create(city=CITY, source={"kind": "facts", "jobs": city.book_jobs})
    run.run_job(job.id, city.store, client, data_root=city.data, stop_after="TODAY")
    assert (job.status, list(job.phases)) == ("stopped", ["TODAY"]), job.error
    with pytest.raises(ValueError, match="stops only after"):
        run.run_job(job.id, city.store, client, data_root=city.data, stop_after="P2")


# ── Stopping and starting again ─────────────────────────────────────────────


def test_a_stop_while_matching_keeps_the_places_already_matched(tmp_path):
    city = City(tmp_path)
    client = llm.MockClient(
        lambda _k, _p: None, batch_answers=city.today_answers({}),
        answers={"merge_judge": [
            llm.MockAnswer(json.dumps({"groups": g}), MATCHER) for g in ([OPENING], [])
        ]},
    )
    job = city.store.create(city=CITY, source={"kind": "facts", "jobs": city.book_jobs})
    run.run_job(job.id, city.store, client, data_root=city.data)
    assert job.status == "error"  # no narration is scripted
    matched = [e for e in job.events if e.message == "facts_matched"]
    assert len(matched) == 1 and "MATCH" in job.phases

    # Put the job back to where it stood with its one place matched but the phase open.
    job.phases = {"TODAY": job.phases["TODAY"]}
    place = {"settled": [], "stories": []}
    job.partial = {"MATCH": {"places": {PLACE: place}}}
    again = llm.MockClient(lambda _k, _p: None)
    run.run_job(job.id, city.store, again, data_root=city.data)
    assert again.calls == [] and job.phases["MATCH"]["stories"] == []


def test_a_story_left_out_before_a_stop_is_not_written_again(tmp_path):
    city = City(tmp_path)
    told = write.read_facts(
        city.store.create(city=CITY, source={"kind": "facts", "jobs": city.book_jobs}),
        city.store,
    )[0].stories
    job = city.store.create(city=CITY, source={"kind": "facts", "jobs": city.book_jobs})
    stage = write.CityStage(job, city.store, llm.MockClient(lambda _k, _p: None), city.data)
    stage.progress("P4", {"drafts": {}, "skipped": {}, "left_out": [told[0].key]})
    drafts, _stories = stage.p4(told)
    assert drafts == {}


# ── Look-ups ────────────────────────────────────────────────────────────────


def look_up(city: City, *rows: dict) -> None:
    (city.data / CITY).mkdir(parents=True, exist_ok=True)
    (city.data / CITY / lookups.LOOKUPS_FILE).write_text(json.dumps([
        {"source": ["https://example.org/harbour"], "checked_on": date.today().isoformat(),
         **row}
        for row in rows
    ]), encoding="utf-8")


def test_a_looked_up_correction_is_told_instead_of_the_books_mistake(tmp_path):
    city = City(tmp_path)
    right = "A shipping heir, not an heiress, paid for the building."
    look_up(city, {"fact": A_FACTS[1], "label": "fact", "tell": right})
    facts = [right, A_FACTS[2]]
    told = "An heir to a shipping fortune paid. The tower had a harbour light once."
    job = city.run(
        groups=[OPENING], told=[told, B_FULL],
        checks=[(A_KEY, told, facts, 1, []), PASSING[1]],
    )
    assert job.status == "committed", job.error
    claim = next(r for r in city.records() if r["story_slug"] == "the-heiress")["claims"][0]
    assert claim["text"] == right
    assert claim["resolution"] == {
        "by": "decided", "decided_by": "https://example.org/harbour",
        "decided_at": date.today().isoformat(),
    }
    # Looked up already, so nobody is asked to look it up.
    assert city.store.items(CITY) == []


def test_a_persons_look_up_outranks_the_engines_both_ways(tmp_path):
    city = City(tmp_path)
    look_up(city, {"fact": A_FACTS[1], "label": "fact", "tell": A_FACTS[1]},
            {"fact": A_FACTS[0], "label": "left_out"})
    job = city.run(groups=[], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert [c["text"] for c in heiress["claims"]] == A_LEFT


def test_a_fact_looked_up_once_is_not_looked_up_again(tmp_path):
    city = first_run(tmp_path)
    remembered = lookups.load_remembered(city.data / CITY, date.today())
    assert set(remembered) == set(A_FACTS + B_FACTS)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    assert "TODAY" not in [phase for _role, phase in city.client.calls]
    assert city.phases()["TODAY"]["found"] == {A_KEY: {}, B_KEY: {}}


def test_a_look_up_older_than_the_keeping_time_is_asked_again(tmp_path):
    city = first_run(tmp_path)
    path = city.data / CITY / lookups.REMEMBERED_FILE
    old = [{**row, "checked_on": "2000-01-01"} for row in json.loads(path.read_text())]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert lookups.load_remembered(city.data / CITY, date.today()) == {}
    city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert [phase for _role, phase in city.client.calls].count("TODAY") == 2


def test_a_persons_look_up_outranks_what_the_engine_remembers(tmp_path):
    city = first_run(tmp_path)
    # The engine remembers the opening as settled fact; a person says leave it out.
    look_up(city, {"fact": A_FACTS[0], "label": "left_out"},
            {"fact": A_FACTS[1], "label": "fact", "tell": A_FACTS[1]})
    job = city.run(groups=[], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert [c["text"] for c in heiress["claims"]] == A_LEFT


def test_a_persons_look_up_over_a_year_old_is_asked_again_and_the_answer_replaces_it(tmp_path):
    city = City(tmp_path)
    look_up(city, {"fact": A_FACTS[1], "label": "left_out", "checked_on": "2000-01-01"})
    assert lookups.load(city.data / CITY, date.today()) == {}
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert A_FACTS[1] in [c["text"] for c in heiress["claims"]]


def test_a_story_whose_facts_did_not_change_keeps_its_narration(tmp_path):
    city = first_run(tmp_path)
    before = json.loads((city.data / CITY / "beats.json").read_text())
    job = city.run(groups=[OPENING], told=[], checks=[])
    assert job.status == "committed", job.error
    phases = [phase for _role, phase in city.client.calls]
    assert "P4" not in phases and "P5" not in phases
    assert json.loads((city.data / CITY / "beats.json").read_text()) == before
    reused = [e.data["story_slug"] for e in job.events if e.message == "story_reused"]
    assert sorted(reused) == ["the-heiress", "the-ship-models"]


def test_only_the_story_whose_facts_changed_is_written_again(tmp_path):
    city = first_run(tmp_path)
    right = "A shipping heir, not an heiress, paid for the building."
    look_up(city, {"fact": A_FACTS[1], "label": "fact", "tell": right})
    told = "An heir to a shipping fortune paid. The tower had a harbour light once."
    job = city.run(groups=[OPENING], told=[told],
                   checks=[(A_KEY, told, [right, A_FACTS[2]], 1, [])])
    assert job.status == "committed", job.error
    assert [phase for _role, phase in city.client.calls].count("P4") == 1
    texts = {r["story_slug"]: r["narration"]["text"] for r in city.records()}
    assert texts == {"the-heiress": told, "the-ship-models": B_FULL}


def test_a_story_written_under_other_rules_is_written_again(tmp_path, monkeypatch):
    claims = City(tmp_path).claims["book-a"]
    before = narrate.written_from(claims)
    monkeypatch.setattr(prompts, "CHECK_STORY_PROMPT", prompts.CHECK_STORY_PROMPT + " ")
    assert narrate.written_from(claims) != before


def test_a_repair_writes_its_story_again_even_when_nothing_changed(tmp_path):
    city = first_run(tmp_path)
    again = "A shipping heiress settled the bill. A light for the harbour sat in the tower."
    job, client = repair_run(city, city.job_id, [A_KEY], told=[again],
                             checks=[(A_KEY, again, A_LEFT, 1, [])])
    assert job.status == "committed", job.error
    assert [phase for _role, phase in client.calls] == ["TODAY", "P4", "P5"]


def test_a_book_added_at_a_new_place_leaves_every_other_story_as_it_is(tmp_path):
    city = City(tmp_path, places={"book-b": "Ferry Slip"})
    first = city.run(books=city.book_jobs[:1], groups=[], told=[A_TEXT],
                     checks=[(A_KEY, A_TEXT, A_FACTS, 1, [])])
    assert first.status == "committed", first.error
    before = json.loads((city.data / CITY / "beats.json").read_text())
    job = city.add_book("book-b", groups=[], told=[B_TEXT],
                        checks=[(B_KEY, B_TEXT, B_FACTS, 1, [])])
    assert job.status == "committed", job.error
    rows = json.loads((city.data / CITY / "beats.json").read_text())
    assert [r for r in rows if r["script_body"] == A_TEXT] == before
    assert {r["script_body"] for r in rows} == {A_TEXT, B_TEXT}
    # Only book B's facts are looked up and only its story is written.
    assert [phase for _role, phase in city.client.calls] == ["TODAY", "MATCH", "P4", "P5"]


def test_a_book_added_at_a_place_with_stories_is_matched_with_them_once(tmp_path):
    city = City(tmp_path)
    first = city.run(books=city.book_jobs[:1], groups=[], told=[A_TEXT],
                     checks=[(A_KEY, A_TEXT, A_FACTS, 1, [])])
    assert first.status == "committed", first.error
    job = city.add_book("book-b", groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    told = [c["text"] for r in city.records() for c in r["claims"]]
    assert told.count(B_FACTS[0]) == 1 and A_FACTS[0] not in told
    # Book A's facts were looked up in the first run and are not asked again.
    assert city.phases()["TODAY"]["found"][A_KEY] == {}
    log = json.loads((city.data / CITY / "book-log.json").read_text())
    assert [b["book_slug"] for b in log["books_processed"]] == ["book-a", "book-b"]


def test_adding_a_book_to_a_city_with_no_stories_is_refused(tmp_path):
    city = City(tmp_path)
    assert ingest_job.earlier_books(city.data / CITY) == []
    job = city.store.create(city=CITY, source={
        "kind": "add_book", "jobs": [city.book_jobs[1]], "adds": city.book_jobs[1]})
    run.run_job(job.id, city.store, llm.MockClient(lambda _k, _p: None), data_root=city.data)
    assert job.status == "error" and "first book" in job.error


def test_a_book_added_where_a_story_was_edited_by_hand_stops_before_spending(tmp_path):
    city = City(tmp_path)
    first = city.run(books=city.book_jobs[:1], groups=[], told=[A_TEXT],
                     checks=[(A_KEY, A_TEXT, A_FACTS, 1, [])])
    assert first.status == "committed", first.error
    path = city.data / CITY / "beats.json"
    rows = json.loads(path.read_text())
    rows[0]["script_body"] = "Edited by hand."
    path.write_text(json.dumps(rows))
    job = city.add_book("book-b", groups=[], told=[], checks=[])
    assert job.status == "error" and "changed by hand" in job.error
    assert city.client.calls == []


@pytest.mark.parametrize("row", [
    {"fact": "x", "label": "left_out", "tell": "y"},
    {"fact": "x", "label": "fact", "tell": "y", "source": []},
    {"fact": "x", "label": "legend", "tell": "x", "source": []},
    {"fact": "x", "label": "rumour", "tell": "x"},
    {"fact": "x", "label": "fact"},
])
def test_a_look_up_without_a_source_a_telling_or_with_a_stray_one_is_refused(tmp_path, row):
    """A kept fact always says what to tell: what a look-up found never sits in a note the
    writer does not see."""
    city = City(tmp_path)
    look_up(city, row)
    with pytest.raises(ValueError):
        lookups.load(city.data / CITY, date.today())


def test_a_settled_book_fact_or_one_left_out_needs_no_web_page():
    """Settled history nothing online mentions may still be told as its book gives it, and
    a fact told in its book's own words keeps its book's verdict."""
    claim = _judged_claim()
    told = lookups.Lookup(fact="t", label="fact", tell="t", source=(), checked_on="2026-12-15")
    assert lookups.settled(claim, told) == claim
    gone = lookups.Lookup(fact="x", label="left_out", source=(), checked_on="2026-12-15")
    assert lookups.settled(claim, gone) is None


@pytest.mark.parametrize("label", ["changed", "legend", "fiction", "disputed"])
def test_a_labelled_fact_is_told_in_its_own_words_and_marked_for_the_writer(label):
    tale = "The story goes that the keeper slept in the tower."
    lookup = lookups.Lookup(fact="t", label=label, tell=tale, source=("https://a.org",),
                            checked_on="2026-12-15")
    told = lookups.settled(_judged_claim(), lookup)
    assert (told.draft.text, told.label, told.dated) == (tale, label, None)
    assert narrate.told_line(told) == f"{tale} {prompts.LABEL_MARKS[label]}"
    # The record and its hash carry the fact itself, never the mark.
    assert narrate.claim_texts([told]) == [tale]


def test_the_writer_and_the_checker_both_know_every_label():
    for mark in prompts.LABEL_MARKS.values():
        assert mark in prompts.NARRATE_PROMPT and mark in prompts.CHECK_STORY_PROMPT


# ── Repairs ─────────────────────────────────────────────────────────────────


def repair_run(city: City, before: str, keys: list[str], *, told: list[str], checks, looked=None):
    """A repair of `keys`, with what the look-up says of the first one's facts."""
    raw = {s["key"]: s for s in city.store.get(before).phases["MATCH"]["stories"]}
    answers = {}
    for key in keys:
        claims = [JudgedClaim.model_validate(c) for c in raw[key]["claims"]]
        answers[still_true.custom_id(question(key, claims), 1)] = look_up_answer(
            claims, (looked or {}) if key == keys[0] else {})
    client = llm.MockClient(
        lambda _k, _p: None,
        answers={"author": [llm.MockAnswer(json.dumps({"narration": t}), AUTHOR) for t in told]},
        batch_answers=answers | {
            judge_narration.check_custom_id(key, city._draft(text, facts), n): llm.MockAnswer(
                json.dumps({"flags": flags, "only_temporary": False}), CHECKER)
            for key, text, facts, n, flags in checks
        },
    )
    job = city.store.create(
        city=CITY, source={"kind": "repair", "jobs": [before], "stories": keys})
    run.run_job(job.id, city.store, client, data_root=city.data)
    return job, client


def first_run(tmp_path) -> City:
    city = City(tmp_path)
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    return city


def test_a_repair_writes_only_the_named_story_and_keeps_the_rest_as_it_is(tmp_path):
    city = first_run(tmp_path)
    def rows():
        stories = json.loads((city.data / CITY / "beats.json").read_text())
        return {row["script_body"]: row for row in stories}
    before = rows()
    better = "A shipping heiress settled the bill. A light for the harbour sat in the tower."
    job, client = repair_run(city, city.job_id, [A_KEY], told=[better],
                             checks=[(A_KEY, better, A_LEFT, 1, [])])
    assert job.status == "committed", job.error
    assert [phase for _role, phase in client.calls] == ["TODAY", "P4", "P5"]
    assert set(rows()) == {better, B_FULL}
    assert rows()[B_FULL] == before[B_FULL]
    [fate] = ingest_job.story_fate_rows(job)
    assert (fate["key"], fate["fate"]) == (A_KEY, "written")


def test_a_repaired_story_that_can_no_longer_be_told_leaves_the_city(tmp_path):
    city = first_run(tmp_path)
    job, _client = repair_run(city, city.job_id, [A_KEY], told=[], checks=[],
                              looked={"f01": gone(), "f02": gone()})
    assert job.status == "committed", job.error
    assert [r["story_slug"] for r in city.records()] == ["the-ship-models"]


def test_a_repair_refuses_a_story_a_person_has_changed_or_one_it_does_not_know(tmp_path):
    city = first_run(tmp_path)
    path = city.data / CITY / "beats.json"
    rows = json.loads(path.read_text())
    next(r for r in rows if r["script_body"] == A_ALONE)["script_body"] = "Edited by hand."
    path.write_text(json.dumps(rows))
    job, client = repair_run(city, city.job_id, [A_KEY], told=[], checks=[])
    assert job.status == "error" and "not the engine's to write again" in job.error
    assert client.calls == []
    job = city.store.create(
        city=CITY, source={"kind": "repair", "jobs": [city.job_id], "stories": ["nope:x"]})
    run.run_job(job.id, city.store, client, data_root=city.data)
    assert "has no stories ['nope:x']" in job.error


def test_a_look_up_drops_the_books_year_stamp_from_a_fact_it_confirms():
    """A fact an earlier run stamped "true in 2024" is told plainly once a look-up confirms
    it: the look-up says what is true today."""
    stamped = _judged_claim().model_copy(update={"dated": 2024})
    lookup = lookups.Lookup(fact="t", label="fact", tell="t", source=(HARBOUR,),
                            checked_on="2026-12-15")
    assert lookups.settled(stamped, lookup).dated is None
