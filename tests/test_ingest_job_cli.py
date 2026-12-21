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
from src.ingest import jobs, llm, pricing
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
    assert "P1" in out and "P3" in out and "MATCH" not in out
    assert "in/call=" in out  # per-call input, so each model's own token count is visible
    assert "--yes" in out
    beats = ws["data_root"] / script_mod.CITY / "beats.json"
    assert json.loads(beats.read_text(encoding="utf-8")) == []
    assert "phase P1" not in out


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
    queue what still needs a person. Withdrawing from P5 drops this job's P5 and P7
    items, from memory and from the held file; its P4 item and another job's items
    stay."""
    store = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    job, other = (
        store.create(city="new_york", source={"kind": "book", "chunk_dir": "x"}, as_of=2022,
                     rights_basis="owned_copy")
        for _ in range(2)
    )
    for job_id, phase, reason in (
        (job.id, "P4", "lift"), (job.id, "P5", "check"), (job.id, "P7", "arc"),
        (other.id, "P5", "other job"),
    ):
        store.queue(
            job_id=job_id, city="new_york", kind="narration_held", story_slug=reason,
            place="P", reason=reason, shown={"reason": reason, "job": job_id},
            held_back={"claims": 1, "duration_sec": 0}, phase=phase,
        )

    store.withdraw(job.id, "P5")

    assert sorted(i.reason for i in store.items("new_york")) == ["lift", "other job"]
    sidecar = tmp_path / "new_york" / "held" / f"{job.id}.jsonl"
    on_disk = [json.loads(line)["reason"] for line in sidecar.read_text().splitlines()]
    assert on_disk == ["lift"]

    # A new process sees only the file: withdrawing there clears it the same way.
    fresh = ingest_job._PrintingStore(tmp_path / "new_york" / "jobs")
    store.queue(
        job_id=job.id, city="new_york", kind="new_place", story_slug="s", place="P",
        reason="again", shown={"reason": "again"}, held_back={"claims": 1}, phase="P5",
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
        for call in (row.call for row in pricing.BOOK_PLAN)
    ]
    estimate = ingest_job.llm.CostEstimate(
        units=1, rows=zero_rows, total_input_tokens=0, total_output_tokens=0, total_usd=0.0,
        prices_cached_on="x",
    )
    lines = ingest_job._spend_lines(estimate, pricing.BOOK_PLAN, meter)
    calls_line = next(line for line in lines if line.startswith("calls:"))
    assert "P4 est=0 act=2 in/call=500 out/call=900" in calls_line
    assert "P3 est=0 act=2 in/call=6000 out/call=90" in calls_line


def _jobs_on_disk(ws) -> list[str]:
    folder = ws["data_root"] / script_mod.CITY / "jobs"
    return [p.name for p in folder.iterdir() if p.is_dir()]


def _answer_with(ws, scripted: dict) -> None:
    script_mod.write_script(ws["chunks"].parent.parent.parent / "script.json", scripted)


def _common(ws) -> list[str]:
    return ["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
            "--repo-data", str(ws["repo_data"])]


def _stories_job(ws, *more: str) -> list[str]:
    """The stories job's arguments over the one book job on disk, its answers scripted."""
    [book] = _jobs_on_disk(ws)
    _answer_with(ws, script_mod.stories_script(script_mod.unit(ws["chunks"])))
    return [*_common(ws), "--facts-from", book, *more]


def test_a_books_job_prints_its_facts_its_calls_and_writes_its_log(tmp_path, monkeypatch, capsys):
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=facts_ready" in out and "facts: 3 in 1 stories" in out
    assert "refused_attempt1=0 dropped=0 leak_gate_drops=0" in out
    assert "spend: projected=$" in out and "actual=$0.0000" in out
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    assert "P2 est=2 act=1" in calls_line  # the grouping and its redo; one real call
    assert "act=4" in calls_line.split("P3 est=")[1]  # three claims and the omission check
    [log] = (ws["data_root"] / script_mod.CITY / "jobs").glob("*.jsonl")
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["message"] == "cost_estimate"
    assert (lines[-1]["kind"], lines[-1]["message"]) == ("phase", "P3")
    assert [line["seq"] for line in lines] == list(range(1, len(lines) + 1))


def test_the_stories_job_is_priced_first_then_writes_and_says_what_became_of_each_story(
    tmp_path, monkeypatch, capsys
):
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    argv = _stories_job(ws)
    capsys.readouterr()

    assert ingest_job.main(argv) == 2
    out = capsys.readouterr().out
    assert "estimated spend: $" in out and "MATCH" in out and "P1 " not in out
    assert len(_jobs_on_disk(ws)) == 1  # nothing ran

    assert ingest_job.main([*argv, "--yes"]) == 0
    out = capsys.readouterr().out
    assert "summary: status=committed beats_written=1" in out
    assert "stories: produced=1 written=1" in out
    assert [r["beat_id"] for r in script_mod.engine_records(ws["data_root"])] == [
        script_mod.BEAT_ID
    ]


def test_a_refresh_asks_only_what_is_over_a_year_old_and_keeps_unchanged_stories(
    tmp_path, monkeypatch, capsys
):
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*_common(ws), "--refresh"]) == 2
    assert "no stories from the engine yet" in capsys.readouterr().out
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    assert ingest_job.main([*_stories_job(ws), "--yes"]) == 0
    capsys.readouterr()

    assert ingest_job.main([*_common(ws), "--refresh", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "stories kept as they were (facts unchanged): 1" in out
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    # Nothing is looked up again and no story is written or checked again.
    assert all(f"{p} est={n} act=0" in calls_line
               for p, n in (("TODAY", 1), ("P4", 3), ("P5", 2)))


def test_adding_a_book_the_city_already_has_is_refused(tmp_path, monkeypatch, capsys):
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    assert ingest_job.main([*_stories_job(ws), "--yes"]) == 0
    [book] = [j for j in _jobs_on_disk(ws)
              if json.loads((ws["data_root"] / script_mod.CITY / "jobs" / j / "job.json")
                            .read_text())["source"]["kind"] == "book"]
    capsys.readouterr()
    assert ingest_job.main([*_common(ws), "--add-book", book, "--yes"]) == 2
    assert "already has the stories" in capsys.readouterr().out


def test_a_story_that_cannot_be_written_is_on_disk_whole_for_later(tmp_path, monkeypatch, capsys):
    """The review queue lives in the process; the held file is what survives it."""
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    argv = _stories_job(ws, "--yes")
    scripted = script_mod.stories_script(script_mod.unit(ws["chunks"]))
    scripted["answers"]["author"] = [script_mod.narration_answer("Imagine the museum.")] * 4
    _answer_with(ws, scripted)
    capsys.readouterr()

    assert ingest_job.main(argv) == 0

    out = capsys.readouterr().out
    assert "stories: produced=1 left_out=1" in out
    assert f"left out [narration] {script_mod.STORY_SLUG}: framing" in out
    [held] = (ws["data_root"] / script_mod.CITY / "held").glob("*.jsonl")
    [item] = [json.loads(line) for line in held.read_text(encoding="utf-8").splitlines()]
    assert (item["kind"], item["phase"]) == ("narration_held", "P4")
    assert [c["draft"]["text"] for c in item["shown"]["judged_claims"]] == [
        c["text"] for c in script_mod.CLAIMS
    ]


def test_the_fates_always_add_up_to_the_stories_produced(tmp_path):
    """Rules must not kill good stories unseen: every story a book gave ends one way, and
    one that is not told names the rule that stopped it."""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    job = store.create(city="new_york", source={"kind": "facts", "jobs": ["b"]})
    keys = ["kept", "waits", "thin", "absorbed", "alone", "unsaid", "lifted"]
    store.set_phase(job.id, "MATCH", {
        "stories": [], "produced": [
            {"key": k, "story_slug": k, "place": "P", "title": k, "facts": []} for k in keys
        ],
        "settled": [
            {"event": "story_joined", "key": "thin", "into": "kept"},
            {"event": "story_told_elsewhere", "key": "absorbed"},
            {"event": "story_left_out", "key": "alone", "rule": "too_few_facts", "reason": "r"},
        ],
    })
    for key, rule in (("unsaid", "narration"), ("lifted", "commit_check")):
        store.append_event(job.id, "info", "story_left_out", data={
            "key": key, "story_slug": key, "place": "P", "rule": rule, "reason": "why"})
    store.set_phase(job.id, "P7", {"written": {"kept": "id1", "waits": "id2"},
                                   "waiting": ["waits"]})

    fates = {r["key"]: (r["fate"], r["rule"]) for r in ingest_job.story_fate_rows(job)}

    assert fates == {
        "kept": ("written", None), "waits": ("waiting", None), "thin": ("joined", None),
        "absorbed": ("told_elsewhere", None), "alone": ("left_out", "too_few_facts"),
        "unsaid": ("left_out", "narration"), "lifted": ("left_out", "commit_check"),
    }
    text = ingest_job.summary(job, tmp_path / "x.jsonl")
    assert "produced=7 joined=1 left_out=3 told_elsewhere=1 waiting=1 written=1" in text


def test_summary_of_reprints_a_finished_job_from_disk_and_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    [book] = _jobs_on_disk(ws)
    assert ingest_job.main(_stories_job(ws, "--yes")) == 0
    [stories] = [job for job in _jobs_on_disk(ws) if job != book]
    capsys.readouterr()
    before = sorted((p, p.stat().st_mtime) for p in ws["data_root"].rglob("*"))

    for job, said in ((book, "facts: 3 in 1 stories"), (stories, "produced=1 written=1")):
        assert ingest_job.main([*_common(ws), "--summary-of", job]) == 0
        assert said in capsys.readouterr().out

    assert sorted((p, p.stat().st_mtime) for p in ws["data_root"].rglob("*")) == before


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


def test_a_job_killed_in_p3_resumes_without_repaying_p1_or_p2(tmp_path, monkeypatch, capsys):
    """The script for the resume holds no P1 or P2 answer, so repaying either would fail."""
    ws = _mock_env(tmp_path, monkeypatch)
    job_id = _kill_in_p3(ws, capsys)
    job_dir = ws["data_root"] / script_mod.CITY / "jobs" / job_id
    assert sorted(p.name for p in job_dir.glob("P*.json")) == ["P0.json", "P1.json", "P2.json"]
    unit = script_mod.unit(ws["chunks"])
    batch = dict(script_mod.script(unit)["batch_answers"])
    del batch[unit.custom_id(1)]
    _answer_with(ws, {"answers": {}, "batch_answers": batch})

    rc = ingest_job.main([*_common(ws), "--resume", job_id, "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "status=facts_ready" in out
    log = [json.loads(line) for line in
           (job_dir.parent / f"{job_id}.jsonl").read_text("utf-8").splitlines()]
    [resumed] = [e for e in log if e["message"] == "resumed"]
    assert resumed["data"]["phases"] == ["P0", "P1", "P2"]
    assert [e["seq"] for e in log] == sorted({e["seq"] for e in log})  # no restart at 1


@pytest.mark.parametrize(("case", "expected"), [
    ("unknown", "unknown job"),
    ("finished", "already finished"),
    ("gap", "gap in the phase files"),
    ("chunk_changed", "changed since it started"),
    ("conflicting_as_of", "conflicts with the job's"),
])
def test_a_resume_that_could_repay_or_corrupt_is_refused_before_any_call(
    tmp_path, monkeypatch, capsys, case, expected
):
    ws = _mock_env(tmp_path, monkeypatch)
    job_id = _kill_in_p3(ws, capsys)
    job_dir = ws["data_root"] / script_mod.CITY / "jobs" / job_id
    extra: list[str] = []
    if case == "unknown":
        job_id = "nope"
    elif case == "finished":
        (job_dir / "P3.json").write_text("{}", encoding="utf-8")
    elif case == "gap":
        (job_dir / "P1.json").unlink()
    elif case == "chunk_changed":
        chunk = ws["chunks"] / f"{script_mod.LP_CHUNK}.txt"
        chunk.write_text(chunk.read_text(encoding="utf-8") + "\nedited", encoding="utf-8")
    else:
        extra = ["--as-of", "1999"]

    rc = ingest_job.main([*_common(ws), "--resume", job_id, "--yes", *extra])

    out = capsys.readouterr().out
    assert rc == 2, out
    assert "resume refused" in out and expected in out, out


@pytest.mark.parametrize(("case", "expected"), [
    ("city_changed", "changed since the job started"),
    ("facts_changed", "changed since it started"),
    ("logged", "already finished"),
])
def test_a_stories_job_resumes_only_over_the_facts_and_files_it_started_with(
    tmp_path, monkeypatch, capsys, case, expected
):
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes"]) == 0
    [book] = _jobs_on_disk(ws)
    argv = _stories_job(ws, "--yes")
    scripted = script_mod.stories_script(script_mod.unit(ws["chunks"]))
    _answer_with(ws, {**scripted, "batch_answers": {}})  # dies at the story check
    assert ingest_job.main(argv) == 1
    [job_id] = [job for job in _jobs_on_disk(ws) if job != book]
    city_dir = ws["data_root"] / script_mod.CITY
    if case == "city_changed":
        (city_dir / "beats.json").write_text("[ ]", encoding="utf-8")
    elif case == "facts_changed":
        facts = city_dir / "jobs" / book / "P3.json"
        facts.write_text(facts.read_text().replace("sixties", "fifties"), encoding="utf-8")
    else:
        (city_dir / "book-log.json").write_text(
            json.dumps({"books_processed": [{"job_id": job_id}]}), encoding="utf-8")
    _answer_with(ws, scripted)
    capsys.readouterr()

    rc = ingest_job.main([*_common(ws), "--resume", job_id, "--yes"])

    out = capsys.readouterr().out
    assert rc == 2, out
    assert "resume refused" in out and expected in out, out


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
    store.set_phase(job.id, "P3", {"stories": {}, "judged": {}})
    finished = store.get(job.id)

    text = ingest_job.summary(finished, tmp_path / "x.jsonl")

    assert "stories_held (P3)=1" in text, text
    assert "derided-then-adored" in text and "errored" in text, text


def test_stop_after_p2_runs_only_p1_and_p2_and_prices_only_them(tmp_path, monkeypatch, capsys):
    ws = _mock_env(tmp_path, monkeypatch)

    rc = ingest_job.main([*ws["argv"], "--stop-after", "P2", "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=stopped" in out and "only the rows this run can reach" in out
    calls_line = next(line for line in out.splitlines() if line.startswith("calls:"))
    assert "P3" not in calls_line
    city_dir = ws["data_root"] / script_mod.CITY
    (job_dir,) = [p for p in (city_dir / "jobs").iterdir() if p.is_dir()]
    assert (job_dir / "P2.json").is_file() and not (job_dir / "P3.json").exists()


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


def test_web_searches_are_metered_in_full_beside_the_tokens():
    """A look-up's searches are billed per search, with no Batch discount."""
    inner = _PricedInner()
    inner.roles = {"narration_judge": "claude-opus-5-5"}
    searched = llm.Completion(
        text="{}", model_id="claude-opus-5-5", stop_reason="end_turn",
        usage=llm.Usage(0, 0, 0, 0, True, "b", None, web_searches=7),
    )
    inner.complete_batch = lambda role, prompts, schema, *, phase, max_tokens: {
        cid: searched for cid, _p in prompts
    }
    meter = ingest_job._CountingClient(inner)
    meter.complete_batch("narration_judge", [("a", "p")], None, phase="TODAY", max_tokens=10)
    assert meter.usd == pytest.approx(7 * llm.WEB_SEARCH_USD)
    assert meter.searches == 7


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
    `--resume <job>` (with a higher ceiling, or none) carries it to the end."""
    ws = _mock_env(tmp_path, monkeypatch)
    assert ingest_job.main([*ws["argv"], "--yes", "--max-usd", "0"]) == 1
    capsys.readouterr()
    jobs_dir = ws["data_root"] / script_mod.CITY / "jobs"
    [job_id] = [p.name for p in jobs_dir.iterdir() if p.is_dir()]

    rc = ingest_job.main(["--city", script_mod.CITY, "--data-root", str(ws["data_root"]),
                          "--repo-data", str(ws["repo_data"]), "--resume", job_id, "--yes"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "summary: status=facts_ready" in out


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


def test_the_ceiling_counts_what_earlier_runs_of_the_job_spent(tmp_path):
    """A resume that counted from zero would let a job spend its ceiling over again."""
    store = ingest_job._PrintingStore(tmp_path / "jobs")
    store.set_spent("job-1", 1.5)
    meter = ingest_job._CountingClient(llm.MockClient(lambda _k, _p: None), max_usd=1.5,
                                       already=store.spent("job-1"))
    with pytest.raises(ingest_job.SpendCeilingReached, match=r"\$1.50 metered"):
        meter.complete("author", "p", {}, phase="P4", max_tokens=10)
    assert store.spent("another job") == 0.0


def test_cached_input_is_metered_at_its_own_rates():
    """A look-up re-reads its earlier steps from the cache; the meter prices those
    tokens as the provider bills them, not at the full input price."""
    inner = _PricedInner()
    inner.roles = {"narration_judge": "claude-opus-5-5"}
    cached = llm.Completion(
        text="{}", model_id="claude-opus-5-5", stop_reason="end_turn",
        usage=llm.Usage(1_000, 0, 20_000, 300_000, True, "b", None),
    )
    inner.complete_batch = lambda role, prompts, schema, *, phase, max_tokens: {
        cid: cached for cid, _p in prompts
    }
    meter = ingest_job._CountingClient(inner)
    meter.complete_batch("narration_judge", [("a", "p")], None, phase="TODAY", max_tokens=10)
    expected = llm.input_usd("claude-opus-5-5", 1_000, written=20_000, read=300_000)
    assert meter.usd == pytest.approx(expected * llm.BATCH_DISCOUNT)
    assert meter.tokens["input"] == 321_000
