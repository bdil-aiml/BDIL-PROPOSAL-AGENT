"""Soft authoring-quality diagnostics (warnings only; no hard fail).

Grounding validators remain authoritative. These heuristics surface inventory,
formulaic register, and shallow-paragraph patterns for review manifests.
"""

from __future__ import annotations

import re
from typing import Any

from .models import FrozenModel, SlotContract

_FORMULAIC = (
    "in addition",
    "furthermore",
    "moreover",
    "comprise",
    "encompasses",
    "consists of",
    "as well as",
    "it is important to note",
)
_PROGRAMME_MARKERS = (
    "tactical uav",
    "all-weather",
    "vertical take",
)


class QualityDiagnostic(FrozenModel):
    code: str
    severity: str = "WARNING"
    detail: str


class QualityDiagnosticReport(FrozenModel):
    warnings: tuple[QualityDiagnostic, ...] = ()
    inventory_comma_runs: int = 0
    formulaic_marker_hits: int = 0
    programme_marker_hits: int = 0
    word_count: int = 0
    paragraph_count: int = 0


def assess_narrative_quality(
    *,
    slot: SlotContract,
    narrative: str,
    target_words: int | None = None,
) -> QualityDiagnosticReport:
    text = (narrative or "").strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    words = text.split()
    folded = text.casefold()
    comma_runs = re.findall(r"(?:[^.\n]*,){3,}[^.\n]*", text)
    formulaic = sum(1 for marker in _FORMULAIC if marker in folded)
    programme = sum(1 for marker in _PROGRAMME_MARKERS if marker in folded)
    warnings: list[QualityDiagnostic] = []

    if comma_runs:
        warnings.append(
            QualityDiagnostic(
                code="INVENTORY_STYLE_PROSE",
                detail=f"{len(comma_runs)} long comma-enumeration run(s) detected",
            )
        )
    if formulaic >= 2:
        warnings.append(
            QualityDiagnostic(
                code="FORMULAIC_REGISTER",
                detail=f"{formulaic} formulaic connector/register marker(s)",
            )
        )
    if programme >= 2 and "milestone" in (slot.semantic_role or ""):
        warnings.append(
            QualityDiagnostic(
                code="CROSS_SECTION_REPETITION",
                detail="programme-identity markers repeated in a narrow milestone slot",
            )
        )
    if paragraphs and slot.paragraphs.preferred >= 2:
        short = sum(1 for p in paragraphs if len(p.split()) < 25)
        if short >= 2:
            warnings.append(
                QualityDiagnostic(
                    code="SHALLOW_PARAGRAPHS",
                    detail=f"{short} paragraph(s) under 25 words",
                )
            )
    if (words and words[-1].endswith(":")) or text.lstrip().startswith(("- ", "* ", "1. ")):
        warnings.append(
            QualityDiagnostic(
                code="LIST_OR_BULLET_MISUSE",
                detail="narrative appears to open as a list/bullet form",
            )
        )
    from .length_flexibility import preferred_depth_warning, resolve_narrative_length

    bounds = resolve_narrative_length(
        content_type=slot.content_type.value,
        min_words=slot.length.min_words,
        preferred_words=slot.length.preferred_words,
        max_words=slot.length.max_words,
        target_words=target_words,
    )
    preferred = (
        bounds.target_words
        if bounds.target_words is not None
        else slot.length.preferred_words
    )
    if preferred and preferred_depth_warning(len(words), bounds):
        warnings.append(
            QualityDiagnostic(
                code="BELOW_PREFERRED_DEPTH",
                detail=f"{len(words)} words vs preferred {preferred}",
            )
        )

    return QualityDiagnosticReport(
        warnings=tuple(warnings),
        inventory_comma_runs=len(comma_runs),
        formulaic_marker_hits=formulaic,
        programme_marker_hits=programme,
        word_count=len(words),
        paragraph_count=len(paragraphs),
    )


def quality_report_as_dict(report: QualityDiagnosticReport) -> dict[str, Any]:
    return {
        "warnings": [item.model_dump(mode="json") for item in report.warnings],
        "inventory_comma_runs": report.inventory_comma_runs,
        "formulaic_marker_hits": report.formulaic_marker_hits,
        "programme_marker_hits": report.programme_marker_hits,
        "word_count": report.word_count,
        "paragraph_count": report.paragraph_count,
    }


__all__ = [
    "QualityDiagnostic",
    "QualityDiagnosticReport",
    "assess_narrative_quality",
    "quality_report_as_dict",
]
