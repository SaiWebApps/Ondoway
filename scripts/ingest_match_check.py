"""Cross-book matching check — does the book engine fold the same fact from two books into
one, without losing facts, good stories or the listener's patience? $0, credential-free.

Two steps around a scratch folder that a `make ingest-stories` run filled:

  build  Read the folder (the fact list, the last stories job's phase files and events, and
         its review queue) and write what a checker reads, one file per question:
           merges.json        every group of facts the engine took for one fact, with the
                              wording it kept and each book's passage: "is this really the
                              same fact?"
           lost.json          every story that is not playing (joined to another, told
                              elsewhere, waiting or left out), its facts and where each
                              went: "how interesting was it, and did a detail get lost?"
           places.json        every place with a playing story, its facts, and the places
                              within walking distance with theirs: "which facts repeat?"
           review.json        every story the engine parked for a person to review:
                              "did it need a person?"
           word-repeats.json  the same repeat question answered by the tour engine's own
                              word-overlap test, shown beside the checker's answer.
           facts.json         the test's size: words read, stories produced.
  tally  Read the checker's labels (and the owner's answers, once given) and report each
         bar as pass, fail, waiting for the owner, or not checked, with the short lists the
         owner reads in `owner-review.md`.

The checker is a model that took no part in writing or merging the stories (Claude Code
subagents between the steps); this tool only builds their inputs and reads their outputs.

Label files the tally reads from the same folder:
  merges-labels.json   {id: {"verdict": "fine"|"wrong"|"unsure", "why": str}}
  lost-labels.json     {id: {"interest": 1-5, "detail_lost": bool, "what": str}}
  repeats-labels.json  {place: [{"a": ref, "b": ref, "why": str}]}   ref = "<beat_id>#<claim>"
  review-labels.json   {id: {"needless": bool, "why": str}}
  owner-merges.json    {id: "right"|"wrong"}     the owner's answers
  owner-lost.json      {id: "fine"|"lost"}

The packets hold book text and the repository is public: the CLI writes only under
data-ingest/ (git-ignored) or outside the repository.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.ingest_job import _PrintingStore, story_fate_rows
from scripts.ingest_richness import safe_out
from src.ingest import city_files, jobs
from src.tour.claim_dedup import (
    CLAIM_DEDUP_THRESHOLD,
    MIN_SHARED_TOKENS,
    _overlap,
    _signature,
)
from src.tour.routing import haversine_m

# ── The owner's bars ────────────────────────────────────────────────────────

#: Places this close are reachable on one walk: a fact told at both is a repeat.
NEARBY_RADIUS_M: float = 800.0
#: Facts told twice at one place, across the whole test: a match the engine misses is
#: told twice, and a few are accepted.
SAME_PLACE_REPEATS_MAX: int = 5
#: Facts told at two nearby places, across the whole test.
NEARBY_REPEATS_MAX: int = 2
#: Merges the owner reads in one sitting, and how many of the checker's "fine" ones are
#: among them to show whether the checker can be trusted.
OWNER_MERGE_LIST_MAX: int = 20
RANDOM_FINE_SAMPLE: int = 5
#: Lost stories the owner reads; a story the checker scores this high (of 5) must not
#: have lost its best detail.
OWNER_LOST_LIST_MAX: int = 10
TOP_INTEREST: int = 4
#: Stories parked for review, projected to the full run, and the share of them that need
#: not have been parked.
REVIEW_PROJECTED_MAX: int = 100
REVIEW_NEEDLESS_SHARE_MAX: float = 0.5


# ── Reading the scratch folder ──────────────────────────────────────────────


@dataclass(frozen=True)
class BookView:
    """One book a stories job wrote from."""

    book: str
    chunk_dir: Path
    chunks: list[str] | None


@dataclass(frozen=True)
class JobView:
    """The stories job under test, with the books it read."""

    id: str
    snap: jobs.IngestJob
    events: list[tuple[str, dict]]
    books: list[BookView]


@dataclass(frozen=True)
class Sandbox:
    city: str
    books_root: Path
    records: list[dict]
    pois: list[dict]
    job: JobView
    held: list[dict]


def final_attempt_events(events: Sequence[Any]) -> list[tuple[str, dict]]:
    """A job's info events as `(message, data)`, each phase's from the last attempt that ran it.

    A resumed job logs every attempt, and an attempt starts with a cost estimate and runs from
    the first phase with no saved output; its first phase marker names that phase. An event
    belongs to the phase whose marker follows it. A phase run again by a later attempt keeps
    only that attempt's events, so a fact matched once is never counted twice."""
    attempts: list[list[Any]] = []
    for event in events:
        if not attempts or (event.kind == "info" and event.message == "cost_estimate"):
            attempts.append([])
        attempts[-1].append(event)
    order = {phase: i for i, phase in enumerate(jobs.PHASES)}
    starts, done = [], -1
    for attempt in attempts:
        marks = [order[e.message] for e in attempt if e.kind == "phase" and e.message in order]
        starts.append(marks[0] if marks else done + 1)
        done = max([done, *marks])
    kept: list[tuple[str, dict]] = []
    for i, attempt in enumerate(attempts):
        # The last attempt keeps everything, even events logged after its last marker.
        rerun_from = min(starts[i + 1:], default=len(jobs.PHASES) + 1)
        phase = starts[i]
        for event in attempt:
            if event.kind == "phase" and event.message in order:
                phase = order[event.message] + 1
            elif event.kind == "info" and phase < rerun_from:
                kept.append((event.message, event.data))
    return kept


def load_sandbox(data_root: Path, city: str, books_root: Path | None = None) -> Sandbox:
    """Everything the engine left in `{data_root}/{city}/`: the last stories job there, the
    books it read, the fact list it wrote and what it queued."""
    city_dir = Path(data_root) / city
    books = Path(books_root) if books_root is not None else REPO_ROOT / "Books"
    jobs_dir = city_dir / "jobs"
    store = _PrintingStore(jobs_dir)
    snaps = [store.restore(p.parent.name)[0] for p in sorted(jobs_dir.glob("*/job.json"))]
    stories_jobs = [snap for snap in snaps if snap.source.kind == "facts"]
    if not stories_jobs:
        raise SystemExit(f"no stories job under {jobs_dir}: run make ingest-stories first")
    snap = max(stories_jobs, key=lambda job: (job.created_at or "", job.id))
    sources = {job.id: job.source for job in snaps}
    job = JobView(
        id=snap.id, snap=snap, events=final_attempt_events(snap.events),
        books=[
            BookView(Path(sources[i].chunk_dir or "").name, Path(sources[i].chunk_dir or ""),
                     sources[i].chunks)
            for i in snap.source.jobs or []
        ],
    )
    held_path = city_dir / "held" / f"{snap.id}.jsonl"
    held = [
        json.loads(line)
        for line in (held_path.read_text(encoding="utf-8").splitlines()
                     if held_path.is_file() else [])
        if line.strip()
    ]
    poi_path = city_dir / "poi-raw.json"
    pois = json.loads(poi_path.read_text(encoding="utf-8")) if poi_path.is_file() else []
    return Sandbox(
        city=city, books_root=books, records=city_files.load(city_dir).engine_records,
        pois=pois, job=job, held=held,
    )


# ── Build: what the checker reads ───────────────────────────────────────────


def _matches(box: Sandbox) -> list[dict]:
    return [data for message, data in box.job.events if message == "facts_matched"]


def merge_items(box: Sandbox) -> list[dict]:
    """Every group of facts the job took for one fact, with what it kept."""
    return [
        {
            # Numbered: a place is matched twice, so one telling can open two groups.
            "id": f"{box.job.id}:{n}:{found['told'][0]['story']}",
            "kind": found["relation"], "place": found["place"], "kept": found["plays"],
            "why": found["why"],
            "told": [
                {"book": t["book"], "fact": t["text"], "passage": t["span"]}
                for t in found["told"]
            ],
        }
        for n, found in enumerate(_matches(box), 1)
    ]


def lost_items(box: Sandbox) -> list[dict]:
    """Every story a book gave that is not playing under its own name, with each of its
    facts, the book passage it came from, and the wording told in its place."""
    went = {
        told["text"]: found["plays"] or "the books disagree"
        for found in _matches(box) for told in found["told"]
    }
    return [
        {
            "id": f"{box.job.id}:{row['key']}", "book": row["facts"][0]["book"],
            "story_slug": row["story_slug"], "title": row["title"], "place": row["place"],
            "fate": row["fate"], "why": row["reason"] or row["fate"].replace("_", " "),
            "facts": [
                {"fact": f["text"], "passage": f["span"],
                 "went_to": went.get(f["text"], "")}
                for f in row["facts"]
            ],
        }
        for row in story_fate_rows(box.job.snap) if row["fate"] != "written"
    ]


def _coords(pois: Sequence[Mapping[str, Any]]) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for poi in pois:
        if poi.get("latitude") is None or poi.get("longitude") is None:
            continue
        for name in (poi.get("name"), *(poi.get("name_variations") or [])):
            if name:
                out.setdefault(str(name).casefold(), (poi["latitude"], poi["longitude"]))
    return out


def _playing_stories(box: Sandbox) -> dict[str, list[dict]]:
    """Per place, the stories a tour plays: not held."""
    by_place: dict[str, list[dict]] = {}
    for record in box.records:
        if (record.get("review") or {}).get("held"):
            continue
        facts = [
            {"ref": f"{record['beat_id']}#{c['claim_id']}", "fact": c.get("text", "")}
            for c in record.get("claims") or []
        ]
        if facts:
            by_place.setdefault(record.get("poi_name", ""), []).append(
                {"beat_id": record["beat_id"], "title": record.get("title", ""), "facts": facts})
    return by_place


def place_packets(box: Sandbox, radius_m: float = NEARBY_RADIUS_M) -> list[dict]:
    """One packet per place with a playing story: its stories' facts, and every other such
    place within `radius_m` with theirs, nearest first. A place with no coordinates on the
    place list has no neighbours."""
    stories = _playing_stories(box)
    where = _coords(box.pois)
    packets = []
    for place in sorted(stories):
        here = where.get(place.casefold())
        neighbours = []
        for other in sorted(stories):
            there = where.get(other.casefold())
            if other == place or here is None or there is None:
                continue
            metres = haversine_m(here[0], here[1], there[0], there[1])
            if metres <= radius_m:
                neighbours.append({"place": other, "metres": round(metres),
                                   "stories": stories[other]})
        neighbours.sort(key=lambda n: n["metres"])
        packets.append({"place": place, "stories": stories[place], "neighbours": neighbours})
    return packets


def _same_fact_by_words(a: str, b: str) -> bool:
    """The tour engine's own repeat test: two facts share most of their key words."""
    sa, sb = _signature(a), _signature(b)
    return _overlap(sa, sb) >= CLAIM_DEDUP_THRESHOLD and len(sa & sb) >= MIN_SHARED_TOKENS


def word_repeats(packets: Sequence[Mapping[str, Any]]) -> dict[str, list[dict]]:
    """Repeats the word test finds, each pair once: at one place, and at nearby places."""
    same_place, nearby, seen = [], [], set()
    for packet in packets:
        here = [f for s in packet["stories"] for f in s["facts"]]
        for a, b in combinations(here, 2):
            if _same_fact_by_words(a["fact"], b["fact"]):
                same_place.append({"place": packet["place"], "a": a["ref"], "b": b["ref"]})
        for n in packet["neighbours"]:
            for a in here:
                for b in (f for s in n["stories"] for f in s["facts"]):
                    pair = frozenset((a["ref"], b["ref"]))
                    if pair not in seen and _same_fact_by_words(a["fact"], b["fact"]):
                        seen.add(pair)
                        nearby.append({"places": [packet["place"], n["place"]],
                                       "metres": n["metres"], "a": a["ref"], "b": b["ref"]})
    return {"same_place": same_place, "nearby": nearby}


def review_items(box: Sandbox) -> list[dict]:
    """Every item the engine queued that still needs a person (`jobs.needs_person`),
    with what it showed them; a settled one is a lost story, not review work."""
    return [
        {
            "id": item["item_id"], "kind": item.get("kind"), "place": item.get("place"),
            "story_slug": item.get("story_slug"), "reason": item.get("reason"),
            "facts": list((item.get("shown") or {}).get("claims") or []),
            "narration": (item.get("shown") or {}).get("narration", ""),
        }
        for item in box.held
        if jobs.needs_person(jobs.ReviewItem.model_validate(item))
    ]


def book_words(chunk_dir: Path, chunks: Sequence[str] | None = None) -> int:
    """Words in a book's chapters as its manifest lists them (`chunks` = some, by stem)."""
    manifest = json.loads((Path(chunk_dir) / "manifest.json").read_text(encoding="utf-8"))
    total = 0
    for entry in manifest["chunks"]:
        stem = entry["filename"].removesuffix(".txt")
        if chunks is None or stem in chunks:
            total += len((Path(chunk_dir) / entry["filename"]).read_text(encoding="utf-8").split())
    return total


def build(box: Sandbox, out: Path) -> dict[str, int]:
    """Write every checker file into `out`; returns how many items each holds."""
    packets = place_packets(box)
    files: dict[str, Any] = {
        "merges": merge_items(box),
        "lost": lost_items(box),
        "places": packets,
        "review": review_items(box),
        "word-repeats": word_repeats(packets),
        "facts": {
            "test_words": sum(book_words(b.chunk_dir, b.chunks) for b in box.job.books),
            "stories_produced": len(story_fate_rows(box.job.snap)),
            "books": [b.book for b in box.job.books],
        },
    }
    for name, data in files.items():
        safe_out(Path(out) / f"{name}.json").write_text(
            json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return {name: len(data) for name, data in files.items() if isinstance(data, list)}


# ── Tally: the bars ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Bar:
    name: str
    #: "pass", "fail", "waiting" (for the owner's answers) or "not checked" (no labels).
    status: str
    detail: str


def owner_merge_list(
    items: Sequence[Mapping], labels: Mapping[str, Mapping], seed: int
) -> list[Mapping]:
    """Every merge the checker called wrong, then every one it was unsure of, then a few
    random ones it called fine — at most `OWNER_MERGE_LIST_MAX`."""
    def verdict(item: Mapping) -> str:
        return (labels.get(item["id"]) or {}).get("verdict", "unsure")

    wrong = [i for i in items if verdict(i) == "wrong"]
    unsure = [i for i in items if verdict(i) == "unsure"]
    fine = [i for i in items if verdict(i) == "fine"]
    sample = random.Random(seed).sample(fine, min(RANDOM_FINE_SAMPLE, len(fine)))
    return [*wrong, *unsure, *sample][:OWNER_MERGE_LIST_MAX]


def merge_bar(
    items: Sequence[Mapping], labels: Mapping | None, owner: Mapping[str, str] | None
) -> Bar:
    """Fails on any merge the owner calls wrong; passes once the owner has answered every
    merge the checker called wrong or unsure."""
    if labels is None:
        return Bar("wrong merges", "not checked", f"merges={len(items)}")
    counts = {v: sum(1 for i in items if (labels.get(i["id"]) or {}).get("verdict", "unsure")
                     == v) for v in ("fine", "wrong", "unsure")}
    detail = (f"merges={len(items)} checker: fine={counts['fine']} wrong={counts['wrong']} "
              f"unsure={counts['unsure']}")
    if owner is None:
        return Bar("wrong merges", "waiting", detail)
    if any(answer == "wrong" for answer in owner.values()):
        wrong = sum(1 for a in owner.values() if a == "wrong")
        return Bar("wrong merges", "fail", f"{detail}; owner: wrong={wrong}")
    flagged = [i["id"] for i in items
               if (labels.get(i["id"]) or {}).get("verdict", "unsure") != "fine"]
    unanswered = [i for i in flagged if i not in owner]
    if unanswered:
        return Bar("wrong merges", "waiting", f"{detail}; owner has not answered "
                   f"{len(unanswered)}")
    return Bar("wrong merges", "pass", detail)


def owner_lost_list(items: Sequence[Mapping], labels: Mapping[str, Mapping]) -> list[Mapping]:
    """The most interesting stories that are not playing, a lost detail first on a tie."""
    def key(item: Mapping) -> tuple[int, int]:
        label = labels.get(item["id"]) or {}
        return (-int(label.get("interest", 0)), 0 if label.get("detail_lost") else 1)

    return sorted(items, key=key)[:OWNER_LOST_LIST_MAX]


def lost_bar(
    items: Sequence[Mapping], labels: Mapping | None, owner: Mapping[str, str] | None
) -> Bar:
    """Fails when the owner agrees a top story lost its best detail; waits until the owner
    has answered every top story the checker flagged."""
    if labels is None:
        return Bar("good stories lost", "not checked", f"not playing={len(items)}")
    flagged = [
        i["id"] for i in items
        if int((labels.get(i["id"]) or {}).get("interest", 0)) >= TOP_INTEREST
        and (labels.get(i["id"]) or {}).get("detail_lost")
    ]
    detail = f"not playing={len(items)} top stories with a lost detail={len(flagged)}"
    if owner is None:
        return Bar("good stories lost", "waiting", detail)
    if any(answer == "lost" for answer in owner.values()):
        return Bar("good stories lost", "fail", f"{detail}; owner confirmed a loss")
    if any(i not in owner for i in flagged):
        return Bar("good stories lost", "waiting", f"{detail}; owner has not answered all")
    return Bar("good stories lost", "pass", detail)


def repeat_counts(
    places: Sequence[Mapping], labels: Mapping[str, Sequence[Mapping]]
) -> tuple[list[frozenset[str]], list[frozenset[str]]]:
    """The checker's repeats, each pair once: same place, and nearby."""
    place_of = {f["ref"]: p["place"] for p in places for s in p["stories"] for f in s["facts"]}
    same, nearby = [], []
    for found in labels.values():
        for repeat in found:
            pair = frozenset((repeat["a"], repeat["b"]))
            if len(pair) < 2 or pair in same or pair in nearby:
                continue
            a_place, b_place = place_of.get(repeat["a"]), place_of.get(repeat["b"])
            (same if a_place is not None and a_place == b_place else nearby).append(pair)
    return same, nearby


def repeat_bar(places: Sequence[Mapping], labels: Mapping | None) -> Bar:
    if labels is None:
        return Bar("repeats", "not checked", f"places={len(places)}")
    same, nearby = repeat_counts(places, labels)
    ok = len(same) <= SAME_PLACE_REPEATS_MAX and len(nearby) <= NEARBY_REPEATS_MAX
    return Bar("repeats", "pass" if ok else "fail",
               f"same_place={len(same)} nearby={len(nearby)}")


def review_bar(
    items: Sequence[Mapping], labels: Mapping | None, *, test_words: int, full_words: int
) -> Bar:
    """The parked stories, scaled from the test's words to the full run's."""
    projected = round(len(items) * full_words / test_words) if test_words else 0
    detail = f"parked={len(items)} projected={projected}"
    if labels is None:
        return Bar("review load", "not checked", detail)
    needless = sum(1 for i in items if (labels.get(i["id"]) or {}).get("needless"))
    share = needless / len(items) if items else 0.0
    ok = projected <= REVIEW_PROJECTED_MAX and share <= REVIEW_NEEDLESS_SHARE_MAX
    return Bar("review load", "pass" if ok else "fail",
               f"{detail} needless={needless}/{len(items)}")


def overall(bars: Sequence[Bar]) -> str:
    statuses = {b.status for b in bars}
    if "fail" in statuses:
        return "fail"
    if statuses - {"pass"}:
        return "waiting"
    return "pass"


def _load_optional(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _owner_page(merges: Sequence[Mapping], merge_labels: Mapping, lost: Sequence[Mapping],
                lost_labels: Mapping) -> str:
    """The owner's two short lists in plain words."""
    lines = ["# Matching test: what needs your eye", "",
             "## Merges to confirm", "",
             'For each, answer "right" or "wrong": are the two books saying the same thing?', ""]
    for item in merges:
        label = merge_labels.get(item["id"]) or {}
        lines.append(f"### {item['id']} — {item['place']}")
        for told in item["told"]:
            lines.append(f"- {told['book']}: \"{told['passage'] or told['fact']}\"")
        lines.append(f"- Kept: {item['kept'] or 'nothing, until you decide'}")
        lines.append(f"- The engine treated these as {item['kind']}. Checker: "
                     f"{label.get('verdict', 'unsure')} — {label.get('why', '')}")
        lines.append("")
    lines += ["## Stories not playing", "",
              'For each, answer "fine" or "lost": is something worth hearing gone?', ""]
    for item in lost:
        label = lost_labels.get(item["id"]) or {}
        lines.append(f"### {item['id']} — {item['title'] or item['story_slug']} "
                     f"({item['place']}, {item['book']})")
        lines.append(f"- Why it is not playing: {item['why']}")
        lines.append(f"- Checker: interest {label.get('interest', '?')} of 5"
                     + (f"; lost detail: {label.get('what', '')}"
                        if label.get("detail_lost") else ""))
        lines.append("")
    return "\n".join(lines)


def tally(out: Path, full_words: int, seed: int) -> list[Bar]:
    """Every bar from the checker's labels and the owner's answers in `out`, and the
    owner's page `owner-review.md`."""
    out = Path(out)
    merges = json.loads((out / "merges.json").read_text(encoding="utf-8"))
    lost = json.loads((out / "lost.json").read_text(encoding="utf-8"))
    places = json.loads((out / "places.json").read_text(encoding="utf-8"))
    review = json.loads((out / "review.json").read_text(encoding="utf-8"))
    facts = json.loads((out / "facts.json").read_text(encoding="utf-8"))
    merge_labels = _load_optional(out / "merges-labels.json")
    lost_labels = _load_optional(out / "lost-labels.json")
    bars = [
        merge_bar(merges, merge_labels, _load_optional(out / "owner-merges.json")),
        lost_bar(lost, lost_labels, _load_optional(out / "owner-lost.json")),
        repeat_bar(places, _load_optional(out / "repeats-labels.json")),
        review_bar(review, _load_optional(out / "review-labels.json"),
                   test_words=facts["test_words"], full_words=full_words),
    ]
    if merge_labels is not None and lost_labels is not None:
        page = _owner_page(owner_merge_list(merges, merge_labels, seed), merge_labels,
                           owner_lost_list(lost, lost_labels), lost_labels)
        safe_out(out / "owner-review.md").write_text(page, encoding="utf-8")
    return bars


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write the checker's files from a scratch folder")
    b.add_argument("--data-root", type=Path, required=True)
    b.add_argument("--city", required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--books-root", type=Path, default=None)
    t = sub.add_parser("tally", help="report the bars from the labels in a build folder")
    t.add_argument("--out", type=Path, required=True)
    t.add_argument("--full-book", type=Path, action="append", required=True,
                   help="a Books/<city>/<book> dir the full run reads; repeat per book")
    t.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)

    if args.cmd == "build":
        counts = build(load_sandbox(args.data_root, args.city, args.books_root), args.out)
        print(" ".join(f"{name}={n}" for name, n in counts.items()), f"-> {args.out}")
        return 0

    full_words = sum(book_words(d) for d in args.full_book)
    bars = tally(args.out, full_words, args.seed)
    for bar in bars:
        print(f"{bar.name}: {bar.status.upper()} ({bar.detail})")
    print(f"overall: {overall(bars).upper()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
