"""Tests for scripts/ingest_job.py — `make ingest-job CITY= CHUNK_DIR= [ARGS=]`,
the headless launcher slice 9 runs the first REAL jobs through
(Docs/ingestion/rebuild-spec.md §8 slice 9; owner rulings 2026-09-12).

Every test runs the mock provider (`INGEST_PROVIDER=mock`, the scripted
Guggenheim job in tests/ingest_job_script.py); no live client, no network,
no spend (test_no_live_client_in_this_file). Nothing touches the repo's
data/: every job writes under a per-test data root.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import scripts.ingest_job as ingest_job
from src.ingest import jobs, llm
from tests import ingest_job_script as script_mod


def _mock_env(tmp_path, monkeypatch) -> dict:
    """A per-test chunk dir, the repo-shaped data dir (real poi-raw.json),
    an empty data-ingest root, and the scripted mock wired into the env
    `run.client_from_env` reads."""
    chunks = script_mod.chunk_dir(tmp_path)
    repo_data = script_mod.data_dir(tmp_path)
    data_root = tmp_path / "data-ingest"
    unit = script_mod.unit(chunks)
    script_path = tmp_path / "script.json"
    script_mod.write_script(script_path, script_mod.script(unit))
    monkeypatch.setenv("INGEST_PROVIDER", "mock")
    monkeypatch.setenv("INGEST_MOCK_SCRIPT", str(script_path))
    monkeypatch.delenv("INGEST_DATA_ROOT", raising=False)
    argv = [
        "--city", script_mod.CITY,
        "--chunk-dir", str(chunks),
        "--chunk", script_mod.LP_CHUNK,
        "--as-of", "2023",
        "--data-root", str(data_root),
        "--repo-data", str(repo_data),
    ]
    return {"chunks": chunks, "repo_data": repo_data, "data_root": data_root, "argv": argv}



def _fact_list(city_dir: Path, records: list[dict]) -> None:
    """The engine's records as a finished job leaves them in the fact list.
    The summary reads only these, never the story rows."""
    (city_dir / "beats.json").write_text("[]", encoding="utf-8")
    (city_dir / "claims.json").write_text(
        json.dumps([{"row_id": None, "row_hash": None, "record": r} for r in records]),
        encoding="utf-8",
    )

def test_the_data_root_is_created_from_the_repos_poi_file_and_never_overwritten(tmp_path):
    """The new-schema beats file lives in a root beside data/ until the
    slice-10 swap (owner ruling): `ensure_root` copies the city's real
    poi-raw.json there and starts an EMPTY new-shape beats.json, so P0's
    legacy-shape gate never sees the real legacy file. A root that already
    holds beats is left exactly as it is — a second job must merge into
    the first job's beats, never restart from nothing."""
    repo_data = script_mod.data_dir(tmp_path)  # the city's real poi-raw.json
    data_root = tmp_path / "data-ingest"

    paths = ingest_job.ensure_root(data_root, repo_data, script_mod.CITY)

    city_dir = data_root / script_mod.CITY
    assert paths == {"poi_raw": city_dir / "poi-raw.json", "beats": city_dir / "beats.json"}
    assert (city_dir / "poi-raw.json").read_bytes() == (
        repo_data / script_mod.CITY / "poi-raw.json"
    ).read_bytes()
    assert json.loads((city_dir / "beats.json").read_text(encoding="utf-8")) == []

    (city_dir / "beats.json").write_text('[{"beat_id": "kept"}]', encoding="utf-8")
    ingest_job.ensure_root(data_root, repo_data, script_mod.CITY)
    assert (city_dir / "beats.json").read_text(encoding="utf-8") == '[{"beat_id": "kept"}]'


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


def test_without_yes_the_estimate_is_printed_and_nothing_runs(tmp_path, monkeypatch, capsys):
    """The owner sees the ceiling before every real job (spend is approved,
    the estimate is still shown): without `--yes` the run prints the
    estimate — total, per-phase rows, the prices' date — names the flag
    that spends, exits 2, and no phase runs: the beats file is still empty
    and no job log line beyond the estimate exists."""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main(ws["argv"])

    out = capsys.readouterr().out
    assert rc == 2
    assert "estimated spend: $" in out and "(a projection:" in out  # never "ceiling"
    assert "first-pass (no re-asks): $" in out
    assert "expected (re-asks at measured rates): $" in out  # the number the go decision reads
    assert "cap-bound (every row at its max_tokens): $" in out  # the true upper limit
    assert "ceiling" not in out
    assert "P1" in out and "P6" in out
    assert "in/call=" in out  # per-call input, so each model's own token count is visible
    assert "--yes" in out
    beats = ws["data_root"] / script_mod.CITY / "beats.json"
    assert json.loads(beats.read_text(encoding="utf-8")) == []
    assert "phase P1" not in out


def test_with_yes_the_job_commits_writes_its_log_and_prints_the_measurements(
    tmp_path, monkeypatch, capsys
):
    """With `--yes` the job runs P0-P7 on the provider the env names and
    commits into the data root's beats file. Because the store is
    process-local, the WHOLE job log is written to
    `{data_root}/{city}/jobs/{job_id}.jsonl` (one event per line, the
    estimate first, P7 last) so the slice-9 measurements survive the
    process; the run closes with the summary the owner reads: status and
    beats written, the P6 hold rate with its denominator spelled out
    (here: one story, skipped because no beat was at the place, so no
    merge was judged and the rate is n/a), and the P3 precision counters
    (attempt-one refusals, drops, leak-gate drops)."""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    records = script_mod.engine_records(ws["data_root"])
    assert [r["beat_id"] for r in records] == [script_mod.BEAT_ID]

    logs = list((ws["data_root"] / script_mod.CITY / "jobs").glob("*.jsonl"))
    assert len(logs) == 1
    lines = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    assert lines[0]["message"] == "cost_estimate"
    assert lines[-1]["kind"] == "phase" and lines[-1]["message"] == "P7"
    assert [line["seq"] for line in lines] == list(range(1, len(lines) + 1))

    assert "status=committed" in out and "beats_written=1" in out
    assert "stories=1" in out and "merge_judged=0" in out and "held=0" in out
    assert "skipped_no_beat=1" in out and "new_place=0" in out and "hold_rate=n/a" in out
    assert "refused_attempt1=0" in out and "dropped=0" in out and "leak_gate_drops=0" in out


def test_the_summary_measures_real_calls_and_spend_against_the_estimate(
    tmp_path, monkeypatch, capsys
):
    """Slice 9's bar is "cost within 25% of the estimate", so the run must
    measure itself: the CLI counts every call the client actually made,
    per phase (a batch counts each prompt), prices the usage the
    completions report at the same table the estimate used, and prints
    both beside the estimate. On the scripted mock the Guggenheim job
    makes one P1, one P2, four P3 (three verdicts + the omission check),
    one P4, one P5 batch of the narration's sentences and no P6 call, and
    the mock reports zero usage, so actual spend is $0."""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "spend: projected=$" in out and "actual=$0.0000" in out
    assert "cap_bound=$" in out and "actual/projected=" in out and "ceiling" not in out
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    assert "P2 est=2 act=1" in calls_line  # group + its re-ask row, no fan-out; one real call
    assert "P3 est=" in calls_line and "act=4" in calls_line
    assert "P6 est=" in calls_line and "act=0" in calls_line


def test_a_story_held_at_p4_survives_the_cli_in_the_held_sidecar(tmp_path, monkeypatch, capsys):
    """Slice 9 job 1 run 4 end to end: the CLI runs a job whose only story's
    narration copies the source twice, the story is held at P4, the process
    returns — and the held story is on disk with its judged claims whole, in
    `{data_root}/{city}/held/{job_id}.jsonl`, where the next session can
    re-narrate it. Before this, the item lived only in the process."""
    ws = _mock_env(tmp_path, monkeypatch)
    unit = script_mod.unit(ws["chunks"])
    lifted = (
        "Solomon Guggenheim bought abstract art at the behest of his art adviser, "
        "an eccentric German baroness named Hilla Rebay."
    )
    lifted_again = (
        "A mining magnate began acquiring abstract art in his 60s at the behest of "
        "his adviser, Hilla Rebay."
    )
    scripted = script_mod.script(unit)
    scripted["answers"]["author"] = [
        scripted["answers"]["author"][0],
        script_mod.narration_answer(lifted),
        script_mod.narration_answer(lifted_again),
        # ADR-0005's one more try at P4, lifted again, so the story stays held.
        script_mod.narration_answer(lifted),
        script_mod.narration_answer(lifted_again),
    ]
    script_mod.write_script(tmp_path / "script.json", scripted)

    rc = ingest_job.main([*ws["argv"], "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "status=committed" in out and "beats_written=0" in out
    sidecars = list((ws["data_root"] / script_mod.CITY / "held").glob("*.jsonl"))
    assert len(sidecars) == 1
    items = [json.loads(line) for line in sidecars[0].read_text(encoding="utf-8").splitlines()]
    assert [(i["kind"], i["story_slug"], i["shown"]["phase"]) for i in items] == [
        ("narration_held", script_mod.STORY_SLUG, "P4")
    ]
    spans = [c["draft"]["source"]["span"] for c in items[0]["shown"]["judged_claims"]]
    assert spans == [c["span"] for c in script_mod.CLAIMS]
    assert f"queued narration_held {script_mod.STORY_SLUG} -> {sidecars[0]}" in out


def test_the_job_log_survives_a_run_that_dies_mid_way(tmp_path, monkeypatch):
    """The judge on the first paid job: the store is in-memory, so a
    SIGINT, a crash or an OOM during a paid run must not lose what was
    already bought. Every event is written to the JSONL the moment it
    lands, not when the run ends: here the runner is replaced by one that
    logs an event and then dies with KeyboardInterrupt (which `run_job`
    does not catch), and the line is on disk when `main` propagates it."""
    ws = _mock_env(tmp_path, monkeypatch)

    def dying_run_job(job_id, store, client, *, data_root=None, stop_after=None):
        store.append_event(job_id, "info", "batch_submitted", data={"phase": "P1"})
        raise KeyboardInterrupt

    monkeypatch.setattr(ingest_job.run, "run_job", dying_run_job)
    with pytest.raises(KeyboardInterrupt):
        ingest_job.main([*ws["argv"], "--yes"])

    logs = list((ws["data_root"] / script_mod.CITY / "jobs").glob("*.jsonl"))
    assert len(logs) == 1
    lines = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    assert [line["message"] for line in lines] == ["batch_submitted"]


class _Usage:
    input_tokens = 10
    output_tokens = 5
    cache_creation_input_tokens = 0
    cache_read_input_tokens = 0


class _Completion:
    model_id = "claude-opus-5-20260601"
    usage = _Usage()


class _RolelessClient:
    """A client whose `roles` lacks the role it answers for — the meter's
    price lookup raises, and that must never reach the run."""

    def __init__(self) -> None:
        self.roles: dict[str, str] = {}

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        return _Completion()


def test_the_meter_never_alters_or_ends_a_paid_run(capsys):
    """The judge on the first paid job: the meter sits on the call path, so
    an exception inside it would end a paid run in `error` after the
    money is spent. A metering failure loses a number, printed as a
    warning; the completion still comes back and the call is still
    counted."""
    meter = ingest_job._CountingClient(_RolelessClient())

    completion = meter.complete("author", "p", None, phase="P2", max_tokens=1)

    assert isinstance(completion, _Completion)
    assert meter.calls == {"P2": 1}
    assert meter.usd == 0.0
    assert "meter warning" in capsys.readouterr().out


class _RaisingClient:
    roles: dict[str, str]

    def __init__(self) -> None:
        self.roles = {}

    def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
        raise RuntimeError("truncated at max_tokens")


def test_the_meter_counts_a_batch_that_raised(capsys):
    """Job 1 (2026-09-12): the P1 batch was submitted and billed, then the
    client raised on the truncated answer — and the meter reported zero
    calls, because it counted only after the inner call returned. A
    submitted prompt is a call whether or not its answer was usable: the
    count lands even when the client raises, and the exception still
    propagates. Usage is unknowable then (the exception carries no usage),
    so spend stays a lower bound and the summary must say so."""
    meter = ingest_job._CountingClient(_RaisingClient())

    with pytest.raises(RuntimeError):
        meter.complete_batch("author", [("a1", "p"), ("a2", "q")], None, phase="P1", max_tokens=1)

    assert meter.calls == {"P1": 2}
    assert meter.unmetered == {"P1": 2}


def test_client_events_reach_the_job_log_once_the_job_exists(tmp_path, capsys):
    """Job 1's JSONL log had no batch id in it — `batch_submitted` and the
    heartbeats go to the client's sink, which only printed. Once the job
    exists they are appended to the job log through the store (which also
    prints them); before it exists they are printed; and `cost_estimate`
    is only ever printed, because the runner logs its own copy."""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    holder: dict[str, str] = {}
    sink = ingest_job.client_event_sink(store, holder)

    sink("batch_submitted", {"phase": "P1", "batch_id": "early"})  # no job yet: printed only
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
        rights_basis="owned_copy",
    )
    holder["job_id"] = job.id
    sink("cost_estimate", {"total_usd": 1.0})
    sink("batch_submitted", {"phase": "P1", "batch_id": "msgbatch_1"})
    sink("batch_polling", {"phase": "P1", "batch_id": "msgbatch_1", "elapsed_s": 10})

    out = capsys.readouterr().out
    assert out.count("batch_submitted") == 2 and "batch_polling" in out
    log_text = (tmp_path / "jobs" / f"{job.id}.jsonl").read_text(encoding="utf-8")
    logged = [json.loads(line) for line in log_text.splitlines()]
    assert [e["message"] for e in logged] == ["batch_submitted", "batch_polling"]
    assert logged[0]["data"]["batch_id"] == "msgbatch_1"


def test_every_new_review_item_is_written_to_the_held_sidecar_as_it_is_queued(tmp_path):
    """Slice 9 job 1 run 4 (2026-09-14): the review queue lived only in the
    CLI's process, so four held stories were lost when the job ended. The
    store now appends each NEW queue item, whole, to
    `{city root}/held/{job_id}.jsonl` the moment it is queued — the same
    crash-safe rule as the job log — and re-queueing identical content (one
    item, by hash) writes nothing more."""
    store = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
        rights_basis="owned_copy",
    )
    held = {"story": {"story_slug": "a"}, "judged_claims": [{"claim": 1}], "reason": "lift"}
    for shown in (held, held, {**held, "reason": "not_entailed"}):
        store.queue(
            job_id=job.id, city="new_york", kind="narration_held", story_slug="a",
            place="Solomon R. Guggenheim Museum", reason=shown["reason"], shown=shown,
            held_back={"claims": 1, "duration_sec": 0},
        )

    sidecar = tmp_path / "new_york" / "held" / f"{job.id}.jsonl"
    lines = [json.loads(line) for line in sidecar.read_text(encoding="utf-8").splitlines()]
    assert [item["reason"] for item in lines] == ["lift", "not_entailed"]
    assert lines[0]["shown"] == held
    assert lines[0]["item_id"] == jobs.shown_hash(held)


def test_a_resume_withdraws_the_items_its_rerun_phases_had_queued(tmp_path):
    """An item queued by a phase that a resume runs again is stale: the phase will
    queue what still needs a person. Withdrawing from P6 drops this job's P6 and P7
    items, from memory and from the held file; its P4 item and another job's items
    stay."""
    store = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    job, other = (
        store.create(city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
                     rights_basis="owned_copy")
        for _ in range(2)
    )
    for job_id, phase, reason in (
        (job.id, "P4", "lift"), (job.id, "P6", "merge"), (job.id, "P7", "arc"),
        (other.id, "P6", "other job"),
    ):
        store.queue(
            job_id=job_id, city="new_york", kind="narration_held", story_slug=reason,
            place="P", reason=reason, shown={"reason": reason, "job": job_id},
            held_back={"claims": 1, "duration_sec": 0}, phase=phase,
        )

    store.withdraw(job.id, "P6")

    assert sorted(i.reason for i in store.items("new_york")) == ["lift", "other job"]
    sidecar = tmp_path / "new_york" / "held" / f"{job.id}.jsonl"
    on_disk = [json.loads(line)["reason"] for line in sidecar.read_text().splitlines()]
    assert on_disk == ["lift"]

    # A new process sees only the file: withdrawing there clears it the same way.
    fresh = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    store.queue(
        job_id=job.id, city="new_york", kind="new_place", story_slug="s", place="P",
        reason="again", shown={"reason": "again"}, held_back={"claims": 1}, phase="P6",
    )
    fresh.withdraw(job.id, "P4")
    assert sidecar.read_text() == ""


def test_only_an_item_with_no_safe_default_waits_for_a_person():
    """A story the job already settled (left out, or written as its own story) is a
    record, not a decision: the pile a person works through holds only items with no
    default applied and no decision yet."""
    store = jobs.IngestJobStore()
    for reason, default in (("left out", {"applied": "left_out"}), ("new place", None)):
        store.queue(
            job_id="j", city="new_york", kind="new_place", story_slug=reason, place="P",
            reason=reason, shown={"reason": reason}, held_back={"claims": 1}, default=default,
        )

    assert [i.reason for i in store.for_review("new_york")] == ["new place"]
    assert len(store.items("new_york")) == 2


class _UsageOf:
    def __init__(self, i: int, o: int) -> None:
        self.input_tokens, self.output_tokens = i, o
        self.cache_creation_input_tokens = self.cache_read_input_tokens = 0


class _CompletionOf:
    model_id = "claude-opus-5-20260601"

    def __init__(self, i: int, o: int) -> None:
        self.usage = _UsageOf(i, o)


class _PhasedClient:
    def __init__(self) -> None:
        self.roles = {"author": "claude-opus-5", "claim_judge": "claude-haiku-4-5"}

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        return _CompletionOf(500, 900)

    def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
        return {cid: _CompletionOf(6000, 90) for cid, _p in prompts}


def test_the_meter_keeps_tokens_per_phase(capsys):
    """Job 1's summary had only total tokens; the sync phases (P2, P4) were
    unrecoverable afterwards because only batches can be read back. The
    meter keeps input and output tokens per phase and the calls line
    prints them, so every phase's real per-call shape is on the console
    and in the log after any run."""
    meter = ingest_job._CountingClient(_PhasedClient())
    meter.complete("author", "p", None, phase="P4", max_tokens=1)
    meter.complete("author", "p", None, phase="P4", max_tokens=1)
    meter.complete_batch("claim_judge", [("a", "p"), ("b", "q")], None, phase="P3", max_tokens=1)

    assert meter.phase_tokens == {"P4": {"in": 1000, "out": 1800}, "P3": {"in": 12000, "out": 180}}
    zero_rows = [
        ingest_job.llm.PhaseCost(
            phase=call.phase, role=call.role, model_id="claude-opus-5", batch=False,
            calls=0, input_tokens=0, output_tokens=0, usd=0.0,
        )
        for call in ingest_job.run.PLAN
    ]
    estimate = ingest_job.llm.CostEstimate(
        units=1, rows=zero_rows, total_input_tokens=0, total_output_tokens=0, total_usd=0.0,
        prices_cached_on="x",
    )
    lines = ingest_job._spend_lines(estimate, meter)
    calls_line = next(line for line in lines if line.startswith("calls:"))
    assert "P4 est=0 act=2 in/call=500 out/call=900" in calls_line
    assert "P3 est=0 act=2 in/call=6000 out/call=90" in calls_line


def test_the_hold_rate_counts_only_stories_a_merge_actually_judged(tmp_path):
    """Job 1's summary printed merge_judged=12 on a run whose P6 made zero
    calls: the denominator was stories minus `merge_skipped`, and a story
    at a NEW place skips the merge without that event. A story is judged
    only when a merge decided it (`merge_decided`) or held it (`beat_held`
    in P6); the rate is held over judged, and the stories that never
    reached a merge are reported by why."""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
        rights_basis="owned_copy",
    )
    for slug in ("a", "b", "c"):
        store.append_event(job.id, "info", "merge_skipped", data={"story_slug": slug})
    store.append_event(job.id, "info", "merge_decided", data={"story_slug": "d", "story": "same"})
    store.append_event(
        job.id, "info", "beat_held", data={"story_slug": "e", "phase": "P6", "reason": "disagree"}
    )
    store.set_phase(job.id, "P6", {"new": ["a", "b", "c", "f", "g"], "applied": ["d"]})
    store.set_phase(job.id, "P7", {"written": 6})
    finished = store.get(job.id)

    text = ingest_job.summary(finished, tmp_path / "x.jsonl")

    assert (
        "p6: stories=7 merge_judged=2 held=1 skipped_no_beat=3 new_place=2 hold_rate=0.50"
        in text
    )


def _kill_in_p3(ws, capsys) -> str:
    """Run the scripted job with no P3 answers (the mock never fabricates, so
    it dies in P3 with P0-P2 done) and return its job id."""
    unit = script_mod.unit(ws["chunks"])
    full = script_mod.script(unit)
    script_mod.write_script(
        ws["chunks"].parent.parent.parent / "script.json",
        {
            "answers": full["answers"],
            "batch_answers": {unit.custom_id(1): full["batch_answers"][unit.custom_id(1)]},
        },
    )
    rc = ingest_job.main([*ws["argv"], "--yes"])
    capsys.readouterr()
    assert rc == 1
    jobs_dir = ws["data_root"] / script_mod.CITY / "jobs"
    job_dirs = [p for p in jobs_dir.iterdir() if p.is_dir()]
    assert len(job_dirs) == 1, list(jobs_dir.iterdir())
    return job_dirs[0].name


def _resume_script(ws) -> None:
    """Answers for P3 onward only: no P1 claims answer and no P2 stories
    answer, so a resume that repaid P1 or P2 could not commit the beat."""
    unit = script_mod.unit(ws["chunks"])
    full = script_mod.script(unit)
    batch = dict(full["batch_answers"])
    del batch[unit.custom_id(1)]
    script_mod.write_script(
        ws["chunks"].parent.parent.parent / "script.json",
        {"answers": {"author": [script_mod.narration_answer()]}, "batch_answers": batch},
    )


def test_a_job_killed_in_p3_resumes_from_its_phase_files_without_repaying_p1_or_p2(
    tmp_path, monkeypatch, capsys
):
    """Slice 9 job 2 lost ten hours three times because phase outputs lived
    only in the CLI's process. Each phase's output is now written under
    `{data_root}/{city}/jobs/{job_id}/`, and `--resume JOB_ID --yes` rebuilds
    the job from disk and runs from the first missing phase: with a script
    that holds no P1 or P2 answers it still commits the beat, and the job log
    carries a `resumed` event and continues its seq numbering."""
    ws = _mock_env(tmp_path, monkeypatch)
    job_id = _kill_in_p3(ws, capsys)
    job_dir = ws["data_root"] / script_mod.CITY / "jobs" / job_id
    assert sorted(p.name for p in job_dir.glob("P*.json")) == ["P0.json", "P1.json", "P2.json"]
    assert (job_dir / "job.json").exists()
    _resume_script(ws)

    rc = ingest_job.main(["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
                          "--repo-data", str(ws["repo_data"]), "--resume", job_id, "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "status=committed" in out
    records = script_mod.engine_records(ws["data_root"])
    assert [r["beat_id"] for r in records] == [script_mod.BEAT_ID]
    assert records[0]["narration"]["text"] == script_mod.NARRATION
    log_path = ws["data_root"] / script_mod.CITY / "jobs" / f"{job_id}.jsonl"
    log = [json.loads(line) for line in log_path.read_text("utf-8").splitlines()]
    resumed = [e for e in log if e["message"] == "resumed"]
    assert resumed and resumed[0]["data"]["phases"] == ["P0", "P1", "P2"]
    assert [e["seq"] for e in log] == sorted({e["seq"] for e in log})  # no restart at 1


def test_a_phase_file_is_on_disk_before_its_phase_event_is_logged(tmp_path):
    """A phase the log calls done must be resumable: the file is written (to a
    temporary name, then renamed) before the `phase` event is appended."""
    store = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
        rights_basis="owned_copy",
    )
    seen: list[bool] = []
    original = store.append_event

    def spying(job_id, kind, message, **kwargs):
        if kind == "phase":
            seen.append((tmp_path / "new_york" / "jobs" / job_id / f"{message}.json").exists())
        return original(job_id, kind, message, **kwargs)

    store.append_event = spying
    store.set_phase(job.id, "P1", {"claims": {}})
    assert seen == [True]
    assert json.loads((tmp_path / "new_york" / "jobs" / job.id / "P1.json").read_text()) == {
        "claims": {}
    }


@pytest.mark.parametrize(
    "case",
    ["unknown", "committed_p7", "committed_book_log", "gap", "chunk_changed", "beats_changed",
     "conflicting_as_of"],
)
def test_a_resume_that_could_repay_or_corrupt_is_refused_before_any_call(
    tmp_path, monkeypatch, capsys, case
):
    """`--resume` refuses — exit 2, the reason printed, nothing run — for an
    unknown job; a job that already committed (its P7.json, or the book log
    naming its id: P7 commits before its phase file lands); phase files with
    a gap; a source chunk whose text changed; a beats file another run
    changed since the job started (a saved P6 holds the whole file); or a
    flag that contradicts the job."""
    ws = _mock_env(tmp_path, monkeypatch)
    job_id = _kill_in_p3(ws, capsys)
    city_dir = ws["data_root"] / script_mod.CITY
    job_dir = city_dir / "jobs" / job_id
    extra: list[str] = []
    expected = {
        "unknown": "unknown job", "committed_p7": "already committed",
        "committed_book_log": "already committed", "gap": "gap",
        "chunk_changed": "chunk", "beats_changed": "story file or fact list changed",
        "conflicting_as_of": "as-of",
    }[case]
    if case == "unknown":
        job_id = "0" * 32
    elif case == "committed_p7":
        (job_dir / "P7.json").write_text('{"written": 1}', encoding="utf-8")
    elif case == "committed_book_log":
        (city_dir / "book-log.json").write_text(
            json.dumps({"city": script_mod.CITY, "books_processed": [{"job_id": job_id}]}),
            encoding="utf-8",
        )
    elif case == "gap":
        (job_dir / "P1.json").unlink()
    elif case == "chunk_changed":
        chunk = ws["chunks"] / f"{script_mod.LP_CHUNK}.txt"
        chunk.write_text(chunk.read_text(encoding="utf-8") + "\nedited", encoding="utf-8")
    elif case == "beats_changed":  # another job committed beats meanwhile
        script_mod.seed_beats(ws["data_root"], script_mod.existing_records())
    elif case == "conflicting_as_of":
        extra = ["--as-of", "1999"]
    _resume_script(ws)
    before = (city_dir / "beats.json").read_bytes()

    rc = ingest_job.main(["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
                          "--repo-data", str(ws["repo_data"]), "--resume", job_id, "--yes",
                          *extra])

    out = capsys.readouterr().out
    assert rc == 2, out
    assert "resume refused" in out and expected in out, out
    assert (city_dir / "beats.json").read_bytes() == before
    assert "phase P3" not in out


def test_the_summary_names_a_story_held_by_an_isolated_transport_failure(tmp_path):
    """The round collapse made a per-request transport failure hold ONE story
    (`story_held`) instead of the unit — so a job can now finish `committed`
    with a story silently missing. The summary is the only place a reader
    would see it, and it counted `beat_held` alone.
    """
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
        rights_basis="owned_copy",
    )
    store.append_event(
        job.id,
        "info",
        "story_held",
        data={
            "unit_key": "lonely-planet-chunk-07",
            "story_slug": "derided-then-adored",
            "reason": "transport: batch unit 'lp-c61-j1' errored: boom",
        },
    )
    store.set_phase(job.id, "P7", {"written": 41})
    finished = store.get(job.id)

    text = ingest_job.summary(finished, tmp_path / "x.jsonl")

    assert "stories_held (P3)=1" in text, text
    assert "derided-then-adored" in text and "errored" in text, text


def test_stop_after_p3_runs_only_p1_to_p3_prices_only_them_and_writes_no_beat(
    tmp_path, monkeypatch, capsys
):
    """A measurement of P1's claims needs P1-P3 exactly as a job runs them,
    and nothing after: `--stop-after P3` ends the job after P3 with status
    `stopped` (never `committed`: nothing was written), keeps P1-P3's saved
    output for a later look, calls no P4, P5 or P6, and prints what P1-P3
    alone are projected to cost beside the whole job's figure — a go must be
    asked against the run's own price."""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--stop-after", "P3", "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=stopped" in out
    stop_line = next(line for line in out.splitlines() if line.startswith("stop-after P3:"))
    spend_line = next(line for line in out.splitlines() if line.startswith("spend:"))
    stage = float(stop_line.split("projected=$")[1].split()[0])
    whole = float(spend_line.split("projected=$")[1].split()[0])
    assert 0 < stage < whole
    assert "cap_bound=$" in stop_line and "expected=$" in stop_line
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    for phase in ("P4", "P5", "P6"):
        assert f"{phase} est=" in calls_line
        assert f"{phase} est=" not in calls_line or calls_line.split(f"{phase} est=")[1].split(
            "act="
        )[1].split()[0] == "0", calls_line
    assert "act=4" in calls_line.split("P3 est=")[1].split("|")[0]
    city_dir = ws["data_root"] / script_mod.CITY
    assert json.loads((city_dir / "beats.json").read_text(encoding="utf-8")) == []
    (job_dir,) = [p for p in (city_dir / "jobs").iterdir() if p.is_dir()]
    assert (job_dir / "P3.json").is_file() and not (job_dir / "P4.json").exists()


def test_stop_after_p2_runs_only_p1_and_p2_and_prices_only_them(tmp_path, monkeypatch, capsys):
    """Confirming the P2 re-ask fix on the production model (2026-11-30) needs P2 alone over
    frozen P1 claims: `--stop-after P2` ends the job after P2 with status `stopped`, calls no
    P3 judge, keeps P2's output, and prints P1-P2's own price.
    [undo: drop "P2" from STOP_AFTER_ROWS or its early return -> RED]"""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--stop-after", "P2", "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=stopped" in out
    stop_line = next(line for line in out.splitlines() if line.startswith("stop-after P2:"))
    assert float(stop_line.split("projected=$")[1].split()[0]) > 0
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    assert calls_line.split("P3 est=")[1].split("act=")[1].split()[0] == "0", calls_line
    city_dir = ws["data_root"] / script_mod.CITY
    (job_dir,) = [p for p in (city_dir / "jobs").iterdir() if p.is_dir()]
    assert (job_dir / "P2.json").is_file() and not (job_dir / "P3.json").exists()


def test_the_summary_says_what_became_of_every_story_and_which_rule_stopped_it(tmp_path):
    """Owner, 2026-10-01: "make sure the rules we put in place aren't going to kill a ton
    of good stories". Every story P2 produced ends one of four ways — written, written but
    held, folded into an existing beat, or left out — and a story left out names the rule
    that stopped it, read off its last hold. Before this, r5's three lost stories took a
    hand-rolled script to find. Event shapes are r5's own. [undo: drop the stories line →
    RED]"""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2024,
        rights_basis="owned_copy",
    )
    place = "Frick Collection"
    slugs = ["kept", "kept-held", "lifted", "folded", "one-fact"]
    store.set_phase(job.id, "P2", {"stories": {"u1": [
        {"story_slug": s, "place": place} for s in slugs
    ]}})
    ids = {s: f"new_york/frick-collection/{s}" for s in slugs}
    store.set_phase(job.id, "P6", {"new": [ids["kept"], ids["kept-held"], ids["one-fact"]]})
    beats = tmp_path / "beats.json"
    _fact_list(tmp_path, [
        {"beat_id": ids["kept"], "story_slug": "kept", "review": {"held": False}},
        {"beat_id": ids["kept-held"], "story_slug": "kept-held", "review": {"held": True}},
        {"beat_id": "new_york/frick-collection/older", "story_slug": "older",
         "review": {"held": False}},
    ])
    store.set_phase(job.id, "P7", {"beats_path": str(beats), "written": 3})
    for message, data in (
        ("beat_held", {"story_slug": "lifted", "phase": "P4",
                       "reason": "lift: 'for the deadly johnstown flood of 1889' copied"}),
        ("merge_absorbed", {"story_slug": "folded"}),
        ("commit_held", {"beat_id": ids["one-fact"], "errors": [
            f"ARC_TOO_FEW_CLAIMS {ids['one-fact']}: beat_type 'anecdote' requires >=2 claims"
        ]}),
    ):
        store.append_event(job.id, "info", message, data=data)

    text = ingest_job.summary(store.get(job.id), tmp_path / "x.jsonl")

    assert (
        "stories: produced=5 written=2 (held=1) folded=1 left_out=2 "
        "by_rule: arc_minimum=1 lift=1"
    ) in text, text
    assert "  left out [lift] lifted:" in text and "  left out [arc_minimum] one-fact:" in text


def test_two_units_with_the_same_story_slug_are_two_stories_with_two_fates(tmp_path):
    """The judge, 2026-10-01: P2 slugs are unique within a UNIT only, and the job writes a
    second same-slug story at the same place as "<slug>-2" (run._free_slug). Keyed by
    slug, both collapsed into one "written" — produced=2, written=1, left_out=0 — and a
    story actually lost read as written. Each produced story now takes its own beat id,
    and fates always add up to produced. [undo: match by bare slug → RED]"""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2024,
        rights_basis="owned_copy",
    )
    place = "Frick Collection"
    store.set_phase(job.id, "P2", {"stories": {
        "u1": [{"story_slug": "visiting", "place": place}],
        "u2": [{"story_slug": "visiting", "place": place},
               {"story_slug": "visiting", "place": place}],
    }})
    first, second = "new_york/frick-collection/visiting", "new_york/frick-collection/visiting-2"
    store.set_phase(job.id, "P6", {"new": [first, second]})
    beats = tmp_path / "beats.json"
    _fact_list(tmp_path, [
        {"beat_id": first, "story_slug": "visiting", "review": {"held": False}},
        {"beat_id": second, "story_slug": "visiting-2", "review": {"held": False}},
    ])
    store.set_phase(job.id, "P7", {"beats_path": str(beats), "written": 2})

    text = ingest_job.summary(store.get(job.id), tmp_path / "x.jsonl")

    assert "stories: produced=3 written=2 (held=0) folded=0 left_out=1 " in text, text
    assert "  left out [unknown] visiting:" in text


def test_summary_of_reprints_a_finished_jobs_summary_from_disk_and_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    """`--summary-of <job>` ($0, `make ingest-job-summary`): rebuilds a finished job from
    its directory (`restore`) and prints the same summary, story fates included — so a
    past job (job-B r3-r5) can be read the way the next one will be. It writes nothing.
    [undo: drop the --summary-of branch → argparse refuses → RED]"""
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    capsys.readouterr()
    jobs_dir = ws["data_root"] / script_mod.CITY / "jobs"
    [job_id] = [p.name for p in jobs_dir.iterdir() if p.is_dir()]
    before = sorted((p, p.stat().st_mtime) for p in ws["data_root"].rglob("*"))

    rc = ingest_job.main(["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
                          "--summary-of", job_id])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "read from disk: phases P0 P1 P2 P3 P4 P5 P6 P7" in out
    assert "stories: produced=1 written=1 (held=0) folded=0 left_out=0 by_rule: none" in out
    assert sorted((p, p.stat().st_mtime) for p in ws["data_root"].rglob("*")) == before


def test_a_story_whose_every_claim_the_claim_check_refused_is_left_out_by_that_rule(tmp_path):
    """Job-B r5 (2026-10-01): three stories ("the famous dollhouse upstairs", the
    Guggenheim's retrospectives and admission) left no event in the replay's log — P3, run
    once in the original job, had refused every claim (one for saying "noted for its fame"
    of "a famed dollhouse"). Their fate comes from P3's own record: no surviving claim →
    left out [claim_check]. P3's story list is the one counted (it adds re-ask stories).
    [undo: count P2 and skip the P3 check → "unknown" → RED]"""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(
        city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2024,
        rights_basis="owned_copy",
    )
    place = "Museum of the City of New York"
    stories = [{"story_slug": "the-famous-dollhouse-upstairs", "place": place},
               {"story_slug": "from-the-reask", "place": place}]
    store.set_phase(job.id, "P2", {"stories": {"u1": stories[:1]}})
    store.set_phase(job.id, "P3", {
        "stories": {"u1": stories},
        "judged": {"u1": {"the-famous-dollhouse-upstairs": [], "from-the-reask": [{"c": 1}]}},
    })
    kept = "new_york/museum-of-the-city-of-new-york/from-the-reask"
    store.set_phase(job.id, "P6", {"new": [kept]})
    beats = tmp_path / "beats.json"
    _fact_list(tmp_path, [{"beat_id": kept, "review": {"held": False}}])
    store.set_phase(job.id, "P7", {"beats_path": str(beats), "written": 1})

    text = ingest_job.summary(store.get(job.id), tmp_path / "x.jsonl")

    assert "stories: produced=2 written=1 (held=0) folded=0 left_out=1 by_rule: claim_check=1" in (
        text
    ), text
    assert "  left out [claim_check] the-famous-dollhouse-upstairs: every claim" in text


class _PricedInner:
    """A stub client whose every sync answer reports 100k output tokens on the author
    (opus, $25/Mtok → $2.50 a call), so the meter crosses a ceiling on a known call."""

    def __init__(self) -> None:
        self.roles = {"author": "claude-opus-5"}
        self.calls = 0

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self.calls += 1
        return llm.Completion(
            text="{}", model_id="claude-opus-5", stop_reason="end_turn",
            usage=llm.Usage(input_tokens=0, output_tokens=100_000,
                            cache_creation_input_tokens=0, cache_read_input_tokens=0,
                            batch=False, batch_id=None, request_id=None),
        )


def test_the_meter_refuses_a_new_call_once_spend_reaches_the_ceiling():
    """The judge, 2026-10-01: a "$45 ceiling" watched by hand is no ceiling — the only
    real bound on a 7-unit pilot was its $754 cap-bound. `--max-usd` makes the meter
    refuse any NEW call once metered spend reaches it, so the overshoot is at most the
    call already made. It raises SpendCeilingReached, not a ValueError: P5 treats a
    ValueError from a batch as a transport hold and would carry on story by story.
    [undo: drop the ceiling check → the third call is made → RED]"""
    inner = _PricedInner()
    meter = ingest_job._CountingClient(inner, max_usd=4.0)
    meter.complete("author", "p", {}, phase="P4", max_tokens=10)   # $2.50
    meter.complete("author", "p", {}, phase="P4", max_tokens=10)   # $5.00, past the ceiling
    with pytest.raises(ingest_job.SpendCeilingReached) as refused:
        meter.complete("author", "p", {}, phase="P4", max_tokens=10)
    assert inner.calls == 2
    assert not isinstance(refused.value, ValueError)
    assert "$5.00" in str(refused.value) and "$4.00" in str(refused.value)
    unlimited = ingest_job._CountingClient(_PricedInner())
    for _ in range(3):
        unlimited.complete("author", "p", {}, phase="P4", max_tokens=10)


def test_the_ceiling_also_refuses_a_new_batch():
    """P1, P3 and P5 spend through complete_batch — most of a job's money. A new batch is
    refused at the ceiling too; a batch is metered at the Batch discount (two calls here,
    $2.50). [undo: drop the check from complete_batch → RED]"""
    inner = _PricedInner()
    inner.complete_batch = lambda role, prompts, schema, *, phase, max_tokens: {
        cid: inner.complete(role, p, schema, phase=phase, max_tokens=max_tokens)
        for cid, p in prompts
    }
    meter = ingest_job._CountingClient(inner, max_usd=2.0)
    meter.complete_batch("author", [("a", "p"), ("b", "p")], {}, phase="P1", max_tokens=10)
    with pytest.raises(ingest_job.SpendCeilingReached):
        meter.complete_batch("author", [("c", "p")], {}, phase="P1", max_tokens=10)
    assert inner.calls == 2


def test_a_job_that_hits_its_ceiling_ends_in_error_and_spends_nothing_more(
    tmp_path, monkeypatch, capsys
):
    """End to end on the mock: `--max-usd 0` refuses the first call, the job ends
    `error` with the ceiling named (run_job keeps finished phases for --resume), and the
    CLI exits nonzero. [undo: ignore --max-usd → the job commits → RED]"""
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--yes", "--max-usd", "0"])

    out = capsys.readouterr().out
    assert rc == 1, out
    assert "summary: status=error" in out
    assert "spend ceiling" in out


def test_a_job_stopped_by_its_ceiling_resumes_and_commits(tmp_path, monkeypatch, capsys):
    """The ceiling is a pause, not a loss: the stopped job's directory is kept, and
    `--resume <job>` (with a higher ceiling, or none) carries it to `committed`."""
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes", "--max-usd", "0"]) == 1
    capsys.readouterr()
    jobs_dir = ws["data_root"] / script_mod.CITY / "jobs"
    [job_id] = [p.name for p in jobs_dir.iterdir() if p.is_dir()]

    rc = ingest_job.main(["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
                          "--repo-data", str(ws["repo_data"]), "--resume", job_id, "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=committed" in out


def test_ingest_job_gives_a_sync_call_time_for_a_full_length_p2_answer():
    """Big Onion chunk-01 (50 KB, 2026-11-30): P2's re-ask ran past the shared 300 s
    sync timeout on all four tries and ended the job. `make ingest-job` must set
    ONDOWAY_BATCH_REVIEW_TIMEOUT_S to at least the time a P2_MAX_TOKENS answer takes
    at 50 output tokens a second, a 2x margin on the ~103/s measured on that chunk's
    first P2 ask (12,274 output tokens in 119 s).
    [undo: drop ONDOWAY_BATCH_REVIEW_TIMEOUT_S from the ingest-job recipe → RED]"""
    import re

    from src.ingest import group

    makefile = (Path(__file__).resolve().parent.parent / "Makefile").read_text()
    recipe = makefile.split("\ningest-job:", 1)[1].split("\n\n", 1)[0]
    found = re.search(r"ONDOWAY_BATCH_REVIEW_TIMEOUT_S=\$\((\w+)\)", recipe)
    assert found, "ingest-job does not set ONDOWAY_BATCH_REVIEW_TIMEOUT_S"
    default = re.search(rf"^{found.group(1)}\s*\?=\s*(\d+)\s*$", makefile, re.M)
    assert default, f"{found.group(1)} has no ?= default"
    assert int(default.group(1)) >= group.P2_MAX_TOKENS / 50
