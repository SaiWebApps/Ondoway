"""One headless ingest job: `make ingest-job` (a book's facts), `make ingest-stories` (a
city's stories from the facts of finished book jobs), `make ingest-add-book` (one more
book added to a city's stories), `make ingest-refresh` (every fact whose look-up is over a
year old asked again) or `make ingest-repair` (some stories of a finished stories job,
written again).

All print the estimate and stop unless `--yes`. A job writes into a gitignored
`data-ingest/` root beside `data/` by default, so a trial never touches the city's real
story file; the live client takes its key from the environment `make` fetches.

    make ingest-job CITY=new_york \\
        CHUNK_DIR=Books/new_york/lonely-planet-new-york-city \\
        ARGS="--chunk chunk-07-upper-east-side --as-of 2023"        # estimate, STOP
    ... ARGS="--chunk chunk-07-upper-east-side --as-of 2023 --yes"  # spend
    make ingest-stories CITY=new_york JOBS="<job id> <job id>" [ARGS=--yes]
    make ingest-add-book CITY=new_york BOOK=<book job id> [ARGS=--yes]
    make ingest-refresh CITY=new_york [ARGS=--yes]
    make ingest-repair CITY=new_york JOB=<stories job id> STORIES=<file> [ARGS=--yes]

A book's job ends with its checked facts. The stories job matches the facts of every
named book at each place, then writes, checks and commits each story once; its stories
land in `{root}/{city}/beats.json` in the format every tool reads, with their full
records in `claims.json` beside it.

The whole job log is written to `{data_root}/{city}/jobs/{job_id}.jsonl` and each phase's
output to `{data_root}/{city}/jobs/{job_id}/` as it lands, so a job that dies continues
from its last finished phase with `--resume <job_id> --yes`. A resume is refused, before
any call, for an unknown or finished job, a gap in its phase files, changed chapter text
or facts, city files changed since a stories job started, or a flag that contradicts the
job.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.ingest import (
    add_book,
    city_files,
    jobs,
    llm,
    lookups,
    pricing,
    repair,
    run,
    stage,
    write,
)


def ensure_root(data_root: Path, repo_data: Path, city: str) -> dict[str, Path]:
    """Make `{data_root}/{city}/` a home for the job's output: the city's
    real `poi-raw.json` copied in (place resolution reads it) and an EMPTY
    `beats.json`. A file already there is never touched — the second job of
    a proof must merge into the first's stories."""
    city_dir = Path(data_root) / city
    city_dir.mkdir(parents=True, exist_ok=True)
    poi_raw = city_dir / "poi-raw.json"
    beats = city_dir / "beats.json"
    if not poi_raw.is_file():
        shutil.copyfile(Path(repo_data) / city / "poi-raw.json", poi_raw)
    if not beats.is_file():
        beats.write_text(json.dumps([]) + "\n", encoding="utf-8")
    return {"poi_raw": poi_raw, "beats": beats}


def _sha256(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _city_sha256(city_dir: Path) -> str:
    """One hash over the city's story file and the engine's fact list, as
    they stand: a stories job replaces what is there, so a resume must find both
    exactly as the job started."""
    parts = [
        (Path(city_dir) / name).read_bytes() if (Path(city_dir) / name).is_file() else b""
        for name in (city_files.BEATS_FILE, city_files.FACTS_FILE)
    ]
    return _sha256(b"\0".join(parts))


def _write_text_atomic(path: Path, text: str) -> None:
    """Write to a temporary name and rename, so a crash never leaves a
    half-written file that a resume would trust."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _write_json_atomic(path: Path, payload: object) -> None:
    _write_text_atomic(path, json.dumps(payload, ensure_ascii=False))


def _print_event(kind: str, payload: dict) -> None:
    print(f"event {kind}: {json.dumps(payload, ensure_ascii=False)}")


def client_event_sink(store: jobs.IngestJobStore, holder: dict[str, str]):
    """The model client's event sink: once `holder["job_id"]` is set, every
    client event (batch_submitted, the batch_polling heartbeats, ...) is
    appended to the job log through the store, which also prints it;
    before that it is printed. `cost_estimate` is only printed — the
    runner logs its own copy as the job's first event."""

    def sink(kind: str, payload: dict) -> None:
        job_id = holder.get("job_id")
        if kind == "cost_estimate" or job_id is None:
            _print_event(kind, payload)
            return
        store.append_event(job_id, "info", kind, data=payload)

    return sink


def _print_estimate(estimate: llm.CostEstimate, plan: tuple[pricing.PlanRow, ...]) -> None:
    figures = pricing.spend(plan, estimate)
    print(f"estimated spend: ${figures['projected']:.4f} (a projection: every row at its "
          f"expected output, every re-ask fired; prices of {estimate.prices_cached_on}; "
          f"{estimate.units} unit(s))")
    print(f"first-pass (no re-asks): ${figures['first_pass']:.4f}")
    print(f"expected (re-asks at measured rates): ${figures['expected']:.4f}")
    print(f"cap-bound (every row at its max_tokens): ${figures['cap_bound']:.4f}")
    for row in estimate.rows[: len(plan)]:
        per_call = row.input_tokens // row.calls if row.calls else 0
        print(
            f"  {row.phase:<5} {row.role:<16} {row.model_id:<28} calls={row.calls:<4} "
            f"in={row.input_tokens:<8} in/call={per_call:<6} out={row.output_tokens:<7} "
            f"${row.usd:.4f}"
        )


#: The kinds of job that write a city's stories.
CITY_JOBS: tuple[str, ...] = ("facts", "repair", "add_book")


class SpendCeilingReached(Exception):  # noqa: N818 — named for what it reports
    """`--max-usd` reached: no new call is made. Deliberately NOT a ValueError (P5 holds a
    story on a batch ValueError and carries on); run_job ends the job `error` with its
    finished phases kept, so `--resume` picks it up."""


class _CountingClient:
    """The model client with a meter on it: every call the run actually
    makes, per phase (a batch counts each prompt), and the usage the
    completions report, priced at the same table the estimate used. The
    protocol methods are forwarded; everything else too."""

    def __init__(
        self, inner: llm.ModelClient, max_usd: float | None = None, *,
        already: float = 0.0, on_spend: Callable[[float], None] | None = None,
    ) -> None:
        self._inner = inner
        #: The hard ceiling (`--max-usd`): once metered spend reaches it, every new
        #: call is refused, so a run overshoots by at most the call already made.
        self.max_usd = max_usd
        #: What earlier runs of the job spent: the ceiling is for the whole job.
        self.already = already
        self._on_spend = on_spend
        self.calls: dict[str, int] = {}
        self.usd: float = 0.0
        self.tokens: dict[str, int] = {"input": 0, "output": 0}
        #: Web searches the look-ups ran, each billed in full.
        self.searches: int = 0
        #: Per phase, so the sync phases (never recoverable from a batch) are measured too.
        self.phase_tokens: dict[str, dict[str, int]] = {}
        #: Calls the client raised on (truncated, empty, transport): billed,
        #: but their usage never reached the meter — spend is a lower bound.
        self.unmetered: dict[str, int] = {}

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def _meter(self, phase: str, role: str, completion) -> None:
        """Failure-isolated: a metering error loses a number (printed as a
        warning), never the paid run it sits on the call path of."""
        try:
            self._meter_unsafe(phase, role, completion)
        except Exception as exc:  # a meter must never end a paid run
            print(f"meter warning: {type(exc).__name__}: {exc} (phase {phase}, role {role})")

    def _meter_unsafe(self, phase: str, role: str, completion) -> None:
        usage = getattr(completion, "usage", None)
        if usage is None:  # a request that never got an answer
            return
        # Priced by the ROLE's configured model (the estimate's key); the
        # response reports a dated id the price table does not carry.
        model_id = self._inner.roles[role]
        _price_in, price_out = llm.PRICES_USD_PER_MTOK[model_id]
        in_tokens = (
            usage.input_tokens + usage.cache_creation_input_tokens + usage.cache_read_input_tokens
        )
        usd = llm.input_usd(
            model_id, usage.input_tokens, written=usage.cache_creation_input_tokens,
            read=usage.cache_read_input_tokens,
        ) + (usage.output_tokens / 1_000_000) * price_out
        if phase in llm.BATCH_PHASES:
            usd *= llm.BATCH_DISCOUNT
        searches = getattr(usage, "web_searches", 0)
        usd += searches * llm.WEB_SEARCH_USD
        self.searches += searches
        self.usd += usd
        if self._on_spend is not None:
            self._on_spend(self.already + self.usd)
        self.tokens["input"] += in_tokens
        self.tokens["output"] += usage.output_tokens
        per_phase = self.phase_tokens.setdefault(phase, {"in": 0, "out": 0})
        per_phase["in"] += in_tokens
        per_phase["out"] += usage.output_tokens

    def _refuse_past_ceiling(self, phase: str) -> None:
        spent = self.already + self.usd
        if self.max_usd is not None and spent >= self.max_usd:
            raise SpendCeilingReached(
                f"spend ceiling reached: ${spent:.2f} metered of the ${self.max_usd:.2f} "
                f"--max-usd; no {phase} call made (resume the job to continue)"
            )

    def count_tokens(self, model_id: str, text: str) -> int:
        return self._inner.count_tokens(model_id, text)

    def estimate(self, units, plan, prices=None):
        if prices is None:
            return self._inner.estimate(units, plan)
        return self._inner.estimate(units, plan, prices=prices)

    def complete(self, role, prompt, schema, *, phase, max_tokens):
        self._refuse_past_ceiling(phase)
        self.calls[phase] = self.calls.get(phase, 0) + 1
        metered = False
        try:
            completion = self._inner.complete(
                role, prompt, schema, phase=phase, max_tokens=max_tokens
            )
            self._meter(phase, role, completion)
            metered = True
            return completion
        finally:
            if not metered:  # a call the client raised on was still billed
                self.unmetered[phase] = self.unmetered.get(phase, 0) + 1

    def complete_batch(self, role, prompts, schema, *, phase, max_tokens):
        self._refuse_past_ceiling(phase)
        self.calls[phase] = self.calls.get(phase, 0) + len(prompts)
        metered = False
        try:
            results = self._inner.complete_batch(
                role, prompts, schema, phase=phase, max_tokens=max_tokens
            )
            for completion in results.values():
                self._meter(phase, role, completion)
            metered = True
            return results
        finally:
            if not metered:  # a submitted batch the client raised on was still billed
                self.unmetered[phase] = self.unmetered.get(phase, 0) + len(prompts)


def _spend_lines(
    estimate: llm.CostEstimate, plan: tuple[pricing.PlanRow, ...], meter: _CountingClient
) -> list[str]:
    """Projection, first-pass and cap-bound beside what the run actually made."""
    figures = pricing.spend(plan, estimate)
    est_calls: dict[str, int] = {}
    for row in estimate.rows[: len(plan)]:
        est_calls[row.phase] = est_calls.get(row.phase, 0) + row.calls
    phases = sorted(set(est_calls) | set(meter.calls))
    ratio = f"{meter.usd / figures['projected']:.2f}" if figures["projected"] else "n/a"

    def per_call(phase: str) -> str:
        made = meter.calls.get(phase, 0)
        toks = meter.phase_tokens.get(phase)
        if not made or toks is None:
            return ""
        return f" in/call={toks['in'] // made} out/call={toks['out'] // made}"

    return [
        f"spend: projected=${figures['projected']:.4f} "
        f"first_pass=${figures['first_pass']:.4f} "
        f"expected=${figures['expected']:.4f} "
        f"cap_bound=${figures['cap_bound']:.4f} "
        f"actual=${meter.usd:.4f} actual/projected={ratio} "
        f"tokens_in={meter.tokens['input']} tokens_out={meter.tokens['output']} "
        f"web_searches={meter.searches}"
        + (
            f" unmetered_calls={sum(meter.unmetered.values())} (billed, usage unknown: "
            "actual is a LOWER BOUND)"
            if meter.unmetered
            else ""
        ),
        "calls: "
        + " | ".join(
            f"{p} est={est_calls.get(p, 0)} act={meter.calls.get(p, 0)}{per_call(p)}"
            for p in phases
        ),
    ]


class _PrintingStore(jobs.IngestJobStore):
    """The process-local store with two side effects per event: it prints
    the event as it lands (a long live job — batch rounds poll for minutes
    — shows its progress) and appends it to `{log_dir}/{job_id}.jsonl`
    THE MOMENT IT LANDS, so a SIGINT, crash or OOM during a paid run
    loses nothing already bought (the judge on the first paid job)."""

    def __init__(self, log_dir: Path) -> None:
        super().__init__()
        self.log_dir = Path(log_dir)

    def log_path(self, job_id: str) -> Path:
        return self.log_dir / f"{job_id}.jsonl"

    def append_event(self, job_id, kind, message, *, source=None, url=None, data=None):
        event = super().append_event(
            job_id, kind, message, source=source, url=url, data=data
        )
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with self.log_path(job_id).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event.model_dump(), ensure_ascii=False) + "\n")
        if kind == "phase":
            print(f"phase {message} done")
        elif kind == "error":
            print(f"ERROR: {message}")
        elif message != "cost_estimate":  # the estimate is printed in full above
            print(f"event {message}: {json.dumps(event.data, ensure_ascii=False)}")
        return event

    def job_dir(self, job_id: str) -> Path:
        return self.log_dir / job_id

    def set_phase(self, job_id: str, phase: str, output: dict) -> None:
        """The phase's output lands on disk BEFORE its `phase` event: a phase
        the log calls done is always resumable (slice 9 job 2 lost ten hours
        three times with its outputs only in this process)."""
        if phase not in jobs.PHASES:
            raise ValueError(f"unknown phase {phase!r}")
        _write_json_atomic(self.job_dir(job_id) / f"{phase}.json", output)
        self._partial_file(job_id, phase).unlink(missing_ok=True)
        super().set_phase(job_id, phase, output)

    def _partial_file(self, job_id: str, phase: str) -> Path:
        return self.job_dir(job_id) / "partial" / f"{phase}.json"

    def set_partial(self, job_id: str, phase: str, output: dict) -> None:
        _write_json_atomic(self._partial_file(job_id, phase), output)
        super().set_partial(job_id, phase, output)

    def write_job_file(self, job: jobs.IngestJob, inputs: dict[str, str], city_dir: Path) -> None:
        """What a resume needs to rebuild the job and to refuse a changed world: the
        job's own fields, the hash of everything it reads (`job_inputs`), and the city
        files' hash when it started."""
        _write_json_atomic(
            self.job_dir(job.id) / "job.json",
            {
                "id": job.id,
                "city": job.city,
                "source": job.source.model_dump(mode="json"),
                "as_of": job.as_of,
                "rights_basis": job.rights_basis,
                "created_at": job.created_at,
                "inputs_sha256": inputs,
                "city_files_sha256": _city_sha256(city_dir),
            },
        )

    def restore(self, job_id: str) -> tuple[jobs.IngestJob, dict]:
        """Rebuild a job from its directory: fields from job.json, every phase
        file present, and the events already in its log (so seq numbering and
        the summary's counters continue)."""
        job_dir = self.job_dir(job_id)
        meta = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        job = jobs.IngestJob(
            id=meta["id"], city=meta["city"], source=meta["source"], as_of=meta["as_of"],
            rights_basis=meta["rights_basis"], created_at=meta.get("created_at"),
        )
        for phase in jobs.PHASES:
            phase_file = job_dir / f"{phase}.json"
            if phase_file.is_file():
                job.phases[phase] = json.loads(phase_file.read_text(encoding="utf-8"))
            elif self._partial_file(job_id, phase).is_file():
                job.partial[phase] = json.loads(
                    self._partial_file(job_id, phase).read_text(encoding="utf-8")
                )
        log = self.log_path(job_id)
        if log.is_file():
            job.events = [
                jobs.OnboardEvent.model_validate(json.loads(line))
                for line in log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        with self._lock:
            self._jobs[job.id] = job
        return job, meta

    def spent(self, job_id: str) -> float:
        """What every run of the job so far has spent."""
        path = self.job_dir(job_id) / "spend.json"
        return json.loads(path.read_text(encoding="utf-8"))["usd"] if path.is_file() else 0.0

    def set_spent(self, job_id: str, usd: float) -> None:
        _write_json_atomic(self.job_dir(job_id) / "spend.json", {"usd": usd})

    def held_path(self, job_id: str) -> Path:
        return self.log_dir.parent / "held" / f"{job_id}.jsonl"

    def queue(self, **kwargs):
        """The review queue is process-local; slice 9 job 1 run 4 lost four
        held stories when the CLI exited. Each NEW item is appended, whole,
        to `held_path` the moment it is queued (identical content is one
        item by hash and writes nothing more)."""
        item_id = jobs.shown_hash(kwargs["shown"])
        is_new = self.item(item_id) is None
        item = super().queue(**kwargs)
        if is_new:
            path = self.held_path(item.job_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n")
            print(f"queued {item.kind} {item.story_slug} -> {path}")
        return item

    def withdraw(self, job_id: str, from_phase: str):
        """Withdraw in memory and in the held file: a resumed process holds none of
        the earlier process's items in memory, only the file."""
        gone = super().withdraw(job_id, from_phase)
        path = self.held_path(job_id)
        if path.is_file():
            kept = [
                line for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
                and not jobs.withdrawn_by(
                    (item := json.loads(line))["job_id"], item.get("phase"), job_id, from_phase
                )
            ]
            _write_text_atomic(path, "".join(f"{line}\n" for line in kept))
        return gone


def story_fate_rows(snap: jobs.IngestJob) -> list[dict]:
    """What became of every story the books gave a stories job, one row per story:
    `key`, `story_slug`, `place`, `title`, `facts`, and `fate`: `written`, `waiting` (written,
    held for a person), `joined` another story, `told_elsewhere` (another story tells
    every fact it had) or `left_out`, with the `rule` and `reason`; `beat_id` when it was
    written. Rules must not kill good stories unseen, so the fates always add up to the
    stories produced."""
    matched, committed = snap.phases.get("MATCH") or {}, snap.phases.get("P7") or {}
    written, waiting = committed.get("written") or {}, set(committed.get("waiting") or [])
    settled = {row["key"]: row for row in matched.get("settled") or []}
    for event in snap.events:
        if event.message == "story_left_out":
            settled[event.data["key"]] = {"event": event.message, **event.data}
    settled = {k: row for k, row in settled.items() if row["event"] != "story_stands_alone"}
    fate_of = {"story_joined": "joined", "story_told_elsewhere": "told_elsewhere",
               "story_left_out": "left_out"}
    rows = []
    for story in matched.get("produced") or []:
        key = story["key"]
        row = {**story, "fate": "unfinished", "beat_id": written.get(key), "rule": None,
               "reason": None}
        if key in written:
            row["fate"] = "waiting" if key in waiting else "written"
        elif key in settled:
            end = settled[key]
            row.update(fate=fate_of[end["event"]], rule=end.get("rule"),
                       reason=end.get("reason"))
            if row["fate"] == "joined":
                row["reason"] = f"joined {end['into']}"
        rows.append(row)
    # A story that joined one that was then left out is not told either.
    gone = {(row["place"], row["story_slug"]) for row in rows if row["fate"] == "left_out"}
    for row in rows:
        if row["fate"] == "joined" and (row["place"], settled[row["key"]]["into"]) in gone:
            row.update(fate="left_out", rule="joined_left_out")
    return rows


def _book_summary(snap: jobs.IngestJob, events: list[tuple[str, dict]]) -> list[str]:
    """A book job's facts: how many, and every claim refused or dropped with its reason."""
    facts = snap.phases.get("P3") or {}
    judged = {(chapter, slug): claims
              for chapter, stories in (facts.get("judged") or {}).items()
              for slug, claims in stories.items()}
    refused = [d for m, d in events if m == "claim_refused" and d.get("attempt") == 1]
    dropped = [d for m, d in events if m == "claim_dropped"]
    leaks = [d for d in dropped if str(d.get("reason", "")).startswith("leak")]
    story_held = [d for m, d in events if m == "story_held"]
    empty = [slug for (_chapter, slug), claims in judged.items() if not claims]
    return [
        f"facts: {sum(map(len, judged.values()))} in {len(judged) - len(empty)} stories",
        *(f"  nothing left of {slug}: every claim was refused" for slug in empty),
        # A story whose round lost one request is held on its own and the job carries on,
        # so without this line a missing story leaves no trace.
        f"stories_held (P3)={len(story_held)}",
        *(f"  {d.get('story_slug')}: {d.get('reason')}" for d in story_held),
        f"claims: refused_attempt1={len(refused)} dropped={len(dropped)} "
        f"leak_gate_drops={len(leaks)}",
        *(f"  refused: {d.get('claim_id')}: {d.get('reason')}" for d in refused),
        *(f"  dropped: {d.get('claim_id')}: {d.get('reason')}" for d in dropped),
    ]


def _stories_summary(snap: jobs.IngestJob, events: list[tuple[str, dict]]) -> list[str]:
    """A stories job's matches and what became of every story."""
    relations = Counter(d["relation"] for m, d in events if m == "facts_matched")
    failed = [d for m, d in events if m == "match_failed"]
    refused = [d for m, d in events if m == "sentence_refused"]
    rows = story_fate_rows(snap)
    reused = [d for m, d in events if m == "story_reused"]
    count = Counter(row["fate"] for row in rows)
    lost = [row for row in rows if row["fate"] == "left_out"]
    return [
        f"matched: {sum(relations.values())} facts told more than once: "
        + (" ".join(f"{name}={n}" for name, n in sorted(relations.items())) or "none"),
        *(f"  not matched: {d['place']}: {d['reason']}" for d in failed),
        f"sentences refused by the story check: {len(refused)}",
        *(f"  [{d['story_slug']}] {d['sentence']!r}: {d['reason']}" for d in refused),
        f"stories: produced={len(rows)} "
        + " ".join(f"{fate}={n}" for fate, n in sorted(count.items())),
        f"stories kept as they were (facts unchanged): {len(reused)}",
        *(f"  left out [{r['rule']}] {r['story_slug']}: {r['reason']}" for r in lost),
    ]


def summary(snap: jobs.IngestJob, log_path: Path) -> str:
    """The job's measurements, read off its log and phases."""
    events = [(e.message, e.data) for e in snap.events if e.kind == "info"]
    written = len((snap.phases.get("P7") or {}).get("written") or {})
    lines = [f"summary: status={snap.status} beats_written={written} job_log={log_path}"]
    held = [d for m, d in events if m in ("beat_held", "unit_held")]
    lines += [
        "holds: " + ("none" if not held else ""),
        *(f"  [{d.get('phase')}] {d.get('story_slug') or d.get('unit_key')}: {d.get('reason')}"
          for d in held),
    ]
    part = _stories_summary if snap.source.kind in CITY_JOBS else _book_summary
    lines += part(snap, events)
    if snap.error:
        lines.append(f"error: {snap.error}")
    return "\n".join(lines)


def _as_of(value: str) -> int | str:
    return int(value) if value.isdigit() else value


def _resume_refusal(store: _PrintingStore, args, city_dir: Path) -> str | None:
    """Why `--resume` must not run, or None. Checked before any call."""
    job_dir = store.job_dir(args.resume)
    if not (job_dir / "job.json").is_file():
        return f"unknown job {args.resume!r} (no {job_dir / 'job.json'})"
    meta = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    source = meta["source"]
    city_job = source["kind"] in CITY_JOBS
    phases = jobs.CITY_PHASES if city_job else jobs.BOOK_PHASES
    present = [phase for phase in phases if (job_dir / f"{phase}.json").is_file()]
    if phases[-1] in present or (city_job and _logged(city_dir, args.resume)):
        return f"already finished ({phases[-1]} ran)"
    if present != list(phases[: len(present)]):
        return f"gap in the phase files: {present}"
    if args.chunk_dir is not None and str(args.chunk_dir) != source.get("chunk_dir"):
        return f"--chunk-dir {args.chunk_dir} conflicts with the job's {source.get('chunk_dir')}"
    if args.chunk is not None and args.chunk != source.get("chunks"):
        return f"--chunk {args.chunk} conflicts with the job's {source.get('chunks')}"
    if args.add_book is not None and args.add_book != source.get("adds"):
        return f"--add-book {args.add_book} conflicts with the job's {source.get('adds')}"
    if args.repair is not None and [args.repair] != source.get("jobs"):
        return f"--repair {args.repair} conflicts with the job's {source.get('jobs')}"
    if args.stories is not None and _story_keys(args.stories) != source.get("stories"):
        return f"--stories {args.stories} does not list the job's stories"
    if args.facts_from is not None and args.facts_from != source.get("jobs"):
        return f"--facts-from {args.facts_from} conflicts with the job's {source.get('jobs')}"
    if args.as_of is not None and _as_of(args.as_of) != meta["as_of"]:
        return f"--as-of {args.as_of} conflicts with the job's {meta['as_of']}"
    if city_job and _city_sha256(city_dir) != meta["city_files_sha256"]:
        return "the city's story file or fact list changed since the job started"
    return None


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


def _story_keys(path: Path) -> list[str]:
    """The stories a repair names: a JSON list of their keys."""
    return list(json.loads(Path(path).read_text(encoding="utf-8")))


def _restore_jobs_read(store: _PrintingStore, job: jobs.IngestJob) -> None:
    """Load every finished job `job` reads, and the ones those read."""
    for job_id in job.source.jobs or []:
        if (store.job_dir(job_id) / "job.json").is_file():
            read, _meta = store.restore(job_id)
            _restore_jobs_read(store, read)


def _logged(city_dir: Path, job_id: str) -> bool:
    """Whether the city's book log says this job already wrote its stories."""
    path = city_dir / city_files.LOG_FILE
    if not path.is_file():
        return False
    log = json.loads(path.read_text(encoding="utf-8"))
    return any(book.get("job_id") == job_id for book in log.get("books_processed", []))


def job_inputs(
    job: jobs.IngestJob, store: _PrintingStore, client: llm.ModelClient
) -> tuple[dict[str, str], llm.CostEstimate, tuple[pricing.PlanRow, ...], str]:
    """Everything the job reads, hashed by name; its estimate; the plan the estimate
    prices; and one line saying what it reads. Raises `stage.JobRefused`."""
    found = store.log_dir.parent / lookups.LOOKUPS_FILE
    looked_up = {found.name: _sha256(found.read_bytes())} if found.is_file() else {}
    if job.source.kind == "repair":
        before = repair.repaired_job(job, store)
        stories = repair.named_stories(job, before)
        hashes = {before.id: _sha256(json.dumps(
            {phase: before.phases[phase] for phase in ("MATCH", "P7")}, sort_keys=True
        ))}
        for book in repair.books_of(job, store):
            hashes[book.job.id] = _sha256(json.dumps(book.job.phases["P3"], sort_keys=True))
        plan = pricing.REPAIR_PLAN
        return (hashes | looked_up, write.estimate(client, stories, plan), plan,
                f"{len(stories)} stories of {before.id}, written again")
    if job.source.kind == "add_book":
        books = write.read_facts(job, store)
        stories = add_book.touched_stories(job, books, stage.load_pois(store.log_dir.parent))
        hashes = {
            book.job.id: _sha256(json.dumps(book.job.phases["P3"], sort_keys=True))
            for book in books
        }
        added = next(book for book in books if book.job.id == job.source.adds)
        reads = (f"{Path(added.job.source.chunk_dir or '').name} added; "
                 f"{len({told.story.place for told in stories})} places rebuilt")
        # Facts an earlier run looked up are priced too, though not asked: it errs high.
        return hashes | looked_up, write.estimate(client, stories), pricing.WRITE_PLAN, reads
    if job.source.kind == "facts":
        books = write.read_facts(job, store)
        stories = [told for book in books for told in book.stories]
        hashes = {
            book.job.id: _sha256(json.dumps(book.job.phases["P3"], sort_keys=True))
            for book in books
        }
        reads = ", ".join(Path(book.job.source.chunk_dir or "").name for book in books)
        return hashes | looked_up, write.estimate(client, stories), pricing.WRITE_PLAN, reads
    units, _manifest = run.intake(job)
    chunks = ", ".join(dict.fromkeys(unit.chunk for unit in units))
    reads = (f"{Path(job.source.chunk_dir or '').name} [{chunks}] "
             f"parts={len(units)} "
             f"as_of={job.as_of} rights={job.rights_basis}")
    hashes = {unit.key: _sha256(unit.text) for unit in units}
    return hashes, pricing.estimate_book(client, units), pricing.BOOK_PLAN, reads


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--city", required=True)
    parser.add_argument("--chunk-dir", type=Path, default=None, help="the book a new job reads")
    parser.add_argument("--facts-from", action="append", default=None, metavar="JOB_ID",
                        help="write the city's stories from this finished book job's facts; "
                        "repeat per book")
    parser.add_argument("--repair", default=None, metavar="JOB_ID",
                        help="write some stories of this finished stories job again; every "
                        "other story stays as it is")
    parser.add_argument("--add-book", default=None, metavar="JOB_ID",
                        help="add this finished book job to the city's stories; only the "
                        "places it touches are rebuilt")
    parser.add_argument("--refresh", action="store_true",
                        help="write the city's stories again from every book it has: only facts "
                        "whose look-up is over a year old are asked, and only stories whose "
                        "telling changed are rewritten")
    parser.add_argument("--stories", type=Path, default=None,
                        help="with --repair: a JSON file listing the keys of those stories")
    parser.add_argument(
        "--chunk", action="append", default=None,
        help="a chunk stem from the manifest; repeatable; absent = the whole book",
    )
    parser.add_argument("--as-of", default=None,
                        help="the book's as-of year (or ISO date); required for a book job")
    parser.add_argument("--rights-basis", default="owned_copy")
    parser.add_argument("--data-root", type=Path, default=None,
                        help="defaults to INGEST_DATA_ROOT, then the repo's data-ingest/")
    parser.add_argument("--repo-data", type=Path, default=ROOT / "data")
    parser.add_argument("--resume", default=None, metavar="JOB_ID",
                        help="continue a job from its phase files instead of starting one")
    parser.add_argument("--yes", action="store_true", help="proceed past the estimate and spend")
    parser.add_argument("--max-usd", type=float, default=None,
                        help="hard spend ceiling for the whole job, resumes included: once "
                        "metered spend reaches it no new call is made and the job ends error, "
                        "resumable (default: the printed estimate)")
    parser.add_argument("--summary-of", default=None, metavar="JOB_ID",
                        help="print a finished job's summary from its directory ($0, writes "
                        "nothing) and exit")
    parser.add_argument("--stop-after", choices=tuple(run.STOP_AFTER.values()),
                        default=None, help="end the job after this phase, its output kept: P2 "
                        "for a book's facts, TODAY (the look-ups) for a city's stories")
    args = parser.parse_args(argv)
    data_root = args.data_root or Path(os.environ.get("INGEST_DATA_ROOT") or ROOT / "data-ingest")
    if args.summary_of is not None:
        # Read-only: no ensure_root, no client. A past job is read the way the next one is.
        jobs_dir = data_root / args.city / "jobs"
        if not (jobs_dir / args.summary_of / "job.json").is_file():
            print(f"unknown job {args.summary_of!r} under {jobs_dir}")
            return 2
        reader = _PrintingStore(jobs_dir)
        job, _meta = reader.restore(args.summary_of)
        print(
            f"read from disk: phases {' '.join(p for p in jobs.PHASES if p in job.phases)} "
            "(a job's status is not stored; its last phase says whether it finished)"
        )
        print(summary(reader.get(args.summary_of), reader.log_path(args.summary_of)))
        return 0
    if args.resume is None:
        chosen = (args.chunk_dir, args.facts_from, args.repair, args.add_book,
                  args.refresh or None)
        if sum(x is not None for x in chosen) != 1:
            parser.error("a new job needs one of --chunk-dir, --facts-from, --repair, "
                         "--add-book and --refresh")
        if (args.repair is None) != (args.stories is None):
            parser.error("--repair and --stories go together")
        if args.chunk_dir is not None and args.as_of is None:
            parser.error("a book job needs --as-of")

    paths = ensure_root(data_root, args.repo_data, args.city)
    city_dir = paths["beats"].parent
    print(f"data root: {data_root} (beats: {paths['beats']})")

    store = _PrintingStore(data_root / args.city / "jobs")
    holder: dict[str, str] = {}
    resumed_phases: list[str] = []
    meta = None
    if args.resume is not None:
        refusal = _resume_refusal(store, args, city_dir)
        if refusal is not None:
            print(f"resume refused: {refusal}")
            return 2
        job, meta = store.restore(args.resume)
        resumed_phases = [phase for phase in jobs.PHASES if phase in job.phases]
    elif args.repair is not None:
        job = store.create(city=args.city, source={
            "kind": "repair", "jobs": [args.repair], "stories": _story_keys(args.stories),
        })
    elif args.add_book is not None:
        earlier = earlier_books(city_dir)
        if args.add_book in earlier:
            print(f"job refused: the city already has the stories of {args.add_book}")
            return 2
        job = store.create(city=args.city, source={
            "kind": "add_book", "jobs": [*earlier, args.add_book], "adds": args.add_book,
        })
    elif args.refresh:
        # A refresh is a stories run over every book the city has: what was looked up less
        # than a year ago is not asked, and an unchanged story keeps its narration.
        earlier = earlier_books(city_dir)
        if not earlier:
            print("job refused: the city has no stories from the engine yet")
            return 2
        job = store.create(city=args.city, source={"kind": "facts", "jobs": earlier})
    elif args.facts_from is not None:
        job = store.create(city=args.city, source={"kind": "facts", "jobs": args.facts_from})
    else:
        job = store.create(
            city=args.city,
            source={"kind": "book", "chunk_dir": str(args.chunk_dir), "chunks": args.chunk},
            as_of=_as_of(args.as_of),
            rights_basis=args.rights_basis,
        )
    _restore_jobs_read(store, job)
    client = _CountingClient(
        run.client_from_env(client_event_sink(store, holder)), max_usd=args.max_usd,
        already=store.spent(job.id), on_spend=lambda usd: store.set_spent(job.id, usd),
    )
    holder["job_id"] = job.id

    try:
        city_files.load(city_dir)  # an unreadable city file stops the job first
        inputs, estimate, plan, reads = job_inputs(job, store, client)
    except stage.JobRefused as refused:
        print(f"job refused: {refused}")
        return 2
    if meta is not None:
        changed = [name for name, sha in inputs.items() if meta["inputs_sha256"].get(name) != sha]
        if changed:
            print(f"resume refused: what the job reads changed since it started: {changed}")
            return 2
    print(f"job {job.id}: {args.city} <- {reads}")
    if args.stop_after is not None:
        if args.stop_after != run.STOP_AFTER.get(job.source.kind):
            print(f"job refused: a {job.source.kind} job does not stop after {args.stop_after}")
            return 2
        plan = plan[: pricing.ROWS_THROUGH[args.stop_after]]
        print(f"stop-after {args.stop_after}: only the rows this run can reach are priced")
    _print_estimate(estimate, plan)
    if client.max_usd is None:
        client.max_usd = pricing.spend(plan, estimate)["projected"]
    if not args.yes:
        print("run refused: re-run with ARGS=\"... --yes\" to spend this.")
        return 2
    print(f"spend ceiling: ${client.max_usd:.2f} for the whole job, of which "
          f"${client.already:.2f} is already spent")

    if args.resume is not None:
        store.append_event(job.id, "info", "resumed", data={"phases": resumed_phases})
    else:
        store.write_job_file(job, inputs, city_dir)
    run.run_job(job.id, store, client, data_root=data_root, stop_after=args.stop_after)
    finished = store.get(job.id)
    if finished is None:  # the store never forgets a job it created
        raise KeyError(job.id)
    print(summary(finished, store.log_path(job.id)))
    print("\n".join(_spend_lines(estimate, plan, client)))
    return 1 if finished.status == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
