"""Label/value input accepts the same scalar fact names as structured JSON."""

from pathlib import Path

import pytest

from proposal_ai_agent.application.brief_input import process_brief_with_supplement
from proposal_ai_agent.project_facts import Phase2DError, load_project_input


def test_plain_text_accepts_projectfacts_field_names(tmp_path: Path) -> None:
    source = tmp_path / "facts.txt"
    source.write_text(
        "project_name: Cedar Workshop\npurpose: technician training\nmodules: Training; Inspection\n",
        encoding="utf-8",
    )
    facts, input_hash, adapted = load_project_input(source)
    assert len(input_hash) == 64
    assert adapted is None
    assert facts.project_name == "Cedar Workshop"
    assert facts.purpose == "technician training"
    assert facts.modules == ("Training", "Inspection")


def test_plain_text_still_rejects_unknown_labels(tmp_path: Path) -> None:
    source = tmp_path / "facts.txt"
    source.write_text("not_a_fact: invented\n", encoding="utf-8")
    with pytest.raises(Phase2DError) as captured:
        load_project_input(source)
    assert captured.value.code == "UNSUPPORTED_PROJECT_FACT"


def test_prose_does_not_invent_modules_or_power() -> None:
    facts, mode, note, _combined = process_brief_with_supplement(
        project_brief=(
            "A fictional surveillance platform contains six modules, uses specified "
            "sensors, consumes a defined power budget and requires software and "
            "hardware integration."
        )
    )
    assert mode == "FREEFORM_BRIEF_ONLY"
    assert facts == {}
    assert note and "will not invent" in note


def test_mixed_prose_keeps_only_explicit_labels_with_spans() -> None:
    brief = "project_name: Cedar Workshop\nThe platform needs unspecified sensors.\n"
    facts, mode, note, _combined = process_brief_with_supplement(project_brief=brief)
    assert mode == "LABEL_VALUE_TEXT"
    assert facts["project_name"] == "Cedar Workshop"
    assert facts.get("modules") in (None, [])
    start, end = facts["provenance"]["project_name"].split(":", 1)[1].split("-")
    assert brief[int(start) : int(end)] == "Cedar Workshop"
    assert note and "Unlabeled prose" in note


def test_contradictory_labels_stay_missing() -> None:
    facts, mode, note, _combined = process_brief_with_supplement(
        project_brief="purpose: training\npurpose: operations\n"
    )
    assert mode == "FREEFORM_BRIEF_ONLY"
    assert facts == {}
    assert note and "purpose" in note


def test_plain_text_rejects_nested_object_field_names(tmp_path: Path) -> None:
    source = tmp_path / "facts.txt"
    source.write_text("module_facts: not-a-structure\n", encoding="utf-8")
    with pytest.raises(Phase2DError) as captured:
        load_project_input(source)
    assert captured.value.code == "UNSUPPORTED_PROJECT_FACT"
