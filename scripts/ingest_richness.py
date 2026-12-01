"""Story-richness test — can the pipeline's narration at a place stand beside narration
written straight from the book? (Docs/ingestion/2026-11-30-story-richness-plan.md)

Three steps, all $0 and credential-free. The narrations and the blind judging are done by
model stand-ins (Claude Code subagents) between the steps; this tool only builds their
inputs and reads their outputs, so the measurement itself is reproducible:

  build  For each frozen stop (scripts/ingest_richness_stops.json: a place and byte
         windows into one chunk — no book text) write two narrate prompts, both titled
         with the picked story's title:
         pipeline  the production P4 prompt over the told story at that place with the
                   most claims inside the windows, from a stopped job's P3.json;
         book      the same prompt with its source swapped for the windowed passage.
  pair   Two answer files ({stop: narration}) -> a blind X/Y packet and its key, seeded.
  tally  The key + each judge's rulings ([{stop, prefer: X|Y|tie}]) -> votes per side.

Packets and prompts hold book text, and the repository is public: the CLI writes only under
data-ingest/ (git-ignored) or outside the repository.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from src.ingest import narrate, prompts
from src.ingest.judge_claims import JudgedClaim
from src.ingest.model import STRUCTURAL_BEAT_TYPES
from src.ingest.unit import Unit

REPO_ROOT = Path(__file__).resolve().parent.parent
STOPS_PATH = Path(__file__).with_name("ingest_richness_stops.json")

#: Book apparatus a passage window can catch: transit directions, web addresses, bare page
#: numbers. The narrator is told never to mention a book or route; this keeps them out of
#: its source too (2026-11-30 round 1).
_APPARATUS_RE = re.compile(r"trains? to|www\.|https?://|^\s*\d{1,3}\s*$")


@dataclass
class Job:
    stories: dict[str, list[dict]]
    judged: dict[str, dict[str, list[JudgedClaim]]]
    texts: dict[str, str]


def load_job(job_dir: Path) -> Job:
    """A stopped job's P3 stories and judged claims, with its units' texts from P0."""
    p3 = json.loads((job_dir / "P3.json").read_text())
    units = [Unit.model_validate(u) for u in json.loads((job_dir / "P0.json").read_text())["units"]]
    judged = {
        unit: {slug: [JudgedClaim.model_validate(j) for j in items] for slug, items in by.items()}
        for unit, by in p3["judged"].items()
    }
    return Job(stories=p3["stories"], judged=judged, texts={u.key: u.text for u in units})


def _in_windows(claim: JudgedClaim, windows: Sequence[Sequence[int]]) -> bool:
    a, b = claim.draft.source.byte_span
    return any(a < hi and b > lo for lo, hi in windows)


def pick_story(job: Job, stop: Mapping) -> tuple[dict, list[JudgedClaim]]:
    """The story the pipeline tells at the stop's place: a told (non-structural) story when
    there is one, with the most claims inside the stop's windows, then the most claims;
    first in story order on a tie. Raises LookupError when no story is at that place."""
    unit = stop["unit_key"]
    want = stop["place"].casefold()
    at = [s for s in job.stories.get(unit, []) if s["place"].casefold() == want]
    if not at:
        raise LookupError(f"{stop['stop']}: no story at {stop['place']} in {unit}")
    told = [s for s in at if s["beat_type"] not in STRUCTURAL_BEAT_TYPES] or at

    def claims(story: dict) -> list[JudgedClaim]:
        return job.judged.get(unit, {}).get(story["story_slug"], [])

    best = max(told, key=lambda s: (sum(_in_windows(c, stop["windows"]) for c in claims(s)),
                                    len(claims(s))))
    return best, claims(best)


def pipeline_prompt(story: Mapping, judged: Sequence[JudgedClaim]) -> str:
    """Exactly what P4 sends for this story."""
    return prompts.render_narrate(story["place"], story["title"],
                                  narrate.resolved_claim_texts(judged))


def passage(raw: bytes, windows: Sequence[Sequence[int]]) -> str:
    """The windows' text, each cut to whole sentences, apparatus lines dropped."""
    parts = []
    for lo, hi in windows:
        text = raw[lo:hi].decode("utf-8", "ignore")
        head = re.search(r"[.!?][\"”]?\s+", text) if lo else None
        tail = max(text.rfind(". "), text.rfind(".\n"), text.rfind(".") if hi >= len(raw) else -1)
        text = text[head.end() if head else 0: tail + 1 if tail > 0 else None]
        kept = [ln for ln in text.splitlines() if not _APPARATUS_RE.search(ln)]
        parts.append(" ".join(" ".join(kept).split()))
    return "\n\n[...]\n\n".join(p for p in parts if p)


#: The book prompt is the production prompt with its SOURCE swapped and nothing else. Each
#: pair is (production text, replacement); every one must hit, so a narrate prompt edit
#: that moves one fails loudly here instead of quietly comparing different rules.
def _book_swaps(place: str) -> list[tuple[str, str]]:
    return [
        (", using only the claims below.",
         f", using only what the book passage below says about {place}. The passage may run "
         "into neighbouring entries about other places: leave those out."),
        ("Every sentence states something one of the claims says. Add nothing the claims do "
         "not say, however well known; drop nothing a claim says except a street address "
         "(below).",
         "Every sentence states something the passage says. Add nothing the passage does not "
         "say, however well known; you need not use everything the passage says."),
        ("Claims:\n- PASSAGE", "Book passage:\nPASSAGE"),
    ]


#: The rule a length-matched book prompt extends (2026-11-30 step-1 judge: Big Onion's book
#: narrations ran 2.6x the pipeline's, so the judges may be preferring length).
_LENGTH_RULE = "- Plain spoken English, one story, no headings, no lists."


def book_prompt(place: str, title: str, passage_text: str, words: int | None = None) -> str:
    """The production narrate prompt with its source swapped for the passage. `words`
    adds a length target (the pipeline narration's length), for a length-matched control."""
    out = prompts.render_narrate(place, title, ["PASSAGE"])
    swaps = _book_swaps(place)
    if words is not None:
        swaps.append((_LENGTH_RULE, f"{_LENGTH_RULE} Use about {words} words."))
    for old, new in swaps:
        if old not in out:
            raise ValueError(f"narrate prompt changed; book swap no longer applies: {old!r}")
        out = out.replace(old, new)
    return out.replace("PASSAGE", passage_text)


def build(
    job: Job, stops: Sequence[Mapping], book: str, out: Path,
    match_words: Mapping[str, str] | None = None,
) -> dict[str, dict]:
    """Write both prompts for each of `book`'s stops and `picked_<book>.json`. Both sides
    get the picked story's title, so they tell the same arc. `match_words` ({stop:
    pipeline narration}) writes length-matched book prompts to `book_matched/` instead."""
    picked = {}
    for stop in (s for s in stops if s["book"] == book):
        story, judged = pick_story(job, stop)
        text = passage(job.texts[stop["unit_key"]].encode(), stop["windows"])
        if match_words is None:
            sides = {"pipeline": pipeline_prompt(story, judged),
                     "book": book_prompt(stop["place"], story["title"], text)}
        else:
            words = len(match_words[stop["stop"]].split())
            sides = {"book_matched": book_prompt(stop["place"], story["title"], text, words)}
        for side, prompt in sides.items():
            _safe_out(out / side / f"{stop['stop']}.txt").write_text(prompt)
        picked[stop["stop"]] = {
            "place": stop["place"], "story": story["title"], "claims": len(judged),
            "in_windows": sum(_in_windows(c, stop["windows"]) for c in judged),
        }
    _safe_out(out / f"picked_{book}.json").write_text(json.dumps(picked, indent=1,
                                                                ensure_ascii=False))
    return picked


def mean_words(answers: Mapping[str, str]) -> dict[str, int]:
    """Mean narration length per book (the stop id's prefix): reported beside every tally,
    since a longer narration can win on length alone."""
    by: dict[str, list[int]] = {}
    for stop, text in answers.items():
        by.setdefault(stop.rsplit("-", 1)[0], []).append(len(text.split()))
    return {book: round(sum(n) / len(n)) for book, n in sorted(by.items())}


def pair_packet(
    sides: Mapping[str, Mapping[str, str]], places: Mapping[str, str], seed: int
) -> tuple[list[dict], dict[str, dict[str, str]]]:
    """A blind two-way packet over the stops both sides answered, and its key."""
    names = sorted(sides)
    if len(names) != 2:
        raise ValueError(f"pair needs exactly two sides, got {names}")
    rng = random.Random(seed)
    stops = sorted(set(sides[names[0]]) & set(sides[names[1]]))
    # Each side holds slot X at half the stops (step-1 judge: a 14/6 split left a lean to
    # slot Y indistinguishable from a lean to one side), in a seeded random order.
    first = [names[i % 2] for i in range(len(stops))]
    rng.shuffle(first)
    packet, key = [], {}
    for stop, x in zip(stops, first, strict=True):
        order = [x, names[1] if x == names[0] else names[0]]
        key[stop] = {"X": order[0], "Y": order[1]}
        packet.append({"stop": stop, "place": places[stop],
                       "versions": {"X": sides[order[0]][stop], "Y": sides[order[1]][stop]}})
    return packet, key


def tally(key: Mapping[str, Mapping[str, str]], rulings: Mapping[str, Sequence[Mapping]]) -> dict:
    """Votes per side through the key; a stop's majority is the side with more than half of
    its votes, else "split". Three judges on one text are not independent: read per stop."""
    votes: Counter[str] = Counter()
    per_stop: dict[str, list[str]] = {}
    for judge in sorted(rulings):
        for r in rulings[judge]:
            side = "tie" if r["prefer"] == "tie" else key[r["stop"]][r["prefer"]]
            votes[side] += 1
            per_stop.setdefault(r["stop"], []).append(side)
    majority = {}
    for stop, got in sorted(per_stop.items()):
        top, n = Counter(got).most_common(1)[0]
        majority[stop] = top if n * 2 > len(got) else "split"
    return {"votes": dict(sorted(votes.items())), "per_stop": dict(sorted(per_stop.items())),
            "majority": majority}


def _safe_out(path: Path) -> Path:
    """Refuse a path inside the repository but outside git-ignored data-ingest/."""
    resolved = path.resolve()
    inside = resolved.is_relative_to(REPO_ROOT)
    if inside and not resolved.is_relative_to(REPO_ROOT / "data-ingest"):
        raise SystemExit(f"refusing {path}: book text goes only under data-ingest/ or outside "
                         "the repository (the repository is public)")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def _named_files(pairs: Sequence[str]) -> dict[str, dict]:
    out = {}
    for pair in pairs:
        name, _, file = pair.partition("=")
        out[name] = json.loads(Path(file).read_text())
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write pipeline and book narrate prompts per stop")
    b.add_argument("--job-dir", type=Path, required=True)
    b.add_argument("--book", required=True, help="the stops' book name, e.g. moon")
    b.add_argument("--out", type=Path, required=True, help="a directory")
    b.add_argument("--match-words", type=Path, default=None,
                   help="pipeline answers.json: write length-matched book prompts instead")
    p = sub.add_parser("pair", help="build a blind packet from two answer files")
    p.add_argument("--side", action="append", required=True, help="NAME=answers.json, twice")
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--out", type=Path, required=True, help="the packet; the key is <out>.key.json")
    t = sub.add_parser("tally", help="votes per side from a key and judges' rulings")
    t.add_argument("--key", type=Path, required=True)
    t.add_argument("--ruling", action="append", required=True, help="JUDGE=rulings.json")
    t.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    stops = json.loads(STOPS_PATH.read_text())

    if args.cmd == "build":
        match = json.loads(args.match_words.read_text()) if args.match_words else None
        picked = build(load_job(args.job_dir), stops, args.book, args.out, match)
        for stop, row in picked.items():
            print(stop, json.dumps(row, ensure_ascii=False))
        return 0

    if args.cmd == "pair":
        sides = _named_files(args.side)
        places = {s["stop"]: s["place"] for s in stops}
        packet, key = pair_packet(sides, places, args.seed)
        _safe_out(args.out).write_text(json.dumps(packet, indent=1, ensure_ascii=False))
        _safe_out(args.out.with_suffix(".key.json")).write_text(json.dumps(key, indent=1))
        print(f"{len(packet)} stops -> {args.out} (+ key)")
        for name, answers in sorted(sides.items()):
            print(f"mean words {name}: {json.dumps(mean_words(answers))}")
        return 0

    result = tally(json.loads(args.key.read_text()), _named_files(args.ruling))
    _safe_out(args.out).write_text(json.dumps(result, indent=1))
    print(json.dumps(result["votes"]), json.dumps(result["majority"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
