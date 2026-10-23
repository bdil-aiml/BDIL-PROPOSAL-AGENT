from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path

import pytest

from proposal_ai_agent.template_architecture.benchmark import NarrativeValidator
from proposal_ai_agent.template_architecture.e0_offline_fixtures import build_complete_facts
from proposal_ai_agent.template_architecture.models import (
    ContentType,
    LengthContract,
    ParagraphContract,
    SlotContract,
)
from proposal_ai_agent.template_architecture.provider_contracts import (
    CompletionStatus,
    ProviderResponse,
)
from proposal_ai_agent.template_architecture.quantitative_provenance import (
    ApprovedDerivationRule,
    QuantitativeClaimProvenanceEngine,
    QuantitativeClaimType,
    QuantitativeMatchStatus,
    QuantitativeOperator,
)
from proposal_ai_agent.template_architecture.registry import TemplateRegistry
from proposal_ai_agent.template_architecture.runtime import TemplateRuntime
from proposal_ai_agent.template_architecture.validated_generation import (
    ValidatedTemplateGenerationService,
)


ROOT = Path(__file__).resolve().parents[1]
SLOT = SlotContract(
    slot_id="section_8_2",
    display_name="Section 8.2 Milestone 1",
    semantic_role="milestone_1_body",
    content_type=ContentType.NARRATIVE,
    purpose="Describe Milestone 1 in Section 8.2.",
    required_facts=(),
    coverage_requirements=("milestone delivery",),
    length=LengthContract(min_words=0, preferred_words=20, max_words=200),
    paragraphs=ParagraphContract(min=1, preferred=1, max=2),
    binding_id="binding_999",
)
ENGINE = QuantitativeClaimProvenanceEngine()


def _validate(
    narrative: str,
    selected_facts: dict[str, object],
    *,
    rules: tuple[ApprovedDerivationRule, ...] = (),
):
    index = ENGINE.build_evidence_index(
        selected_facts=selected_facts,
        slot=SLOT,
        derivation_rules=rules,
    )
    return ENGINE.validate(
        narrative=narrative,
        selected_facts=selected_facts,
        slot=SLOT,
        evidence_index=index,
    )


def _only(narrative: str, selected_facts: dict[str, object], **kwargs):
    result = _validate(narrative, selected_facts, **kwargs)
    assert len(result.claims) == 1
    return result.claims[0]


def test_direct_and_hyphen_normalized_measurements_pass() -> None:
    exact = _only("The operating range is 20 km.", {"operating_range": "20 km"})
    normalized = _only("The operating range is 20-km.", {"operating_range": "20 km"})
    assert exact.match_status is QuantitativeMatchStatus.EXACT
    assert normalized.match_status is QuantitativeMatchStatus.NORMALIZED_EQUIVALENT
    assert exact.claim.normalized_value == "20000"
    assert exact.claim.normalized_unit == "meter"


@pytest.mark.parametrize(
    ("generated", "fact"),
    [
        ("The operating range is 20000 m.", "20 km"),
        ("The duration is 1 hour.", "60 minutes"),
        ("The response time is 1000 ms.", "1 second"),
        ("The power is 1000 W.", "1 kW"),
        ("The distance is 1e3 m.", "1 km"),
        ("The duration is 1/2 hour.", "30 minutes"),
    ],
)
def test_unit_and_exact_numeric_equivalence(generated: str, fact: str) -> None:
    evidence = _only(generated, {"verified_value": fact})
    assert evidence.supported
    assert evidence.match_status is QuantitativeMatchStatus.UNIT_EQUIVALENT


def test_decimal_equality_never_uses_binary_float() -> None:
    evidence = _only("The voltage is 0.3 V.", {"voltage": "0.300 V"})
    assert evidence.supported
    assert evidence.claim.numeric_value == Decimal("0.3")


def test_negative_and_multiplication_scientific_notation_are_deterministic() -> None:
    negative = _only("The temperature is -10 degC.", {"temperature": "-10 degC"})
    scientific = _only("The distance is 1×10^3 m.", {"distance": "1 km"})
    assert negative.supported
    assert scientific.supported
    assert scientific.claim.numeric_value == Decimal("1000")


@pytest.mark.parametrize(
    "quantity",
    [
        "10 m/s", "36 km/h", "1 W", "1 kW", "1 V", "1 A", "1 Wh",
        "1 kWh", "1 Hz", "1 MHz", "1 GHz", "1 bps", "1 Mbps", "1 Gbps",
        "1 kg/m3", "1 m2", "1 m3", "1 N", "1 Nm", "1 Pa", "1 bar",
        "20 °C", "1 degree", "1000 rpm",
    ],
)
def test_requested_physical_and_compound_units_resolve(quantity: str) -> None:
    evidence = _only(f"The verified value is {quantity}.", {"verified_value": quantity})
    assert evidence.supported
    assert evidence.claim.claim_type in {
        QuantitativeClaimType.MEASUREMENT,
        QuantitativeClaimType.DURATION,
    }
    assert evidence.claim.normalized_value is not None
    assert evidence.claim.normalized_unit is not None


def test_counts_are_semantically_bound() -> None:
    supported = _only("The plan uses 3 prototypes.", {"prototype_count": 3})
    unsupported = _only("The plan uses 3 prototypes.", {"facility_count": 3})
    assert supported.supported
    assert supported.claim.claim_type is QuantitativeClaimType.COUNT
    assert supported.matched_fact_paths == ("prototype_count",)
    assert not unsupported.supported
    assert unsupported.rejection_reason == "NO_AUTHORIZED_SLOT_FACT"


def test_hyphenated_processor_core_count_matches_exact_evidence() -> None:
    evidence = _only(
        "Onboard compute comprises an 8-core industrial processor.",
        {"compute": "Onboard compute: 8-core industrial processor."},
    )
    assert evidence.supported
    assert evidence.claim.claim_type is QuantitativeClaimType.COUNT
    assert evidence.claim.normalized_unit == "core"


def test_multiword_count_fact_keeps_the_count_noun_semantics() -> None:
    evidence = _only(
        "The organization operates 3 facilities.",
        {"manufacturing_footprint": "3 advanced manufacturing facilities"},
    )
    assert evidence.supported
    assert evidence.claim.normalized_unit == "facility"


def test_numeric_fact_uses_explicit_sibling_unit_metadata() -> None:
    evidence = _only(
        "Propulsion peak power is 1.2 kW.",
        {"power": {"propulsion_peak_w": 1200, "unit": "W"}},
    )
    assert evidence.supported
    assert evidence.matched_fact_paths == ("power.propulsion_peak_w",)


def test_numeric_fact_can_use_a_safe_unit_suffix() -> None:
    evidence = _only("Latency remains 20 ms.", {"latency_ms": 20})
    assert evidence.supported


def test_same_magnitude_with_wrong_semantics_fails() -> None:
    result = _validate(
        "Delivery is planned within 3 months.",
        {"manufacturing_facilities": "3 facilities"},
    )
    assert not result.passed
    assert result.claims[0].claim.claim_type is QuantitativeClaimType.DURATION


def test_percentage_supported_and_hallucinated() -> None:
    supported = _only(
        "The measured success rate is 90%.",
        {"success_rate": "verified success rate 90%"},
    )
    unsupported = _only("The success rate is 90%.", {})
    assert supported.supported
    assert supported.claim.claim_type is QuantitativeClaimType.PERCENTAGE
    assert not unsupported.supported


def test_ratio_range_and_tolerance() -> None:
    ratio = _only("The mix uses a 3:1 ratio.", {"mix_ratio": "3:1"})
    bounded = _only("The payload range is 10–15 kg.", {"payload": "10 to 15 kg"})
    tolerance = _only("The latency is 20 ± 2 ms.", {"latency": "20 +/- 2 ms"})
    assert ratio.supported and ratio.claim.claim_type is QuantitativeClaimType.RATIO
    assert bounded.supported and bounded.claim.claim_type is QuantitativeClaimType.RANGE
    assert tolerance.supported and tolerance.claim.claim_type is QuantitativeClaimType.TOLERANCE
    assert tolerance.claim.secondary_value == Decimal("2")


def test_range_is_not_authorized_by_a_single_maximum() -> None:
    evidence = _only("Payload is between 10 and 15 kg.", {"maximum_payload": "maximum 10 kg"})
    assert not evidence.supported


def test_comparator_direction_is_preserved() -> None:
    passing = _only("Latency is <= 20 ms.", {"latency": "<= 20 ms"})
    failing = _only("Latency is >= 20 ms.", {"latency": "<= 20 ms"})
    assert passing.supported
    assert passing.claim.operator is QuantitativeOperator.LTE
    assert failing.match_status is QuantitativeMatchStatus.UNSUPPORTED
    assert failing.rejection_reason == "OPERATOR_OR_BOUND_MISMATCH"


def test_currency_normalization_never_converts_currencies() -> None:
    rupees = _only("The budget is ₹5 crore.", {"budget": "INR 5 crore"})
    dollars = _only("The budget is USD 1 million.", {"budget": "INR 10 lakh"})
    assert rupees.supported
    assert rupees.claim.normalized_value == "50000000"
    assert rupees.claim.currency == "INR"
    assert not dollars.supported


def test_date_year_and_period_are_typed_and_evidence_bound() -> None:
    full_date = _only("Delivery is 21 August 2026.", {"delivery_date": "21 August 2026"})
    year = _only("Delivery is in 2026.", {"delivery_year": 2026})
    quarter = _only("Delivery is planned for Q3 2026.", {"delivery_period": "Q3 2026"})
    invented = _only("Delivery is in 2027.", {"delivery_year": 2026})
    assert full_date.supported and full_date.claim.claim_type is QuantitativeClaimType.DATE
    assert year.supported and year.claim.claim_type is QuantitativeClaimType.YEAR
    assert quarter.supported and quarter.claim.claim_type is QuantitativeClaimType.PERIOD
    assert not invented.supported


@pytest.mark.parametrize(
    "identifier",
    ["TRL 6", "AES-256", "IP67", "C-130J", "T-90", "Mi-17", "Mk II", "5G", "Wi-Fi 6", "MIL-STD-810", "DO-160", "ISO 9001", "Version 1.0.0"],
)
def test_digit_bearing_identifiers_are_typed_and_evidence_bound(identifier: str) -> None:
    supported = _only(f"The selected designation is {identifier}.", {"designation": identifier})
    unsupported = _only(f"The selected designation is {identifier}.", {})
    assert supported.supported
    assert supported.match_status is QuantitativeMatchStatus.ALLOWED_IDENTIFIER
    assert not unsupported.supported


def test_current_and_target_trl_in_one_evidence_sentence_match_separately() -> None:
    result = _validate(
        (
            "The current baseline is TRL 4, reflecting technology validated in the lab. "
            "The project target at completion is TRL 6, representing technology "
            "demonstrated in a relevant environment."
        ),
        {
            "readiness": (
                "Current TRL: 4 (technology validated in lab); Target at completion: "
                "TRL 6 (technology demonstrated in relevant environment)."
            )
        },
    )
    trl_claims = [item for item in result.claims if item.claim.claim_type is QuantitativeClaimType.TRL]
    assert [item.claim.normalized_value for item in trl_claims] == ["4", "6"]
    assert all(item.supported for item in trl_claims)
    assert result.passed


def test_nearest_authority_cue_owns_each_quantity_in_a_shared_clause() -> None:
    result = _validate(
        (
            "The platform incorporates a battery runtime target of 4 hours of "
            "continuous operation to support a planned inspection mission duration "
            "of 3.5 hours."
        ),
        {
            "mission": (
                "Battery runtime target 4 hours continuous operation; planned "
                "inspection mission duration 3.5 hours."
            )
        },
    )
    assert result.passed


def test_identifier_digits_are_not_emitted_as_separate_quantities() -> None:
    claims = ENGINE.extract_claims("AES-256 and Version 1.0.0 are selected.")
    assert len(claims) == 2
    assert {claim.claim_type for claim in claims} == {
        QuantitativeClaimType.RATING_IDENTIFIER,
        QuantitativeClaimType.VERSION,
    }


def test_resolution_identifier_prose_by_matches_multiplication_sign_evidence() -> None:
    """Prose 'N by M' must bind to evidence written with × / x (not split into quantities)."""
    evidence = {
        "integration": (
            "Integrates a multi-axis stabilized gimbal, 4K EO camera, "
            "640 × 512-class thermal sensor, payload controller."
        )
    }
    narrative = (
        "The integration includes a multi-axis stabilized gimbal, 4K EO camera, "
        "640 by 512-class thermal sensor, and payload controller."
    )
    result = _validate(narrative, evidence)
    resolution = [
        item
        for item in result.claims
        if item.claim.claim_type is QuantitativeClaimType.RATING_IDENTIFIER
        and "640" in (item.claim.identifier_value or "")
    ]
    assert len(resolution) == 1
    assert resolution[0].match_status is QuantitativeMatchStatus.ALLOWED_IDENTIFIER
    assert result.passed
    # Must not emit bare 640 / 512 quantity splits beside the identifier.
    surfaces = {item.claim.surface_text for item in result.claims}
    assert "640 by" not in surfaces
    assert "512-class" not in surfaces


def test_resolution_identifier_unsupported_matrix_still_hard_fails() -> None:
    evidence = {"integration": "640 × 512-class thermal sensor"}
    result = _validate("Payload uses a 1024 by 768-class thermal sensor.", evidence)
    assert not result.passed
    unsupported = [item for item in result.claims if not item.supported]
    assert unsupported
    assert any("1024" in (item.claim.surface_text or "") for item in unsupported)


def test_module_label_is_structure_not_count_when_evidence_path_names_module() -> None:
    result = _validate(
        (
            "Module 5 supports regulated avionics power together with payload "
            "power distribution."
        ),
        {
            "module_facts.module_5.introduction.1": (
                "Supports regulated avionics power, payload power distribution, "
                "current/voltage monitoring, thermal monitoring, protective "
                "shutdown reporting and reserve-power management."
            )
        },
    )
    module_claims = [
        item
        for item in result.claims
        if item.claim.claim_type is QuantitativeClaimType.STRUCTURAL_NUMBER
    ]
    assert len(module_claims) == 1
    assert module_claims[0].match_status is QuantitativeMatchStatus.ALLOWED_STRUCTURE
    assert result.passed
    assert not any(item.claim.surface_text == "5 supports" for item in result.claims)


def test_module_label_wrong_module_still_hard_fails() -> None:
    result = _validate(
        "Module 9 supports regulated avionics power.",
        {
            "module_facts.module_5.introduction.1": (
                "Supports regulated avionics power and payload power distribution."
            )
        },
    )
    assert not result.passed


def test_bare_count_supports_still_hard_fails_without_module_structure() -> None:
    result = _validate("The arrangement provides 5 supports for the payload.", {})
    assert not result.passed


def test_structural_numbers_require_slot_semantics() -> None:
    milestone = _only("Milestone 1 begins with design.", {})
    section = _only("Section 8.2 describes delivery.", {})
    arbitrary = _only("Milestone 7 begins with design.", {})
    assert milestone.match_status is QuantitativeMatchStatus.ALLOWED_STRUCTURE
    assert section.match_status is QuantitativeMatchStatus.ALLOWED_STRUCTURE
    assert not arbitrary.supported


def test_structural_number_does_not_hide_an_unsupported_count() -> None:
    result = _validate("Milestone 1 will deliver 3 units.", {})
    assert len(result.claims) == 2
    assert result.claims[0].match_status is QuantitativeMatchStatus.ALLOWED_STRUCTURE
    assert result.claims[1].claim.claim_type is QuantitativeClaimType.COUNT
    assert not result.claims[1].supported
    assert not result.passed


def _power_rule(expression: str = "voltage * current") -> ApprovedDerivationRule:
    return ApprovedDerivationRule(
        formula_id="electrical_power_v1",
        expression=expression,
        input_fact_paths={"voltage": "voltage", "current": "current"},
        output_unit="W",
    )


def test_only_an_explicit_approved_derivation_authorizes_a_result() -> None:
    facts = {"voltage": "24 V", "current": "5 A"}
    supported = _only("Calculated power is 120 W.", facts, rules=(_power_rule(),))
    wrong = _only("Calculated power is 150 W.", facts, rules=(_power_rule(),))
    unapproved = _only("Calculated power is 120 W.", facts)
    assert supported.match_status is QuantitativeMatchStatus.DERIVED_SUPPORTED
    assert supported.derivation is not None
    assert supported.derivation.formula_id == "electrical_power_v1"
    assert supported.derivation.input_fact_paths == ("voltage", "current")
    assert supported.derivation.operation == "MULT"
    assert not wrong.supported
    assert not unapproved.supported


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os')",
        "voltage.real",
        "voltage[0]",
        "(lambda: voltage)()",
        "sum([voltage, current])",
    ],
)
def test_safe_ast_rejects_executable_or_unapproved_nodes(expression: str) -> None:
    facts = {"voltage": "24 V", "current": "5 A"}
    evidence = _only("Calculated power is 120 W.", facts, rules=(_power_rule(expression),))
    assert not evidence.supported
    assert evidence.derivation is None


def test_unknown_physical_unit_is_unresolved_and_fails_closed() -> None:
    evidence = _only("The flux is 20 quux.", {"flux": "20 quux"})
    assert evidence.match_status is QuantitativeMatchStatus.UNRESOLVED
    assert not evidence.supported


def test_authority_upgrade_is_rejected() -> None:
    proposed = _only(
        "The proposed latency target is < 20 ms.",
        {"latency": "proposed latency target < 20 ms"},
    )
    upgraded = _only(
        "The system achieves < 20 ms latency.",
        {"latency": "proposed latency target < 20 ms"},
    )
    assert proposed.supported
    assert not upgraded.supported
    assert upgraded.rejection_reason == "FACTUAL_AUTHORITY_UPGRADE"


def test_unselected_whole_input_fact_cannot_authorize_a_claim() -> None:
    selected = {"scope": "design only"}
    whole_user_json = {**selected, "unselected_range": "20 km"}
    selected_result = _only("The range is 20 km.", selected)
    whole_result = _only("The range is 20 km.", whole_user_json)
    assert not selected_result.supported
    assert whole_result.supported


def test_evidence_contains_span_context_paths_and_reason() -> None:
    narrative = "Testing precedes a 7 km unsupported flight range."
    evidence = _only(narrative, {"scope": "testing"})
    assert narrative[evidence.claim.start_offset:evidence.claim.end_offset] == evidence.claim.surface_text
    assert "flight range" in evidence.claim.semantic_context
    assert evidence.candidate_fact_paths == ()
    assert evidence.matched_fact_paths == ()
    assert evidence.rejection_reason == "NO_AUTHORIZED_SLOT_FACT"


def test_existing_validator_keeps_external_failure_code_and_adds_evidence() -> None:
    result = NarrativeValidator().validate(
        slot=SLOT,
        selected_facts={"scope": "Milestone delivery is planned."},
        raw_output=(
            "Milestone delivery is planned. "
            "Testing includes an unsupported 7 km range."
        ),
    )
    assert "UNSUPPORTED_QUANTITY" in result.failures
    assert result.quantitative_evidence
    report = result.report()
    assert report["unsupported_quantity"] == "FAIL"
    assert report["quantitative_evidence"][0]["match_status"] == "UNSUPPORTED"


def test_prebuilt_evidence_index_is_reused_across_validations() -> None:
    class CountingEngine(QuantitativeClaimProvenanceEngine):
        def __init__(self) -> None:
            self.build_calls = 0

        def build_evidence_index(self, **kwargs):
            self.build_calls += 1
            return super().build_evidence_index(**kwargs)

    engine = CountingEngine()
    validator = NarrativeValidator(engine)
    facts = {"operating_range": "20 km", "coverage": "Milestone delivery is planned."}
    index = validator.build_quantitative_evidence_index(slot=SLOT, selected_facts=facts)
    for output in (
        "Milestone delivery is planned. The operating range is 20 km.",
        "Milestone delivery is planned. The operating range is 20000 m.",
    ):
        validator.validate(
            slot=SLOT,
            selected_facts=facts,
            raw_output=output,
            quantitative_evidence_index=index,
        )
    assert engine.build_calls == 1


def test_validated_generation_reuses_one_index_for_initial_and_repair() -> None:
    package = TemplateRegistry(ROOT / "template_registry").load("project_pru", "1.0.0")
    facts = build_complete_facts(package.slot_contracts)

    class RecordingValidator:
        def __init__(self) -> None:
            self.build_calls = 0
            self.index = object()
            self.received_indexes: list[object] = []

        def build_quantitative_evidence_index(self, **kwargs):
            self.build_calls += 1
            return self.index

        def validate(self, **kwargs):
            from proposal_ai_agent.template_architecture.benchmark import (
                NarrativeValidationResult,
            )

            self.received_indexes.append(kwargs["quantitative_evidence_index"])
            raw = kwargs["raw_output"]
            failures = ("WORD_COUNT_BELOW_MINIMUM",) if len(self.received_indexes) == 1 else ()
            return NarrativeValidationResult(
                failures=failures,
                normalized_output=raw,
                word_count=len(raw.split()),
                paragraph_count=1,
                missing_coverage=(),
            )

    class Provider:
        provider_id = "mock"
        model = "mock-model"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, request):
            self.calls += 1
            return ProviderResponse(
                text="short" if self.calls == 1 else "accepted repaired narrative",
                completion_status=CompletionStatus.COMPLETE,
                stop_reason=CompletionStatus.COMPLETE,
                provider_attempts=1,
                provider=self.provider_id,
                model=self.model,
            )

    validator = RecordingValidator()
    result = ValidatedTemplateGenerationService(
        TemplateRuntime(TemplateRegistry(ROOT / "template_registry")),
        Provider(),
        validator=validator,  # type: ignore[arg-type]
    ).generate_slot("project_pru", "1.0.0", "integration_timeline", facts)
    assert result["repair_used"] is True
    assert result["model_call_count"] == 2
    assert validator.build_calls == 1
    assert validator.received_indexes == [validator.index, validator.index]


def test_postposed_target_quantity_matches_target_evidence() -> None:
    evidence = {
        "metrics": (
            "Metrics tracked: platform mass vs. target 95 kg; payload capacity 25 kg; "
            "runtime vs. 4-hour target."
        )
    }
    supported = _validate(
        "Monitoring tracks platform mass against a 95 kg target and runtime against a 4-hour target.",
        evidence,
    )
    assert supported.passed
    assert all(item.supported for item in supported.claims)


def test_quantity_mutation_95_to_105_kg_fails() -> None:
    evidence = {"metrics": "platform mass vs. target 95 kg; runtime vs. 4-hour target."}
    mutated = _validate(
        "Monitoring tracks platform mass against a 105 kg target.",
        evidence,
    )
    assert not mutated.passed
    assert any(
        item.claim.surface_text.endswith("105 kg") and not item.supported
        for item in mutated.claims
    )


def test_quantity_mutation_4_hours_to_6_hours_fails() -> None:
    evidence = {"metrics": "runtime vs. 4-hour target."}
    mutated = _validate(
        "Energy management monitors system runtime against a 6-hour target.",
        evidence,
    )
    assert not mutated.passed
    assert any("6" in item.claim.surface_text and not item.supported for item in mutated.claims)


def test_weeks_of_system_integration_is_duration_not_count() -> None:
    evidence = {
        "roadmap": "Phase 4: System integration (4 weeks, TRL 5 to TRL 6)."
    }
    result = _validate(
        "Phase 4 advances through 4 weeks of system integration from TRL 5 to TRL 6.",
        evidence,
    )
    week_claims = [
        item for item in result.claims
        if item.claim.claim_type is QuantitativeClaimType.DURATION
        and item.claim.normalized_unit == "second"
        and item.claim.normalized_value == "2419200"
    ]
    assert week_claims, [item.claim.model_dump(mode="json") for item in result.claims]
    assert all(item.supported for item in week_claims)
    assert not any(
        item.claim.claim_type is QuantitativeClaimType.COUNT
        and "weeks of system" in item.claim.surface_text.casefold()
        for item in result.claims
    )
    assert result.passed


@pytest.mark.parametrize(
    "claim_phrase",
    [
        "target TRL 6",
        "targeted TRL 6",
        "targeting TRL 6",
        "targets TRL 6",
    ],
)
def test_target_language_paraphrases_match_selected_trl_target(claim_phrase: str) -> None:
    """Generic TARGET markers: target/targets/targeted/targeting are equivalent."""
    evidence = {
        "objective": (
            "Current representative maturity is TRL 4; "
            "target maturity after programme completion is TRL 6."
        )
    }
    result = _validate(
        f"Current representative maturity is TRL 4, with the programme {claim_phrase} by completion.",
        evidence,
    )
    trl6 = [
        item
        for item in result.claims
        if item.claim.claim_type is QuantitativeClaimType.TRL
        and item.claim.normalized_value == "6"
    ]
    assert len(trl6) == 1
    assert trl6[0].supported
    assert result.passed


def test_target_language_paraphrases_match_selected_measurement_target() -> None:
    """Non-TRL TARGET paraphrase must also be recognized generically."""
    evidence = {"range": "target line-of-sight range is 25 km"}
    for phrase in (
        "target 25 km range",
        "targeted 25 km range",
        "targeting 25 km range",
        "targets 25 km range",
    ):
        result = _validate(f"The programme is {phrase} under suitable conditions.", evidence)
        assert result.passed, phrase
        assert all(item.supported for item in result.claims)


def test_wrong_target_trl_still_hard_fails() -> None:
    evidence = {
        "objective": "target maturity after programme completion is TRL 6"
    }
    result = _validate(
        "The programme is targeting TRL 7 by completion.",
        evidence,
    )
    assert not result.passed
    unsupported = [item for item in result.claims if not item.supported]
    assert unsupported
    assert any(item.claim.surface_text == "TRL 7" for item in unsupported)


def test_targeting_quantity_absent_from_selected_facts_still_hard_fails() -> None:
    evidence = {"scope": "design and integration only"}
    result = _validate(
        "The programme is targeting 40 km range under suitable conditions.",
        evidence,
    )
    assert not result.passed
    assert any(
        "40" in item.claim.surface_text and not item.supported for item in result.claims
    )


def test_identifier_authority_mismatch_reason_when_present_but_incompatible() -> None:
    """When the identifier exists but authority cannot match, do not claim absence."""
    from proposal_ai_agent.template_architecture.quantitative_provenance import (
        QuantitativeAuthority,
    )

    # Observed claim vs target-only fact: present in index, authority incompatible.
    evidence = {"readiness": "target maturity after programme completion is TRL 6"}
    result = _validate("The system has achieved TRL 6 in flight.", evidence)
    trl6 = [
        item
        for item in result.claims
        if item.claim.claim_type is QuantitativeClaimType.TRL
        and item.claim.normalized_value == "6"
    ]
    assert len(trl6) == 1
    assert not trl6[0].supported
    assert trl6[0].candidate_fact_paths == ("readiness",)
    assert trl6[0].rejection_reason == "AUTHORITY_MISMATCH"
    assert trl6[0].claim.authority_interpretation is QuantitativeAuthority.OBSERVED


def test_paid_pru_objective_texts_pass_quantitative_validation_offline() -> None:
    """Exact persisted failed texts from job 80986b8524764c79a1923c0df270900d.

    Fixture relocated to versioned tests/fixtures/quantitative (synthetic-safe
    offline replay inputs; not a live certification artifact dependency).
    """
    extract = ROOT / "tests" / "fixtures" / "quantitative"
    texts = json.loads((extract / "objective_texts.json").read_text(encoding="utf-8"))
    selected = json.loads(
        (extract / "selected_evidence_request.json").read_text(encoding="utf-8")
    )
    for slot_id in ("project_objective_1", "project_objective_2"):
        result = _validate(texts[slot_id], selected[slot_id])
        unsupported = [
            (
                item.claim.surface_text,
                item.rejection_reason,
                item.claim.authority_interpretation,
            )
            for item in result.claims
            if not item.supported
        ]
        assert result.passed, (slot_id, unsupported)
        assert any(
            item.claim.surface_text == "TRL 6" and item.supported
            for item in result.claims
        )
