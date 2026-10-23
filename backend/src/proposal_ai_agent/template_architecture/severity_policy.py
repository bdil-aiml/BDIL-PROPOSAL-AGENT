"""Universal validator-finding disposition policy (Phase 1).

Maps existing finding codes to ``PASS | REVIEW | HARD_FAIL`` without changing
detection logic or wiring into the generation runtime.

Severity is template-agnostic. Unknown / unmapped findings fail closed as
``HARD_FAIL`` so they cannot silently become ``PASS``.
"""

from __future__ import annotations

from enum import Enum
from typing import Iterable, Mapping, Sequence

from .models import FrozenModel


POLICY_ID = "universal_severity_policy_v1"
POLICY_VERSION = "2"


class FindingDisposition(str, Enum):
    PASS = "PASS"
    REVIEW = "REVIEW"
    HARD_FAIL = "HARD_FAIL"


# Exact base codes (text before the first ":") that always hard-fail.
_HARD_FAIL_BASES = frozenset({
    "MALFORMED_PROVIDER_RESPONSE",
    "MALFORMED_BLOCK_RESPONSE",
    "MALFORMED_STRUCTURED_RESPONSE",
    "EMPTY_OUTPUT",
    "TRUNCATED_OUTPUT",
    "PROVIDER_FAILURE",
    "PROVIDER_REFUSAL",
    "PROVIDER_UNAVAILABLE",
    "CONTENT_FILTERED",
    "CONTEXT_LIMIT",
    "AUTH_ERROR",
    "QUOTA_EXCEEDED",
    "RATE_LIMITED",
    "TIMEOUT",
    "SERVICE_UNAVAILABLE",
    "PROVIDER_INTERNAL_ERROR",
    "NON_RETRYABLE_PROVIDER_ERROR",
    "REQUEST_BUDGET_EXCEEDED",
    "PROVIDER_CIRCUIT_OPEN",
    "SINGLE_DESTINATION_OUTPUT_BUDGET_EXCEEDED",
    "MISSING_REQUIRED_FACTS",
    "FACT_VALUE_CONTROL_METADATA_LEAK",
    "UNRESOLVED_REQUIRED_PLACEHOLDER",
    "UNSUPPORTED_FACT",
    "UNSUPPORTED_QUANTITY",
    "UNSUPPORTED_DATE",
    "UNSUPPORTED_IDENTIFIER",
    "UNSUPPORTED_UNIT",
    "UNSUPPORTED_ATTRIBUTE",
    "PACKAGE_SCHEMA_UNSATISFIABLE",
    "COVERAGE_CONTRACT_UNSATISFIABLE",
    "PACKAGE_HASH_MISMATCH",
    "PLAN_HASH_MISMATCH",
    "PLAN_PACKAGE_HASH_MISMATCH",
    "BINDING_FAILURE",
    "WORD_COUNT_ABOVE_MAXIMUM",
    "DOCX_INTEGRITY_FAILURE",
    "RESUME_CONFIGURATION_MISMATCH",
    "FACTUAL_AUTHORITY_FAILURE",
    "BLOCK_ROUTING_METADATA_LEAK",
    "HISTORICAL_PACKAGE_BLOCKED",
})

# Exact base codes that always require human review (never auto-PASS).
_REVIEW_BASES = frozenset({
    "UNSUPPORTED_ASSURANCE",
    "MISSING_REQUIRED_COVERAGE",
    "WORD_COUNT_BELOW_MINIMUM",
    "PARAGRAPH_COUNT_MISMATCH",
    "PARAPHRASE_SIMILARITY",
    "INVENTORY_STYLE_PROSE",
    "FORMULAIC_REGISTER",
    "CROSS_SECTION_REPETITION",
    "SHALLOW_PARAGRAPHS",
    "LIST_OR_BULLET_MISUSE",
    "BELOW_PREFERRED_DEPTH",
})

# GROUNDING_FAILURE subtypes are dispositioned independently of the base.
_HARD_FAIL_GROUNDING_SUBTYPES = frozenset({
    "STATUS_STRENGTHENING",
})

_REVIEW_GROUNDING_SUBTYPES = frozenset({
    "UNSUPPORTED_ELABORATION",
    "UNSUPPORTED_ENTITY",
    "UNSUPPORTED_COVERAGE",
    "NON_RESPONSIVE_TO_DESTINATION_EVIDENCE",
})

# UNKNOWN_CRITICAL_VALIDATION_FAILURE subtypes.
_REVIEW_UNKNOWN_CRITICAL_SUBTYPES = frozenset({
    "DETERMINISTIC_REPETITION",
})


class FindingSeverity(FrozenModel):
    finding: str
    base: str
    subtype: str | None = None
    disposition: FindingDisposition
    mapped: bool


class SeverityDecision(FrozenModel):
    policy_id: str = POLICY_ID
    policy_version: str = POLICY_VERSION
    disposition: FindingDisposition
    findings: tuple[FindingSeverity, ...] = ()
    hard_fail_findings: tuple[str, ...] = ()
    review_findings: tuple[str, ...] = ()
    unmapped_findings: tuple[str, ...] = ()

    @property
    def blocking(self) -> bool:
        return self.disposition is FindingDisposition.HARD_FAIL

    @property
    def requires_review(self) -> bool:
        return self.disposition is FindingDisposition.REVIEW

    def as_dict(self) -> dict[str, object]:
        return {
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "disposition": self.disposition.value,
            "blocking": self.blocking,
            "requires_review": self.requires_review,
            "findings": [item.model_dump(mode="json") for item in self.findings],
            "hard_fail_findings": list(self.hard_fail_findings),
            "review_findings": list(self.review_findings),
            "unmapped_findings": list(self.unmapped_findings),
        }


def _split_finding(code: str) -> tuple[str, str | None]:
    text = (code or "").strip()
    if not text:
        return "", None
    if ":" not in text:
        return text, None
    base, rest = text.split(":", 1)
    subtype = rest.split(":", 1)[0].strip() or None
    return base.strip(), subtype


def classify_finding(code: str) -> FindingSeverity:
    """Classify one existing finding code. Unknown codes fail closed."""

    raw = (code or "").strip()
    base, subtype = _split_finding(raw)
    if not raw or not base:
        return FindingSeverity(
            finding=raw or code,
            base=base or "EMPTY_FINDING_CODE",
            subtype=subtype,
            disposition=FindingDisposition.HARD_FAIL,
            mapped=False,
        )

    if base in _HARD_FAIL_BASES:
        return FindingSeverity(
            finding=raw,
            base=base,
            subtype=subtype,
            disposition=FindingDisposition.HARD_FAIL,
            mapped=True,
        )

    if base in _REVIEW_BASES:
        return FindingSeverity(
            finding=raw,
            base=base,
            subtype=subtype,
            disposition=FindingDisposition.REVIEW,
            mapped=True,
        )

    if base == "GROUNDING_FAILURE":
        if subtype in _HARD_FAIL_GROUNDING_SUBTYPES:
            return FindingSeverity(
                finding=raw,
                base=base,
                subtype=subtype,
                disposition=FindingDisposition.HARD_FAIL,
                mapped=True,
            )
        if subtype in _REVIEW_GROUNDING_SUBTYPES:
            return FindingSeverity(
                finding=raw,
                base=base,
                subtype=subtype,
                disposition=FindingDisposition.REVIEW,
                mapped=True,
            )
        # Bare GROUNDING_FAILURE is a known critical family → HARD_FAIL.
        # Unknown subtype fails closed and is reported as unmapped.
        return FindingSeverity(
            finding=raw,
            base=base,
            subtype=subtype,
            disposition=FindingDisposition.HARD_FAIL,
            mapped=subtype is None,
        )

    if base == "UNKNOWN_CRITICAL_VALIDATION_FAILURE":
        if subtype in _REVIEW_UNKNOWN_CRITICAL_SUBTYPES:
            return FindingSeverity(
                finding=raw,
                base=base,
                subtype=subtype,
                disposition=FindingDisposition.REVIEW,
                mapped=True,
            )
        return FindingSeverity(
            finding=raw,
            base=base,
            subtype=subtype,
            disposition=FindingDisposition.HARD_FAIL,
            mapped=False,
        )

    return FindingSeverity(
        finding=raw,
        base=base,
        subtype=subtype,
        disposition=FindingDisposition.HARD_FAIL,
        mapped=False,
    )


class SeverityPolicy:
    """Generic disposition layer over validator findings. No template IDs."""

    policy_id = POLICY_ID
    policy_version = POLICY_VERSION

    def classify(self, finding: str) -> FindingSeverity:
        return classify_finding(finding)

    def evaluate(self, findings: Sequence[str] | Iterable[str] | None) -> SeverityDecision:
        items = tuple(classify_finding(code) for code in (findings or ()))
        if not items:
            return SeverityDecision(disposition=FindingDisposition.PASS)

        hard = tuple(
            item.finding for item in items
            if item.disposition is FindingDisposition.HARD_FAIL
        )
        review = tuple(
            item.finding for item in items
            if item.disposition is FindingDisposition.REVIEW
        )
        unmapped = tuple(item.finding for item in items if not item.mapped)
        # HARD_FAIL blocks; otherwise any REVIEW finding keeps REVIEW (never PASS).
        if hard:
            disposition = FindingDisposition.HARD_FAIL
        elif review:
            disposition = FindingDisposition.REVIEW
        else:
            disposition = FindingDisposition.PASS

        return SeverityDecision(
            disposition=disposition,
            findings=items,
            hard_fail_findings=hard,
            review_findings=review,
            unmapped_findings=unmapped,
        )


def mapped_finding_matrix() -> Mapping[str, FindingDisposition]:
    """Canonical code → disposition matrix for regression coverage."""

    matrix: dict[str, FindingDisposition] = {}
    for code in sorted(_HARD_FAIL_BASES):
        matrix[code] = FindingDisposition.HARD_FAIL
    for code in sorted(_REVIEW_BASES):
        matrix[code] = FindingDisposition.REVIEW
    for subtype in sorted(_HARD_FAIL_GROUNDING_SUBTYPES):
        matrix[f"GROUNDING_FAILURE:{subtype}"] = FindingDisposition.HARD_FAIL
    for subtype in sorted(_REVIEW_GROUNDING_SUBTYPES):
        matrix[f"GROUNDING_FAILURE:{subtype}"] = FindingDisposition.REVIEW
    for subtype in sorted(_REVIEW_UNKNOWN_CRITICAL_SUBTYPES):
        matrix[f"UNKNOWN_CRITICAL_VALIDATION_FAILURE:{subtype}"] = (
            FindingDisposition.REVIEW
        )
    # Representative prefixed forms used in production traces.
    matrix["GROUNDING_FAILURE:STATUS_STRENGTHENING:operational"] = (
        FindingDisposition.HARD_FAIL
    )
    matrix["GROUNDING_FAILURE:UNSUPPORTED_ENTITY:AcmeCorp"] = (
        FindingDisposition.REVIEW
    )
    matrix["GROUNDING_FAILURE:UNSUPPORTED_COVERAGE:system integration"] = (
        FindingDisposition.REVIEW
    )
    matrix["FACTUAL_AUTHORITY_FAILURE:STYLE_LEAK:secret"] = (
        FindingDisposition.HARD_FAIL
    )
    matrix["MISSING_REQUIRED_COVERAGE:offline_probe"] = FindingDisposition.REVIEW
    return matrix


DEFAULT_SEVERITY_POLICY = SeverityPolicy()


def severity_fields(decision: SeverityDecision) -> dict[str, object]:
    """Stable persistence payload for checkpoints, attempts, and run results."""

    return {
        "severity_policy_id": decision.policy_id,
        "severity_policy_version": decision.policy_version,
        "severity_disposition": decision.disposition.value,
        "review_findings": list(decision.review_findings),
        "hard_fail_findings": list(decision.hard_fail_findings),
        "unmapped_findings": list(decision.unmapped_findings),
        "severity_blocking": decision.blocking,
        "severity_requires_review": decision.requires_review,
    }


def evaluate_findings(
    findings: Sequence[str] | Iterable[str] | None,
    *,
    policy: SeverityPolicy | None = None,
) -> SeverityDecision:
    return (policy or DEFAULT_SEVERITY_POLICY).evaluate(findings)


__all__ = [
    "DEFAULT_SEVERITY_POLICY",
    "FindingDisposition",
    "FindingSeverity",
    "POLICY_ID",
    "POLICY_VERSION",
    "SeverityDecision",
    "SeverityPolicy",
    "classify_finding",
    "evaluate_findings",
    "mapped_finding_matrix",
    "severity_fields",
]
