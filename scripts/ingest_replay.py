"""Replay the saved Upper East Side cases through the engine's own matching step and story
check: `make ingest-replay`. Prints the estimate and stops unless `--yes`.

`fixtures/ingestion/ues-test-set/` holds two books' checked facts, the stories a past run
wrote, and the right answers two checkers agreed on. The replay asks the engine's current
instructions the same questions and reports, against those answers:

- repeats: facts two stories share that now land in one group;
- fixed cases: pairs the matching must keep apart, or must put in front of a person;
- wrong sentences: how many the story check flags, and how many other sentences it flags.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.ingest_job import _CountingClient
from src.ingest import judge_narration, llm, match, model, narrate, run, write
from src.ingest.decompose import ClaimDraft
from src.ingest.group import Enrichment, Story
from src.ingest.judge_claims import JudgedClaim

CASES = ROOT / "fixtures" / "ingestion" / "ues-test-set"
FACT_FILES = ("facts-lonely-planet.json", "facts-frommers.json")

#: Pairs of facts the matching has to get right, by a phrase of each:
#: `apart` (two facts), `person` (the books disagree), or `one` (one fact).
FIXED_CASES: tuple[tuple[str, str, str], ...] = (
    ("1700 European canvases", "some 700 works", "apart or newest"),
    ("28-minute", "30-minute", "one"),
    ("most recognizable landmarks", "sculpture in its own right", "apart"),
    ("beaux-arts structure", "ornate neoclassical mansion", "no conflict"),
    ("30,000 items", "nearly 800 exquisite", "apart"),
    ("built in 1901", "1902 mansion", "person"),
    ("mansion dating from 1908", "30,000 items", "apart"),
)

#: The relations that satisfy each expectation; None is "not in one group".
_SATISFIES: dict[str, frozenset[str | None]] = {
    "apart": frozenset({None}),
    "apart or newest": frozenset({None, "unclear_number"}),
    "no conflict": frozenset({None, "same", "fuller", "overlap"}),
    "one": frozenset({"same", "fuller", "overlap", "rounding"}),
    "person": frozenset({"conflict"}),
}


def saved_stories(cases: Path = CASES) -> list[write.ToldStory]:
    """Both books' stories with their checked facts."""
    told = []
    for name in FACT_FILES:
        facts = json.loads((cases / name).read_text(encoding="utf-8"))
        for chapter, stories in facts["stories"].items():
            for raw in stories:
                story = Story.model_validate(raw)
                claims = facts["judged"][chapter].get(story.story_slug, [])
                if claims:
                    told.append(write.ToldStory(
                        f"{chapter}:{story.story_slug}", story,
                        [JudgedClaim.model_validate(c) for c in claims],
                    ))
    return told


def match_all(
    stories: Sequence[write.ToldStory], client: llm.ModelClient, events: llm.EventSink
) -> dict[str, list[match.Group]]:
    """The groups found at every place."""
    places = {
        place: [match.Fact(t.key, claim) for t in told for claim in t.claims]
        for place, told in write.by_place(stories).items()
    }
    with ThreadPoolExecutor(6) as pool:
        found = pool.map(
            lambda item: match.match_place(item[0], item[1], client, events)[0], places.items()
        )
        return dict(zip(places, found, strict=True))


def _short_ref(ref: str) -> str:
    """`slug#claim` of a saved story's fact; a second story of one name was saved `-2`."""
    slug, claim = ref.split("/")[2].split("#")
    return f"{re.sub(r'-2$', '', slug)}#{claim}"


def _member_ref(member: match.Fact) -> str:
    return f"{member.story.rsplit(':', 1)[-1]}#{member.claim.draft.claim_id}"


def score_matches(groups: dict[str, list[match.Group]], cases: dict) -> list[str]:
    """The repeats caught and every fixed case, as printed lines."""
    flat = [group for found in groups.values() for group in found]
    refs = [{_member_ref(m) for m in group.members} for group in flat]
    agreed = [c for c in cases["repeats"] if c["status"] == "agreed"]
    missed = [
        c for c in agreed if not any({_short_ref(c["a"]), _short_ref(c["b"])} <= r for r in refs)
    ]
    lines = [f"repeats caught: {len(agreed) - len(missed)} of {len(agreed)}"]
    lines += [f"  missed: {c['place']}: {c['why']}" for c in missed]
    for one, other, expected in FIXED_CASES:
        relation = next(
            (
                group.relation for group in flat
                if any(one in m.claim.draft.text for m in group.members)
                and any(other in m.claim.draft.text for m in group.members)
            ),
            None,
        )
        ok = relation in _SATISFIES[expected]
        lines.append(f"{'ok   ' if ok else 'WRONG'} {one!r} / {other!r}: "
                     f"want {expected}, got {relation or 'apart'}")
    lines.append("every group:")
    for place, found in groups.items():
        for group in found:
            lines.append(f"  [{place}] {group.relation}: {group.why}")
            lines += [
                f"    {'*' if m is match.playing(group) else ' '} {m.claim.draft.text}"
                for m in group.members
            ]
    return lines


def saved_narrations(cases: Path, books_root: Path) -> list[judge_narration.StoryToCheck]:
    """The stories the past run wrote, ready to check."""
    chapters: dict[str, list[str]] = {}
    for told in saved_stories(cases):
        source = told.claims[0].draft.source
        path = books_root / source.source_id / f"{source.chunk}.txt"
        if source.source_id not in chapters:
            chapters[source.source_id] = [path.read_text(encoding="utf-8")]
    items = []
    for raw in json.loads((cases / "stories.json").read_text(encoding="utf-8")):
        claims = [_saved_claim(fact) for fact in raw["facts"] if fact["status"] == "resolved"]
        if raw["held"] or not claims:
            continue
        story = Story(
            title=raw["title"], story_slug=raw["beat_id"].rsplit("/", 1)[-1],
            place=raw["place"], new_poi=False, lenses=["hidden_history"], beat_type="anecdote",
            enrichment=Enrichment(), claim_ids=[c.draft.claim_id for c in claims],
        )
        items.append(judge_narration.StoryToCheck(
            raw["beat_id"], story,
            narrate.draft_from(raw["narration"], claims, llm.ROLE_MODEL["author"]), claims,
            [text for texts in chapters.values() for text in texts],
        ))
    return items


def _saved_claim(fact: dict) -> JudgedClaim:
    first, *others = [
        model.Source(source_id=q["book"], chunk="", span=q["quote"], as_of=2024,
                     rights_basis="owned_copy")
        for q in fact["quotes"]
    ]
    return JudgedClaim(
        draft=ClaimDraft(claim_id=fact["ref"].rsplit("#", 1)[-1], text=fact["fact"],
                         kind="state", source=first),
        verdict=model.Verdict(judge_model="saved", entailed=True,
                              bound_to=match.bound_over(fact["fact"], [first, *others])),
        also_told_by=tuple(others),
    )


def score_check(checked: dict[str, judge_narration.Checked], cases: dict) -> list[str]:
    """The wrong sentences flagged and the other flags, as printed lines."""
    agreed = [c for c in cases["wrong_sentences"] if c["status"] == "agreed"]
    known = {c["sentence"] for c in cases["wrong_sentences"]}

    def flagged(case: dict) -> bool:
        found = checked.get(case["beat_id"])
        return found is not None and any(
            sentence.strip() == case["sentence"] for sentence, _why in found.refusals
        )

    caught = [c for c in agreed if flagged(c)]
    others = [
        (beat_id, sentence, why) for beat_id, found in checked.items()
        for sentence, why in found.refusals if sentence.strip() not in known
    ]
    return [
        f"wrong sentences flagged: {len(caught)} of {len(agreed)}",
        *(f"  missed: {c['sentence']!r}: {c['why']}" for c in agreed if c not in caught),
        f"other sentences flagged: {len(others)} in {len(checked)} stories",
        *(f"  [{beat_id}] {sentence!r}: {why}" for beat_id, sentence, why in others),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--yes", action="store_true", help="proceed past the estimate and spend")
    parser.add_argument("--max-usd", type=float, default=2.0, help="hard spend ceiling")
    parser.add_argument("--books-root", type=Path, default=ROOT / "Books" / "new_york")
    args = parser.parse_args(argv)
    client = _CountingClient(run.client_from_env(lambda _k, _p: None), max_usd=args.max_usd)
    stories, items = saved_stories(), saved_narrations(CASES, args.books_root)
    estimate = write.estimate(client, stories)
    # Only the first match and the first check run: no story is written or rewritten.
    matching, checking = (
        next(row for row in estimate.rows if row.phase == phase) for phase in ("MATCH", "P5")
    )
    usd = matching.usd + checking.usd * len(items) / len(stories)
    print(f"estimate: ${usd:.2f} ({matching.calls} places matched, {len(items)} stories checked)")
    if not args.yes:
        print("run refused: re-run with --yes to spend this.")
        return 2
    cases = json.loads((CASES / "cases.json").read_text(encoding="utf-8"))
    events: list[tuple[str, dict]] = []
    groups = match_all(stories, client, lambda kind, data: events.append((kind, data)))
    print("\n".join(score_matches(groups, cases)))
    print("\n".join(f"not matched: {d}" for kind, d in events if kind == "match_failed"))
    checked, failed = judge_narration.flag_sentences(items, client, attempt=1)
    print("\n".join(score_check(checked, cases)))
    print("\n".join(f"not checked: {key}: {why}" for key, why in failed.items()))
    print(f"spend: ${client.usd:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
