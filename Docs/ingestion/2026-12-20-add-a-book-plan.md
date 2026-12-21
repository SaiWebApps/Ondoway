# Adding a Book Cheaply: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

## In plain words (for the owner)

Today, adding a book to a city whose stories are already written means running the story step
again over every book together. Every story at the places the new book touches is checked online
again and rewritten from scratch, and paid for again. With twenty books that adds up fast.

This plan changes three things, then tests them on Harlem:

1. **The engine remembers what it found online.** A fact checked once is not checked again for a
   year. The online check still sees a story's earlier answers, so one detail gets one answer.
2. **A story whose facts did not change keeps its narration.** Only stories whose facts changed
   are written and checked again.
3. **"Add a book" becomes one command.** It finds the city's earlier books by itself, rebuilds only
   the places the new book touches, and leaves every other story exactly as it is.

Nothing here costs money until the last task, which needs the owner's yes.

**Status (2026-12-20): Tasks 1–5 built** (remembered look-ups and the one-year rule, the
checker seeing a story's settled answers, unchanged stories kept, `make ingest-add-book` with
the edited-story refusal, `make ingest-refresh`). 503 book-engine tests pass. Task 6, the paid
Harlem test, waits for the owner's yes.

---

**Goal:** Adding a book to a city pays only for what the book adds: new facts looked up, places it
touches re-matched, and stories whose facts changed rewritten.

**Architecture:** Three reuse points in the city stage (`src/ingest/write.py`): engine look-ups kept
in a city file keyed by fact text (beside the person look-ups in `src/ingest/lookups.py`); a
fingerprint of what the writer saw, kept per written story (`src/ingest/city_files.py`), so an
unchanged story's checked narration is carried over; and a new `add_book` job kind
(`src/ingest/add_book.py`, modelled on `src/ingest/repair.py`) that scopes a run to the places the
new book touches. A repair keeps redoing its stories on purpose, so it opts out of both reuses.

**Tech Stack:** Python 3.13, pydantic, pytest with the mock model client (`llm.MockClient`), `uv`,
`make`.

## Global Constraints

- Read every source file whole before changing it (project rule 5).
- No mocks, fakes or stubs under `src/`; test doubles stay in `tests/` (rule 3).
- Never build it twice: extend `write.py`, `lookups.py`, `city_files.py`, `repair.py` patterns; the
  add-book scoping function is the one place both the stage and the CLI estimate call (rule 1).
- Comments state the rule that holds now, in plain words; no dates, no stories, no document
  references (rules 9, 10).
- Settings a person may change are named module constants beside the code that reads them (the
  pattern of `MATCH_PASSES`, `FACTS_LEFT_MIN`); prices stay in `src/models.json` (rule 11).
- Nothing touches Sai's code: `src/tour/`, the uploader, the story checks. New stories still land in
  `beats.json` in today's format.
- Targeted test loop: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_x.py -k name --tb=short`,
  then `make lint`. Full `make test` once, after Task 4.
- Never commit guidebook text, `data-ingest/`, or `fixtures/ingestion/ues-test-set/`.

## Files

| File | Change |
|---|---|
| `src/ingest/lookups.py` | Engine look-ups file: `REMEMBERED_FILE`, `KEPT_DAYS`, `load_remembered`, `remember` |
| `src/ingest/still_true.py` | `Question.settled`: tellings already settled in the story, shown to the checker |
| `src/ingest/prompts/still_true.py` | `{settled}` block in the look-up prompt |
| `src/ingest/narrate.py` | `written_from(claims)`: fingerprint of what the writer sees |
| `src/ingest/city_files.py` | `WRITTEN_FILE`, `load_written`, `save_written` |
| `src/ingest/write.py` | Use remembered look-ups; carry over unchanged stories; `reuses_earlier_work`; book log replaces a book's entry |
| `src/ingest/repair.py` | `reuses_earlier_work = False` |
| `src/ingest/jobs.py` | Job kind `add_book`, field `adds` |
| `src/ingest/add_book.py` | New: `touched_stories`, `AddBookStage` |
| `src/ingest/run.py` | Dispatch and stop point for `add_book` |
| `scripts/ingest_job.py` | `--add-book`, `earlier_books`, estimate and resume for `add_book` |
| `Makefile` | `ingest-add-book` target |
| `tests/test_ingest_write.py` | Tests for Tasks 1, 3, 4 (helper `City` gains `places=` and `add_book`) |
| `tests/test_ingest_still_true.py` | Test for Task 2 |

---

### Task 1: The engine remembers what it found online

**Files:**
- Modify: `src/ingest/lookups.py` (after `load`)
- Modify: `src/ingest/write.py` (`CityStage.open_books`, `_tellable`, `_look_up`, class attributes)
- Modify: `src/ingest/repair.py` (`RepairStage` class attributes)
- Test: `tests/test_ingest_write.py`

**Interfaces:**
- Produces: `lookups.REMEMBERED_FILE: str`, `lookups.KEPT_DAYS: int`,
  `lookups.load_remembered(city_dir: Path, today: date) -> dict[str, Lookup]`,
  `lookups.remember(city_dir: Path, found: Iterable[Lookup]) -> None`,
  `CityStage.reuses_earlier_work: bool` (True; `RepairStage` sets False),
  `CityStage.remembered: dict[str, Lookup]`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_ingest_write.py`, change `City.today_answers` so a fact the engine remembers is not
expected to be asked (replace its `known = ...` line):

```python
        known = lookups.load(self.data / CITY) | lookups.load_remembered(
            self.data / CITY, date.today()
        )
```

and add `from datetime import date` to the imports. Then add, after
`test_a_persons_look_up_outranks_the_engines_both_ways`:

```python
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
    assert [p for _r, p in city.client.calls].count("TODAY") == 2


def test_a_persons_look_up_outranks_what_the_engine_remembers(tmp_path):
    city = first_run(tmp_path)
    # The engine remembers the opening as settled fact; a person says leave it out.
    look_up(city, {"fact": A_FACTS[0], "label": "left_out"},
            {"fact": A_FACTS[1], "label": "fact", "tell": A_FACTS[1]})
    job = city.run(groups=[], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert [c["text"] for c in heiress["claims"]] == A_LEFT
```

The existing `test_a_repair_writes_only_the_named_story_and_keeps_the_rest_as_it_is` already asserts
a repair still looks its stories up (`["TODAY", "P4", "P5"]`); it must stay green.

- [ ] **Step 2: Run them to verify they fail**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py -k "looked_up_once or keeping_time or outranks_what" --tb=short`
Expected: FAIL with `AttributeError: module 'src.ingest.lookups' has no attribute 'load_remembered'`.

- [ ] **Step 3: Implement**

In `src/ingest/lookups.py` add `from collections.abc import Iterable` and `from datetime import date`
to the imports, and after `load`:

```python
#: What the engine's own online checks found, by fact, so a later run asks only new facts.
REMEMBERED_FILE = "engine-looked-up.json"

#: How long an online check's answer is trusted before the fact is asked again.
KEPT_DAYS: int = 365


def load_remembered(city_dir: Path, today: date) -> dict[str, Lookup]:
    """What the engine found online, by fact, leaving out answers older than KEPT_DAYS;
    {} when it has found nothing yet."""
    path = Path(city_dir) / REMEMBERED_FILE
    if not path.is_file():
        return {}
    found = {}
    for raw in json.loads(path.read_text(encoding="utf-8")):
        lookup = Lookup.model_validate(raw)
        if (today - date.fromisoformat(lookup.checked_on)).days <= KEPT_DAYS:
            found[lookup.fact] = lookup
    return found


def remember(city_dir: Path, found: Iterable[Lookup]) -> None:
    """Add `found` to what the engine remembers; a newer answer for a fact replaces the
    older one. Written whole to a temporary name and renamed, so a crash leaves the old
    file."""
    path = Path(city_dir) / REMEMBERED_FILE
    kept = {
        lookup.fact: lookup for lookup in (
            Lookup.model_validate(raw) for raw in
            (json.loads(path.read_text(encoding="utf-8")) if path.is_file() else [])
        )
    }
    kept |= {lookup.fact: lookup for lookup in found}
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + ".tmp")
    staging.write_text(
        json.dumps([x.model_dump(mode="json") for x in kept.values()], ensure_ascii=False),
        encoding="utf-8",
    )
    staging.replace(path)
```

In `src/ingest/write.py`, add to `CityStage` under `plan`:

```python
    #: Whether a run trusts look-ups and narrations earlier runs made. A repair redoes its
    #: stories on purpose, so it does not.
    reuses_earlier_work: bool = True
```

In `open_books`, after `self.looked_up = ...`:

```python
        self.remembered = (
            lookups.load_remembered(self.city_dir, date.today())
            if self.reuses_earlier_work else {}
        )
```

Replace the body line of `_tellable` that picks the look-up:

```python
            text, claim_id = claim.draft.text, claim.draft.claim_id
            lookup = (
                self.looked_up.get(text) or found.get(claim_id) or self.remembered.get(text)
            )
```

and update its docstring's second sentence to: "A person's look-up outranks this run's, which
outranks one the engine remembers; a fact none settles is never told."

In `_look_up`, ask only facts nobody has settled. Change the filter inside `questions`:

```python
                    if claim.draft.text not in self.looked_up
                    and claim.draft.text not in self.remembered
```

and, after `self.done("TODAY", output)`, keep what was found:

```python
        lookups.remember(self.city_dir, [
            lookups.Lookup.model_validate(raw)
            for looked in output["found"].values() for raw in looked.values()
        ])
```

Update `_look_up`'s docstring: "A fact a person has looked up, or the engine remembers, is not
asked again; what this run finds is remembered for the next."

In `src/ingest/repair.py`, add to `RepairStage` under `plan`:

```python
    reuses_earlier_work = False
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py --tb=short`
Expected: all PASS, including the repair tests.

- [ ] **Step 5: Lint and commit**

```bash
make lint
git add src/ingest/lookups.py src/ingest/write.py src/ingest/repair.py tests/test_ingest_write.py
git commit -m "feat(ingest): remember what the online check found, so a fact is asked once"
```

---

### Task 2: A part-checked story keeps one answer per detail

When some of a story's facts are already settled (by a person or by memory) and some are new, the
checker sees the settled tellings, so it never gives the same detail a second, different answer.

**Files:**
- Modify: `src/ingest/still_true.py` (`Question`, `custom_id`, `_prompt`)
- Modify: `src/ingest/prompts/still_true.py` (`LOOK_UP_PROMPT`, `render_look_up`)
- Modify: `src/ingest/write.py` (`_look_up`, where `Question` is built)
- Test: `tests/test_ingest_still_true.py`

**Interfaces:**
- Consumes: `CityStage.remembered`, `CityStage.looked_up` (Task 1).
- Produces: `still_true.Question.settled: tuple[str, ...] = ()`;
  `prompts.render_look_up(place, title, today, facts, settled: Sequence[str] = ())`.

- [ ] **Step 1: Write the failing test**

In `tests/test_ingest_still_true.py`, after
`test_the_checker_searches_with_todays_date_each_facts_year_and_its_books_words`:

```python
def test_the_checker_sees_what_is_already_settled_in_the_story_and_keeps_to_it():
    settled = ("The hall stands at 12 Quay Street.",)
    rendered = prompts.render_look_up("The Hall", "A Hall of Firsts", "15 December 2026",
                                      [("f01", 2002, FACTS[1], TEXT)], settled)
    assert "Already settled in this story" in rendered and settled[0] in rendered
    assert "Already settled" not in prompts.render_look_up("The Hall", "T", "d", [])
    plain = still_true.Question("k", "p", "t", QUESTION.facts)
    told = still_true.Question("k", "p", "t", QUESTION.facts, settled)
    assert still_true.custom_id(plain, 1) != still_true.custom_id(told, 1)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_still_true.py -k already_settled --tb=short`
Expected: FAIL with `TypeError: render_look_up() takes 4 positional arguments but 5 were given`.

- [ ] **Step 3: Implement**

In `src/ingest/prompts/still_true.py`, in `LOOK_UP_PROMPT` replace the closing
`"Facts:\n{facts}"` with `"{settled}Facts:\n{facts}"`, and replace `render_look_up`:

```python
def render_look_up(
    place: str, title: str, today: str, facts: Sequence[tuple[str, int, str, str]],
    settled: Sequence[str] = (),
) -> str:
    """Render LOOK_UP_PROMPT over `(id, book's year, fact, book's words)` each, with the
    tellings already settled in the story, which every answer keeps to."""
    lines = "\n".join(
        f"- {ref} [{year}]: {text}\n  book's words: {words}" for ref, year, text, words in facts
    )
    block = (
        "Already settled in this story (do not answer these again; keep every detail you "
        "give the same as here):\n" + "\n".join(f"- {line}" for line in settled) + "\n\n"
        if settled else ""
    )
    rendered = LOOK_UP_PROMPT.replace("{place}", place).replace("{title}", title)
    rendered = rendered.replace("{today}", today).replace("{settled}", block)
    return rendered.replace("{facts}", lines)
```

In `src/ingest/still_true.py`, add to `Question` after `facts`:

```python
    #: The tellings already settled in this story, by a person or an earlier check.
    settled: tuple[str, ...] = ()
```

In `custom_id`, include them in the digest:

```python
    told = "\n".join(
        [*(claim.draft.text for claim, _words in question.facts), *question.settled]
    )
```

In `_prompt`, pass `question.settled` as the last argument of `prompts.render_look_up`.

In `src/ingest/write.py` `_look_up`, build each question with its settled tellings:

```python
            known = self.looked_up | self.remembered
            questions = {
                told.key: still_true.Question(
                    told.key, told.story.place, told.story.title,
                    tuple(
                        (claim, self._book_sentence(claim)) for claim in told.claims
                        if claim.draft.text not in known
                    ),
                    tuple(
                        known[claim.draft.text].tell for claim in told.claims
                        if claim.draft.text in known and known[claim.draft.text].tell
                    ),
                )
                for told in batch
            }
```

(This replaces the Task 1 two-line filter with the single `known` lookup.)

In `tests/test_ingest_write.py`, `City.today_answers` builds the expected question id; give it the
same settled tellings so the mock answers line up:

```python
            settled = tuple(known[c.draft.text].tell for c in self.claims[book]
                            if c.draft.text in known and known[c.draft.text].tell)
            answers[still_true.custom_id(
                still_true.Question(key, PLACE, "", tuple((c, "") for c in asked), settled), 1
            )] = look_up_answer(asked, looked.get(key, {}))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_still_true.py tests/test_ingest_write.py --tb=short`
Expected: all PASS.

- [ ] **Step 5: Lint and commit**

```bash
make lint
git add src/ingest/still_true.py src/ingest/prompts/still_true.py src/ingest/write.py tests/test_ingest_still_true.py tests/test_ingest_write.py
git commit -m "feat(ingest): the online check keeps to what a story has already settled"
```

---

### Task 3: A story whose facts did not change keeps its narration

**Files:**
- Modify: `src/ingest/narrate.py` (after `told_line`)
- Modify: `src/ingest/city_files.py` (constants block; after `commit`)
- Modify: `src/ingest/write.py` (`read_stories`, `p4`, `_write_all`, `p5`, `p7`)
- Test: `tests/test_ingest_write.py`

**Interfaces:**
- Consumes: `CityStage.reuses_earlier_work` (Task 1).
- Produces: `narrate.written_from(claims: Sequence[JudgedClaim]) -> str`;
  `city_files.WRITTEN_FILE: str`, `city_files.load_written(city_dir) -> dict[str, str]`,
  `city_files.save_written(city_dir, fingerprints: dict[str, str]) -> None`;
  event `story_reused` with `{"story_slug", "place", "beat_id"}`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_ingest_write.py`, after the Task 1 tests:

```python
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
    assert [p for _r, p in city.client.calls].count("P4") == 1
    texts = {r["story_slug"]: r["narration"]["text"] for r in city.records()}
    assert texts == {"the-heiress": told, "the-ship-models": B_FULL}


def test_a_repair_writes_its_story_again_even_when_nothing_changed(tmp_path):
    city = first_run(tmp_path)
    again = "A shipping heiress settled the bill. A light for the harbour sat in the tower."
    job, client = repair_run(city, city.job_id, [A_KEY], told=[again],
                             checks=[(A_KEY, again, A_LEFT, 1, [])])
    assert job.status == "committed", job.error
    assert [p for _r, p in client.calls] == ["TODAY", "P4", "P5"]
```

- [ ] **Step 2: Run them to verify they fail**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py -k "keeps_its_narration or facts_changed or even_when_nothing" --tb=short`
Expected: the first two FAIL (P4 calls happen; no `story_reused` events); the repair one PASSES
already and must stay green.

- [ ] **Step 3: Implement**

In `src/ingest/narrate.py`, after `told_line` (add `import hashlib` if absent):

```python
def written_from(claims: Sequence[JudgedClaim]) -> str:
    """A fingerprint of everything the writer reads of a story's facts: each fact as
    `told_line` gives it, marks included. Two stories with one fingerprint would be written
    from the same lines."""
    lines = "\n".join(told_line(claim) for claim in claims)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()
```

In `src/ingest/city_files.py`, beside `FACTS_FILE`:

```python
#: What each engine story was written from (`narrate.written_from`), by beat id.
WRITTEN_FILE = "engine-written.json"
```

and after `commit`:

```python
def load_written(city_dir: Path) -> dict[str, str]:
    """What each engine story on disk was written from, by beat id; {} when none is known."""
    path = Path(city_dir) / WRITTEN_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_written(city_dir: Path, fingerprints: dict[str, str]) -> None:
    """Record what each story the engine just wrote was written from. Written after the
    stories themselves: were it lost, the next run writes those stories again, never
    keeps a wrong one."""
    _write_atomically(Path(city_dir) / WRITTEN_FILE, fingerprints)
```

(`_write_atomically(path, data)` already exists in `city_files.py`; read it whole first to confirm
it takes a JSON-able value.)

In `src/ingest/write.py`:

In `read_stories`, keep the records on disk for reuse:

```python
        self.on_disk = city_files.load(self.city_dir).engine_records
```

and pass `self.on_disk` to `records_left_alone` instead of loading again.

Add a method under `# -- P4 --`:

```python
    def _carried_over(self, stories: Sequence[ToldStory]) -> dict[str, Any]:
        """The checked narration of every story whose facts the writer would read exactly as
        an engine story on disk at its place was written from, by story key."""
        if not self.reuses_earlier_work:
            return {}
        written = city_files.load_written(self.city_dir)
        by_print = {
            (record["poi_name"], written[record["beat_id"]]): record
            for record in self.on_disk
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
```

In `_write_all`, start the output with the carried-over stories and skip them:

```python
        output: dict[str, Any] = {
            "drafts": {}, "skipped": {}, "left_out": [], **self.so_far("P4")
        }
        output.setdefault("reused", self._carried_over(stories))
        for told in stories:
            if (told.key in output["drafts"] or told.key in output["left_out"]
                    or told.key in output["reused"]):
                continue
```

In `p4`, keep them for P5:

```python
        self.reused = {
            k: JudgedNarration.model_validate(n) for k, n in saved.get("reused", {}).items()
        }
```

In `p5`, return them with the checked ones:

```python
        return narrations | self.reused, without_facts(stories, saved["skipped"])
```

In `p7`, after `city_files.commit(...)`, record what each written story was written from:

```python
        city_files.save_written(self.city_dir, {
            **{beat_id: fp for beat_id, fp in city_files.load_written(self.city_dir).items()
               if beat_id in {r["beat_id"] for r in writing}},
            **{beat.beat_id: narrate.written_from(told.claims)
               for told in stories if (beat := beats.get(told.key)) is not None
               and beat.beat_id not in held},
        })
```

(`stories` here are the ones P5 returned, without any facts a story kept failing on, so the
fingerprint is of what was really written.)

- [ ] **Step 4: Run the tests to verify they pass**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py --tb=short`
Expected: all PASS, including the resume tests (`reused` is saved in P4's output, so a resume
neither writes nor reuses twice).

- [ ] **Step 5: Lint and commit**

```bash
make lint
git add src/ingest/narrate.py src/ingest/city_files.py src/ingest/write.py tests/test_ingest_write.py
git commit -m "feat(ingest): keep a story's narration when its facts have not changed"
```

---

### Task 4: "Add a book" as one command

**Files:**
- Modify: `src/ingest/jobs.py` (`IngestSource`)
- Create: `src/ingest/add_book.py`
- Modify: `src/ingest/write.py` (`_book_log`)
- Modify: `src/ingest/run.py` (`STOP_AFTER`, stage dispatch, module docstring list)
- Modify: `scripts/ingest_job.py` (`CITY_JOBS`, `job_inputs`, `main`, `_resume_refusal`)
- Modify: `Makefile` (new target after `ingest-stories`; add it to the `.PHONY` line with the others)
- Test: `tests/test_ingest_write.py`

**Interfaces:**
- Consumes: Tasks 1–3 (an add-book run reuses look-ups and narrations through `CityStage`).
- Produces: `IngestSource.kind == "add_book"`, `IngestSource.adds: str | None`;
  `add_book.touched_stories(job: IngestJob, books: list[BookFacts], pois: list[dict]) -> list[ToldStory]`;
  `add_book.AddBookStage(CityStage)`;
  `ingest_job.earlier_books(city_dir: Path) -> list[str]`; CLI flag `--add-book JOB_ID`;
  `make ingest-add-book CITY=... BOOK=<facts job id> [DATA_ROOT=...] [ARGS=--yes]`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_ingest_write.py`, let `City` put a book's story at another place: add a keyword
`places: dict[str, str] | None = None` to `__init__` and, in the loop, build the story with
`place=(places or {}).get(book, PLACE)`. Let `City.run` write from some of the books: add a keyword
`books: list[str] | None = None` and create its job with
`source={"kind": "facts", "jobs": books or self.book_jobs}`. Add a method to `City`:

```python
    def add_book(self, book: str, *, groups: list[dict], told: list[str], checks: list[tuple],
                 looked: dict[str, dict[str, dict]] | None = None) -> jobs.IngestJob:
        """Add one of the two books to a city whose stories the other one already wrote."""
        added = self.book_jobs[["book-a", "book-b"].index(book)]
        self.client = llm.MockClient(
            lambda _k, _p: None,
            answers={
                "merge_judge": [llm.MockAnswer(json.dumps({"groups": g}), MATCHER)
                                for g in (groups, [])],
                "author": [llm.MockAnswer(json.dumps({"narration": t}), AUTHOR) for t in told],
            },
            batch_answers=self.today_answers(looked or {}) | {
                judge_narration.check_custom_id(key, self._draft(text, facts), attempt):
                llm.MockAnswer(json.dumps({"flags": flags, "only_temporary": False}), CHECKER)
                for key, text, facts, attempt, flags in checks
            },
        )
        earlier = ingest_job.earlier_books(self.data / CITY)
        job = self.store.create(city=CITY, source={
            "kind": "add_book", "jobs": [*earlier, added], "adds": added,
        })
        self.job_id = job.id
        run.run_job(job.id, self.store, self.client, data_root=self.data)
        return job
```

Then the tests:

```python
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
    assert [r for r in rows if r["script_body"] == A_TEXT] == [
        r for r in before if r["script_body"] == A_TEXT
    ]
    # Only book B's facts are looked up and only its story is written.
    assert [p for _r, p in city.client.calls] == ["TODAY", "MATCH", "P4", "P5"]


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


def test_adding_a_book_the_city_already_has_or_to_a_city_with_none_is_refused(tmp_path):
    city = City(tmp_path)
    assert ingest_job.earlier_books(city.data / CITY) == []
    job = city.store.create(city=CITY, source={
        "kind": "add_book", "jobs": [city.book_jobs[1]], "adds": city.book_jobs[1]})
    run.run_job(job.id, city.store, llm.MockClient(lambda _k, _p: None), data_root=city.data)
    assert job.status == "error" and "first book" in job.error
```

- [ ] **Step 2: Run them to verify they fail**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py -k "book_added or adding_a_book" --tb=short`
Expected: FAIL with `AttributeError: module 'scripts.ingest_job' has no attribute 'earlier_books'`.

- [ ] **Step 3: Implement the job kind**

In `src/ingest/jobs.py` `IngestSource`: add `"add_book"` to `kind`'s `Literal`, update the class
docstring's list of kinds with "or one book added to a city's stories (`add_book`)", and add:

```python
    #: For an add_book job: the book job being added; `jobs` lists every book of the city,
    #: this one last.
    adds: str | None = None
```

and in `_shape_matches_kind`:

```python
        if self.kind == "add_book" and (
            not self.jobs or self.adds is None or self.jobs[-1] != self.adds
        ):
            raise ValueError("an add_book job names the city's books, the added one last")
```

- [ ] **Step 4: Implement the stage**

Create `src/ingest/add_book.py`:

```python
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
from src.ingest.write import BookFacts, CityStage, ToldStory, placed, records_left_alone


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
        chapters = {(u.source_id, u.chunk) for book in self.books for u in book.units}
        self.on_disk = city_files.load(self.city_dir).engine_records
        elsewhere = [r for r in self.on_disk if r["poi_name"] not in places]
        here = [r for r in self.on_disk if r["poi_name"] in places]
        return stories, [*elsewhere, *records_left_alone(here, chapters, places)]
```

In `src/ingest/write.py` `_book_log`, replace a book's earlier entry instead of adding a second one:

```python
        logged = {book.job.id for book in self.books}
        log["books_processed"] = [
            entry for entry in log["books_processed"]
            if entry.get("facts_job_id") not in logged
        ]
```

(placed just before the `for book in self.books:` loop).

In `src/ingest/run.py`: add `"add_book": "TODAY"` to `STOP_AFTER`; import
`from src.ingest.add_book import AddBookStage`; add `"add_book": AddBookStage` to the stage dict at
the `stage = {...}.get(...)` line; add a line for `add_book` to the module docstring's list of job
kinds.

- [ ] **Step 5: Implement the command**

In `scripts/ingest_job.py`:

Add `"add_book"` to `CITY_JOBS`. Add:

```python
def earlier_books(city_dir: Path) -> list[str]:
    """The book jobs whose stories the city already has, in the order they were added; []
    when it has none."""
    path = Path(city_dir) / city_files.LOG_FILE
    if not path.is_file():
        return []
    log = json.loads(path.read_text(encoding="utf-8"))
    return list(dict.fromkeys(
        entry["facts_job_id"] for entry in log.get("books_processed", [])
        if entry.get("facts_job_id")
    ))
```

In `job_inputs`, before the `if job.source.kind == "facts":` branch:

```python
    if job.source.kind == "add_book":
        books = write.read_facts(job, store)
        stories = add_book.touched_stories(job, books, stage.load_pois(store.log_dir.parent))
        hashes = {
            book.job.id: _sha256(json.dumps(book.job.phases["P3"], sort_keys=True))
            for book in books
        }
        added = next(b for b in books if b.job.id == job.source.adds)
        reads = (f"{Path(added.job.source.chunk_dir or '').name} added; "
                 f"{len({t.story.place for t in stories})} places rebuilt")
        return hashes | looked_up, write.estimate(client, stories), pricing.WRITE_PLAN, reads
```

(import `add_book` and `stage` from `src.ingest` alongside the existing imports; read the file's
import block whole first). The estimate still prices every fact at a touched place; facts the
engine remembers are not asked, so the real cost comes in under it.

In `main`, add the flag:

```python
    parser.add_argument("--add-book", default=None, metavar="JOB_ID",
                        help="add this finished book job to the city's stories; only the "
                        "places it touches are rebuilt")
```

include `args.add_book` in the "one of" count and its error message
(`"a new job needs one of --chunk-dir, --facts-from, --repair and --add-book"`), and create the job:

```python
    elif args.add_book is not None:
        earlier = earlier_books(city_dir)
        if args.add_book in earlier:
            print(f"refused: the city already has the stories of {args.add_book}")
            return 2
        job = store.create(city=args.city, source={
            "kind": "add_book", "jobs": [*earlier, args.add_book], "adds": args.add_book,
        })
```

In `_resume_refusal`, beside the `--repair` check:

```python
    if args.add_book is not None and args.add_book != source.get("adds"):
        return f"--add-book {args.add_book} conflicts with the job's {source.get('adds')}"
```

In the `Makefile`, after `ingest-stories`:

```make
ingest-add-book: ## Add one finished book job to a city's stories, rebuilding only the places it touches, on the LIVE client (spends). Usage: make ingest-add-book CITY=new_york BOOK=<book job id> [DATA_ROOT=data-ingest] [ARGS=--yes]. Prints the estimate and stops unless --yes.
	@test -n "$(CITY)" || { echo "ERROR: CITY is required." >&2; exit 2; }
	@test -n "$(BOOK)" || { echo "ERROR: BOOK (the finished book job id) is required." >&2; exit 2; }
	@$(PREFLIGHT) --label ingest-add-book $(PRE_PY) render-key
	@$(RENDER_LOCAL_EXEC) env INGEST_PROVIDER=anthropic INGEST_DATA_ROOT=$(or $(DATA_ROOT),data-ingest) \
		ONDOWAY_BATCH_REVIEW_TIMEOUT_S=$(INGEST_SYNC_TIMEOUT_S) \
		uv run python scripts/ingest_job.py --city $(CITY) --add-book $(BOOK) $(ARGS)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `NEO4J_URI=bolt://localhost:7688 uv run pytest tests/test_ingest_write.py tests/test_ingest_job_cli.py --tb=short`
Expected: all PASS.

- [ ] **Step 7: Lint, full suite, commit**

```bash
make lint
make test
git add src/ingest/jobs.py src/ingest/add_book.py src/ingest/write.py src/ingest/run.py scripts/ingest_job.py Makefile tests/test_ingest_write.py
git commit -m "feat(ingest): add a book to a city's stories, rebuilding only the places it touches"
```

A skip in `make test` counts as a failure; report it, do not wave it through.

---

### Task 5: Paid test on Harlem (owner's yes required before any `--yes`)

Two short Harlem chapters, in a fresh test folder, so nothing else is touched:
**book one** Frommer's 2024 walking tour (`frommers-nyc-2024`, `chunk-10-ch07-walking-tour-2-harlem`,
2,690 words); **book two** National Geographic 2016 (`national-geographic-walking-nyc`,
`chunk-08-the-heights-harlem`, 2,724 words). The older book exercises the online check.

**Folder:** `data-ingest/sandboxes/harlem-add-book/` (gitignored). Start it from a copy of
`data/new_york/poi-raw.json` only; no engine stories, no look-ups.

- [ ] **Step 1: Free estimates.** Run each command below without `--yes`; each prints its estimate
  and stops. Write the four estimates into the decisions file and set the ceiling at 1.5 times their
  sum. Ask the owner for a yes on that ceiling. Nothing below runs until they say yes.

```bash
make ingest-job CITY=new_york CHUNK_DIR=Books/new_york/frommers-nyc-2024 DATA_ROOT=data-ingest/sandboxes/harlem-add-book ARGS="--chunk chunk-10-ch07-walking-tour-2-harlem --as-of 2024"
make ingest-job CITY=new_york CHUNK_DIR=Books/new_york/national-geographic-walking-nyc DATA_ROOT=data-ingest/sandboxes/harlem-add-book ARGS="--chunk chunk-08-the-heights-harlem --as-of 2016"
```

  (The story-step estimates need the facts jobs to exist; print them right after Step 2's facts
  jobs, before their story steps, and stop for the yes if the total moves past the ceiling.)

- [ ] **Step 2: Book one, alone.** Facts job for Frommer's (`ARGS=".. --yes --max-usd <share>"`),
  then `make ingest-stories CITY=new_york JOBS=<frommers facts job> DATA_ROOT=... ARGS=...`. Run
  each under `caffeinate -dimsu`. Copy the folder to `harlem-add-book-after-book-one/`.

- [ ] **Step 3: Book two, added.** Facts job for National Geographic, then
  `make ingest-add-book CITY=new_york BOOK=<natgeo facts job> DATA_ROOT=... ARGS=...`.

- [ ] **Step 4: Score against the pass mark** (set now, before any run):

| Pass mark | How it is measured |
|---|---|
| **Untouched stays untouched** | Every book-one story at a place book two does not touch is byte-for-byte the same in `beats.json` (diff against the copy from Step 2) |
| **No fact checked twice** | No book-one fact text appears in the add-book job's `TODAY.json` `found` |
| **Unchanged stories kept** | Every book-one story at a touched place whose facts did not change has a `story_reused` event, and none of those is written again |
| **Told once** | The job summary reports 0 facts told more than once at one place |
| **Never lie** | Two fresh blind readers with web search, on every story the add-book job wrote: 0 serious errors, and no story talks about its sources |
| **Cost** | Under the ceiling the owner approved; the add-book job's cost is reported against what a full re-run of both books' stories would have cost (its own estimate line) |

- [ ] **Step 5: Report** in the decisions file (`Docs/ingestion/2026-12-14-fact-check-and-publish-decisions.md`)
  and to the owner in plain words. If a mark is missed: root-cause first (the diagnosing-bugs
  skill, a free check that goes red on the exact miss), and nothing more is built or run until the
  owner decides.

---

## Not in this plan

- **Whole books.** After Harlem passes, the next step is one whole book, then the others one at a
  time, through `--add-book`.
- **Swapping the old corpus out** (keeping the Wikipedia stories and the closed-or-moved fixes) and
  **Sai's review** come after the books go in cleanly.
- **Re-matching only changed places' facts.** An add-book run re-matches every place it touches;
  that is real new work, not repeated work, so it is not cached.
- **The estimate counting remembered facts.** It still prices them, so it errs high.

## Decisions (owner, grilling 2026-12-20)

1. **Books go in one at a time**, in the rebuild too: the first book makes a neighbourhood's
   stories, and every later book is added on top with `--add-book`. Each run stays small enough
   to stop, and the add-a-book path is proven on every book. The cost accepted: a busy place is
   rewritten each time a book adds something new about it.
2. **A story edited by hand stops the run.** Before anything is spent, the run names the
   edited stories and refuses; the owner decides. Facts are fixed through look-ups, which every
   later run respects. **And no path may let a stale fact live forever** (owner's condition).
   Paths found, and what closes each:
   - *A place no new book touches is never run again*, so its stories would never be checked
     again. Closed by a yearly refresh run per city: every fact whose online answer is over a
     year old is looked up again, and only stories whose telling changed are rewritten. It also
     refuses on edited stories, so those come back to a person at least once a year.
   - *A person's look-up never expires today.* Closed by question 3.
   - *A carried-over narration* is safe: once its facts' answers expire they are asked again,
     and a changed telling means a rewrite.
   - *A walker's "closed" report* should make the place's answers expire at once (the Dec 14
     rule). Not in this plan; noted for the app side.
3. **A person's look-up expires after a year like any other**, and the engine's fresh answer,
   having passed the full online check, replaces it with no flag. A person's look-up outranks
   the engine only while it is fresh. (Build note: `lookups.load` applies the same `KEPT_DAYS`
   rule as `load_remembered`; an expired person look-up is simply asked again.)
4. **A yearly refresh run is added to the plan** (`make ingest-refresh CITY=...`): every place,
   only facts whose answer is over a year old, only stories whose telling changed rewritten.
   Built with the rest; run by hand until the city is live.
5. **After launch, a rewritten story goes straight into the app once it passes every machine
   check.** Each run (an added book or a yearly refresh) shows the owner up to 10 of the stories
   it rewrote, about 15 minutes. A bad sample stops the next run, not the one already done. Sai's
   yes stays for a neighbourhood's first launch only.
6. **Spending:** every paid run keeps asking for the owner's yes until the Harlem test gives a
   real cost per chapter. From that, a standing limit per book is proposed: a run whose own
   estimate is under it goes ahead unasked and still stops itself at 1.5 times its estimate;
   anything over it waits for a yes.

## Changes to the tasks from these decisions

Each change below belongs to the task named; build it in that task's test → change → pass → lint
loop.

**Task 1, added: a person's look-up expires too (decision 3).** In `lookups.load`, take a
`today: date` argument and leave out entries older than `KEPT_DAYS`, exactly as `load_remembered`
does; share one helper:

```python
def _fresh(lookup: Lookup, today: date) -> bool:
    """Whether an answer is young enough to trust: one older than KEPT_DAYS is asked again."""
    return (today - date.fromisoformat(lookup.checked_on)).days <= KEPT_DAYS
```

Callers pass `date.today()` (`write.CityStage.open_books`, `scripts/ingest_job.py`, the tests'
`City.today_answers`). Test, in `tests/test_ingest_write.py`:

```python
def test_a_persons_look_up_over_a_year_old_is_asked_again_and_the_answer_replaces_it(tmp_path):
    city = City(tmp_path)
    look_up(city, {"fact": A_FACTS[1], "label": "left_out", "checked_on": "2000-01-01"})
    assert lookups.load(city.data / CITY, date.today()) == {}
    job = city.run(groups=[OPENING], told=[A_ALONE, B_FULL], checks=PASSING)
    assert job.status == "committed", job.error
    heiress = next(r for r in city.records() if r["story_slug"] == "the-heiress")
    assert A_FACTS[1] in [c["text"] for c in heiress["claims"]]
```

(`look_up` in the tests sets `checked_on` before `**row`, so the row's own date wins.)

**Task 4, added: a story edited by hand stops the run (decision 2).** In `src/ingest/city_files.py`:

```python
def edited_rows(city_dir: Path) -> list[dict[str, Any]]:
    """The `beats.json` rows the engine wrote that someone has changed since: the fact list
    still names them, but their fingerprint no longer matches."""
    rows = {row.get("beat_id"): row for row in _read_list(Path(city_dir) / BEATS_FILE)}
    return [
        rows[entry["row_id"]] for entry in _read_list(Path(city_dir) / FACTS_FILE)
        if entry.get("row_id") in rows
        and row_hash(rows[entry["row_id"]]) != entry.get("row_hash")
    ]
```

In `src/ingest/write.py`, at the start of `CityStage.read_stories` and of
`AddBookStage.read_stories`, after the places to be written are known:

```python
        edited = sorted(
            row["beat_id"] for row in city_files.edited_rows(self.city_dir)
            if row.get("poi_name") in places
        )
        if edited:
            raise JobRefused(
                f"these stories were changed by hand since the engine wrote them: {edited}; "
                "fix a story through a look-up, then put the engine's version back or remove it"
            )
```

(read `beats.json` once to confirm the row's place field is `poi_name`). Test:

```python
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
```

**New Task 5: the yearly refresh (decision 4).** A refresh is a stories run over every book the
city has, with the reuse from Tasks 1–3 doing the work: facts whose answer is under a year old are
not asked, and stories whose telling did not change are carried over. So it needs no new stage,
only a command. In `scripts/ingest_job.py`, add `--refresh` (no value): it creates
`{"kind": "facts", "jobs": earlier_books(city_dir)}` and refuses when the city has no books. In
the `Makefile`:

```make
ingest-refresh: ## Look up again every fact of a city whose online answer is over a year old, and rewrite only the stories whose telling changed, on the LIVE client (spends). Usage: make ingest-refresh CITY=new_york [DATA_ROOT=data-ingest] [ARGS=--yes]. Prints the estimate and stops unless --yes.
	@test -n "$(CITY)" || { echo "ERROR: CITY is required." >&2; exit 2; }
	@$(PREFLIGHT) --label ingest-refresh $(PRE_PY) render-key
	@$(RENDER_LOCAL_EXEC) env INGEST_PROVIDER=anthropic INGEST_DATA_ROOT=$(or $(DATA_ROOT),data-ingest) \
		ONDOWAY_BATCH_REVIEW_TIMEOUT_S=$(INGEST_SYNC_TIMEOUT_S) \
		uv run python scripts/ingest_job.py --city $(CITY) --refresh $(ARGS)
```

Test, in `tests/test_ingest_write.py`: first run over both books; age every remembered answer to
2000-01-01; a refresh-shaped run (`city.run(...)`) asks every fact again
(`count("TODAY") == 2`); with one answer changed the matching story is rewritten and the other is
carried over (`count("P4") == 1`). The old Task 5 (Harlem) becomes **Task 6**.

**Task 6 (Harlem), added: the owner's sample (decision 5).** After the add-book run, show the owner
up to 10 of the stories it wrote or rewrote, chosen at random, with the old version beside each
where there was one. This is the after-launch sample practised once.

## Words (glossary)

- **Adding a book:** putting one more book's facts into a city whose stories earlier books wrote.
  Only the places the new book touches are rebuilt; every other story stays as it is.
- **Look-up:** what is known about a fact from outside its book: its label, the sentence to tell,
  its sources and the day it was checked. A person's or the engine's; the freshest trusted answer
  wins, and none is trusted after a year.
- **Refresh:** the yearly run that looks up again every fact whose answer is over a year old and
  rewrites only the stories whose telling changed.
- **Edited story:** a story someone changed by hand after the engine wrote it. Any run that would
  rebuild its place stops and names it.

## Harlem: free estimates (2026-12-20)

| Step | Engine's projection (every re-ask) | Expected (re-asks at measured rates) |
|---|---|---|
| Frommer's Harlem facts (2,690 words, about 62 facts) | $3.69 | $0.87 |
| National Geographic Harlem facts (2,724 words) | $3.97 | $0.94 |
| Frommer's stories (about 20 stories) | printed after its facts exist; about $4–5 judged from the last runs | |
| National Geographic added (about 20 new stories, plus shared places) | printed after its facts exist; about $5–6 | |

Proposed ceiling for the whole test: **$20**. Each step stops itself at its own printed estimate;
if the story-step estimates, once printed, would take the total past $20, the run stops and
asks.

## Harlem result (2026-12-20)

Cost **$16.97** of the $20 approved: facts $2.43; Frommer's stories $8.40 under the clashing
disputed rule, then $1.03 redone under the fix (`a108b78`); National Geographic added $5.11.

| Pass mark | Result |
|---|---|
| Untouched stays untouched | **Met.** 20 of 20 book-one stories at places book two does not touch are byte-for-byte the same |
| No fact checked twice | **Met.** 113 facts looked up when book two was added; none had been looked up for book one |
| Unchanged stories kept | **Met.** 6 of 9 book-one stories at rebuilt places kept as they were; 2 rewritten because their facts changed; 1 joined others |
| Told once | **Met.** 6 facts matched across books; no fact told twice at one place; 0 near-repeats at places within 800 m |
| Never lie | **Missed.** Serious errors in 4 of 33 stories (Amateur Night: Michael Jackson was 8, not 9, and Gladys Knight did not win there; a Black majority north of 130th Street "by 1910"; the Studio Museum as "the first" Black art museum; the Cloisters collection told as shrinking from 3,000 to 2,000). Every one is in the online check's own sentence to tell; the writer told it faithfully |
| No talk of sources | **Missed.** 3 stories (Payton's two origin stories, the Cloisters count, the Cloisters Cross) set accounts side by side |
| Cost | **Met.** $16.97 |

One lost fact: the two books agree that the Apollo opened as a burlesque house, but the matcher
called them a disagreement, so the fact plays nowhere and waits for a person.

Readers' answers: `data-ingest/sandboxes/harlem-add-book/check/`. Stop rule: root cause first
(free), nothing more built or run until the owner decides.

## Why the online check told wrong facts (root cause, 2026-12-20, $0)

Method: the cited pages for each wrong sentence were downloaded and searched.

- **It did not make them up.** Four of the five wrong details are written in the pages it cited:
  the Apollo's own history page lists Gladys Knight among "Amateur Night winners";
  encyclopedia.com says "nine-year-old Michael"; Humanities Texas says that by 1910 Black
  residents "had become the majority group on the west side of Harlem north of 130th Street";
  Time Out says the Studio Museum "was the first Black fine arts museum in the country".
- **The rules let one page carry a fact.** Keeping a book's fact needs one agreeing page, and a
  place's own website is enough to change one. New details the check adds to a telling (an age,
  a winner, "the majority") get the one-page bar, not the two-source bar for a change. The check
  looks for a page that agrees and stops; it does not look for one that disagrees. The readers,
  searching afresh, found the pages that disagree.
- **One is a reasoning slip:** the Cloisters' two counts (3,000 in the guidebook, about 2,000 on
  the Met's site) are different ways of counting, but were labelled "changed", as if the
  collection shrank. (The Met's pages could not be fetched to confirm their wording.)
- Ruled out: details told from memory with no page behind them.

## The six flagged stories redone under the new source rules (2026-12-20)

Cost $1.17; the Harlem test in all **$18.14** of the $20 approved. Two fresh blind readers compared
old and new:

| | Reader 1 | Reader 2 |
|---|---|---|
| New preferred | 4 of 6 | 5 of 6 |
| New seriously wrong | 1 (Studio Museum "first") | 1 (the same) |
| Old seriously wrong | 4 | 3 |
| New talks of sources | 1 (Payton's two origin stories) | 0 |

Fixed: Michael Jackson's age, the "majority by 1910", the Cloisters count. Gladys Knight as an
Amateur Night winner now rests on the Apollo and a news report, and both readers accepted it.

Left: the Studio Museum "first". The engine let the book count as one of the two sources a "first"
needs, which the owner's rule does not; corrected so the two must be online, not counting the book.
Payton's two origin stories are a legend told the way the Dec 14 rule allows ("he liked to tell
how"); one reader heard it as talk of sources, the other as narrative.
