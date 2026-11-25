"""Offline P1 prompt harness — iterate on the extractor prompt with no API spend.

Two steps, both $0 and credential-free:

  render  Write the P1 prompt for one chunk to a file — the production prompt
          (`prompts.render_decompose`) by default, or a candidate template whose
          `{source}` marks where the passage goes. Anyone (a Claude Code subagent,
          a human) answers it as JSON in the P1 schema.

  score   Grade that answer with the pipeline's own code: `parse_claims`, then
          `ground_span` + `claim_gates` per claim. Failing claims are dropped
          (attempt-2 semantics; offline there is no re-ask). Writes the kept and
          dropped claims as JSON for classification and before/after comparison.

This is directional evidence only: the answering model is not the pipeline's
`claude-opus-5` batch call. A locked prompt is confirmed by one paid `make ingest-job`
run (Docs/ingestion/2026-11-23-extractor-tightening-scope.md).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from src.ingest import prompts
from src.ingest.decompose import parse_claims
from src.ingest.gates import claim_gates, ground_span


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


def _chunk_text(book_dir: Path, chunk: str) -> str:
    return (book_dir / f"{chunk}.txt").read_text()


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

    args = parser.parse_args(argv)
    text = _chunk_text(args.book_dir, args.chunk)
    args.out.parent.mkdir(parents=True, exist_ok=True)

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
