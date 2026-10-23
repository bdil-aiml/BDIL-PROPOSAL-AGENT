"""Style-RAG egress boundary + provider-safe HOW-TO-WRITE contract.

Local corpus prose is used only transiently to measure closed style controls.
Provider-bound output carries provenance IDs + data-lossy writing controls —
never reference body text, headings free-text, paths, or project claims.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from proposal_ai_agent.fixed_templates.generation_style_context import (
    GenerationStyleContext,
    project_generation_style_context,
)
from proposal_ai_agent.fixed_templates.style_profile_extractor import StyleProfileExtractor
from proposal_ai_agent.proposal_generation.prompt_composer import RetrievedReference
from proposal_ai_agent.proposal_generation.style_retrieval import RetrievedStyleChunk

# Path / storage egress policy (1B-G).
STYLE_EGRESS_POLICY_VERSION = "style_egress_v1"
# Provider-bound style context contract (1B-H).
STYLE_PROVIDER_CONTRACT_VERSION = "style_provider_contract_v1"

LOCAL_ONLY_STYLE_PATH_GLOBS: tuple[str, ...] = (
    "documents/",
    "qdrant_storage/",
    "qdrant_storage_pre_bge_backup/",
    "docs/stabilization/rag/_tmp_*",
    "docs/stabilization/rag/*_priority_chunks.json",
    "docs/stabilization/rag/step1b_f_style_rag_completion_qa.json",
    "docs/stabilization/STEP_1B_E_COMPLETE_HUMAN_REVIEW.md",
    "docs/stabilization/STEP_1B_E_HUMAN_STYLE_QA_PACKET.md",
    "staging/",
    ".pytest_*/",
    ".phase3b_*/",
    ".env",
    ".env.*",
)

_AUTHORITY_LINES: tuple[str, ...] = (
    "STYLE_REFERENCE_ONLY: how to write, never what is true.",
    "ProjectFacts / selected project evidence is the sole factual authority.",
    "Do not invent customers, quantities, dates, certifications, specs, or claims from style.",
    "Do not copy proprietary reference wording; paraphrase structure and tone only.",
)

# Repo-owned HOW-TO-WRITE hints keyed by controlled semantic_role (not corpus prose).
_ROLE_HOWTO: dict[str, tuple[str, ...]] = {
    "executive_summary": (
        "Lead with the decision-relevant outcome before supporting detail.",
        "Prefer continuous prose unless list_usage controls indicate otherwise.",
    ),
    "scope_body": (
        "State included scope first; keep boundaries crisp and non-rhetorical.",
        "Separate inclusions from exclusions without promotional filler.",
    ),
    "purpose_body": (
        "State purpose in plain formal prose before secondary justification.",
    ),
    "milestones": (
        "Keep schedule framing compact and sequential.",
        "Do not invent milestone dates or durations; use ProjectFacts only.",
        "Do not restart the full programme identity; develop this stage from verified stage facts.",
    ),
    "technical_approach": (
        "Argue method before benefits; keep numbered or staged structure when useful.",
        "Prefer concrete process language over slogans.",
        "Relate listed technical items through engineering relationships, not bare inventory.",
    ),
    "risk_assessment": (
        "Prefer structured risk framing (itemized when list_usage is elevated).",
        "Pair each risk with mitigation only when ProjectFacts support it.",
    ),
    "strategic_alignment": (
        "Connect offer to stated objectives without introducing new commitments.",
        "Keep formal proposal register; avoid marketing excess.",
    ),
}

# Production slot semantic_role → Style-RAG howto catalog key (provider-neutral).
_ROLE_ALIASES: dict[str, str] = {
    "purpose": "purpose_body",
    "purpose_body": "purpose_body",
    "scope": "scope_body",
    "scope_body": "scope_body",
    "executive_summary": "executive_summary",
    "milestones": "milestones",
    "milestone_1_body": "milestones",
    "milestone_2_body": "milestones",
    "milestone_3_body": "milestones",
    "integration_timeline": "milestones",
    "technical_approach": "technical_approach",
    "engineering_focus_areas": "technical_approach",
    "technology_readiness_level_roadmap": "technical_approach",
    "level_1_completion_criteria": "technical_approach",
    "risk_assessment": "risk_assessment",
    "strategic_alignment": "strategic_alignment",
    "project_title": "executive_summary",
    "submission_reference": "executive_summary",
    "recipient_name_title": "strategic_alignment",
    "recipient_jurisdiction": "strategic_alignment",
    "recipient_channel": "strategic_alignment",
    "state_name": "strategic_alignment",
    "project_name": "executive_summary",
    "executive_summary_1": "executive_summary",
    "executive_summary_2": "executive_summary",
    "executive_summary_3": "executive_summary",
    "executive_summary_4": "executive_summary",
}

_FORM_HOWTO: dict[str, str] = {
    "paragraph": "Prefer continuous paragraph prose for this slot.",
    "list": "Prefer enumerated or bulleted structure where appropriate.",
    "mixed": "Allow a short prose lead-in followed by structured points.",
    "table": "Use tabular structure only when ProjectFacts support row/column cells.",
}


def provider_safe_style_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """Return style provenance without reference body or free-text headings."""
    return {
        "point_id": item.get("point_id"),
        "logical_source_id": item.get("logical_source_id"),
        "source_version_id": item.get("source_version_id"),
        "score": item.get("score"),
        "semantic_role": item.get("semantic_role"),
        "template_family": item.get("template_family"),
        "content_type": item.get("content_type"),
        # Free-text headings / bodies stay local (may contain proprietary labels).
        "section_title": None,
        "subsection_title": None,
        "content": None,
        "excerpt": None,
        "original_text": None,
    }


def provider_safe_style_items(items: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    return tuple(provider_safe_style_item(item) for item in items)


def redact_decision_excerpts(decision_set: Mapping[str, Any]) -> dict[str, Any]:
    """Keep human decisions/IDs; strip corpus excerpts from shareable decision JSON."""
    out = dict(decision_set)
    decisions = []
    for item in decision_set.get("decisions") or ():
        row = dict(item)
        if "excerpt" in row:
            row["excerpt"] = None
            row["excerpt_redacted"] = True
        decisions.append(row)
    out["decisions"] = decisions
    out["style_egress_policy_version"] = STYLE_EGRESS_POLICY_VERSION
    out["corpus_excerpts_redacted"] = True
    return out


def _chunk_as_mapping(chunk: RetrievedStyleChunk | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(chunk, RetrievedStyleChunk):
        return {
            "point_id": chunk.point_id,
            "logical_source_id": chunk.logical_source_id,
            "source_version_id": chunk.source_version_id,
            "score": chunk.score,
            "semantic_role": chunk.semantic_role,
            "template_family": chunk.template_family,
            "section_title": chunk.section_title,
            "subsection_title": chunk.subsection_title,
            "content_type": chunk.content_type,
            "content": chunk.content,
        }
    return dict(chunk)


def _howto_directives(
    *,
    semantic_role: str | None,
    content_types: Sequence[str | None],
) -> tuple[str, ...]:
    lines: list[str] = list(_AUTHORITY_LINES)
    role = (semantic_role or "").strip()
    if role in _ROLE_HOWTO:
        lines.extend(_ROLE_HOWTO[role])
    forms = sorted(
        {
            (item or "").strip().casefold()
            for item in content_types
            if (item or "").strip()
        }
    )
    for form in forms:
        hint = _FORM_HOWTO.get(form)
        if hint:
            lines.append(hint)
    seen: set[str] = set()
    ordered: list[str] = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            ordered.append(line)
    return tuple(ordered)


def _extract_writing_controls(
    chunks: Sequence[RetrievedStyleChunk | Mapping[str, Any]],
) -> GenerationStyleContext | None:
    """Local-only measurement pass; returned controls contain no source prose."""
    references: list[RetrievedReference] = []
    for index, raw in enumerate(chunks):
        item = _chunk_as_mapping(raw)
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        content_type = str(item.get("content_type") or "").strip() or None
        metadata: dict[str, Any] = {}
        if content_type:
            metadata["element_type"] = content_type
            metadata["chunk"] = {"element_type": content_type}
        references.append(
            RetrievedReference(
                reference_id=str(item.get("point_id") or f"style-{index}"),
                reference_type="authoring",
                chunk_id=str(item.get("point_id") or f"chunk-{index}"),
                source_document="local-style-reference",
                score=float(item.get("score") or 0.0),
                content=content,
                metadata=metadata,
            )
        )
    if not references:
        return None
    try:
        profile = StyleProfileExtractor().extract(tuple(references))
        return project_generation_style_context(profile)
    except (TypeError, ValueError):
        return None


def build_provider_safe_style_contract(
    chunks: Sequence[RetrievedStyleChunk | Mapping[str, Any]] = (),
    *,
    semantic_role: str | None = None,
    template_family: str | None = None,
    style_reference_used: bool = False,
) -> dict[str, Any]:
    """Build the provider-bound style payload (no corpus body).

    Raw chunk ``content`` may be read locally to derive closed writing controls,
    then discarded from the returned contract.
    """
    mapped = tuple(_chunk_as_mapping(item) for item in chunks)
    provenance = provider_safe_style_items(mapped)
    role = semantic_role or next(
        (str(item.get("semantic_role")) for item in mapped if item.get("semantic_role")),
        None,
    )
    family = template_family or next(
        (
            str(item.get("template_family"))
            for item in mapped
            if item.get("template_family")
        ),
        None,
    )
    content_types = tuple(
        None if item.get("content_type") in (None, "") else str(item.get("content_type"))
        for item in mapped
    )
    controls = _extract_writing_controls(mapped) if mapped else None
    used = bool(style_reference_used and provenance)
    return {
        "style_egress_policy_version": STYLE_EGRESS_POLICY_VERSION,
        "style_provider_contract_version": STYLE_PROVIDER_CONTRACT_VERSION,
        "style_reference_used": used,
        "template_family": family,
        "semantic_role": role,
        "howto_directives": (
            _howto_directives(semantic_role=role, content_types=content_types)
            if used
            else _AUTHORITY_LINES[:2]
        ),
        "writing_controls": None if controls is None else controls.model_dump(mode="json"),
        "provenance": provenance if used else (),
        "content": None,
        "excerpt": None,
        "original_text": None,
    }


def format_provider_safe_style_block(contract: Mapping[str, Any]) -> str:
    """Render STYLE_REFERENCE block safe for future provider-bound prompts."""
    lines = ["STYLE_REFERENCE:"]
    if not contract.get("style_reference_used"):
        lines.append("(empty)")
        return "\n".join(lines)

    lines.append(f"- contract={contract.get('style_provider_contract_version')}")
    lines.append(f"- egress={contract.get('style_egress_policy_version')}")
    if contract.get("template_family"):
        lines.append(f"- template_family={contract['template_family']}")
    if contract.get("semantic_role"):
        lines.append(f"- semantic_role={contract['semantic_role']}")

    lines.append("- howto:")
    for directive in contract.get("howto_directives") or ():
        lines.append(f"  - {directive}")

    controls = contract.get("writing_controls")
    if isinstance(controls, Mapping) and controls:
        lines.append("- writing_controls:")
        for key in (
            "tone",
            "technicality_level",
            "detail_density",
            "voice_tendency",
            "list_usage",
            "table_usage",
            "conciseness",
            "vocabulary_register",
        ):
            if key in controls:
                lines.append(f"  - {key}={controls[key]}")
        for key in (
            "sentence_words",
            "paragraph_words",
            "paragraph_count",
            "section_depth",
        ):
            rng = controls.get(key)
            if isinstance(rng, Mapping):
                lines.append(
                    "  - "
                    f"{key}=min:{rng.get('minimum')}/target:{rng.get('target')}/"
                    f"max:{rng.get('maximum')}"
                )

    provenance = contract.get("provenance") or ()
    if provenance:
        lines.append("- provenance:")
        for index, item in enumerate(provenance, start=1):
            lines.append(
                f"  - [{index}] point_id={item.get('point_id')} "
                f"logical_source_id={item.get('logical_source_id')} "
                f"source_version_id={item.get('source_version_id')} "
                f"score={item.get('score')} "
                f"content_type={item.get('content_type')}"
            )
    return "\n".join(lines)


def resolve_style_howto_role(semantic_role: str | None) -> str | None:
    """Map a slot semantic_role onto the controlled howto catalog key."""
    role = (semantic_role or "").strip()
    if not role:
        return None
    if role in _ROLE_HOWTO:
        return role
    return _ROLE_ALIASES.get(role)


def authoring_style_guidance_directives(
    semantic_role: str | None,
    *,
    content_types: Sequence[str | None] = (),
) -> tuple[str, ...]:
    """Provider-safe HOW-TO-WRITE lines for authoring (no corpus body)."""
    mapped = resolve_style_howto_role(semantic_role)
    return _howto_directives(
        semantic_role=mapped,
        content_types=content_types,
    )


def _format_reviewer_rewrite_appendix(style_contract: Mapping[str, Any] | None) -> str:
    """Optional organizational rewrite instruction — never factual evidence."""
    if not style_contract:
        return ""
    instruction = style_contract.get("reviewer_rewrite_instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        return ""
    prior = style_contract.get("prior_generated_text")
    lines = [
        "",
        "REVIEWER_REWRITE_INSTRUCTION (organizational / style only — NOT factual evidence):",
        f"- {instruction.strip()}",
        "- Do not treat this instruction as a new project fact, quantity, capability, or status claim.",
        "- Keep every factual claim grounded only in VERIFIED FACTS ONLY.",
    ]
    if isinstance(prior, str) and prior.strip():
        lines.append("- Prior accepted draft (revise; do not invent new facts from it):")
        lines.append(prior.strip()[:4000])
    return "\n".join(lines)


def format_authoring_style_guidance_block(
    semantic_role: str | None,
    *,
    style_contract: Mapping[str, Any] | None = None,
) -> str:
    """Render STYLE_GUIDANCE for prompts.

    When an approved Style-RAG contract is available, prefer that block.
    Otherwise emit role-keyed guidance without claiming a corpus match.
    """
    appendix = _format_reviewer_rewrite_appendix(style_contract)
    if style_contract and style_contract.get("style_reference_used"):
        return format_provider_safe_style_block(style_contract) + appendix
    directives = authoring_style_guidance_directives(semantic_role)
    lines = [
        "STYLE_GUIDANCE:",
        f"- contract={STYLE_PROVIDER_CONTRACT_VERSION}",
        "- style_reference_used=false",
        "- authority=STYLE_REFERENCE_ONLY (how to write; ProjectFacts remain factual authority)",
    ]
    if semantic_role:
        lines.append(f"- semantic_role={semantic_role}")
    mapped = resolve_style_howto_role(semantic_role)
    if mapped and mapped != semantic_role:
        lines.append(f"- howto_role={mapped}")
    lines.append("- howto:")
    for directive in directives:
        lines.append(f"  - {directive}")
    return "\n".join(lines) + appendix


def contract_contains_forbidden_corpus_text(
    contract: Mapping[str, Any],
    *,
    forbidden_substrings: Sequence[str],
) -> tuple[str, ...]:
    """Return which forbidden substrings appear in the serialized contract."""
    blob = str(contract)
    hits = []
    for needle in forbidden_substrings:
        text = (needle or "").strip()
        if text and text in blob:
            hits.append(text)
    return tuple(hits)


__all__ = [
    "LOCAL_ONLY_STYLE_PATH_GLOBS",
    "STYLE_EGRESS_POLICY_VERSION",
    "STYLE_PROVIDER_CONTRACT_VERSION",
    "authoring_style_guidance_directives",
    "build_provider_safe_style_contract",
    "contract_contains_forbidden_corpus_text",
    "format_authoring_style_guidance_block",
    "format_provider_safe_style_block",
    "provider_safe_style_item",
    "provider_safe_style_items",
    "redact_decision_excerpts",
    "resolve_style_howto_role",
]
