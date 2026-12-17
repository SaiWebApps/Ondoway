"""Tests for src/ingest/run.py, src/ingest/pricing.py and src/ingest/jobs.py: a book's job
from its chapters to its checked facts, resuming, and what either job is priced at.

Every test runs against llm.MockClient over the scripted Guggenheim job in
tests/ingest_job_script.py (the real Lonely Planet chunk-07 unit); no live client, no
network, no spend. Nothing here touches the repo's data/: every job writes under a
per-test data root. The stories job is tested in tests/test_ingest_write.py.
"""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest

from src.ingest import jobs, judge_claims, llm, match, pricing, run, write
from src.ingest import unit as unit_mod
from tests import ingest_job_script as script_mod


def _sink_and_events():
    events: list[tuple[str, dict]] = []

    def sink(kind: str, payload: dict) -> None:
        events.append((kind, payload))

    return events, sink


def _book_job(store: jobs.IngestJobStore, chunks: Path) -> jobs.IngestJob:
    return store.create(
        city=script_mod.CITY,
        source={"kind": "book", "chunk_dir": str(chunks)},
        as_of=2023,
        rights_basis="owned_copy",
    )


def _setup(tmp_path, place: str = script_mod.PLACE):
    """A store, its book job, the unit it reads, its data root and its script."""
    chunks = script_mod.chunk_dir(tmp_path)
    store = jobs.IngestJobStore()
    unit = script_mod.unit(chunks)
    return store, _book_job(store, chunks), unit, script_mod.data_dir(tmp_path), (
        script_mod.script(unit, place=place)
    )


def _facts(store, job, unit) -> dict[str, list[str]]:
    """The checked facts a book's job ended with, by story."""
    judged = store.phase_output(job.id, "P3")["judged"][unit.key]
    return {slug: [c["draft"]["text"] for c in claims] for slug, claims in judged.items()}


class _RecordingClient:
    """Records every call's (role, phase) in order; forwards to the mock."""

    def __init__(self, client) -> None:
        self._client = client
        self.calls: list[tuple[str, str]] = []
        self.batches: list[tuple[str, list[str], list[str]]] = []  # phase, ids, prompts

    def count_tokens(self, model_id, text):
        return self._client.count_tokens(model_id, text)

    def estimate(self, units, plan, **kwargs):
        return self._client.estimate(units, plan, **kwargs)

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self.calls.append((role, phase))
        return self._client.complete(role, prompt, schema, phase=phase, max_tokens=max_tokens)

    def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
        self.calls.append((role, phase))
        self.batches.append((phase, [cid for cid, _ in prompts], [p for _, p in prompts]))
        return self._client.complete_batch(
            role, prompts, schema, phase=phase, max_tokens=max_tokens
        )


def test_a_books_job_ends_with_its_checked_facts_and_writes_nothing(tmp_path):
    store, job, unit, data_root, scripted = _setup(tmp_path)
    _events, sink = _sink_and_events()
    client = llm.MockClient(sink, **scripted)

    run.run_job(job.id, store, client, data_root=data_root)

    assert job.status == "facts_ready", job.error
    assert job.events[0].message == "cost_estimate"
    assert [e.message for e in job.events if e.kind == "phase"] == ["P0", "P1", "P2", "P3"]
    assert {phase for _role, phase in client.calls} == {"P1", "P2", "P3"}
    assert _facts(store, job, unit) == {
        script_mod.STORY_SLUG: [c["text"] for c in script_mod.CLAIMS]
    }
    assert not (data_root / script_mod.CITY / "beats.json").exists()


def test_the_stories_job_writes_what_the_books_job_found(tmp_path):
    store, job, unit, data_root, scripted = _setup(tmp_path)
    _events, sink = _sink_and_events()
    run.run_job(job.id, store, llm.MockClient(sink, **scripted), data_root=data_root)
    stories = store.create(city=script_mod.CITY, source={"kind": "facts", "jobs": [job.id]})

    run.run_job(
        stories.id, store, llm.MockClient(sink, **script_mod.stories_script(unit)),
        data_root=data_root,
    )

    assert stories.status == "committed", stories.error
    [record] = script_mod.engine_records(data_root)
    assert record["beat_id"] == script_mod.BEAT_ID
    assert record["narration"]["text"] == script_mod.NARRATION
    assert all("span" not in s for c in record["claims"] for s in c["sources"])


def test_a_job_resumes_where_it_died(tmp_path):
    """A client with no P3 answers kills the job in P3 (the mock never fabricates); the
    next run starts there and pays for nothing twice."""
    store, job, unit, data_root, full = _setup(tmp_path)
    _events, sink = _sink_and_events()
    first = unit.custom_id(1)
    run.run_job(job.id, store, llm.MockClient(
        sink, answers=full["answers"], batch_answers={first: full["batch_answers"][first]},
    ), data_root=data_root)
    assert job.status == "error" and "no scripted batch answer" in job.error
    assert set(job.phases) == {"P0", "P1", "P2"}

    recorder = _RecordingClient(llm.MockClient(sink, batch_answers=full["batch_answers"]))
    run.run_job(job.id, store, recorder, data_root=data_root)

    assert job.status == "facts_ready", job.error
    assert {phase for _role, phase in recorder.calls} == {"P3"}


def _with_ticket_omitted(unit, scripted: dict) -> None:
    scripted["batch_answers"].update(script_mod.omissions_answer(
        unit, [{"fact": script_mod.TICKET["text"], "span": script_mod.TICKET["span"]}]
    ))


def test_a_fact_the_claims_left_out_is_asked_for_once_and_added(tmp_path):
    """Only the omitted fact is extracted, grouped and checked; the first pass is shown so
    nothing is repeated, and is never run again."""
    store, job, unit, data_root, scripted = _setup(tmp_path)
    _with_ticket_omitted(unit, scripted)
    scripted["answers"]["author"].append(script_mod.ticket_story_answer("c04"))
    scripted["batch_answers"] |= {
        unit.custom_id(2): script_mod.claims_answer([script_mod.TICKET]),
        **script_mod.verdicts(unit, ["c04"]),
    }
    _events, sink = _sink_and_events()
    recorder = _RecordingClient(llm.MockClient(sink, **scripted))

    run.run_job(job.id, store, recorder, data_root=data_root)

    assert job.status == "facts_ready", job.error
    assert [phase for _role, phase in recorder.calls] == [
        "P1", "P2", "P3", "P3", "P1", "P2", "P3"
    ]
    supplement = [prompts for phase, _ids, prompts in recorder.batches if phase == "P1"][1][0]
    assert "Write claims ONLY for" in supplement
    assert all(c["text"] in supplement for c in (*script_mod.CLAIMS, script_mod.TICKET))
    judged = [cid for phase, ids, _ in recorder.batches if phase == "P3" for cid in ids]
    assert judged.count(judge_claims.judge_custom_id(unit, "c01", 1)) == 1
    assert store.phase_output(job.id, "P3")["reasked_units"] == [unit.key]
    first = [c["text"] for c in script_mod.CLAIMS]
    assert list(_facts(store, job, unit).values()) == [first, [script_mod.TICKET["text"]]]


def test_an_omission_reask_that_fails_keeps_the_first_pass(tmp_path):
    store, job, unit, data_root, scripted = _setup(tmp_path)
    _with_ticket_omitted(unit, scripted)
    scripted["batch_answers"][unit.custom_id(2)] = _unreadable(script_mod.RESPONSE_AUTHOR_MODEL)
    _events, sink = _sink_and_events()

    run.run_job(job.id, store, llm.MockClient(sink, **scripted), data_root=data_root)

    assert job.status == "facts_ready", job.error
    assert _facts(store, job, unit) == {
        script_mod.STORY_SLUG: [c["text"] for c in script_mod.CLAIMS]
    }


def _unreadable(model_id: str) -> llm.MockAnswer:
    return llm.MockAnswer(text="not json", model_id=model_id)


@pytest.mark.parametrize("phase", ["P2", "P3"])
def test_one_failing_item_is_held_and_never_ends_the_job(tmp_path, phase):
    store, job, unit, data_root, scripted = _setup(tmp_path)
    bad = _unreadable(script_mod.RESPONSE_AUTHOR_MODEL)
    if phase == "P2":
        scripted["answers"]["author"] = [bad, bad]
    else:
        scripted["batch_answers"][judge_claims.judge_custom_id(unit, "c01", 1)] = _unreadable(
            script_mod.RESPONSE_JUDGE_MODEL
        )
    _events, sink = _sink_and_events()

    run.run_job(job.id, store, llm.MockClient(sink, **scripted), data_root=data_root)

    assert job.status == "facts_ready", job.error
    assert [e for e in job.events if e.message in ("beat_held", "unit_held")
            and e.data.get("phase") == phase]


def test_a_chapter_with_no_facts_stops_the_job_and_is_asked_again_on_resume(tmp_path):
    """Finishing without it would leave part of the book out unseen."""
    store, job, unit, data_root, scripted = _setup(tmp_path)
    bad = _unreadable(script_mod.RESPONSE_AUTHOR_MODEL)
    _events, sink = _sink_and_events()
    run.run_job(job.id, store, llm.MockClient(
        sink, batch_answers={unit.custom_id(1): bad, unit.custom_id(2): bad}
    ), data_root=data_root)
    assert job.status == "error" and unit.key in job.error

    run.run_job(job.id, store, llm.MockClient(sink, **scripted), data_root=data_root)
    assert job.status == "facts_ready", job.error


def test_a_url_source_is_refused_before_any_call(tmp_path):
    store, _job, _unit, data_root, scripted = _setup(tmp_path)
    _events, sink = _sink_and_events()
    url_job = store.create(
        city=script_mod.CITY, source={"kind": "url", "url": "https://en.wikipedia.org/wiki/X"},
        as_of="2026-09-01", rights_basis="cc_by_sa",
    )
    client = llm.MockClient(sink, **scripted)
    run.run_job(url_job.id, store, client, data_root=data_root)
    assert url_job.status == "error"
    assert "url sources are not ingested yet" in url_job.error
    assert client.calls == [] and client.count_calls == []


def test_a_book_source_may_name_the_chunks_it_ingests(tmp_path):
    """Slice 9 runs ONE chunk of a fifteen-chunk book. A book source may
    carry `chunks`, a subset of the manifest's filenames (stems accepted);
    P0 then intakes only those, in manifest order. A name the manifest
    does not carry refuses the job before any call — a typo must never
    quietly ingest the whole book. Without `chunks` every manifest chunk
    is a unit, as before."""
    chunks = script_mod.chunk_dir(tmp_path)
    manifest_path = chunks / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    (chunks / "chunk-08-upper-west-side.txt").write_text(
        "Central Park\n\nThe park opened in 1858.\n", encoding="utf-8"
    )
    manifest["chunks"].append(
        {"chunk_number": 8, "filename": "chunk-08-upper-west-side.txt", "section_title": "UWS"}
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    store = jobs.IngestJobStore()

    whole_book = _book_job(store, chunks)
    units, _manifest = run.intake(whole_book)
    assert [u.chunk for u in units] == [script_mod.LP_CHUNK, "chunk-08-upper-west-side"]

    one_chunk = store.create(
        city=script_mod.CITY,
        source={"kind": "book", "chunk_dir": str(chunks), "chunks": [script_mod.LP_CHUNK]},
        as_of=2023,
        rights_basis="owned_copy",
    )
    units, _manifest = run.intake(one_chunk)
    assert [u.chunk for u in units] == [script_mod.LP_CHUNK]

    typo = store.create(
        city=script_mod.CITY,
        source={"kind": "book", "chunk_dir": str(chunks), "chunks": ["chunk-07-upper-east"]},
        as_of=2023,
        rights_basis="owned_copy",
    )
    _events, sink = _sink_and_events()
    client = llm.MockClient(sink, **script_mod.script(script_mod.unit(chunks)))
    run.run_job(typo.id, store, client, data_root=script_mod.data_dir(tmp_path))
    snap = store.snapshot(typo.id)
    assert snap.status == "error"
    assert "chunk-07-upper-east" in (snap.error or "") and "manifest" in (snap.error or "")
    assert client.calls == [] and client.count_calls == []


def test_each_chapter_is_judged_in_its_own_round(tmp_path):
    """One round per stage holds every claim of a chapter, and a failed round costs at most
    that chapter."""
    chunks = script_mod.chunk_dir(tmp_path)
    second = "chunk-08-upper-west-side-central-park"
    shutil.copyfile(chunks / f"{script_mod.LP_CHUNK}.txt", chunks / f"{second}.txt")
    manifest = json.loads((chunks / "manifest.json").read_text())
    manifest["chunks"].append(
        {"chunk_number": 8, "filename": f"{second}.txt", "section_title": "Upper West Side"}
    )
    (chunks / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    store = jobs.IngestJobStore()
    job = _book_job(store, chunks)
    one = script_mod.unit(chunks)
    other = unit_mod.load_unit(
        chunks.parent, city=script_mod.CITY, source_id=script_mod.LP_SOURCE, chunk=second,
        as_of=2023, rights_basis="owned_copy",
    )
    scripts = [script_mod.script(one), script_mod.script(other)]
    _events, sink = _sink_and_events()
    recorder = _RecordingClient(llm.MockClient(
        sink, answers={"author": [a for s in scripts for a in s["answers"]["author"]]},
        batch_answers={k: v for s in scripts for k, v in s["batch_answers"].items()},
    ))

    run.run_job(job.id, store, recorder, data_root=script_mod.data_dir(tmp_path))

    assert job.status == "facts_ready", job.error
    rounds = [ids for phase, ids, _ in recorder.batches
              if phase == "P3" and all(i.endswith("-j1") for i in ids)]
    assert [len(ids) for ids in rounds] == [3, 3]


# ── What a job is projected to cost ────────────────────────────────────────


def _counting_client() -> llm.MockClient:
    return llm.MockClient(lambda _k, _p: None, count_tokens_fn=lambda _m, text: len(text.split()))


def _eight_sentences(tmp_path):
    unit = script_mod.unit(script_mod.chunk_dir(tmp_path))
    text = " ".join(f"Sentence number {i} states one fact about the place." for i in range(8))
    return unit.model_copy(update={"text": text}), len(text.split())


def test_a_books_estimate_prices_one_check_per_claim_each_reading_the_chapter(tmp_path):
    unit, words = _eight_sentences(tmp_path)
    estimate = pricing.estimate_book(_counting_client(), [unit])
    rows = list(zip(pricing.BOOK_PLAN, estimate.rows, strict=True))
    judge = next(cost for row, cost in rows if row.per == "claims")
    assert judge.calls == 5  # round(8 sentences x 0.63 claims)
    assert judge.input_tokens == 5 * (words + rows[4][0].call.overhead_tokens)
    group = rows[2]
    assert group[1].input_tokens == (
        5 * pricing.CLAIM_TOKENS + group[0].call.overhead_tokens
    )


def test_a_stories_estimate_counts_the_facts_on_disk(tmp_path):
    store, job, _unit, data_root, scripted = _setup(tmp_path)
    run.run_job(job.id, store, llm.MockClient(lambda _k, _p: None, **scripted),
                data_root=data_root)
    stories_job = store.create(city=script_mod.CITY, source={"kind": "facts", "jobs": [job.id]})
    [book] = write.read_facts(stories_job, store)
    estimate = write.estimate(_counting_client(), book.stories)
    calls = {(r.phase, r.role): r.calls for r in estimate.rows}
    assert calls == {("TODAY", "narration_judge"): 1, ("MATCH", "merge_judge"): 1,
                     ("P4", "author"): 1, ("P5", "narration_judge"): 1}
    matching = next(row for row in estimate.rows if row.phase == "MATCH")
    assert matching.output_tokens == 3 * match.MATCH_EXPECTED_OUTPUT_TOKENS_PER_FACT


def test_the_printed_figures_run_from_no_reask_to_every_call_at_its_limit(tmp_path):
    unit, _words = _eight_sentences(tmp_path)
    estimate = pricing.estimate_book(_counting_client(), [unit])
    figures = pricing.spend(pricing.BOOK_PLAN, estimate)
    assert figures["first_pass"] < figures["expected"] < figures["projected"]
    assert figures["projected"] < figures["cap_bound"]
    assert figures["projected"] == pytest.approx(estimate.total_usd)
    through_p2 = pricing.spend(pricing.BOOK_PLAN[: pricing.ROWS_THROUGH["P2"]], estimate)
    assert through_p2["projected"] == pytest.approx(sum(r.usd for r in estimate.rows[:4]))


def test_no_live_client_in_this_file():
    """This $0-spend test file never names a live LLM client or reads its
    API key. Its own body is exempt from the walk below — this docstring
    and the assert messages name those things on purpose to describe the
    rule, which is not the violation the rule guards against.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    self_name = "test_no_live_client_in_this_file"
    forbidden_names = {"AnthropicClient", "anthropic"}
    forbidden_env_var = "ANTHROPIC_API_KEY"

    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == self_name:
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                assert sub.id not in forbidden_names, f"{sub.id!r} must not appear in this file"
            elif isinstance(sub, ast.Attribute):
                assert sub.attr not in forbidden_names, (
                    f"{sub.attr!r} must not appear in this file"
                )
            elif isinstance(sub, ast.ImportFrom) and sub.module:
                assert sub.module.split(".")[0] not in forbidden_names, (
                    f"from-import of {sub.module!r} must not appear in this file"
                )
            elif isinstance(sub, ast.alias):
                top_level_name = sub.name.split(".")[0]
                assert top_level_name not in forbidden_names, (
                    f"import of {sub.name!r} must not appear in this file"
                )
                assert sub.asname not in forbidden_names, (
                    f"import alias {sub.asname!r} must not appear in this file"
                )
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                assert forbidden_env_var not in sub.value, (
                    f"{forbidden_env_var!r} must not appear in this file"
                )
