"""Offline P1/P2 prompt harness — iterate on the extractor prompt with no API spend.

Two steps, both $0 and credential-free:

  render  Write the P1 prompt for one chunk to a file — the production prompt
          (`prompts.render_decompose`) by default, or a candidate template whose
          `{source}` marks where the passage goes. Anyone (a Claude Code subagent,
          a human) answers it as JSON in the P1 schema.

  score   Grade that answer with the pipeline's own code: `parse_claims`, then
          `ground_span` + `claim_gates` per claim. Failing claims are dropped
          (attempt-2 semantics; offline there is no re-ask). Writes the kept and
          dropped claims as JSON for classification and before/after comparison.

  render-group / score-group  The same for P2 grouping, over a stopped job's frozen P1
          claims (P0.json + P1.json). Scoring runs group() itself on the answer.

This is directional evidence only: the answering model is not the pipeline's
`claude-opus-5` batch call. A locked prompt is confirmed by one paid `make ingest-job`
run (Docs/ingestion/2026-11-23-extractor-tightening-scope.md).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from src.ingest import group as group_mod
from src.ingest import llm, prompts
from src.ingest.decompose import ClaimDraft, parse_claims
from src.ingest.gates import candidate_places, claim_gates, ground_span
from src.ingest.model import STRUCTURAL_BEAT_TYPES
from src.ingest.prompts import group as group_prompts
from src.ingest.unit import Unit


def render_prompt(unit_text: str, template: str | None = None) -> str:
    """The P1 prompt for `unit_text`: production when `template` is None."""
    if template is None:
        return prompts.render_decompose(unit_text)
    # str.replace, never str.format: the prompt's JSON example carries braces.
    return template.replace("{source}", unit_text)


def score_answer(answer_text: str, unit_text: str) -> dict:
    """Grade one raw P1 answer exactly as decompose's final attempt does."""
    items = parse_claims(answer_text)
    if items is None:
        return {"readable": False, "kept": [], "dropped": []}
    kept, dropped = [], []
    for item in items:
        span = ground_span(item["span"], unit_text)
        reasons = claim_gates(item["text"], span, unit_text)
        claim = {"text": item["text"], "kind": item["kind"], "span": span}
        if reasons:
            dropped.append({**claim, "reasons": reasons})
        else:
            kept.append(claim)
    return {"readable": True, "kept": kept, "dropped": dropped}


def load_job_unit(job_dir: Path, unit_key: str) -> tuple[Unit, list[ClaimDraft]]:
    """One unit and its P1 claims from a stopped job's P0.json / P1.json — the frozen
    claims a P2 prompt candidate is tried on."""
    units = json.loads((job_dir / "P0.json").read_text())["units"]
    unit = next(u for u in (Unit.model_validate(raw) for raw in units) if u.key == unit_key)
    raw_claims = json.loads((job_dir / "P1.json").read_text())["claims"][unit_key]
    return unit, [ClaimDraft.model_validate(c) for c in raw_claims]


def render_group_prompt(
    claims: Sequence[ClaimDraft],
    unit: Unit,
    pois: Sequence[Mapping[str, object]],
    template: str | None = None,
) -> str:
    """The P2 prompt for `claims`: production when `template` is None. A candidate
    template marks its slots as {tie_break}, {places} and {claims}, like the real one."""
    pairs = [(c.claim_id, c.text) for c in claims]
    places = candidate_places(pois, unit.text)
    if template is None:
        return prompts.render_group(pairs, places=places)
    # The production renderers' own slot fillers, so a candidate differs only in its copy.
    out = template.replace("{tie_break}", prompts.TIE_BREAK)
    out = out.replace("{places}", group_prompts._places_block(places))
    return out.replace("{claims}", "\n".join(f"{cid}: {text}" for cid, text in pairs))


def score_group_answer(
    answer_text: str,
    claims: Sequence[ClaimDraft],
    unit: Unit,
    pois: Sequence[Mapping[str, object]],
) -> dict:
    """Grade one raw P2 answer with group() itself. The same answer is scripted for the
    first ask and the re-ask, so a refused answer is pruned exactly as production prunes
    a second failure (offline there is no fresh re-ask)."""
    events: list[tuple[str, dict]] = []

    def sink(kind: str, payload: dict) -> None:
        events.append((kind, payload))

    answer = llm.MockAnswer(text=answer_text, model_id=llm.ROLE_MODEL["author"])
    client = llm.MockClient(sink, answers={"author": [answer, answer]})
    client.estimate([unit.text], list(group_mod.P2_PLAN))
    try:
        stories = group_mod.group(list(claims), unit, pois, client, events=sink)
    except group_mod.UnitHeld:
        stories = None
    first = [p for k, p in events if k == "stories_refused" and p["attempt"] == 1]
    out = {
        "readable": stories is not None,
        "first_ask_problems": first[0]["reasons"] if first else [],
        "stories": [s.model_dump(mode="json") for s in stories or []],
        "dropped_claims": [p for k, p in events if k == "claim_dropped"],
        "dropped_stories": [p for k, p in events if k == "story_dropped"],
        "unresolved_places": [p for k, p in events if k == "place_unresolved"],
    }
    told = [s for s in stories or [] if s.beat_type not in STRUCTURAL_BEAT_TYPES]
    sizes = sorted(len(s.claim_ids) for s in told)
    out["stats"] = {
        "stories": len(stories or []),
        "told_stories": len(told),
        "claims_kept": sum(len(s.claim_ids) for s in stories or []),
        "told_median_claims": sizes[len(sizes) // 2] if sizes else 0,
        "told_per_place": dict(Counter(s.place for s in told).most_common()),
    }
    return out


def _chunk_text(book_dir: Path, chunk: str) -> str:
    return (book_dir / f"{chunk}.txt").read_text()


def _group_cmd(args: argparse.Namespace) -> int:
    unit, claims = load_job_unit(args.job_dir, args.unit)
    pois = json.loads(args.pois.read_text())
    if args.cmd == "render-group":
        template = args.template.read_text() if args.template else None
        args.out.write_text(render_group_prompt(claims, unit, pois, template))
        print(f"rendered P2 for {args.unit} ({len(claims)} claims) -> {args.out}")
        return 0
    result = score_group_answer(args.answer.read_text(), claims, unit, pois)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["readable"]:
        print(f"UNREADABLE: {args.answer} does not match the P2 stories schema", file=sys.stderr)
        return 1
    stats = {k: v for k, v in result["stats"].items() if k != "told_per_place"}
    print(f"{args.unit}: {json.dumps(stats)} -> {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("render", help="write the P1 prompt for one chunk")
    r.add_argument("--book-dir", type=Path, required=True)
    r.add_argument("--chunk", required=True)
    r.add_argument("--template", type=Path, default=None,
                   help="candidate prompt with {source}; absent = production prompt")
    r.add_argument("--out", type=Path, required=True)

    s = sub.add_parser("score", help="grade an answer with the pipeline's gates")
    s.add_argument("--book-dir", type=Path, required=True)
    s.add_argument("--chunk", required=True)
    s.add_argument("--answer", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)

    for name, help_text in (("render-group", "write the P2 prompt for one unit of a job"),
                            ("score-group", "grade a P2 answer with group() itself")):
        g = sub.add_parser(name, help=help_text)
        g.add_argument("--job-dir", type=Path, required=True,
                       help="a stopped job's directory holding P0.json and P1.json")
        g.add_argument("--unit", required=True, help="unit key, e.g. <source>-<chunk>")
        g.add_argument("--pois", type=Path, required=True, help="the city's poi-raw.json")
        g.add_argument("--out", type=Path, required=True)
        if name == "render-group":
            g.add_argument("--template", type=Path, default=None,
                           help="candidate with {tie_break}/{places}/{claims}; absent = production")
        else:
            g.add_argument("--answer", type=Path, required=True)

    args = parser.parse_args(argv)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.cmd in ("render-group", "score-group"):
        return _group_cmd(args)
    text = _chunk_text(args.book_dir, args.chunk)

    if args.cmd == "render":
        template = args.template.read_text() if args.template else None
        args.out.write_text(render_prompt(text, template))
        print(f"rendered {args.chunk} -> {args.out}")
        return 0

    result = score_answer(args.answer.read_text(), text)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["readable"]:
        print(f"UNREADABLE: {args.answer} does not match the P1 claims schema", file=sys.stderr)
        return 1
    kept, dropped = len(result["kept"]), len(result["dropped"])
    print(f"{args.chunk}: kept={kept} dropped={dropped} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
