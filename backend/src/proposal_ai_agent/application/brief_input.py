"""Convert BriefInput into ProjectFacts-compatible dicts without fabricating facts."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from proposal_ai_agent.project_facts import (
    Phase2DError,
    ProjectFacts,
    _plain_fact_key,
    _plain_fact_value,
    load_project_input,
)
from proposal_ai_agent.user_input import normalize_human_project_brief

from .contracts import BriefInput

InputMode = Literal[
    "STRUCTURED_FACTS",
    "PROJECT_BRIEF_V1",
    "LABEL_VALUE_TEXT",
    "FREEFORM_BRIEF_ONLY",
    "FREEFORM_EXTRACTED",
    "MERGED_INPUT",
]


def _prepare_pru_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Mirror CLI PRU adapter: join survey representatives when present."""

    prepared = dict(facts)
    survey = prepared.get("survey_facts")
    if isinstance(survey, dict):
        reps = survey.get("user_representatives")
        if isinstance(reps, list) and reps and all(
            isinstance(item, str) and item.strip() for item in reps
        ):
            survey = dict(survey)
            survey["user_representatives"] = "; ".join(
                item.strip() for item in reps
            )
            prepared["survey_facts"] = survey
    return prepared


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Merge overlay onto base. Nested dicts merge; other values replace."""

    merged = dict(base)
    for key, value in overlay.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def process_brief_input(brief: BriefInput, *, exclude_unset: bool = False) -> tuple[dict[str, Any], InputMode, str | None]:
    """Return (prepared_facts, input_mode, advisory_note).

    Free-form prose that is not JSON / label-value / brief-v1 yields empty
    facts. Missing facts stay missing.
    """

    if brief.structured_facts is not None:
        facts = ProjectFacts.model_validate(brief.structured_facts).model_dump(mode="json", exclude_unset=exclude_unset)
        return _prepare_pru_facts(facts), "STRUCTURED_FACTS", None

    text = brief.project_brief or ""
    if not text.strip():
        return {}, "FREEFORM_BRIEF_ONLY", "No project brief or structured facts were provided."

    if text.lstrip().startswith("{") or text.lstrip().startswith("["):
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as error:
            raise Phase2DError(
                "INVALID_PROJECT_FACTS",
                "project brief looks like JSON but could not be parsed",
                details={"reason": str(error)[:240]},
            ) from error
        if not isinstance(raw, dict):
            raise Phase2DError(
                "INVALID_PROJECT_FACTS",
                "JSON project input must be an object",
            )
        if raw.get("input_format") == "BDIL_PROJECT_BRIEF_V1":
            adapted = normalize_human_project_brief(raw)
            facts = ProjectFacts.model_validate(adapted.project_facts).model_dump(
                mode="json", exclude_unset=exclude_unset
            )
            return _prepare_pru_facts(facts), "PROJECT_BRIEF_V1", None
        facts = ProjectFacts.model_validate(raw).model_dump(mode="json", exclude_unset=exclude_unset)
        return _prepare_pru_facts(facts), "STRUCTURED_FACTS", None

    extracted, provenance, unmapped, contradictions = _explicit_labeled_facts(text)
    if contradictions:
        note = (
            "Contradictory labels were left missing: "
            + ", ".join(sorted(set(contradictions)))
            + ". The application did not choose one of the conflicting values."
        )
        if not extracted:
            return {}, "FREEFORM_BRIEF_ONLY", note
        extracted["provenance"] = provenance
        facts = ProjectFacts.model_validate(extracted).model_dump(
            mode="json", exclude_unset=exclude_unset
        )
        return (
            _prepare_pru_facts(facts),
            "LABEL_VALUE_TEXT",
            "Only non-conflicting explicit Label: value lines were accepted. " + note,
        )

    # Label: value plain text â€” reuse existing loader via a temporary .txt file.
    if any(
        line.strip() and ":" in line
        for line in text.splitlines()
    ) and all(
        (not line.strip()) or (":" in line and not re.search(r"[.!?]\s+\w|\b(?:is|are|has|requires|requests|uses|targets|lists)\b", line.split(":", 1)[0], re.I))
        for line in text.splitlines()
    ):
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".txt", delete=False
        ) as handle:
            handle.write(text)
            temp_path = Path(handle.name)
        try:
            loaded, _, _ = load_project_input(temp_path)
            facts = loaded.model_dump(mode="json", exclude_unset=exclude_unset)
            return _prepare_pru_facts(facts), "LABEL_VALUE_TEXT", None
        finally:
            temp_path.unlink(missing_ok=True)

    extracted, provenance, unmapped, contradictions = _explicit_labeled_facts(text)
    if extracted:
        extracted["provenance"] = provenance
        try:
            facts = ProjectFacts.model_validate(extracted).model_dump(
                mode="json", exclude_unset=exclude_unset
            )
        except Exception as error:
            raise Phase2DError(
                "INVALID_PROJECT_FACTS",
                "project facts validation failed",
                details={"reason": str(error)[:240]},
            ) from error
        note = None
        if unmapped or contradictions:
            note = (
                "Only explicit Label: value lines were accepted. "
                "Unlabeled prose was not converted into facts."
            )
            if contradictions:
                note += " Contradictory labels were left missing: " + ", ".join(
                    sorted(set(contradictions))
                ) + "."
        return _prepare_pru_facts(facts), "LABEL_VALUE_TEXT", note

    from .prose_intake import extract_prose
    prose, prose_conflicts = extract_prose(text)
    if prose:
        facts = ProjectFacts.model_validate(prose).model_dump(mode="json", exclude_unset=exclude_unset)
        note = "Only explicit prose relations were extracted with source spans; all other details remain unresolved."
        if prose_conflicts:
            note += " Conflicting statements were left missing: " + ", ".join(prose_conflicts)
        return _prepare_pru_facts(facts), "FREEFORM_EXTRACTED", note

    note = (
        "Free-form project brief stored as context only. "
        "Required structured information is still missing and is listed in preflight. "
        "The application will not invent it."
    )
    if contradictions:
        note += " Contradictory labels were left missing: " + ", ".join(
            sorted(set(contradictions))
        ) + "."
    return {}, "FREEFORM_BRIEF_ONLY", note


def _explicit_labeled_facts(
    text: str,
) -> tuple[dict[str, Any], dict[str, str], list[str], list[str]]:
    """Keep Label: value lines that name real fact fields. Leave other prose out.

    A repeated label with a different value is a contradiction and is omitted.
    Offsets refer to the original brief so the value can be checked against it.
    """

    raw: dict[str, Any] = {}
    provenance: dict[str, str] = {}
    seen: dict[str, Any] = {}
    unmapped: list[str] = []
    contradictions: list[str] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        start = offset
        offset += len(line)
        stripped = body.strip()
        if not stripped:
            continue
        if ":" not in stripped:
            unmapped.append(stripped[:240])
            continue
        label, value = stripped.split(":", 1)
        key = _plain_fact_key(label)
        parsed = _plain_fact_value(key, value.strip()) if key is not None else None
        if key is None or parsed in ("", ()):
            unmapped.append(stripped[:240])
            continue
        if key in contradictions:
            continue
        if key in seen and seen[key] != parsed:
            contradictions.append(key)
            raw.pop(key, None)
            provenance.pop(key, None)
            continue
        seen[key] = parsed
        raw[key] = parsed
        value_at = text.find(value.strip(), start)
        value_start = start if value_at < 0 else value_at
        provenance[key] = f"USER_SUPPLIED:{value_start}-{value_start + len(value.strip())}"
    return raw, provenance, unmapped, contradictions


def combine_briefs(project_brief: str, supplemental_brief: str) -> str:
    base = (project_brief or "").strip()
    extra = (supplemental_brief or "").strip()
    if not extra:
        return base
    if not base:
        return extra
    return f"{base}\n\n--- supplemental ---\n\n{extra}"


def process_brief_with_supplement(
    *,
    project_brief: str,
    supplemental_brief: str = "",
    structured_facts: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], InputMode, str | None, str]:
    """Process primary brief and optional supplemental correction text.

    Supplemental facts are merged onto the primary facts when both parse into
    ProjectFacts-compatible structures. Free-form supplemental text that does
    not parse never invents facts.
    """

    combined = combine_briefs(project_brief, supplemental_brief)
    primary = BriefInput(project_brief=project_brief or "", structured_facts=structured_facts)
    primary_facts, primary_mode, primary_note = process_brief_input(primary)

    extra = (supplemental_brief or "").strip()
    if not extra:
        return primary_facts, primary_mode, primary_note, combined

    supplement_facts, supplement_mode, supplement_note = process_brief_input(
        BriefInput(project_brief=extra), exclude_unset=True
    )
    notes = [note for note in (primary_note, supplement_note) if note]
    if not supplement_facts:
        notes.append(
            "Supplemental text did not add verified ProjectFacts "
            f"(mode={supplement_mode}). Missing information remains missing."
        )
        return primary_facts, primary_mode, " ".join(notes) if notes else None, combined

    merged = _deep_merge(primary_facts, supplement_facts)
    # Re-validate merged payload against ProjectFacts so invalid overlays fail loudly.
    validated = ProjectFacts.model_validate(merged).model_dump(mode="json")
    return _prepare_pru_facts(validated), "MERGED_INPUT", " ".join(notes) if notes else None, combined
