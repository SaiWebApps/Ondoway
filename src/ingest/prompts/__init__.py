"""Prompt templates and structured-output schemas for the ingest LLM phases.

This package holds the prompt copy the LLM-facing phases (`decompose`,
`group`) send to the model, plus each phase's structured-output schema.
The facade re-exports every phase submodule's public names so callers write
`import src.ingest.prompts as prompts` and reach `prompts.DECOMPOSE_PROMPT`,
`prompts.render_decompose`, etc. without knowing which submodule owns them.

"""

from __future__ import annotations

from src.ingest.prompts.decompose import (
    DECOMPOSE_PROMPT,
    P1_RESPONSE_SCHEMA,
    REDO_PROMPT,
    render_decompose,
    render_redo,
    render_supplement,
)
from src.ingest.prompts.group import (
    GROUP_AMBIGUITY_CLASSES,
    GROUP_PROMPT_TEMPLATE,
    GROUP_REDO_TEMPLATE,
    P2_RESPONSE_SCHEMA,
    TIE_BREAK,
    TieBreakMissing,
    render_group,
    render_group_redo,
)
from src.ingest.prompts.judge import (
    JUDGE_CLAIM_PROMPT,
    OMISSIONS_PROMPT,
    P3_OMISSIONS_SCHEMA,
    P3_RESTATE_SCHEMA,
    P3_VERDICT_SCHEMA,
    RESTATE_PROMPT,
    render_judge_claim,
    render_omissions,
    render_restate,
)
from src.ingest.prompts.match import (
    MATCH_PROMPT,
    MATCH_REDO_PROMPT,
    MATCH_SCHEMA,
    RELATIONS,
    render_match,
    render_match_redo,
)
from src.ingest.prompts.narrate import (
    CHECK_STORY_PROMPT,
    CORRECTED_WORDS,
    DISPUTED_KEEP,
    DISPUTED_TELLING,
    FLAG_KINDS,
    LABEL_MARKS,
    NARRATE_PROMPT,
    NARRATE_REDO_PROMPT,
    NARRATE_REVISE_PROMPT,
    P4_NARRATION_SCHEMA,
    P5_FLAGS_SCHEMA,
    REWORD_PROMPT,
    REWORD_SCHEMA,
    SOURCE_TALK,
    render_check_story,
    render_narrate,
    render_narrate_redo,
    render_narrate_revise,
    render_reword,
)
from src.ingest.prompts.still_true import (
    LOOK_UP_LABELS,
    LOOK_UP_PROMPT,
    render_look_up,
)

__all__ = [
    "CHECK_STORY_PROMPT",
    "CORRECTED_WORDS",
    "DECOMPOSE_PROMPT",
    "DISPUTED_KEEP",
    "DISPUTED_TELLING",
    "FLAG_KINDS",
    "GROUP_AMBIGUITY_CLASSES",
    "GROUP_PROMPT_TEMPLATE",
    "GROUP_REDO_TEMPLATE",
    "JUDGE_CLAIM_PROMPT",
    "LABEL_MARKS",
    "LOOK_UP_LABELS",
    "LOOK_UP_PROMPT",
    "MATCH_PROMPT",
    "MATCH_REDO_PROMPT",
    "MATCH_SCHEMA",
    "NARRATE_PROMPT",
    "NARRATE_REDO_PROMPT",
    "NARRATE_REVISE_PROMPT",
    "OMISSIONS_PROMPT",
    "P1_RESPONSE_SCHEMA",
    "P2_RESPONSE_SCHEMA",
    "P3_OMISSIONS_SCHEMA",
    "P3_RESTATE_SCHEMA",
    "P3_VERDICT_SCHEMA",
    "P4_NARRATION_SCHEMA",
    "P5_FLAGS_SCHEMA",
    "REDO_PROMPT",
    "RELATIONS",
    "RESTATE_PROMPT",
    "REWORD_PROMPT",
    "REWORD_SCHEMA",
    "SOURCE_TALK",
    "TIE_BREAK",
    "TieBreakMissing",
    "render_check_story",
    "render_decompose",
    "render_group",
    "render_group_redo",
    "render_judge_claim",
    "render_look_up",
    "render_match",
    "render_match_redo",
    "render_narrate",
    "render_narrate_redo",
    "render_narrate_revise",
    "render_omissions",
    "render_redo",
    "render_restate",
    "render_reword",
    "render_supplement",
]
