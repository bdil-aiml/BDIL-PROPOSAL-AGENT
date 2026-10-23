"""Deterministic compile-time GenerationBlock candidate planner.

Batching is transport-only. Evidence, NarrativeValidator, repair, and
checkpoints remain destination-scoped. Candidate plans are not production
authority until a human approves them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from collections import Counter
import json
import re
from pathlib import Path
from statistics import median
from typing import Any

from .fingerprints import canonical_hash
from .generation import derive_output_token_budget
from .generation_blocks import BLOCK_RULES, GenerationBlock, GenerationBlockPlan
from .models import ContentType, FrozenModel, RegistrationStatus, SlotContract, TemplatePackage


PLANNER_POLICY_VERSION = "auto_generation_block_planner_v2_physical_regions"
EXPERIMENTAL_PLANNER_POLICY_VERSION = (
    "experimental_generation_block_planner_v1_physical_region_transport"
)
MAX_PROMPT_CHARS = 140000
MAX_OUTPUT_TOKENS = 7200
MAX_DESTINATIONS_PER_BLOCK = 13
EXPERIMENTAL_BUDGET_HEADROOM_RATIO = 0.8
MAX_LENGTH_CONTRACT_RATIO = 2.0
_PROMPT_BOILERPLATE_CHARS = 3500
_CHARS_PER_WORD = 8
_FACT_ENVELOPE_CHARS = 800
_DESTINATION_WRAPPER_CHARS = 220


class BlockPlanApprovalStatus(str, Enum):
    CANDIDATE = "CANDIDATE"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ApprovedBlockPlanRequired(RuntimeError):
    """Production generation refuses one-call-per-destination fallback."""


def plan_artifact_hash(body: dict[str, Any]) -> str:
    """Version 2 identifies plan content; version 1 verifies historical records."""
    version = body.get("plan_hash_version", "1")
    content = dict(body)
    if version == "1":
        content.pop("plan_hash_version", None)
        content.pop("approved_by", None)
        content.pop("approved_at", None)
    elif version == "2":
        content.pop("approval_status", None)
        content.pop("approved_by", None)
        content.pop("approved_at", None)
    else:
        raise ValueError("unknown plan hash version")
    return canonical_hash(content)


class GenerationBlockPlanArtifact(FrozenModel):
    """Immutable candidate/approved plan bound to package and planner policy."""

    template_id: str
    template_version: str
    package_hash: str
    planner_policy_version: str
    approval_status: BlockPlanApprovalStatus
    plan: GenerationBlockPlan
    plan_hash: str
    plan_hash_version: str = "1"
    approved_by: str | None = None
    approved_at: str | None = None

    def validate_binding(self, package: TemplatePackage) -> None:
        body = self.model_dump(mode="json", exclude={"plan_hash"})
        if plan_artifact_hash(body) != self.plan_hash:
            raise ValueError("block plan artifact hash mismatch")
        if (
            self.plan_hash_version == "2"
            and self.approval_status is BlockPlanApprovalStatus.APPROVED
            and (not self.approved_by or not self.approved_at)
        ):
            raise ValueError("approved block plan requires human approval metadata")
        identity = package.manifest.identity
        if (self.template_id, self.template_version, self.package_hash) != (
            identity.template_id,
            identity.template_version,
            package.manifest.package_hash,
        ):
            raise ValueError("stale block plan artifact: approved package identity mismatch")
        if self.planner_policy_version != self.plan.block_plan_version:
            raise ValueError("block plan artifact policy mismatch")
        if (
            self.approval_status is BlockPlanApprovalStatus.APPROVED
            and self.planner_policy_version != PLANNER_POLICY_VERSION
        ):
            raise ValueError("stale block plan artifact: planner policy mismatch")
        if self.planner_policy_version not in {
            PLANNER_POLICY_VERSION,
            EXPERIMENTAL_PLANNER_POLICY_VERSION,
        }:
            raise ValueError("unknown block plan artifact policy")
        self.plan.validate_package(package)


class GenerationBlockPlanStore:
    """Sidecar store outside immutable template packages."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()

    def candidate_path(self, template_id: str, version: str) -> Path:
        return self.root / "candidates" / f"{template_id}_{version}.json"

    def approved_path(self, template_id: str, version: str) -> Path:
        return self.root / "approved" / f"{template_id}_{version}.json"

    def write_candidate(self, artifact: GenerationBlockPlanArtifact) -> Path:
        if artifact.approval_status is not BlockPlanApprovalStatus.CANDIDATE:
            raise ValueError("write_candidate requires CANDIDATE approval_status")
        path = self.candidate_path(artifact.template_id, artifact.template_version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load_candidate(self, template_id: str, version: str) -> GenerationBlockPlanArtifact:
        return GenerationBlockPlanArtifact.model_validate_json(
            self.candidate_path(template_id, version).read_text(encoding="utf-8")
        )

    def load_approved(self, template_id: str, version: str) -> GenerationBlockPlanArtifact | None:
        path = self.approved_path(template_id, version)
        if not path.is_file():
            return None
        return GenerationBlockPlanArtifact.model_validate_json(path.read_text(encoding="utf-8"))

    def approve_candidate(
        self, package: TemplatePackage, *, actor: str,
        approved_at: str | None = None,
    ) -> GenerationBlockPlanArtifact:
        """Approve an exact candidate content identity and retain its audit actor."""
        if not actor.strip() or actor != actor.strip():
            raise ValueError("plan approval requires a named actor")
        identity = package.manifest.identity
        if identity.registration_status is not RegistrationStatus.APPROVED:
            raise ValueError("package must be approved before plan approval")
        candidate = self.load_candidate(identity.template_id, identity.template_version)
        if candidate.approval_status is not BlockPlanApprovalStatus.CANDIDATE:
            raise ValueError("plan is not a candidate")
        if candidate.plan_hash_version != "2":
            raise ValueError("legacy candidate requires a new content-identity plan")
        candidate.validate_binding(package)
        path = self.approved_path(identity.template_id, identity.template_version)
        if path.exists():
            raise FileExistsError("approved plan is immutable")
        approved = candidate.model_copy(update={
            "approval_status": BlockPlanApprovalStatus.APPROVED,
            "approved_by": actor,
            "approved_at": approved_at or datetime.now(timezone.utc).isoformat(),
        })
        approved.validate_binding(package)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(approved.model_dump_json(indent=2), encoding="utf-8")
        return approved


@dataclass(frozen=True)
class _DestinationView:
    slot: SlotContract
    order_key: tuple[Any, ...]
    boundary: tuple[Any, ...]
    physical_region: tuple[Any, ...]


def eligible_narrative_slots(package: TemplatePackage) -> tuple[SlotContract, ...]:
    return tuple(
        slot
        for slot in package.slot_contracts
        if slot.content_type is ContentType.NARRATIVE
        and package.binding(slot.binding_id).value_owner == "LLM_WORDING"
    )


def plan_generation_blocks(package: TemplatePackage) -> GenerationBlockPlanArtifact:
    """Build a deterministic CANDIDATE plan from certified package metadata only."""

    from .certification_gates import require_coverage_contract_satisfiable

    require_coverage_contract_satisfiable(package)

    views = [_view(package, slot) for slot in eligible_narrative_slots(package)]
    chunks = _stage2_safe_pack(_stage1_structural_chunks(views))
    used_ids: set[str] = set()
    blocks = tuple(
        GenerationBlock(
            block_id=_unique_block_id(_packed_block_id_stem(members, index), used_ids),
            destination_ids=tuple(item.slot.slot_id for item in members),
        )
        for index, members in enumerate(chunks, start=1)
    )
    plan_body = {
        "template_id": package.manifest.identity.template_id,
        "template_version": package.manifest.identity.template_version,
        "package_hash": package.manifest.package_hash,
        "block_plan_version": PLANNER_POLICY_VERSION,
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "blocks": [item.model_dump(mode="json") for item in blocks],

    }
    plan = GenerationBlockPlan.model_validate(
        {**plan_body, "block_plan_hash": canonical_hash(plan_body)}
    )
    plan.validate_package(package)
    artifact_body = {
        "template_id": plan.template_id,
        "template_version": plan.template_version,
        "package_hash": plan.package_hash,
        "planner_policy_version": PLANNER_POLICY_VERSION,
        "approval_status": BlockPlanApprovalStatus.CANDIDATE.value,
        "plan_hash_version": "2",
        "plan": plan.model_dump(mode="json"),
    }
    return GenerationBlockPlanArtifact.model_validate(
        {**artifact_body, "plan_hash": plan_artifact_hash(artifact_body)}
    )


def plan_experimental_physical_region_blocks(
    package: TemplatePackage,
) -> GenerationBlockPlanArtifact:
    """Pack transport calls inside certified physical regions with headroom.

    This candidate-only policy may combine distinct semantic roles in one
    provider request, but it never combines their prompt, evidence, output,
    validation, repair, or checkpoint contracts. Production continues to load
    only an explicitly approved artifact using ``PLANNER_POLICY_VERSION``.
    """

    from .certification_gates import require_coverage_contract_satisfiable

    require_coverage_contract_satisfiable(package)

    grouped: dict[tuple[Any, ...], list[_DestinationView]] = {}
    for slot in eligible_narrative_slots(package):
        view = _view(package, slot)
        grouped.setdefault(view.physical_region, []).append(view)

    chunks: list[list[_DestinationView]] = []
    for region in sorted(grouped):
        members = sorted(grouped[region], key=lambda item: item.order_key)
        current: list[_DestinationView] = []
        for view in members:
            trial = current + [view]
            if current and not _fits_experimental(trial):
                chunks.append(current)
                current = [view]
            else:
                current = trial
        if current:
            chunks.append(current)
    chunks.sort(key=lambda members: members[0].order_key)

    used_ids: set[str] = set()
    blocks = tuple(
        GenerationBlock(
            block_id=_unique_block_id(
                _experimental_block_id_stem(members, index), used_ids
            ),
            destination_ids=tuple(item.slot.slot_id for item in members),
        )
        for index, members in enumerate(chunks, start=1)
    )
    plan_body = {
        "template_id": package.manifest.identity.template_id,
        "template_version": package.manifest.identity.template_version,
        "package_hash": package.manifest.package_hash,
        "block_plan_version": EXPERIMENTAL_PLANNER_POLICY_VERSION,
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "blocks": [item.model_dump(mode="json") for item in blocks],
    }
    plan = GenerationBlockPlan.model_validate(
        {**plan_body, "block_plan_hash": canonical_hash(plan_body)}
    )
    plan.validate_package(package)
    artifact_body = {
        "template_id": plan.template_id,
        "template_version": plan.template_version,
        "package_hash": plan.package_hash,
        "planner_policy_version": EXPERIMENTAL_PLANNER_POLICY_VERSION,
        "approval_status": BlockPlanApprovalStatus.CANDIDATE.value,
        "plan_hash_version": "2",
        "plan": plan.model_dump(mode="json"),
    }
    artifact = GenerationBlockPlanArtifact.model_validate(
        {**artifact_body, "plan_hash": plan_artifact_hash(artifact_body)}
    )
    artifact.validate_binding(package)
    return artifact


def planner_quality_metrics(
    package: TemplatePackage, artifact: GenerationBlockPlanArtifact
) -> dict[str, Any]:
    sizes = [len(block.destination_ids) for block in artifact.plan.blocks]
    block_count = len(sizes)
    narratives = len(eligible_narrative_slots(package))
    singleton_blocks = sum(1 for size in sizes if size == 1)
    reduction = 0.0 if narratives == 0 else round((narratives - block_count) * 100 / narratives, 1)
    input_max = 0
    output_max = 0
    for block in artifact.plan.blocks:
        members = [_view(package, package.slot(slot_id)) for slot_id in block.destination_ids]
        input_max = max(input_max, _estimated_block_prompt_chars(members))
        output_max = max(output_max, _estimated_block_output_tokens(members))
    return {
        "narrative_destinations": narratives,
        "block_count": block_count,
        "average_destinations_per_block": 0.0 if block_count == 0 else round(narratives / block_count, 2),
        "median_destinations_per_block": 0.0 if not sizes else float(median(sizes)),
        "singleton_blocks": singleton_blocks,
        "largest_block": 0 if not sizes else max(sizes),
        "estimated_input_budget_max": input_max,
        "estimated_output_budget_max": output_max,
        "call_reduction_percent": reduction,
        "FRAGMENTATION_RATIO": 0.0 if block_count == 0 else round(singleton_blocks / block_count, 3),
    }


def planner_accounting(package: TemplatePackage, artifact: GenerationBlockPlanArtifact) -> dict[str, Any]:
    narratives = eligible_narrative_slots(package)
    old_calls = len(narratives)
    new_calls = len(artifact.plan.blocks)
    stage1_chunks = _stage1_structural_chunks([_view(package, slot) for slot in narratives])
    quality = planner_quality_metrics(package, artifact)
    return {
        "TEMPLATE": artifact.template_id,
        "NARRATIVES": old_calls,
        "OLD_AUTO_BLOCKS": len(stage1_chunks),
        "NEW_AUTO_BLOCKS": new_calls,
        "AVERAGE_DESTINATIONS_PER_BLOCK": quality["average_destinations_per_block"],
        "MEDIAN_DESTINATIONS_PER_BLOCK": quality["median_destinations_per_block"],
        "SINGLETON_BLOCKS": quality["singleton_blocks"],
        "LARGEST_BLOCK": quality["largest_block"],
        "FRAGMENTATION_RATIO": quality["FRAGMENTATION_RATIO"],
        "CALL_REDUCTION_PERCENT": quality["call_reduction_percent"],
        "MAX_ESTIMATED_INPUT": quality["estimated_input_budget_max"],
        "MAX_ESTIMATED_OUTPUT": quality["estimated_output_budget_max"],
        "PLAN_HASH": artifact.plan_hash,
        "APPROVAL_STATUS": artifact.approval_status.value,
        "TOTAL_DESTINATIONS": len(package.slot_contracts),
        "LLM_NARRATIVE_DESTINATIONS": old_calls,
        "AUTO_GENERATION_BLOCKS": new_calls,
        "OLD_FIRST_PASS_CALLS": old_calls,
        "NEW_FIRST_PASS_CALLS": new_calls,
        "template_id": artifact.template_id,
        "template_version": artifact.template_version,
        "package_hash": artifact.package_hash,
        "planner_policy_version": artifact.planner_policy_version,
        **quality,
    }


def stage1_fragmentation_audit(package: TemplatePackage) -> dict[str, Any]:
    """Observability only: explain Stage-1 chunk sizes before safe packing."""

    chunks = _stage1_structural_chunks(
        [_view(package, slot) for slot in eligible_narrative_slots(package)]
    )
    sizes = [len(chunk) for chunk in chunks]
    histogram = Counter(sizes)
    reasons: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        if len(chunk) > 3:
            continue
        previous = chunks[index - 1] if index else None
        nxt = chunks[index + 1] if index + 1 < len(chunks) else None
        reasons.append(
            {
                "size": len(chunk),
                "boundary": [str(part) for part in chunk[0].boundary],
                "semantic_roles": sorted({item.slot.semantic_role for item in chunk}),
                "split_reason": _stage1_split_reason(chunk, previous, nxt),
            }
        )
    reason_counts = Counter(item["split_reason"] for item in reasons)
    return {
        "stage1_block_count": len(chunks),
        "BLOCK_SIZE_1": histogram.get(1, 0),
        "BLOCK_SIZE_2": histogram.get(2, 0),
        "BLOCK_SIZE_3": histogram.get(3, 0),
        "BLOCK_SIZE_4_PLUS": sum(count for size, count in histogram.items() if size >= 4),
        "small_block_split_reasons": dict(reason_counts),
        "small_blocks": reasons,
    }


def require_approved_production_plan(
    package: TemplatePackage,
    store: GenerationBlockPlanStore,
    *,
    explicit_plan_path: Path | None = None,
) -> GenerationBlockPlan:
    """Load an APPROVED plan or fail closed. Never falls back to per-destination calls."""

    if explicit_plan_path is not None:
        artifact = _load_artifact_or_reject_raw(explicit_plan_path)
    else:
        artifact = store.load_approved(
            package.manifest.identity.template_id,
            package.manifest.identity.template_version,
        )
    if artifact is None or artifact.approval_status is not BlockPlanApprovalStatus.APPROVED:
        raise ApprovedBlockPlanRequired(
            "approved GenerationBlock plan is required; production will not "
            "fall back to one provider call per destination"
        )
    artifact.validate_binding(package)
    return artifact.plan


def _load_artifact_or_reject_raw(path: Path) -> GenerationBlockPlanArtifact:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if "approval_status" not in payload or "planner_policy_version" not in payload:
        raise ApprovedBlockPlanRequired(
            "block plan is not an approved planner artifact; production refuses raw unapproved plans"
        )
    return GenerationBlockPlanArtifact.model_validate(payload)


def physical_region(package: TemplatePackage, slot: SlotContract) -> tuple[Any, ...]:
    """Resolve hash-bound structural IR, never evidence paths or token ordinals.

    An explicit certified_packable_region_id on every participating binding is
    the only cross-heading opt-in. Missing/ambiguous locations stay singleton.
    Repeated heading text is not an identity: use the physical body position.
    """
    binding = package.binding(slot.binding_id)
    explicit = binding.locator.get("certified_packable_region_id")
    if isinstance(explicit, str) and explicit.strip():
        return ("CERTIFIED_PACKABLE_REGION", binding.package_part, explicit)
    regions = sorted((r for r in package.structural_ir.paragraph_regions
                      if r.package_part == binding.package_part), key=lambda r: r.body_index)
    locator = binding.locator
    token = locator.get("token_id")
    positions = []
    if token:
        pattern = re.compile(r"{{\s*" + re.escape(token) + r"\s*}}")
        positions = [r.body_index for r in regions for _ in pattern.finditer(r.text)]
        count = int(locator.get("occurrence_count") or 1)
        occurrence = int(locator.get("occurrence_index") or 0)
        if len(positions) != count or occurrence >= len(positions):
            return ("UNRESOLVED", slot.slot_id)
        position = positions[occurrence]
    else:
        position = locator.get("body_child_index", locator.get("body_index"))
    if position is None:
        return ("UNRESOLVED", slot.slot_id)
    boundaries = {h.body_index for h in package.structural_ir.headings
                  if h.level == 1 and binding.package_part == "word/document.xml"}
    # A printed module/chapter/part banner can be body text or a textbox. The
    # convention is structural and independent of template identity/count.
    banner = re.compile(r"^(?:module|chapter|part)\s+(?:\d+|[IVXLCDM]+)\s*[^\w\s]", re.I)
    boundaries.update(r.body_index for r in regions if banner.match(r.text.strip()))
    preceding = [index for index in boundaries if index <= position]
    if not preceding:
        return ("UNRESOLVED", slot.slot_id)
    return ("PHYSICAL_SECTION", binding.package_part, max(preceding))


def _view(package: TemplatePackage, slot: SlotContract) -> _DestinationView:
    binding = package.binding(slot.binding_id)
    locator = binding.locator
    occurrence_index = int(locator.get("occurrence_index") or 0)
    occurrence_count = int(locator.get("occurrence_count") or 1)
    story = str(locator.get("story") or binding.package_part or "BODY")
    if occurrence_count > 1:
        boundary: tuple[Any, ...] = ("PHYSICAL_COPY", story, occurrence_index)
    else:
        boundary = ("UNIQUE", _evidence_parent(slot), slot.semantic_role)
    order_key = (
        0 if "document.xml" in story.lower() or story.upper() == "BODY" else 1,
        story,
        occurrence_index,
        locator.get("table_index") if locator.get("table_index") is not None else 10**9,
        locator.get("row_index") if locator.get("row_index") is not None else 10**9,
        locator.get("column_index") if locator.get("column_index") is not None else 10**9,
        locator.get("body_child_index") if locator.get("body_child_index") is not None else 10**9,
        str(locator.get("token_id") or ""),
        slot.slot_id,
    )
    return _DestinationView(slot=slot, order_key=order_key, boundary=boundary,
                            physical_region=physical_region(package, slot))


def _evidence_parent(slot: SlotContract) -> str:
    path = slot.collection_path or (slot.required_facts[0] if slot.required_facts else slot.slot_id)
    parts = [part for part in path.split(".") if part]
    if not parts:
        return slot.slot_id
    if parts[-1].isdigit():
        parts = parts[:-1]
    else:
        stripped = re.sub(r"_\d+$", "", parts[-1])
        if stripped:
            parts[-1] = stripped
    return ".".join(parts) or slot.slot_id


def _estimated_prompt_chars(slot: SlotContract) -> int:
    return (
        _PROMPT_BOILERPLATE_CHARS
        + slot.length.max_words * _CHARS_PER_WORD
        + max(len(slot.required_facts), 1) * _FACT_ENVELOPE_CHARS
        + _DESTINATION_WRAPPER_CHARS
        + sum(len(path) for path in slot.required_facts)
        + sum(len(item) for item in slot.coverage_requirements)
        + len(slot.purpose)
        + len(slot.depends_on) * 24
    )


def _estimated_block_prompt_chars(members: list[_DestinationView]) -> int:
    return len(BLOCK_RULES) + sum(_estimated_prompt_chars(item.slot) for item in members)


def _estimated_block_output_tokens(members: list[_DestinationView]) -> int:
    return sum(derive_output_token_budget(item.slot) + 32 for item in members)


def _fits(members: list[_DestinationView]) -> bool:
    return (
        _estimated_block_output_tokens(members) <= MAX_OUTPUT_TOKENS
        and _estimated_block_prompt_chars(members) <= MAX_PROMPT_CHARS
    )


def _fits_experimental(members: list[_DestinationView]) -> bool:
    """Reserve response and prompt headroom for candidate transport packing."""

    return (
        len(members) <= MAX_DESTINATIONS_PER_BLOCK
        and _estimated_block_output_tokens(members)
        <= int(MAX_OUTPUT_TOKENS * EXPERIMENTAL_BUDGET_HEADROOM_RATIO)
        and _estimated_block_prompt_chars(members)
        <= int(MAX_PROMPT_CHARS * EXPERIMENTAL_BUDGET_HEADROOM_RATIO)
    )


def _split_for_budget(members: list[_DestinationView]) -> list[list[_DestinationView]]:
    chunks: list[list[_DestinationView]] = []
    current: list[_DestinationView] = []
    for view in members:
        trial = current + [view]
        if current and not _fits(trial):
            chunks.append(current)
            current = [view]
        else:
            current = trial
    if current:
        chunks.append(current)
    return chunks


def _stage1_structural_chunks(views: list[_DestinationView]) -> list[list[_DestinationView]]:
    grouped: dict[tuple[Any, ...], list[_DestinationView]] = {}
    for view in views:
        grouped.setdefault((view.physical_region, view.boundary), []).append(view)
    chunks: list[list[_DestinationView]] = []
    for boundary in sorted(grouped):
        members = sorted(grouped[boundary], key=lambda item: item.order_key)
        chunks.extend(_split_for_budget(members))
    chunks.sort(key=lambda members: members[0].order_key)
    return chunks


def _stage2_safe_pack(chunks: list[list[_DestinationView]]) -> list[list[_DestinationView]]:
    packed: list[list[_DestinationView]] = []
    for chunk in chunks:
        if packed and _merge_incompatibility(packed[-1], chunk) is None:
            packed[-1] = packed[-1] + chunk
        else:
            packed.append(list(chunk))
    return packed


def _merge_incompatibility(
    left: list[_DestinationView], right: list[_DestinationView]
) -> str | None:
    """Return a split-reason code, or None when a neighboring merge is safe."""

    if not left or not right:
        return "OTHER"
    if not _all_llm_narrative(left) or not _all_llm_narrative(right):
        return "OTHER"
    if len({item.physical_region for item in left + right}) != 1:
        return "TOP_LEVEL_PHYSICAL_BOUNDARY"
    if _physical_identity(left) != _physical_identity(right):
        return "STRUCTURAL_BOUNDARY"
    if _stories(left) != _stories(right):
        return "STRUCTURAL_BOUNDARY"
    if _roles(left) != _roles(right) or len(_roles(left)) != 1:
        return "SEMANTIC_INCOMPATIBILITY"
    if not _output_contracts_compatible(left, right):
        return "OTHER"
    if _dependency_ambiguity(left, right):
        return "DEPENDENCY_BOUNDARY"
    if _contamination_score(left, right) > 0:
        return "EVIDENCE_RISK"
    combined = left + right
    if len(combined) > MAX_DESTINATIONS_PER_BLOCK:
        return "OTHER"
    output = _estimated_block_output_tokens(combined)
    prompt = _estimated_block_prompt_chars(combined)
    if output > MAX_OUTPUT_TOKENS:
        return "OUTPUT_BUDGET"
    if prompt > MAX_PROMPT_CHARS:
        return "TOKEN_BUDGET"
    return None


def _stage1_split_reason(
    chunk: list[_DestinationView],
    previous: list[_DestinationView] | None,
    nxt: list[_DestinationView] | None,
) -> str:
    neighbors = [item for item in (previous, nxt) if item is not None]
    if not neighbors:
        return "OTHER"
    codes = [_merge_incompatibility(chunk, neighbor) or _merge_incompatibility(neighbor, chunk) for neighbor in neighbors]
    codes = [code for code in codes if code]
    if not codes:
        return "STRUCTURAL_BOUNDARY"
    priority = (
        "TOP_LEVEL_PHYSICAL_BOUNDARY",
        "STRUCTURAL_BOUNDARY",
        "SEMANTIC_INCOMPATIBILITY",
        "DEPENDENCY_BOUNDARY",
        "EVIDENCE_RISK",
        "TOKEN_BUDGET",
        "OUTPUT_BUDGET",
        "OTHER",
    )
    for code in priority:
        if code in codes:
            return code
    return "OTHER"


def _all_llm_narrative(members: list[_DestinationView]) -> bool:
    return all(item.slot.content_type is ContentType.NARRATIVE for item in members)


def _physical_identity(members: list[_DestinationView]) -> tuple[Any, ...]:
    kinds = {item.boundary[0] for item in members}
    if kinds == {"PHYSICAL_COPY"}:
        return (
            "PHYSICAL_COPY",
            tuple(sorted({str(item.boundary[1]) for item in members})),
            tuple(sorted({int(item.boundary[2]) for item in members})),
        )
    if kinds == {"UNIQUE"}:
        return ("UNIQUE",)
    return ("MIXED", tuple(sorted(str(kind) for kind in kinds)))


def _stories(members: list[_DestinationView]) -> set[str]:
    return {str(item.order_key[1]) for item in members}


def _roles(members: list[_DestinationView]) -> set[str]:
    return {item.slot.semantic_role for item in members}


def _output_contracts_compatible(
    left: list[_DestinationView], right: list[_DestinationView]
) -> bool:
    words = [item.slot.length.max_words for item in left + right]
    if not words or min(words) <= 0:
        return False
    return max(words) / min(words) <= MAX_LENGTH_CONTRACT_RATIO


def _dependency_ambiguity(left: list[_DestinationView], right: list[_DestinationView]) -> bool:
    right_ids = {item.slot.slot_id for item in right}
    return any(dep in right_ids for item in left for dep in item.slot.depends_on)


def _contamination_score(left: list[_DestinationView], right: list[_DestinationView]) -> int:
    score = 0
    if _roles(left) != _roles(right) or len(_roles(left) | _roles(right)) != 1:
        score += 4
    if _physical_identity(left) != _physical_identity(right):
        score += 4
    if _stories(left) != _stories(right):
        score += 2
    families = {
        item.slot.authoring_family
        for item in left + right
        if item.slot.authoring_family
    }
    if len(families) > 1:
        score += 2
    return score


def _packed_block_id_stem(members: list[_DestinationView], index: int) -> str:
    boundaries = {item.boundary for item in members}
    if len(boundaries) == 1:
        return _block_id_stem(next(iter(boundaries)), index)
    roles = _roles(members)
    if len(roles) == 1:
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", next(iter(roles))).strip("_").upper()
        if cleaned and cleaned[0].isdigit():
            cleaned = f"ROLE_{cleaned}"
        return f"PACKED_{cleaned or index}"[:72]
    return f"SAFE_PACK_{index}"


def _experimental_block_id_stem(
    members: list[_DestinationView], index: int
) -> str:
    region = members[0].physical_region
    raw = "_".join(str(part) for part in region[1:])
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"REGION_{cleaned or index}"
    return f"EXPERIMENTAL_{cleaned}"[:72]


def _block_id_stem(boundary: tuple[Any, ...], index: int) -> str:
    if boundary and boundary[0] == "PHYSICAL_COPY":
        return f"PHYSICAL_COPY_{int(boundary[2]) + 1}"
    raw = "_".join(str(part) for part in boundary[1:])
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
    if not cleaned:
        cleaned = f"BLOCK_{index}"
    if cleaned[0].isdigit():
        cleaned = f"BLOCK_{cleaned}"
    return cleaned[:72]


def _unique_block_id(stem: str, used: set[str]) -> str:
    candidate = stem
    suffix = 2
    while candidate in used:
        candidate = f"{stem}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


__all__ = [
    "ApprovedBlockPlanRequired",
    "BlockPlanApprovalStatus",
    "GenerationBlockPlanArtifact",
    "GenerationBlockPlanStore",
    "EXPERIMENTAL_BUDGET_HEADROOM_RATIO",
    "EXPERIMENTAL_PLANNER_POLICY_VERSION",
    "MAX_DESTINATIONS_PER_BLOCK",
    "MAX_OUTPUT_TOKENS",
    "MAX_PROMPT_CHARS",
    "PLANNER_POLICY_VERSION",
    "eligible_narrative_slots",
    "plan_generation_blocks",
    "plan_experimental_physical_region_blocks",
    "planner_accounting",
    "planner_quality_metrics",
    "require_approved_production_plan",
    "stage1_fragmentation_audit",
]
