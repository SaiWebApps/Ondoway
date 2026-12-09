"""Tests for src/ingest/prompts — specs/2026-09-10-ingest-slice-3, step 4.

Step 4 (this step) lands the package facade (`src/ingest/prompts/__init__.py`,
re-exporting `prompts.decompose`'s public names) and
`src/ingest/prompts/decompose.py`: AC-19 (DECOMPOSE_PROMPT carries every
pinned rule sentence verbatim, names the four `kind` values, never names
"fact"/"observation", and `render_decompose` substitutes the unit's own
text exactly once via `str.replace` — never `str.format`, since the
prompt's own JSON example carries literal braces), AC-20 (REDO_PROMPT /
render_redo quotes every refusal reason back and refuses to render with no
reasons at all), and AC-21 (P1_RESPONSE_SCHEMA stays inside the structured-
output subset of JSON Schema: only type/properties/required/
additionalProperties/items/enum, every object node's required list equals
its own property names, and the claims[].kind enum is exactly the four
pinned values).

AC-55 (test_ingest_prompts is one of the five ingest test files with a
self-contained test_no_live_client_in_this_file).

Step 11 (this step) extends the file with the prompts.group tests: AC-22
(GROUP_PROMPT_TEMPLATE/GROUP_AMBIGUITY_CLASSES/render_group, including the
call-time TIE_BREAK module lookup and TieBreakMissing on an empty/blank
rule), AC-23 (P2_RESPONSE_SCHEMA stays inside the same structured-output
subset as P1_RESPONSE_SCHEMA), and AC-24 (render_group_redo quotes every
story-refusal reason back). Step 12 extends it again with AC-25 (the
owner's real tie-break text).

This file reads the real chunk text directly off disk (decisions.
test_file_rule's minimal-import spirit, mirrored from
tests/test_ingest_gates.py) rather than going through src.ingest.unit —
prompts.decompose has no dependency on Unit, so this file imports only
src.ingest.prompts, plus (for the P2 schema check) src.ingest.model and
TAGGABLE_LENSES. The tie-break test imports src.ingest.prompts.group
directly, but only INSIDE the test function (never at module level): a
module-level import of a not-yet-built submodule would void collection of
this whole file with an ImportError instead of failing one node
(decisions.test_file_rule).
"""

from __future__ import annotations

import ast
import copy
from pathlib import Path

import pytest

import src.ingest.model as model
import src.ingest.prompts as prompts
from src.schema.definitions import TAGGABLE_LENSES

REPO_ROOT = Path(__file__).resolve().parent.parent
LP_CHUNK_PATH = (
    REPO_ROOT
    / "Books"
    / "new_york"
    / "lonely-planet-new-york-city"
    / "chunk-07-upper-east-side.txt"
)

UNIT_TEXT = LP_CHUNK_PATH.read_text()

#: The rule sentences AC-19 pins verbatim inside DECOMPOSE_PROMPT.
PINNED_SENTENCES = (
    "stands entirely on its own",
    'never write "he", "it", "there", "the same year", "later" or "also"',
    "belongs INSIDE a claim that names both sides",
    "Use your own wording",
    "eight words of the passage in a row",
    "Never write a claim about the book, its route, its pages or its author",
)

#: The four `kind` values the pinned kind-sentence must name, quoted.
PINNED_KIND_WORDS = ('"event"', '"state"', '"belief"', '"ambiguous"')

#: AC-21's allowed JSON-schema key subset (the structured-output subset).
ALLOWED_SCHEMA_KEYS = {"type", "properties", "required", "additionalProperties", "items", "enum"}


def _walk_schema(node: object) -> None:
    """Recursively assert `node` stays inside the structured-output subset.

    Every dict node may only use ALLOWED_SCHEMA_KEYS; every dict node whose
    `type` is `"object"` must set `additionalProperties: False` and a
    `required` list equal to its own `properties` keys.
    """
    if isinstance(node, dict):
        for key in node:
            assert key in ALLOWED_SCHEMA_KEYS, f"schema key {key!r} outside the allowed subset"
        if node.get("type") == "object":
            properties = node.get("properties", {})
            assert node.get("additionalProperties") is False, (
                "object node missing additionalProperties: False"
            )
            assert sorted(node.get("required", [])) == sorted(properties.keys()), (
                "object node's required list must equal its own property names"
            )
        for key, value in node.items():
            if key == "properties":
                # `properties`' own keys are field names, not schema keys —
                # walk each field's SCHEMA, never the properties dict itself.
                for field_schema in value.values():
                    _walk_schema(field_schema)
            else:
                _walk_schema(value)
    elif isinstance(node, list):
        for item in node:
            _walk_schema(item)


def test_decomposer_prompt_carries_the_pinned_rules():
    prompt = prompts.DECOMPOSE_PROMPT

    for sentence in PINNED_SENTENCES:
        assert sentence in prompt, f"missing pinned sentence: {sentence!r}"

    for kind_word in PINNED_KIND_WORDS:
        assert kind_word in prompt, f"missing kind value: {kind_word!r}"

    assert "copied exactly" in prompt
    assert '"fact"' not in prompt
    assert '"observation"' not in prompt

    rendered = prompts.render_decompose(UNIT_TEXT)
    assert rendered.count(UNIT_TEXT) == 1
    assert "{passage}" not in rendered
    assert "{source}" not in rendered


def test_redo_prompt_quotes_every_reason():
    rendered = prompts.render_redo(UNIT_TEXT, ["r1", "r2"])
    assert "r1" in rendered
    assert "r2" in rendered
    assert "from the start" in rendered
    assert UNIT_TEXT in rendered

    with pytest.raises(ValueError):
        prompts.render_redo(UNIT_TEXT, [])


def test_p1_schema_stays_in_the_structured_output_subset():
    _walk_schema(prompts.P1_RESPONSE_SCHEMA)

    kind_enum = (
        prompts.P1_RESPONSE_SCHEMA["properties"]["claims"]["items"]["properties"]["kind"]["enum"]
    )
    assert kind_enum == ["event", "state", "belief", "ambiguous"]

    bad_schema = copy.deepcopy(prompts.P1_RESPONSE_SCHEMA)
    bad_schema["properties"]["claims"]["minItems"] = 1
    with pytest.raises(AssertionError):
        _walk_schema(bad_schema)


def test_grouping_prompt_carries_tie_break_slot(monkeypatch):
    import src.ingest.prompts.group as p_group

    template = prompts.GROUP_PROMPT_TEMPLATE
    assert "{tie_break}" in template
    assert "one story at one place" in template
    assert "exactly once" in template

    assert isinstance(prompts.GROUP_AMBIGUITY_CLASSES, tuple)
    assert len(prompts.GROUP_AMBIGUITY_CLASSES) == 3
    assert all(
        isinstance(ambiguity_class, str) for ambiguity_class in prompts.GROUP_AMBIGUITY_CLASSES
    )
    for ambiguity_class in prompts.GROUP_AMBIGUITY_CLASSES:
        assert ambiguity_class in template

    claims = [("c01", "t1"), ("c02", "t2")]
    rendered = prompts.render_group(claims, tie_break="TIEBREAK-MARKER")
    assert "TIEBREAK-MARKER" in rendered
    assert "c01: t1" in rendered
    assert "c02: t2" in rendered
    assert "{tie_break}" not in rendered
    assert "{claims}" not in rendered

    with pytest.raises(prompts.TieBreakMissing):
        prompts.render_group(claims, tie_break="")
    with pytest.raises(prompts.TieBreakMissing):
        prompts.render_group(claims, tie_break="   ")

    # tie_break=None resolves to the module attribute TIE_BREAK looked up
    # AT CALL TIME (never a def-time default) — monkeypatching the real
    # module and calling with no override proves it both ways: the empty
    # leg still raises (this is TIE_BREAK's real value at step 11) and a
    # freshly-patched non-empty leg is picked up without redefining the
    # function. A def-time default (`tie_break=TIE_BREAK` in the
    # signature) would bind '' forever and green the empty leg for the
    # wrong reason while going stale on the non-empty leg.
    monkeypatch.setattr(p_group, "TIE_BREAK", "")
    with pytest.raises(prompts.TieBreakMissing):
        prompts.render_group(claims)

    monkeypatch.setattr(
        p_group, "TIE_BREAK", "MODULE-LOOKUP-MARKER sentence of enough words to pass"
    )
    rendered_lookup = prompts.render_group(claims)
    assert "MODULE-LOOKUP-MARKER sentence of enough words to pass" in rendered_lookup


def test_p2_schema_stays_in_the_structured_output_subset():
    _walk_schema(prompts.P2_RESPONSE_SCHEMA)

    story_props = prompts.P2_RESPONSE_SCHEMA["properties"]["stories"]["items"]["properties"]
    assert story_props["lenses"]["items"]["enum"] == list(TAGGABLE_LENSES)
    assert story_props["beat_type"]["enum"] == list(model.BEAT_TYPE_VALUES)

    enrichment = story_props["enrichment"]
    expected_fields = {
        "physical_cues",
        "entities",
        "narrative_function",
        "emotional_register",
        "sensory_anchor",
        "inline_foreign_phrases",
        "pronunciation",
        "kid_friendly",
        "sub_location",
        "trigger_address",
    }
    assert set(enrichment["properties"].keys()) == expected_fields
    assert set(enrichment["required"]) == expected_fields
    assert enrichment["properties"]["kid_friendly"]["enum"] == ["yes", "no", "unknown"]

    bad_schema = copy.deepcopy(prompts.P2_RESPONSE_SCHEMA)
    bad_schema["properties"]["stories"]["items"]["properties"]["lenses"]["pattern"] = ".*"
    with pytest.raises(AssertionError):
        _walk_schema(bad_schema)


def test_group_redo_prompt_quotes_every_reason():
    claims = [("c01", "t1"), ("c02", "t2")]
    rendered = prompts.render_group_redo(claims, ["p1", "p2"], tie_break="X")
    assert "p1" in rendered
    assert "p2" in rendered
    assert "X" in rendered
    assert "c01: t1" in rendered
    assert "c02: t2" in rendered

    with pytest.raises(ValueError):
        prompts.render_group_redo(claims, [], tie_break="X")


def test_decompose_keeps_a_named_speakers_quotation_whole_in_every_ask():
    """E1 (2026-11-30): P1 cut Washington's farewell after its first sentence; the rest was in
    no claim, and nothing downstream can restore words never extracted. Offline, the sentence
    below kept it whole in 2 of 2 stand-in runs against 1 of 2 without it, and the whole quote
    passed the span and copying gates. Every ask carries it, the re-ask and the supplement
    included, because they share `_RULES`. [undo: delete the sentence -> RED]"""
    rule = "keep the whole quotation in one claim, word for word, with who said it"
    for rendered in (
        prompts.render_decompose("P."),
        prompts.render_redo("P.", ["x"]),
        prompts.render_supplement("P.", ["a"], ["b"]),
    ):
        assert rule in rendered


def test_group_redo_prompt_carries_every_rule_of_the_first_ask():
    """2026-11-30 audit: the P2 re-ask carried only the problems, the tie-break, the places and
    the claims - not "one story at one place", the beat types or the two-claim rule. Both
    audited re-asked units (Big Onion ch. 1, Moon ch. 1) filed claims about other buildings
    at the nearest place (Wall Street 32 of 92) and repeated one-claim stories that were then
    pruned; the two audited units not re-asked came out clean (a correlation over 4 units).
    P1 had the same defect (slice 10 job A), fixed by sharing `_RULES`.
    [undo: restore the short GROUP_REDO_TEMPLATE -> RED]"""
    claims = [("c01", "t1"), ("c02", "t2")]
    places = ["Wall Street", "Federal Hall"]
    first = prompts.render_group(claims, tie_break="X", places=places)
    redo = prompts.render_group_redo(claims, ["p1"], tie_break="X", places=places)
    assert first in redo
    assert redo.index("p1") < redo.index(first)


def test_group_prompt_carries_the_owners_tie_break():
    """AC-25: TIE_BREAK now holds the owner's real Rule-A text, not the
    step-11 sentinel. This node checks shape only (non-empty, no sentinel
    tokens, wired through render_group's call-time module lookup) — the
    anti-fabrication check that TIE_BREAK is byte-identical to
    decisions.rule_a_tie_break_value is the step-12 judge's proof
    requirement, done by reading both files directly, never by this $0
    test reading state.json.
    """
    forbidden = ("{tie_break}", "UNSET", "TODO", "TBD", "placeholder", "proposed default")

    assert isinstance(prompts.TIE_BREAK, str)
    assert len(prompts.TIE_BREAK.split()) >= 12
    for token in forbidden:
        assert token not in prompts.TIE_BREAK

    claims = [("c01", "t1"), ("c02", "t2")]
    rendered = prompts.render_group(claims)
    assert prompts.TIE_BREAK in rendered
    assert "{tie_break}" not in rendered


def test_p4_and_p5_schemas_stay_in_the_structured_output_subset():
    """Slice 5: the narration schema (one string) and the sentence verdict
    schema (a boolean and a sentence) stay inside the same subset as the
    P1-P3 schemas, and the facade re-exports every P4/P5 name."""
    _walk_schema(prompts.P4_NARRATION_SCHEMA)
    _walk_schema(prompts.P5_VERDICT_SCHEMA)
    assert list(prompts.P4_NARRATION_SCHEMA["properties"]) == ["narration"]
    assert list(prompts.P5_VERDICT_SCHEMA["properties"]) == ["entailed", "reason"]

    bad_schema = copy.deepcopy(prompts.P4_NARRATION_SCHEMA)
    bad_schema["properties"]["narration"]["minLength"] = 1
    with pytest.raises(AssertionError):
        _walk_schema(bad_schema)

    for name in (
        "NARRATE_PROMPT",
        "NARRATE_REDO_PROMPT",
        "NARRATE_REVISE_PROMPT",
        "JUDGE_SENTENCE_PROMPT",
        "P4_NARRATION_SCHEMA",
        "P5_VERDICT_SCHEMA",
        "render_narrate",
        "render_narrate_redo",
        "render_narrate_revise",
        "render_judge_sentence",
    ):
        assert name in prompts.__all__, name


def test_narration_prompts_carry_the_voice_rules_and_quote_refusals_back():
    """The P4 prompt tells the author the narration rules CONTEXT.md pins
    (every sentence from a claim, no book, no framing, own wording) and
    carries the claim texts and nothing else; the redo and revise prompts
    quote every reason / refused sentence back verbatim and refuse to
    render with nothing to fix; the P5 prompt carries one sentence and the
    claims. Every slot is substituted by str.replace, so a claim text
    with braces survives."""
    claims = ["The museum opened in 1959.", "Wright designed it {in his 80s}."]
    ask = prompts.render_narrate("Guggenheim Museum", "How it came to be", claims)
    for rule in (
        "Every sentence states something one of the claims says",
        "Never mention a book, a guide, an author",
        '"imagine", "picture", "envision"',
        "Your own wording throughout",
    ):
        assert rule in ask, rule
    assert "Guggenheim Museum" in ask and "How it came to be" in ask
    for claim in claims:
        assert f"- {claim}" in ask
    assert "{claims}" not in ask and "{place}" not in ask and "{title}" not in ask

    redo = prompts.render_narrate_redo(
        "Guggenheim Museum", "How it came to be", claims, "The book says so.",
        ["provenance_leak: 'The book'", "framing: 'Imagine'"],
    )
    assert "The book says so." in redo
    assert "- provenance_leak: 'The book'" in redo and "- framing: 'Imagine'" in redo
    assert "{problems}" not in redo and "{narration}" not in redo
    with pytest.raises(ValueError):
        prompts.render_narrate_redo("P", "T", claims, "x", [])
    with pytest.raises(ValueError):
        prompts.render_narrate_redo("P", "T", claims, "x", ["  "])

    revise = prompts.render_narrate_revise(
        "Guggenheim Museum", "How it came to be", claims, "A. B.",
        [("B.", "no claim says B")],
    )
    assert '- "B.": no claim says B' in revise
    assert "A. B." in revise
    assert "{refusals}" not in revise
    with pytest.raises(ValueError):
        prompts.render_narrate_revise("P", "T", claims, "x", [])

    judge = prompts.render_judge_sentence("The museum opened in 1959.", claims)
    assert "Sentence:\nThe museum opened in 1959." in judge
    assert "- Wright designed it {in his 80s}." in judge
    assert "{sentence}" not in judge and "{claims}" not in judge


def test_no_live_client_in_this_file():
    """AC-55: this $0-spend test file never names a live LLM client or
    reads its API key. Its own body is exempt from the walk below — this
    docstring and the assert messages name those things on purpose to
    describe the rule, which is not the violation the rule guards against.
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
                    "this file must never read ANTHROPIC_API_KEY"
                )


def test_p6_prompt_defines_same_as_containment_and_names_only_existing_claims():
    """Slice 10's Guggenheim replay (2026-09-18): in both runs the merge
    judge folded "this 1959 masterpiece" (a claim about walking the ramps)
    into "completed in 1959" and "begins on the top floor" into Wright's
    INTENDED route — `same` on a shared date or word, which silently drops
    the new claim's content (a fold keeps the existing text). And in run 1 it
    named another claim of the NEW story as a match, which no answer can
    express. The rules now say `same` means the existing claim states
    everything the new claim states, that sharing an element is not sharing
    a fact, and that existing_claim_id only ever names a listed claim — with
    a worked example from outside every calibration and replay place."""
    for rendered in (prompts.MERGE_PROMPT, prompts.MERGE_REDO_PROMPT):
        assert "states EVERYTHING the new claim states" in rendered
        assert "sharing a date, a name, a place or a word is not sharing a fact" in rendered
        assert "never another claim of the new story" in rendered
        assert "Eiffel Tower" in rendered  # the worked example: not a New York place
        assert "Guggenheim" not in rendered


def test_p6_merge_schema_stays_in_the_structured_output_subset_and_prompt_pins_the_rules():
    """Slice 6: the merge judge's answer schema lives inside the same
    structured-output subset as P1-P5's, with the story and claim verdict
    enums pinned; the prompt carries the non-negotiable rule that a newer
    source is never right by default, shows the judge claim texts with
    kinds, years and stated values and never a span; the redo prompt quotes
    the refused answer and every problem back and refuses to render with
    none. All reached through the facade."""
    _walk_schema(prompts.P6_MERGE_SCHEMA)
    assert prompts.P6_MERGE_SCHEMA["properties"]["story"]["enum"] == ["same", "new", "supersedes"]
    item = prompts.P6_MERGE_SCHEMA["properties"]["claims"]["items"]
    assert item["properties"]["verdict"]["enum"] == [
        "new", "same", "conflict", "updated", "covered", "partly"
    ]
    assert prompts.STORY_VERDICTS == ("same", "new", "supersedes")
    assert prompts.CLAIM_VERDICTS == (
        "new", "same", "conflict", "updated", "covered", "partly"
    )
    assert "A newer source is never right by default" in prompts.MERGE_PROMPT

    new_claims = [
        {"claim_id": "c01", "text": "The building was finished in 1959.", "kind": "event",
         "as_of": 2024}
    ]
    existing = [
        {
            "handle": "b1",
            "title": "Y",
            "claims": [
                {"claim_id": "c02", "text": "Finished in 1959.", "kind": "event",
                 "status": "resolved", "as_of": [2023], "stated_values": ["1959"]}
            ],
        }
    ]
    rendered = prompts.render_merge("Guggenheim Museum", "The building", new_claims, existing)
    for slot in ("{place}", "{title}", "{new_claims}", "{existing}"):
        assert slot not in rendered
    assert "- c01 [event, 2024]: The building was finished in 1959." in rendered
    assert 'beat b1 "Y":' in rendered
    assert "  - b1.c02 [event, resolved, 2023]: Finished in 1959. (stated: 1959)" in rendered
    assert "holds no beat at this place" in prompts.render_merge("P", "T", new_claims, [])

    redo = prompts.render_merge_redo(
        "Guggenheim Museum", "The building", new_claims, existing, '{"story": "same"}', ["p1", "p2"]
    )
    assert '{"story": "same"}' in redo
    assert "- p1" in redo and "- p2" in redo
    assert "The building was finished in 1959." in redo
    with pytest.raises(ValueError):
        prompts.render_merge_redo("P", "T", new_claims, existing, "{}", [])
    with pytest.raises(ValueError):
        prompts.render_merge_redo("P", "T", new_claims, existing, "{}", ["  "])


def test_the_claim_judge_reads_the_whole_passage_and_only_refuses_what_it_contradicts():
    """OWNER RULING 2026-09-13 after the proof chunk: at least six of nine
    attempt-one refusals were false — the judge demanded the cited span
    alone state a detail the passage states a clause away ("in 1939 … four
    years later"; "closed in August and June"; Cedar Hill one clause
    earlier). The prompt now says the passage as a whole is the source,
    that arithmetic and reference the passage makes plain count as stated,
    and that the only grounds for refusal are a fact the passage does not
    state or contradicts."""
    text = prompts.JUDGE_CLAIM_PROMPT.lower()
    assert "read the passage as a whole" in text
    assert "four years later" in text  # the worked example of plain arithmetic
    assert "refuse only" in text


def test_p2_offers_practicalities_and_defines_orientation_as_spatial():
    """OWNER RULING 2026-09-13: the P2 schema offers `practicalities` for
    prices, hours, tickets and transport, and the prompt tells the author
    that `stop_orientation` is SPATIAL — where the listener stands, what
    they face, where the entrance or the ramp is — never a listing."""
    enum = prompts.P2_RESPONSE_SCHEMA["properties"]["stories"]["items"]["properties"]["beat_type"]
    assert "practicalities" in enum["enum"]
    text = prompts.GROUP_PROMPT_TEMPLATE.lower()
    assert "practicalities" in text
    assert "stop_orientation" in text and "where the listener stands" in text


def test_the_coverage_check_numbers_claims_and_asks_which_state_more_than_one_fact():
    """Slice 10 step 2: P1 emitted compound claims (Wright + the spiral + the
    Fifth Avenue towers in one claim) against CONTEXT.md's "one atomic
    factual statement", and nothing flagged them. The P3 unit check that
    already looks for omitted facts now also names, by claim id, every
    claim that states more than one fact — with the facts it bundles — while
    a relation the passage itself states (a cause, a contrast) stays one
    fact. Log-only for now: the runner does not re-ask on it."""
    _walk_schema(prompts.P3_OMISSIONS_SCHEMA)
    compound = prompts.P3_OMISSIONS_SCHEMA["properties"]["compound"]["items"]
    assert compound["properties"]["claim_id"] == {"type": "string"}
    assert compound["properties"]["facts"] == {"type": "array", "items": {"type": "string"}}
    assert prompts.P3_OMISSIONS_SCHEMA["required"] == ["omitted", "compound"]

    rendered = prompts.render_omissions([("c01", "A claim."), ("c02", "Another.")], "The text.")
    assert "- c01: A claim." in rendered and "- c02: Another." in rendered
    assert "states more than one fact" in prompts.OMISSIONS_PROMPT
    assert "A relation the passage itself states" in prompts.OMISSIONS_PROMPT


def test_decompose_asks_for_one_fact_per_claim_with_a_worked_example_from_rome():
    """Slice 10 step 2: P1's compound claims (c141 = Wright + the spiral +
    the Fifth Avenue towers, a relative clause; c148 = two facts joined by
    "and"; c156 = a list emitted beside its own items) made the merge judge
    flip between runs. The first ask now requires ONE fact per claim, with a
    worked example that splits all three shapes, from a place no calibration
    or replay uses. The carve-out is only a relation the passage itself
    states — CONTEXT.md's "X caused Y" — never two events that merely follow
    each other, so the "names both sides" rule cannot let a compound back
    in. The re-ask prompt carries the rule too."""
    for rendered in (prompts.DECOMPOSE_PROMPT, prompts.render_redo("P.", ["x"])):
        assert "states exactly one fact" in rendered
        assert "A relation the passage itself states" in rendered
        assert "never two events that merely follow each other" in rendered
        assert "never also a claim that lists them together" in rendered
        assert "Pantheon" in rendered
        assert "Guggenheim" not in rendered and "Eiffel" not in rendered


def test_the_reask_prompt_carries_every_rule_the_first_ask_does():
    """Slice 10 job A: the one omission re-ask regenerated the whole unit
    under a REDO_PROMPT holding only the problems and the one-fact paragraph —
    none of the first ask's rules — and came back with 424 claims (from 190),
    16 phone numbers and websites as claims, and places the first pass had
    named correctly now misnamed. A re-ask answers under exactly the rules the
    first ask set: every pinned sentence, the kind and span sentences, the
    one-fact rule — only the problems are added."""
    redo = prompts.render_redo(UNIT_TEXT, ["omission: a fact"])
    for sentence in PINNED_SENTENCES:
        assert sentence in redo, sentence
    for kind_word in PINNED_KIND_WORDS:
        assert kind_word in redo, kind_word
    assert "The span must be copied exactly from the passage below" in redo
    assert "Every claim states exactly one fact about one subject" in redo
    assert "- omission: a fact" in redo


def test_the_tie_break_makes_a_room_inside_a_place_a_sub_location():
    """Owner ruling B (2026-09-19): "the more specific place wins over its
    parent" was read as licence to write "Metropolitan Museum of Art —
    Egyptian galleries" as a place (job A's re-grouped pass made seven), each
    then held as a new place. The rule now says a room, gallery, floor or
    court inside a place is that place's sub_location, never a place — the
    specific-place rule applies only between places of their own."""
    assert "sub_location, never a place of its own" in prompts.TIE_BREAK
    assert "only between places that are places in their own right" in prompts.TIE_BREAK
    assert prompts.TIE_BREAK.startswith("The arc wins")



def test_the_claim_judge_writes_its_reason_before_its_verdict():
    """Job B (75b8f292): three P3 refusals end by arguing the claim IS
    entailed ("the entailment is actually true", "making the claim
    entailed") — the boolean came first and the reason argued afterwards.
    The schema's property order and the prompt's example shape both put
    `reason` before `entailed`, so the verdict is written after the
    reasoning (structured output follows the schema's order)."""
    import json

    from src.ingest.prompts import judge as judge_prompts

    assert list(prompts.P3_VERDICT_SCHEMA["properties"]) == ["reason", "entailed", "kind"]
    assert prompts.P3_VERDICT_SCHEMA["required"] == ["reason", "entailed", "kind"]
    shape = json.loads(judge_prompts._VERDICT_SHAPE)
    assert list(shape) == ["reason", "entailed", "kind"]
    assert judge_prompts._VERDICT_SHAPE in prompts.JUDGE_CLAIM_PROMPT


def test_the_merge_prompt_separates_an_update_over_time_from_a_disagreement():
    """A newer book replaces an older fact only for a value that changes over time;
    two books that disagree about a fixed fact, or name a style or look differently,
    never make the newer one win."""
    rules = prompts.MERGE_PROMPT
    assert '"updated"' in rules and '"conflict"' in rules
    assert "changes over time" in rules
    assert "beaux-arts" in rules  # two names for one style are two descriptions
    assert "never \"updated\" or \"conflict\"" in rules


def test_the_merge_prompt_names_a_claim_that_repeats_part_of_another():
    """A new claim that states an existing claim's fact and adds more is "partly": it
    keeps its own story, told without the part already told."""
    rules = prompts.MERGE_PROMPT
    assert '"partly" when an existing claim states part of what the new claim states' in rules
    assert (
        '"Gustave Eiffel\'s company built the tower, completing it in 1889." is "partly"'
        in rules
    )


def test_the_merge_prompt_defines_covered_with_an_example_from_another_city():
    """Owner ruling 2026-09-21: `covered` — no single claim states everything
    but two or more TOGETHER do, same values — named by every handle joined
    with "+", never for shared words, never over a differing value (that is
    `conflict`), no values quoted. The worked example is Eiffel, never the
    Guggenheim, so calibration cannot score a copy of it."""
    rules = prompts.MERGE_PROMPT
    assert '"covered" when no single claim states everything' in rules
    assert "TOGETHER state everything the new claim states, with the same values" in rules
    assert 'joined by "+"' in rules
    assert '"conflict" or "updated" with that claim, never' in rules
    assert (
        '"The wrought-iron Eiffel Tower was completed in 1889." is "covered"' in rules
    )
    assert "Guggenheim" not in rules
    assert "covered" in prompts.P6_MERGE_SCHEMA["properties"]["claims"]["items"][
        "properties"]["verdict"]["enum"]


def test_p1_keeps_the_passages_own_judgments_in_the_claim():
    """Owner ruling (2026-09-24, option a): a judgment the passage makes about
    what a claim describes — its importance, size, quality or reputation —
    goes INTO that claim, with the fact it qualifies. Measured before this
    rule: 29 of job B's 164 kept claims dropped one ("beloved",
    "masterpiece", "transporting") and the narrator reads claim text only.
    The rule forbids inventing a judgment the passage does not make, and its
    examples are none of the words the measurement found lost, so a later
    measurement on those claims cannot be passed by copying the examples.
    The first ask, the re-ask and the omission re-ask all carry it."""
    import re

    lost_words = {
        "terrific", "small", "mesmerizing", "famed", "dazzling", "whiz", "bang",
        "beloved", "fascinating", "overdue", "rare", "stunning", "preserved",
        "brilliantly", "colorful", "sentimental", "rippingly", "fun", "architectural",
        "majestic", "truer", "master", "masters", "absorbing", "excellent", "swift",
        "effective", "transporting", "insipid", "delirious", "masterpiece", "towering",
        "handsome", "exquisite", "nifty", "painstakingly", "intriguing", "prized",
    }
    for rendered in (
        prompts.DECOMPOSE_PROMPT,
        prompts.render_redo("P.", ["x"]),
        prompts.render_supplement("P.", ["an existing claim"], ["a fact"]),
    ):
        assert "Keep the passage's own judgments" in rendered
        for category in ("importance", "size", "quality", "reputation"):
            assert category in rendered
        assert "never add a judgment the passage does not make" in rendered
        assert "in your own wording, under the eight-word rule" in rendered
        rule = rendered[rendered.index("Keep the passage's own judgments"):]
        rule = rule[: rule.index("\n\n")]
        leaked = set(re.findall(r"[a-z]+", rule.lower())) & lost_words
        assert not leaked, f"the rule's examples name measured words: {sorted(leaked)}"


def test_the_merge_judge_lists_judgments_and_decides_on_the_facts():
    """Owner ruling 2026-09-24: a judgment of importance, size, quality or
    reputation is part of what a claim states. Job B folded Frommer's "a
    seminal work by El Greco" into "displays works by El Greco", and a prompt
    rule ("a claim that adds one is new") failed live (b4a741d: "iconic"
    folded `same`, the word dropped). ADR-0003: the judge decides on the facts
    alone and LISTS every judgment, verbatim, in `judgments`; code keeps it.
    The worked example stays in Paris, and no measured word, no El Greco and
    no seminal appear in the rules, so calibration cannot score a copy.
    Mutants: the facts-alone clause removed, the `judgments` field
    description removed, the Eiffel example turned back to "new"."""
    import re

    measured = {"seminal", "huge", "beloved", "masterpiece", "transporting", "exquisite",
                "famed", "stunning", "delirious", "insipid", "terrific", "excellent",
                "iconic", "acclaimed"}
    for rendered in (prompts.MERGE_PROMPT, prompts.MERGE_REDO_PROMPT):
        assert "with the same values, its judgments set aside - even when" in rendered
        assert "with the same values, its judgments set aside: name every one" in rendered
        assert (
            'A measured or ranked size ("the tallest", "400 feet", "the largest in the city") '
            "is a fact, never a judgment: it can conflict." in rendered
        )
        assert (
            '"judgments" lists, word for word as the new claim says them, the new claim\'s '
            "judgments of importance, size, quality or reputation, and is empty when it "
            "makes none" in rendered
        )
        assert "decide every verdict on the facts alone" in rendered
        assert 'list every judgment in "judgments" - the merge keeps it' in rendered
        assert (
            '"The celebrated Eiffel Tower was completed in 1889." is "same" with '
            'judgments ["celebrated"]' in rendered
        )
        assert 'adds one is "new"' not in rendered
        assert '"judgments": []' in rendered  # the shape
        assert "El Greco" not in rendered
        words = set(re.findall(r"[a-z]+", rendered.lower()))
        assert not words & measured, sorted(words & measured)


def test_the_restate_never_credits_a_judgment_to_the_book():
    """P1 keep-judgments run (2026-09-24): all three book attributions came
    from the refuse-and-redo loop. P3 refused c199's "is regarded as a
    masterpiece" (a reputation the passage does not report) and c124's
    paraphrased judgment ("rousing" for "rippingly"), and the restate credited
    the book's author or writer instead. The restate now forbids crediting the
    book or claiming a reputation, and asks for the judgment stated about the
    thing itself in the passage's own word — something P3 can accept, rather
    than a plain restate it refuses again and drops."""
    rendered = prompts.render_restate("C.", "S.", "only the author describes it", "P.")
    assert "Never credit the claim to the book, its author or its writer" in rendered
    assert "state the passage's judgment about the thing itself" in rendered
    assert "in the passage's own word for it" in rendered
    assert 'never as a reputation the passage does not report ("is regarded as")' in rendered


def test_the_narrator_says_no_street_address_unless_the_story_is_about_it():
    """OWNER RULING 2026-09-30: "it's weird when we add addresses into story telling …
    unless the story itself is about the address", e.g. Baker Street for a Sherlock
    Holmes beat in London. Job-B replay r2 voiced a street address in 6 of its story
    beats ("This is 1000 Fifth Avenue, at East 82nd Street"). The rule is carried by
    every P4 ask (first, redo, revise); "drop nothing a claim says" names it as the one
    exception. A prompt rule, not a refusing gate: a refused narration is left out after
    one re-ask, and losing a story is worse than hearing an address. The worked example
    stays in London, so no New York address sits in the rule. Mutant: the rule removed."""
    claims = ["The museum stands at 1071 Fifth Ave.", "The museum opened in 1959."]
    for rendered in (
        prompts.render_narrate("Guggenheim Museum", "T", claims),
        prompts.render_narrate_redo("Guggenheim Museum", "T", claims, "x", ["framing: 'x'"]),
        prompts.render_narrate_revise("Guggenheim Museum", "T", claims, "A.", [("A.", "no")]),
    ):
        assert "drop nothing a claim says except a street address" in rendered
        assert "Never say a street address" in rendered
        assert "221B Baker Street" in rendered and "Sherlock Holmes" in rendered
        assert "A claim that says only where the place stands may go untold" in rendered
        assert "Fifth Ave" not in rendered.split("Claims:")[0]


def test_a_conflict_is_two_values_for_the_same_thing():
    """Job-B replays r1-r3 (2026-09-30): 19 `conflict` answers over 9 distinct claims, and
    three were about DIFFERENT things — another category ("the largest museum in the city"
    vs "the largest single-site attraction"), another place (a temporary home vs the
    house), a narrower location ("Gallery 760" inside "the American Collection"). A
    conflict on a present-tense fact SUPERSEDES the older claim, so each lost a true fact
    from the narration. The rule: conflict = two values for the SAME thing about the same
    subject, so an updated count still conflicts (the judge noted 2026-09-30 that more
    than 3 million implies more than 2 million, so "both can be true" would have made
    that update "new"); a different thing is "new". The worked examples stay in Paris.
    Mutant: the rule removed."""
    for rendered in (prompts.MERGE_PROMPT, prompts.MERGE_REDO_PROMPT):
        assert "two values for the same thing about the same subject" in rendered
        assert (
            "a different thing - another category, another place or another time, or a "
            "broader or narrower location - are no conflict" in rendered
        )
        assert '"The Louvre is the most visited museum in Paris."' in rendered
        assert '"The Louvre is the largest museum in Paris."' in rendered
        assert (
            '"The Louvre holds 615,000 objects." gives two values for a count, which changes '
            'over time: "updated"' in rendered
        )
        for nyc in ("Met", "Frick", "Gallery 760", "Fifth Ave"):
            assert nyc not in rendered.split("Answer as JSON")[0], nyc


def test_a_judgment_several_claims_share_is_said_once_over_them():
    """Job-B replays r2-r3 (2026-10-01): the Frick's "Three Vermeers" beat said "a seminal
    work" four times in a row — "a seminal work by Bellini. There is a seminal work by
    Hans Holbein here as well…" — because the rule put each judgment "in the sentence that
    tells that claim". Every word sourced, no longer a person talking. The rule now lets
    one word cover every claim that carries it. Mutant: the sentence removed."""
    claims = ["The collection includes a seminal work by Bellini. (Also called: seminal)"]
    for rendered in (
        prompts.render_narrate("P", "T", claims),
        prompts.render_narrate_redo("P", "T", claims, "x", ["framing: 'x'"]),
        prompts.render_narrate_revise("P", "T", claims, "A.", [("A.", "no")]),
    ):
        assert (
            "When several claims carry the same word, say it once over all of them" in rendered
        )
        assert "never claim by claim" in rendered


def test_a_lift_redo_keeps_the_names_and_judgment_words_and_rewords_around_them():
    """Job-B replay r3 (2026-10-01): most lift refusals quote a claim's own wording, which
    is the book's ("El Greco's brooding landscape of Toledo"); the redo reworded it AND
    the judgment ("dark and heavy in its mood"), and P5 refused that, holding the story.
    The redo now says how to fix a lift. Mutant: the sentence removed."""
    redo = prompts.render_narrate_redo("P", "T", ["c"], "x", ["lift: 'abc' copied verbatim"])
    assert (
        "A lift problem means a claim's own wording is the book's: say that fact in other "
        "words, keeping every name and every judgment word as they are" in redo
    )


def test_the_sentence_judge_is_told_where_the_narration_is_told():
    """Job-B replay r3: P5 refused "Here the museum has presented…" and "The museum has a
    book-and-gift shop…" for not naming which museum — the judge was never told the place,
    so "here" was unresolvable — and the second held a beat. The place now reaches the
    judge with what stands for it: "here", "this place", and "the <kind>" only when the
    place's name ends in a kind of place. Never "it" (an "it" may be a painting) and never
    "the museum" at a mansion (the judge, 2026-10-01: a safety gate must not be loosened
    past the defect). Mutants: the place line dropped; "the museum" offered everywhere."""
    judge = prompts.render_judge_sentence(
        "The museum has a shop.", ["The Folk Art Museum has a shop."],
        place="American Folk Art Museum",
    )
    assert (
        'The narration is told at American Folk Art Museum: "here", "this place" and '
        '"the museum" name American Folk Art Museum' in judge
    )
    assert "{place" not in judge
    mansion = prompts.render_judge_sentence("S.", ["c"], place="Gracie Mansion")
    assert '"the mansion" name Gracie Mansion' in mansion and '"the museum"' not in mansion
    area = prompts.render_judge_sentence("S.", ["c"], place="Upper East Side")
    assert '"here" and "this place" name Upper East Side' in area
    for rendered in (judge, mansion, area):
        assert '"it"' not in rendered
    # No place given (the old call): no place line, nothing left unsubstituted.
    bare = prompts.render_judge_sentence("S.", ["c"])
    assert "The narration is told at" not in bare and "{place" not in bare


def test_the_sentence_judge_reads_the_whole_narration_and_judges_one_sentence():
    """The judge reads a sentence beside the rest of its narration, so a word like "its"
    or "that collection" points where the narration says; it still judges that one
    sentence. Without a narration (the old call) there is no context block."""
    narration = (
        "In 1939 Rebay ran a temporary museum on 54th Street. Its walls were grey velour."
    )
    judge = prompts.render_judge_sentence(
        "Its walls were grey velour.", ["c"], narration=narration
    )
    assert "The whole narration, for context only" in judge
    assert narration in judge
    assert judge.index(narration) < judge.index("Sentence:\nIts walls were grey velour.")
    bare = prompts.render_judge_sentence("S.", ["c"])
    assert "for context only" not in bare and "{narration" not in bare


def test_the_sentence_judge_refuses_a_changed_event_and_a_garbled_line():
    """"Founded in 1870" is not "the doors opened in 1870", and a garbled sentence is
    no story, whatever its facts."""
    rule = prompts.JUDGE_SENTENCE_PROMPT
    assert '"founded" into "opened"' in rule
    assert "garbled or does not read as plain English is not entailed" in rule


def test_the_narrator_never_tells_a_temporary_state_as_current():
    """A closure, a renovation, a temporary move or a temporary show may be over by the
    time a listener stands there, so the narrator tells it in the past, with its year
    when a claim gives one, never as what is there now."""
    for rendered in (
        prompts.NARRATE_PROMPT, prompts.NARRATE_REDO_PROMPT, prompts.NARRATE_REVISE_PROMPT
    ):
        assert (
            "A closure, a renovation, a temporary move or a temporary show is never told as "
            "current" in rendered
        )
        assert "with its year when a claim gives one" in rendered


def test_a_restate_keeps_the_passages_own_words():
    """Job-B claim drops, reviewed 2026-10-01 by two blind models (13 of 28 refusals agreed
    too strict, 0 agreed right): every dropped claim was a RESTATE, and the restate
    prompt's "in your own wording" bred synonym swaps — "a famed dollhouse" became "a
    dollhouse noted for its fame", "the 18th century" became "the 1700s". The restate now
    keeps the passage's own words for what the claim states and rewords only around them.
    A judge-side paraphrase rule was measured the same day (A/B, 11 restated drops x 3
    samples, $2.30) and REVERTED: no gain (32/33 vs 31/33) — the judge passes these
    claims ~97% of the time either way. Mutant: the sentence removed."""
    assert (
        "keep the passage's own word for every name, number, date and judgment" in (
            prompts.RESTATE_PROMPT
        )
    )
    # The judge's rule is unchanged from 2026-09-13.
    assert "A synonym or a restatement" not in prompts.render_judge_claim("c", "s", "p")


def test_p1_writes_claims_only_for_tour_material():
    """Extractor tightening (Docs/ingestion/2026-11-23-extractor-tightening-scope.md):
    on the Moon pilot 35% of P1's claims were guidebook listings and visitor
    logistics no tour can narrate (owner rulings D1/D2). P1 now writes claims
    only for tour material — keeping the life of public spaces, a venue's dated
    story and food culture (D3) — and prefers a fact's story to an inventory.
    Every P1 ask carries the rule: the first ask, the re-ask and the omission
    supplement, because a re-ask without it brought listings straight back."""
    asks = (
        prompts.DECOMPOSE_PROMPT,
        prompts.render_redo("P.", ["x"]),
        prompts.render_supplement("P.", ["A claim."], ["A fact."]),
    )
    for rendered in asks:
        assert "Write claims only for what a narrated walking tour" in rendered
        assert "the life of its public spaces" in rendered
        assert "Always keep a date, a number or a scale" in rendered
        assert "Write NO claim for visitor logistics" in rendered
        assert "covers commercial businesses only" in rendered
        assert "when it opened, who founded it, what it replaced" in rendered
        assert "What a dish, a food or a custom is" in rendered
        assert "Prefer the story behind a fact to an inventory of it" in rendered


def test_the_omission_check_ignores_what_p1_was_told_to_leave_out():
    """P3's omission check re-asks P1 for every fact no claim carries. If it
    did not share P1's tour-material rule it would report each skipped listing
    and price as omitted and ask for it again — undoing the tightening at extra
    cost. It quotes the same sentences, verbatim, from one constant."""
    from src.ingest.prompts.decompose import _NO_INVENTORY, _NOT_TOUR_MATERIAL

    assert _NOT_TOUR_MATERIAL in prompts.OMISSIONS_PROMPT
    assert _NO_INVENTORY in prompts.OMISSIONS_PROMPT
    assert _NOT_TOUR_MATERIAL in prompts.DECOMPOSE_PROMPT
    assert "addresses" in prompts.OMISSIONS_PROMPT
