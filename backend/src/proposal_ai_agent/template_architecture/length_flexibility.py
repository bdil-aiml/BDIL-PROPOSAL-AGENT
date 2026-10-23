"""Universal narrative word-length flexibility resolver.
Single source of truth for preferred-range and hard-limit math.

Per-destination: callers pass that destination's reviewed ``target_words``
(and certified LengthContract). Never apply one global target to all slots.

Production adoption requires authorization to move this module into
``proposal_ai_agent.template_architecture.length_flexibility`` and to wire
PromptEngine / NarrativeValidator / Publisher / fingerprints.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping, Sequence

LENGTH_FLEXIBILITY_POLICY_ID = "narrative_length_flexibility_v1"
LENGTH_FLEXIBILITY_POLICY_VERSION = "1"

PREFERRED_MIN_RATIO = 0.80
NORMAL_MAX_RATIO = 1.40
EXTENDED_MAX_RATIO = 1.60

# Stock quality_diagnostics threshold for legacy packages without target_words.
LEGACY_BELOW_PREFERRED_RATIO = 0.60

LengthMode = Literal["LEGACY_CERTIFIED", "FLEXIBLE_TARGET"]
WordBand = Literal[
    "below_hard_min",
    "below_preferred",
    "within_preferred",
    "within_extended",
    "above_hard_max",
    "not_applicable",
]


def _round_words(value: float) -> int:
    """Deterministic half-up rounding to non-negative int."""
    if value <= 0:
        return 0
    return int(value + 0.5)


@dataclass(frozen=True, slots=True)
class EffectiveNarrativeLength:
    """Resolved limits shared by prompt, validator, and publisher.

    ``hard_max_words`` is the *effective* enforceable publication maximum.
    In FLEXIBLE_TARGET mode that is
    ``min(certified_max_words, round_half_up(1.6 * target_words))``.
    ``certified_max_words`` retains the package LengthContract.max_words.
    """

    mode: LengthMode
    content_applicable: bool
    hard_min_words: int
    hard_max_words: int
    certified_max_words: int
    target_words: int | None
    preferred_min_words: int
    preferred_max_words: int
    extended_max_words: int
    policy_id: str = LENGTH_FLEXIBILITY_POLICY_ID
    policy_version: str = LENGTH_FLEXIBILITY_POLICY_VERSION

    def fingerprint_payload(self) -> Mapping[str, object]:
        return {
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "mode": self.mode,
            "content_applicable": self.content_applicable,
            "hard_min_words": self.hard_min_words,
            "hard_max_words": self.hard_max_words,
            "certified_max_words": self.certified_max_words,
            "target_words": self.target_words,
            "preferred_min_words": self.preferred_min_words,
            "preferred_max_words": self.preferred_max_words,
            "extended_max_words": self.extended_max_words,
            "ratios": {
                "preferred_min": PREFERRED_MIN_RATIO,
                "normal_max": NORMAL_MAX_RATIO,
                "extended_max": EXTENDED_MAX_RATIO,
                "legacy_below_preferred": LEGACY_BELOW_PREFERRED_RATIO,
            },
        }

    def prompt_word_limits(self) -> Mapping[str, int | None]:
        """Exact values PromptEngine must communicate for this destination."""
        return {
            "minimum_words": self.hard_min_words,
            "preferred_words": self.target_words
            if self.target_words is not None
            else None,  # caller substitutes certified preferred_words in legacy
            "preferred_min_words": self.preferred_min_words,
            "preferred_max_words": self.preferred_max_words,
            "maximum_words": self.hard_max_words,  # effective enforceable max
            "certified_max_words": self.certified_max_words,
        }


def flexible_bounds_from_target(target_words: int) -> tuple[int, int, int]:
    """Return (preferred_min, preferred_max/normal, extended_max) from target."""
    if target_words < 1:
        raise ValueError("target_words must be >= 1 when flexibility is approved")
    preferred_min = _round_words(target_words * PREFERRED_MIN_RATIO)
    preferred_max = _round_words(target_words * NORMAL_MAX_RATIO)
    extended_max = _round_words(target_words * EXTENDED_MAX_RATIO)
    if not preferred_min <= preferred_max <= extended_max:
        raise ValueError("flexible bounds must be ordered")
    return preferred_min, preferred_max, extended_max


def resolve_narrative_length(
    *,
    content_type: str,
    min_words: int,
    preferred_words: int,
    max_words: int,
    target_words: int | None = None,
) -> EffectiveNarrativeLength:
    """Resolve per-destination limits from certified contract + optional target.

    Rules:
    - Non-narrative / exact-format destinations: not applicable.
    - ``max_words`` / ``min_words`` are certified package limits (never raised).
    - ``preferred_words`` is never treated as proof of ``target_words``.
    - ``target_words`` is opt-in reviewed metadata for *this* destination only.
    - FLEXIBLE: effective hard max = min(certified max, round_half_up(1.6 * target)).
    - Above effective hard max → WORD_COUNT_ABOVE_MAXIMUM (HARD_FAIL + repair).
    """

    ct = content_type.strip().casefold()
    certified_min = int(min_words)
    certified_max = int(max_words)
    preferred = int(preferred_words)
    if certified_min < 0 or preferred < 0 or certified_max < 0:
        raise ValueError("word limits must be non-negative")
    if not certified_min <= preferred <= certified_max:
        raise ValueError("certified length must be ordered min<=preferred<=max")

    if ct != "narrative":
        return EffectiveNarrativeLength(
            mode="LEGACY_CERTIFIED",
            content_applicable=False,
            hard_min_words=certified_min,
            hard_max_words=certified_max,
            certified_max_words=certified_max,
            target_words=None,
            preferred_min_words=preferred,
            preferred_max_words=preferred,
            extended_max_words=certified_max,
        )

    if target_words is None:
        below_floor = _round_words(preferred * LEGACY_BELOW_PREFERRED_RATIO)
        return EffectiveNarrativeLength(
            mode="LEGACY_CERTIFIED",
            content_applicable=True,
            hard_min_words=certified_min,
            hard_max_words=certified_max,
            certified_max_words=certified_max,
            target_words=None,
            preferred_min_words=below_floor,
            preferred_max_words=certified_max,
            extended_max_words=certified_max,
        )

    target = int(target_words)
    pref_lo, pref_hi, ext = flexible_bounds_from_target(target)
    # Enforceable maximum never exceeds certified max and never exceeds 160% target.
    effective_hard_max = min(certified_max, ext)
    preferred_max = min(pref_hi, effective_hard_max)
    if preferred_max < pref_lo:
        preferred_max = effective_hard_max
    return EffectiveNarrativeLength(
        mode="FLEXIBLE_TARGET",
        content_applicable=True,
        hard_min_words=certified_min,
        hard_max_words=effective_hard_max,
        certified_max_words=certified_max,
        target_words=target,
        preferred_min_words=pref_lo,
        preferred_max_words=preferred_max,
        extended_max_words=effective_hard_max,
    )


def classify_word_count(word_count: int, bounds: EffectiveNarrativeLength) -> WordBand:
    if not bounds.content_applicable:
        return "not_applicable"
    n = int(word_count)
    if n < bounds.hard_min_words:
        return "below_hard_min"
    if n > bounds.hard_max_words:
        return "above_hard_max"
    if n < bounds.preferred_min_words:
        return "below_preferred"
    if n <= bounds.preferred_max_words:
        return "within_preferred"
    # preferred_max < n <= effective hard max (== extended acceptable band)
    return "within_extended"


def hard_bound_failure_codes(word_count: int, bounds: EffectiveNarrativeLength) -> tuple[str, ...]:
    """Failures that must agree between NarrativeValidator and Publisher."""
    if not bounds.content_applicable:
        return ()
    band = classify_word_count(word_count, bounds)
    if band == "below_hard_min":
        return ("WORD_COUNT_BELOW_MINIMUM",)
    if band == "above_hard_max":
        return ("WORD_COUNT_ABOVE_MAXIMUM",)
    return ()


def publication_failure_codes(
    word_count: int,
    bounds: EffectiveNarrativeLength,
    *,
    soft_length_guidance: bool = False,
) -> tuple[str, ...]:
    """Shared Validator/Publisher hard-bound codes with soft-min handling.

    ``soft_length_guidance`` skips only WORD_COUNT_BELOW_MINIMUM.
    The effective hard maximum is never skipped.
    """
    codes = list(hard_bound_failure_codes(word_count, bounds))
    if soft_length_guidance:
        codes = [c for c in codes if c != "WORD_COUNT_BELOW_MINIMUM"]
    return tuple(codes)


def preferred_depth_warning(word_count: int, bounds: EffectiveNarrativeLength) -> bool:
    """Non-blocking preferred-depth signal (maps to BELOW_PREFERRED_DEPTH)."""
    if not bounds.content_applicable:
        return False
    return classify_word_count(word_count, bounds) == "below_preferred"


def assert_engine_contract_agreement(
    word_count: int,
    bounds: EffectiveNarrativeLength,
    *,
    soft_length_guidance: bool = False,
) -> Sequence[str]:
    """Same codes for prompt-effective max, validator, and publisher."""
    return publication_failure_codes(
        word_count, bounds, soft_length_guidance=soft_length_guidance
    )


__all__ = [
    "EXTENDED_MAX_RATIO",
    "EffectiveNarrativeLength",
    "LENGTH_FLEXIBILITY_POLICY_ID",
    "LENGTH_FLEXIBILITY_POLICY_VERSION",
    "LEGACY_BELOW_PREFERRED_RATIO",
    "NORMAL_MAX_RATIO",
    "PREFERRED_MIN_RATIO",
    "assert_engine_contract_agreement",
    "classify_word_count",
    "flexible_bounds_from_target",
    "hard_bound_failure_codes",
    "preferred_depth_warning",
    "publication_failure_codes",
    "resolve_narrative_length",
]
