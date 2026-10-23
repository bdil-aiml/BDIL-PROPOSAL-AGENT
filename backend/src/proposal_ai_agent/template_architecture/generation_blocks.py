"""Runtime-only provider batching contracts; no certification or factual authority."""
from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from collections import Counter

from pydantic import Field

from .fingerprints import canonical_hash
from .models import FrozenModel, ContentType


class ExecutionStrategy(str, Enum):
    SINGLE_DESTINATION = "SINGLE_DESTINATION"
    GENERATION_BLOCK = "GENERATION_BLOCK"


class GenerationBlock(FrozenModel):
    block_id: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    destination_ids: tuple[str, ...] = Field(min_length=1)


class GenerationBlockPlan(FrozenModel):
    template_id: str
    template_version: str
    package_hash: str
    block_plan_version: str
    block_plan_hash: str
    max_prompt_chars: int = Field(gt=0, le=140000)
    max_output_tokens: int = Field(gt=0, le=7200)
    blocks: tuple[GenerationBlock, ...]

    @classmethod
    def load(cls, path: str | Path):
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def validate_package(self, package):
        body = self.model_dump(mode="json", exclude={"block_plan_hash"})
        if canonical_hash(body) != self.block_plan_hash:
            raise ValueError("block plan hash mismatch")
        identity = package.manifest.identity
        if (self.template_id, self.template_version, self.package_hash) != (
            identity.template_id, identity.template_version, package.manifest.package_hash
        ):
            raise ValueError("stale block plan: approved package identity mismatch")
        expected = {s.slot_id for s in package.slot_contracts
                    if package.binding(s.binding_id).value_owner == "LLM_WORDING"}
        actual = [s for b in self.blocks for s in b.destination_ids]
        if set(actual) != expected or any(n != 1 for n in Counter(actual).values()):
            raise ValueError("block plan must cover all and only LLM destinations exactly once")
        if len({b.block_id for b in self.blocks}) != len(self.blocks):
            raise ValueError("duplicate block identity")
        if any(package.slot(s).content_type is not ContentType.NARRATIVE for s in actual):
            raise ValueError("only narrative output semantics may be batched")


BLOCK_RULES = """AUTHOR EACH DESTINATION IN ITS OWN CLOSED EVIDENCE WORLD.
Evidence is scoped to its destination. Do not use Destination A evidence to write
Destination B. Every claim in B must be supported by B's own VERIFIED FACTS ONLY.
Shared evidence must appear explicitly in both authorized envelopes.
Style guidance is STYLE_REFERENCE_ONLY and is never factual evidence.
The following JSON destinations contain individually rendered narrative_v3 contracts.
Follow each contract for the content string, including all grounding and length rules.
Return only a JSON object with results: one {destination_ref, content} for every
requested destination, with no extras or duplicates. The outer JSON wrapper is the
only exception to each contract's plain-prose output rule.
destination_ref is opaque routing metadata only: never include it, internal IDs,
slot indexes or inferred numbering in prose. Do not use sibling generated prose
as evidence. No common factual evidence pool exists.
"""

BLOCK_RESPONSE_SCHEMA = {
    "type": "object", "required": ["results"], "properties": {
        "results": {"type": "array", "items": {
            "type": "object", "required": ["destination_ref", "content"],
            "properties": {"destination_ref": {"type": "string"},
                           "content": {"type": "string"}},
        }}
    }
}


def block_policy_fingerprint():
    return canonical_hash({"rules": BLOCK_RULES, "schema": BLOCK_RESPONSE_SCHEMA,
                           "version": "production_batch_v1"})


def parse_block_response(text: str, requested: set[str]) -> dict[str, str]:
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result
    data = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != {"results"} or not isinstance(data["results"], list):
        raise ValueError("invalid block response envelope")
    outputs = {}
    for item in data["results"]:
        if not isinstance(item, dict) or set(item) != {"destination_ref", "content"}:
            raise ValueError("invalid block result")
        ref = item["destination_ref"]
        if not isinstance(ref, str) or ref not in requested or ref in outputs:
            raise ValueError("unexpected or duplicate destination")
        if not isinstance(item["content"], str):
            raise ValueError("content must be prose")
        outputs[ref] = item["content"]
    # Missing outputs remain unresolved; valid siblings can still be accepted.
    return outputs
