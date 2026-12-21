"""The scripted Guggenheim jobs the ingest runner and command tests share.

One Lonely Planet unit (the real chunk-07 Upper East Side passage, copied into a per-test
chunk dir with a manifest that names only it), one story at the Guggenheim, and the
answers a correct model would give, as `llm.MockAnswer`s keyed the way `llm.MockClient`
draws them. `script` answers a book's job and the stories job over it: one place with one
story still has its facts compared, since a book can repeat itself. The mock never
fabricates, so every answer the runner will draw is spelled here. A test helper, never
product code.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.ingest import (
    city_files,
    judge_claims,
    judge_narration,
    llm,
    model,
    narrate,
    still_true,
)
from src.ingest import unit as unit_mod

REPO_ROOT = Path(__file__).resolve().parent.parent
CITY = "new_york"
LP_SOURCE = "lonely-planet-new-york-city"
LP_CHUNK = "chunk-07-upper-east-side"
REAL_CHUNK = REPO_ROOT / "Books" / CITY / LP_SOURCE / f"{LP_CHUNK}.txt"
PUBLISHER = "Lonely Planet"

#: The poi-raw.json name, so `gates.resolve_place` resolves it (exact match).
PLACE = "Solomon R. Guggenheim Museum"
STORY_TITLE = "How the museum came to be"
STORY_SLUG = model.slug(STORY_TITLE)
BEAT_ID = f"{CITY}/{model.slug(PLACE)}/{STORY_SLUG}"

#: Model ids as the RESPONSE reports them — distinct from the configured
#: ROLE_MODEL entries so a test can tell a stamp from a config copy.
RESPONSE_AUTHOR_MODEL = "claude-opus-5-20260601"
RESPONSE_JUDGE_MODEL = "claude-haiku-4-5-20251001"
RESPONSE_MERGE_MODEL = "claude-sonnet-5-20260601"

# ── The origins story's claims, spans verbatim in chunk-07 ─────────────────
COLLECTING: dict = {
    "text": (
        "Solomon R. Guggenheim began collecting abstract art in his sixties, "
        "urged on by his adviser, the German baroness Hilla Rebay."
    ),
    "kind": "event",
    "span": (
        "a New York mining magnate who began acquiring abstract art in his 60s "
        "at the behest of his art adviser, an eccentric German baroness named Hilla Rebay"
    ),
}
OPENED_1939: dict = {
    "text": (
        "Solomon Guggenheim's temporary museum, run by Hilla Rebay, opened on "
        "54th Street in 1939 under the name Museum of Non-Objective Painting."
    ),
    "kind": "event",
    "span": (
        "In 1939, with Rebay serving as director, Guggenheim opened a temporary "
        "museum on 54th St titled the Museum of Non-Objective Painting."
    ),
}
COMPLETED: dict = {
    "text": (
        "The Guggenheim building was finished in 1959, by which time both "
        "Frank Lloyd Wright and Solomon Guggenheim were dead."
    ),
    "kind": "event",
    "span": (
        "Construction was finally completed in 1959 – after both "  # noqa: RUF001
        "Wright and Guggenheim had passed away."
    ),
}
CLAIMS: list[dict] = [COLLECTING, OPENED_1939, COMPLETED]

#: A fact the three claims above leave out — the omission the judge may
#: find; its span crosses a line break in the chunk (whitespace-folded).
TICKET: dict = {
    "text": "When the Guggenheim opened in October 1959, a ticket cost fifty cents.",
    "kind": "event",
    "span": "When the Guggenheim opened its doors in October 1959, the ticket price was 50¢",
}

#: Three sentences, one per claim, no SEVEN-word run with any span (written under
#: the six-word rule, before the proper-name exemption existed), no leak, no
#: framing verb — passes `narrate.narration_gates` as written.
NARRATION = (
    "Solomon Guggenheim started buying abstract art late in life on the advice "
    "of Hilla Rebay. "
    "In 1939 Hilla Rebay ran a temporary museum for him on 54th Street, named for "
    "non-objective painting. "
    "The building was finished in 1959, by which time both Wright and Guggenheim had died."
)

ENRICHMENT: dict = {
    "physical_cues": [],
    "entities": ["Solomon R. Guggenheim", "Hilla Rebay", "Frank Lloyd Wright"],
    "narrative_function": "establishing",
    "emotional_register": "neutral",
    "sensory_anchor": False,
    "inline_foreign_phrases": [],
    "pronunciation": "",
    "kid_friendly": "yes",
    "sub_location": "",
    "trigger_address": "",
}


def engine_records(data_root: Path) -> list[dict]:
    """The engine's records for the city, as a job leaves them on disk."""
    return city_files.load(data_root / CITY).engine_records


def chunk_dir(root: Path, *, publisher: str | None = PUBLISHER) -> Path:
    """`{root}/Books/new_york/lonely-planet-new-york-city/` holding the real
    chunk-07 byte-for-byte and a manifest naming only it. Its parent is the
    city's chunks root, the shape `model.validate(chunks_root=)` reads."""
    target = root / "Books" / CITY / LP_SOURCE
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_CHUNK, target / f"{LP_CHUNK}.txt")
    manifest: dict[str, Any] = {
        "book_title": "Lonely Planet New York City (12th edition)",
        "author": "Ali Lemer et al.",
        "city": CITY,
        "chunks": [
            {
                "chunk_number": 7,
                "filename": f"{LP_CHUNK}.txt",
                "section_title": "Upper East Side",
            }
        ],
    }
    if publisher is not None:
        manifest["publisher"] = publisher
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return target


def data_dir(root: Path) -> Path:
    """`{root}/data/` holding the city's real poi-raw.json (so P2's place
    resolution sees the real POI names) and nothing else — no beats file,
    so a first job finds no beat at any place."""
    city_dir = root / "data" / CITY
    city_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REPO_ROOT / "data" / CITY / "poi-raw.json", city_dir / "poi-raw.json")
    return root / "data"


def unit(chunks: Path, *, as_of: int = 2023, rights_basis: str = "owned_copy") -> unit_mod.Unit:
    """The one unit a job over `chunk_dir(...)` intakes."""
    return unit_mod.load_unit(
        chunks.parent, city=CITY, source_id=LP_SOURCE, chunk=LP_CHUNK,
        as_of=as_of, rights_basis=rights_basis,
    )


def _author(payload: dict) -> llm.MockAnswer:
    return llm.MockAnswer(text=json.dumps(payload), model_id=RESPONSE_AUTHOR_MODEL)


def _judge(payload: dict) -> llm.MockAnswer:
    return llm.MockAnswer(text=json.dumps(payload), model_id=RESPONSE_JUDGE_MODEL)


def claims_answer(claims: list[dict] = CLAIMS) -> llm.MockAnswer:
    return _author({"claims": [dict(c) for c in claims]})


def stories_answer(*, place: str = PLACE, claim_ids: list[str] | None = None) -> llm.MockAnswer:
    ids = claim_ids or [f"c{i:02d}" for i in range(1, len(CLAIMS) + 1)]
    return _author(
        {
            "stories": [
                {
                    "title": STORY_TITLE,
                    "place": place,
                    "beat_type": "anecdote",
                    "lenses": ["hidden_history", "visual_art"],
                    "claim_ids": ids,
                    "enrichment": ENRICHMENT,
                }
            ]
        }
    )


TICKET_STORY_TITLE = "Fifty cents at the door"


def ticket_story_answer(claim_id: str = "c04") -> llm.MockAnswer:
    """P2's answer over ONLY the claim an omission re-ask added: one
    structural story (a single claim is allowed for a sidebar)."""
    return _author(
        {
            "stories": [
                {
                    "title": TICKET_STORY_TITLE,
                    "place": PLACE,
                    "beat_type": "sidebar",
                    "lenses": ["hidden_history"],
                    "claim_ids": [claim_id],
                    "enrichment": ENRICHMENT,
                }
            ]
        }
    )


#: The kind a CORRECT judge reads for each scripted claim, by id (c01-c03
#: are CLAIMS in order; c04 is the TICKET claim the omission re-ask adds).
KINDS: dict[str, str] = {
    **{f"c{i:02d}": c["kind"] for i, c in enumerate(CLAIMS, 1)},
    "c04": TICKET["kind"],
}


def verdicts(
    u: unit_mod.Unit, claim_ids: list[str], attempt: int = 1, kinds: dict[str, str] | None = None
) -> dict[str, llm.MockAnswer]:
    """Entailed verdicts whose kind AGREES with the author's (`KINDS`, or
    `kinds` per id), so no claim is re-kinded on the happy path."""
    return {
        judge_claims.judge_custom_id(u, cid, attempt): _judge(
            {"entailed": True, "reason": "the span states it", "kind": (kinds or KINDS)[cid]}
        )
        for cid in claim_ids
    }


def omissions_answer(u: unit_mod.Unit, findings: list[dict] = ()) -> dict[str, llm.MockAnswer]:
    return {judge_claims.omissions_custom_id(u): _judge({"omitted": list(findings)})}


def narration_answer(text: str = NARRATION) -> llm.MockAnswer:
    return _author({"narration": text})


def check_answer(u: unit_mod.Unit, text: str = NARRATION) -> dict[str, llm.MockAnswer]:
    """The story check finding nothing wrong with the scripted story told as `text`."""
    draft = narrate.NarrationDraft(
        text=text,
        claims_hash=model.claims_hash([{"text": c["text"], "status": "resolved"}
                                       for c in CLAIMS]),
        author_model=RESPONSE_AUTHOR_MODEL,
        duration_sec=0,
    )
    key = f"{u.key}:{STORY_SLUG}"
    return {
        judge_narration.check_custom_id(key, draft, 1): _judge(
            {"flags": [], "only_temporary": False}
        )
    }


def today_answer(u: unit_mod.Unit) -> dict[str, llm.MockAnswer]:
    """Every fact of the scripted story is confirmed online in its book's words."""
    claims = tuple(
        (SimpleNamespace(draft=SimpleNamespace(text=claim["text"])), "") for claim in CLAIMS
    )
    question = still_true.Question(f"{u.key}:{STORY_SLUG}", PLACE, "", claims)
    return {still_true.custom_id(question, 1): _judge({"facts": [
        {"fact": f"f{n:02d}", "label": "fact", "tell": claim["text"],
         "sources": ["https://example.org/museum"], "why": "confirmed"}
        for n, claim in enumerate(CLAIMS, 1)
    ]})}


def script(u: unit_mod.Unit, *, place: str = PLACE) -> dict[str, Any]:
    """The happy path for a book's job over `u`: kwargs for `llm.MockClient`."""
    claim_ids = [f"c{i:02d}" for i in range(1, len(CLAIMS) + 1)]
    return {
        "answers": {"author": [stories_answer(place=place)]},
        "batch_answers": {
            u.custom_id(1): claims_answer(),
            **verdicts(u, claim_ids),
            **omissions_answer(u),
        },
    }


def stories_script(u: unit_mod.Unit) -> dict[str, Any]:
    """The happy path for the stories job over that book's facts."""
    return {
        "answers": {
            "merge_judge": [
                llm.MockAnswer(text='{"groups": []}', model_id=RESPONSE_MERGE_MODEL)
            ],
            "author": [narration_answer()],
        },
        "batch_answers": {**today_answer(u), **check_answer(u)},
    }


def _answer_to_json(answer: llm.MockAnswer) -> dict:
    return {"text": answer.text, "model_id": answer.model_id, "stop_reason": answer.stop_reason}


def write_script(path: Path, scripted: dict[str, Any]) -> Path:
    """Serialize a `script(...)` dict to the JSON form the mock client
    factory in src.ingest.run reads (INGEST_MOCK_SCRIPT)."""
    payload = {
        "answers": {
            role: [_answer_to_json(a) for a in answers]
            for role, answers in scripted.get("answers", {}).items()
        },
        "batch_answers": {
            cid: _answer_to_json(a) for cid, a in scripted.get("batch_answers", {}).items()
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path
