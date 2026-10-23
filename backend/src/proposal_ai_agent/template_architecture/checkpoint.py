"""Atomic checkpoints and request claims for resumable generation revisions."""

from __future__ import annotations

from enum import Enum
from datetime import datetime, timezone
from math import isfinite
import os
import json
from pathlib import Path
import re
from time import sleep
from typing import Any, Mapping
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from .fingerprints import (
    RegenerationMode,
    SlotFingerprintStatus,
    SlotValueOrigin,
    aggregate_prompt_policy_fingerprint,
    canonical_input_hash,
)
from .models import FrozenModel, TemplatePackage
from .provider_contracts import CompletionStatus, ProviderFailureCategory
from .request_governor import ProviderBudgetState
from .registry import canonical_json
from .runtime import TemplateRuntime


_GENERATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SHA256 = re.compile(r"^[A-Fa-f0-9]{64}$")
# Bounded Windows replace retry for ERROR_ACCESS_DENIED (WinError 5) only.
# 7 attempts, 0.1s base, 0.8s cap: worst-case wait is 3.1s. Do not widen.
_REPLACE_RETRY_ATTEMPTS = 7
_REPLACE_RETRY_BASE_SECONDS = 0.1
_REPLACE_RETRY_MAX_SECONDS = 0.8
_RETRYABLE_WINERROR = 5


class ResumeConfigurationMismatch(ValueError):
    code = "RESUME_CONFIGURATION_MISMATCH"


class BaseGenerationConfigurationMismatch(ValueError):
    code = "BASE_GENERATION_CONFIGURATION_MISMATCH"


class SlotCheckpointStatus(str, Enum):
    PENDING = "PENDING"
    VALIDATED = "VALIDATED"
    FAILED_PROVIDER = "FAILED_PROVIDER"
    FAILED_CONTENT = "FAILED_CONTENT"


class GenerationJobStatus(str, Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ResumeFingerprint(FrozenModel):
    template_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    template_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    template_hash: str = Field(pattern=r"^[A-Fa-f0-9]{64}$")
    input_hash: str = Field(pattern=r"^[A-Fa-f0-9]{64}$")
    prompt_policy_version: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    provider_execution_fingerprint: str = "legacy"


class ProviderCallDiagnostics(FrozenModel):
    """Safe, provider-neutral execution evidence for one model response."""

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    visible_output_budget: int | None = Field(default=None, ge=1)
    provider_execution_budget: int | None = Field(default=None, ge=1)
    prompt_token_count: int | None = Field(default=None, ge=0)
    candidate_token_count: int | None = Field(default=None, ge=0)
    thoughts_token_count: int | None = Field(default=None, ge=0)
    total_token_count: int | None = Field(default=None, ge=0)
    completion_status: CompletionStatus
    raw_finish_reason: str | None = Field(default=None, max_length=256)
    request_duration_seconds: float | None = Field(default=None, ge=0)
    provider_attempt_count: int = Field(ge=0, le=3)
    provider_failure_category: ProviderFailureCategory | None = None
    provider_failure_code: str | None = Field(default=None, max_length=128)
    provider_status_code: int | None = Field(default=None, ge=100, le=599)
    provider_metrics: dict[str, Any] = Field(default_factory=dict)

    @field_validator("provider_metrics")
    @classmethod
    def validate_safe_provider_metrics(cls, value: Mapping[str, Any]) -> dict[str, Any]:
        result = dict(value)
        _validate_safe_metric_mapping(result)
        return result


class SlotCheckpoint(FrozenModel):
    slot_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    status: SlotCheckpointStatus
    origin: SlotValueOrigin | None = None
    slot_generation_fingerprint: str | None = Field(
        default=None, pattern=r"^[A-Fa-f0-9]{64}$"
    )
    fingerprint_status: SlotFingerprintStatus = SlotFingerprintStatus.DIRTY
    accepted_value: str | None = None
    omission_action: str | None = None
    failure_codes: tuple[str, ...] = ()
    word_count: int = Field(default=0, ge=0)
    paragraph_count: int = Field(default=0, ge=0)
    initial_validation: str = Field(default="PENDING", pattern=r"^(PENDING|PASS|FAIL)$")
    initial_validation_codes: tuple[str, ...] = ()
    final_validation: str = Field(default="PENDING", pattern=r"^(PENDING|PASS|FAIL)$")
    severity_policy_id: str | None = None
    severity_policy_version: str | None = None
    severity_disposition: str | None = Field(
        default=None, pattern=r"^(PASS|REVIEW|HARD_FAIL)$"
    )
    review_findings: tuple[str, ...] = ()
    hard_fail_findings: tuple[str, ...] = ()
    unmapped_findings: tuple[str, ...] = ()
    model_call_count: int = Field(default=0, ge=0)
    provider_attempt_count: int = Field(default=0, ge=0)
    content_repair_count: int = Field(default=0, ge=0)
    historical_model_call_count: int = Field(default=0, ge=0)
    historical_provider_attempt_count: int = Field(default=0, ge=0)
    provider_diagnostics: tuple[ProviderCallDiagnostics, ...] = ()
    block_initial_received: bool = False
    pending_block_output: str | None = None
    block_repair_started: bool = False
    logical_block_id: str | None = None
    execution_chunk_id: str | None = None

    @model_validator(mode="after")
    def validate_state(self) -> "SlotCheckpoint":
        if self.status is SlotCheckpointStatus.VALIDATED:
            if not isinstance(self.accepted_value, str) or (not self.accepted_value.strip() and self.omission_action != "BLANK"):
                raise ValueError("validated checkpoint slots require an accepted value")
            if self.failure_codes:
                raise ValueError("validated checkpoint slots cannot retain failure codes")
            if self.final_validation not in {"PASS", "PENDING"}:
                raise ValueError("validated checkpoint slot has failed validation evidence")
            if self.severity_disposition == "HARD_FAIL":
                raise ValueError("validated checkpoint slots cannot carry HARD_FAIL disposition")
            if self.hard_fail_findings:
                raise ValueError("validated checkpoint slots cannot retain hard-fail findings")
            if self.severity_disposition == "REVIEW" and not self.review_findings:
                raise ValueError("REVIEW disposition requires persisted review findings")
            if self.review_findings and self.severity_disposition != "REVIEW":
                raise ValueError("review findings require REVIEW disposition")
        elif self.accepted_value is not None:
            raise ValueError("only validated checkpoint slots may retain accepted values")
        if self.origin is SlotValueOrigin.REUSED_VALIDATED:
            if self.status is not SlotCheckpointStatus.VALIDATED:
                raise ValueError("only validated slots may have reused origin")
            if self.fingerprint_status is not SlotFingerprintStatus.CLEAN_REUSABLE:
                raise ValueError("reused slots require a matching fingerprint")
            if self.model_call_count or self.provider_attempt_count:
                raise ValueError("reused slots cannot contain new provider calls")
        return self


_SENSITIVE_METRIC_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "auth_header",
    "credential",
    "credentials",
    "secret",
    "password",
    "access_token",
    "refresh_token",
    "bearer_token",
    "prompt",
    "system_prompt",
    "user_prompt",
    "raw_http",
    "raw_request",
    "http_request",
    "request_body",
    "response_body",
    "thought_text",
    "reasoning_text",
    "chain_of_thought",
}

# Bounded identity / status strings only — never prompts or bodies.
_SAFE_STRING_METRIC_KEYS = frozenset({"provider_request_id", "stop_reason"})
_SAFE_STRING_METRIC_MAX_LEN = 256


def validate_billing_snapshot(kind: str, value: Any) -> dict[str, Any]:
    """Closed non-secret cost metadata; arbitrary nested strings stay forbidden."""
    from urllib.parse import urlsplit
    from datetime import date
    if not isinstance(value, Mapping):
        raise ValueError("invalid billing snapshot")
    expected = {"model", "source", "rates_usd_per_m"} if kind == "pricing_snapshot" else {"inr_per_usd", "date", "source"}
    if set(value) != expected:
        raise ValueError("invalid billing snapshot fields")
    source = value.get("source")
    if not isinstance(source, str) or len(source) > 512:
        raise ValueError("invalid billing source")
    url = urlsplit(source)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("billing source must be a public HTTPS citation without credentials/query")
    if kind == "pricing_snapshot":
        model = value.get("model")
        rates = value.get("rates_usd_per_m")
        if not isinstance(model, str) or not re.fullmatch(r"claude-[a-zA-Z0-9.-]{1,80}", model):
            raise ValueError("invalid billing model")
        if not isinstance(rates, Mapping) or set(rates) != {"input", "output", "cache_write_5m", "cache_write_1h", "cache_read"}:
            raise ValueError("complete rate snapshot required")
        numbers = {}
        for key, item in rates.items():
            if isinstance(item, bool):
                raise ValueError("invalid billing rate")
            try:
                number = float(item)
            except (ValueError, TypeError, OverflowError):
                raise ValueError("invalid billing rate") from None
            if not isfinite(number) or number < 0:
                raise ValueError("invalid billing rate")
            numbers[key] = number
        return {"model": model, "source": source, "rates_usd_per_m": numbers}
    try:
        day = date.fromisoformat(value["date"])
        rate = float(value["inr_per_usd"])
    except (ValueError, TypeError, OverflowError):
        raise ValueError("invalid FX snapshot") from None
    if isinstance(value["inr_per_usd"], bool) or not isfinite(rate) or rate <= 0:
        raise ValueError("invalid FX rate")
    return {"source": source, "date": day.isoformat(), "inr_per_usd": rate}


def _validate_safe_metric_mapping(value: Mapping[str, Any]) -> None:
    for key, item in value.items():
        normalized = str(key).casefold().strip()
        if normalized in {"pricing_snapshot", "fx_snapshot"}:
            validate_billing_snapshot(normalized, item)
            continue
        if normalized in _SENSITIVE_METRIC_KEYS:
            raise ValueError(f"unsafe provider metric key: {key}")
        if isinstance(item, str):
            if normalized not in _SAFE_STRING_METRIC_KEYS:
                raise ValueError(f"unsafe string provider metric key: {key}")
            if len(item) > _SAFE_STRING_METRIC_MAX_LEN:
                raise ValueError(f"provider metric string too long: {key}")
            continue
        _validate_safe_metric_value(item)


def _validate_safe_metric_value(value: Any) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError("provider metrics must contain finite numbers")
        return
    if isinstance(value, Mapping):
        _validate_safe_metric_mapping(value)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_safe_metric_value(item)
        return
    raise ValueError(
        "provider metrics may contain only numeric, boolean, null, "
        "or allowlisted short identity strings"
    )


class GenerationCheckpoint(FrozenModel):
    schema_version: str = "2.0"
    generation_id: str = Field(min_length=1)
    base_generation_id: str | None = None
    generation_request_fingerprint: str | None = Field(
        default=None, pattern=r"^[A-Fa-f0-9]{64}$"
    )
    job_status: GenerationJobStatus = GenerationJobStatus.RUNNING
    regeneration_mode: RegenerationMode = RegenerationMode.AUTO_CHANGED_SLOTS
    forced_slot_ids: tuple[str, ...] = ()
    fingerprint: ResumeFingerprint
    slots: dict[str, SlotCheckpoint]
    safety_outcome: dict[str, Any] = Field(default_factory=dict)
    sparse_slot_ids: tuple[str, ...] = ()
    provider_budget: ProviderBudgetState | None = None

    @model_validator(mode="after")
    def validate_slots(self) -> "GenerationCheckpoint":
        if not self.slots:
            raise ValueError("checkpoint must contain slot states")
        if any(key != value.slot_id for key, value in self.slots.items()):
            raise ValueError("checkpoint slot keys and IDs must agree")
        if self.base_generation_id == self.generation_id:
            raise ValueError("a generation cannot use itself as its base")
        if len(self.forced_slot_ids) != len(set(self.forced_slot_ids)):
            raise ValueError("forced slot IDs must be unique")
        return self


class GenerationRequestClaim(FrozenModel):
    generation_request_fingerprint: str = Field(pattern=r"^[A-Fa-f0-9]{64}$")
    generation_id: str = Field(min_length=1)


def input_hash(facts: Mapping[str, Any]) -> str:
    return canonical_input_hash(facts)


def prompt_policy_version(runtime: TemplateRuntime, package: TemplatePackage) -> str:
    return aggregate_prompt_policy_fingerprint(runtime, package)


def build_resume_fingerprint(
    *,
    runtime: TemplateRuntime,
    package: TemplatePackage,
    facts: Mapping[str, Any],
    provider: str,
    model: str,
    provider_execution_fingerprint: str = "legacy",
) -> ResumeFingerprint:
    return ResumeFingerprint(
        template_id=package.manifest.identity.template_id,
        template_version=package.manifest.identity.template_version,
        template_hash=package.manifest.package_hash,
        input_hash=input_hash(facts),
        prompt_policy_version=prompt_policy_version(runtime, package),
        provider=provider,
        model=model,
        provider_execution_fingerprint=provider_execution_fingerprint,
    )


class CheckpointStore:
    def __init__(self, root: Path, *, fixed_filename: str | None = None):
        self.root = root.resolve()
        self.fixed_filename = fixed_filename

    def path_for(self, generation_id: str) -> Path:
        _validate_generation_id(generation_id)
        if self.fixed_filename:
            path = (self.root / self.fixed_filename).resolve()
        else:
            path = (self.root / f"{generation_id}.json").resolve()
        if path.parent != self.root:
            raise ValueError("checkpoint path escapes the checkpoint root")
        return path

    def attempt_trace_path_for(self, generation_id: str) -> Path:
        _validate_generation_id(generation_id)
        filename = "attempts.jsonl" if self.fixed_filename else f"{generation_id}.attempts.jsonl"
        path = (self.root / filename).resolve()
        if path.parent != self.root:
            raise ValueError("attempt trace path escapes the checkpoint root")
        return path

    def append_attempt_event(
        self, generation_id: str, record: Mapping[str, Any]
    ) -> Path:
        """Durably append evidence before downstream parsing or validation."""

        target = self.attempt_trace_path_for(generation_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **dict(record),
            },
            ensure_ascii=False,
            default=str,
        ) + "\n"
        with target.open("a", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        return target

    def load_attempt_events(self, generation_id: str) -> tuple[dict[str, Any], ...]:
        path = self.attempt_trace_path_for(generation_id)
        if not path.is_file():
            return ()
        return tuple(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )

    def unconfirmed_provider_calls(self, generation_id: str) -> tuple[str, ...]:
        """Durable ALLOW without a validated response may have been delivered."""
        from .provider_contracts import ProviderResponse
        try:
            events = self.load_attempt_events(generation_id)
        except (OSError, ValueError):
            raise ResumeConfigurationMismatch("RESUME_ATTEMPT_HISTORY_UNREADABLE") from None
        reserved = set()
        confirmed = set()
        for event in events:
            call_id = event.get("logical_call_id")
            if not isinstance(call_id, str) or not call_id:
                continue
            if event.get("stage") == "PROVIDER_BUDGET" and event.get("budget_decision", {}).get("action") == "ALLOW":
                reserved.add(call_id)
            if event.get("stage") == "PROVIDER_RESPONSE":
                try:
                    ProviderResponse.model_validate(event.get("parsed_provider_response"))
                except ValueError:
                    continue
                confirmed.add(call_id)
        return tuple(sorted(reserved - confirmed))

    def initialize(
        self,
        *,
        generation_id: str,
        fingerprint: ResumeFingerprint,
        slot_ids: tuple[str, ...] | None = None,
        initial_slots: Mapping[str, SlotCheckpoint] | None = None,
        base_generation_id: str | None = None,
        generation_request_fingerprint: str | None = None,
        regeneration_mode: RegenerationMode = RegenerationMode.AUTO_CHANGED_SLOTS,
        forced_slot_ids: tuple[str, ...] = (),
        provider_budget: ProviderBudgetState | None = None,
    ) -> GenerationCheckpoint:
        if (slot_ids is None) == (initial_slots is None):
            raise ValueError("provide exactly one of slot_ids or initial_slots")
        slots = (
            dict(initial_slots)
            if initial_slots is not None
            else {
                slot_id: SlotCheckpoint(
                    slot_id=slot_id, status=SlotCheckpointStatus.PENDING
                )
                for slot_id in slot_ids or ()
            }
        )
        checkpoint = GenerationCheckpoint(
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            generation_request_fingerprint=generation_request_fingerprint,
            regeneration_mode=regeneration_mode,
            forced_slot_ids=forced_slot_ids,
            fingerprint=fingerprint,
            slots=slots,
            provider_budget=provider_budget,
        )
        self.save_atomic(checkpoint, require_absent=True)
        return checkpoint

    def load(
        self,
        generation_id: str,
        *,
        expected_fingerprint: ResumeFingerprint | None = None,
    ) -> GenerationCheckpoint:
        path = self.path_for(generation_id)
        checkpoint = GenerationCheckpoint.model_validate_json(
            path.read_text(encoding="utf-8")
        )
        if checkpoint.generation_id != generation_id:
            raise ResumeConfigurationMismatch("checkpoint generation ID does not match")
        if expected_fingerprint is not None and checkpoint.fingerprint != expected_fingerprint:
            raise ResumeConfigurationMismatch(
                "RESUME_CONFIGURATION_MISMATCH: generation fingerprint changed"
            )
        return checkpoint

    def save_atomic(
        self,
        checkpoint: GenerationCheckpoint,
        *,
        require_absent: bool = False,
    ) -> Path:
        target = self.path_for(checkpoint.generation_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        if require_absent and target.exists():
            raise FileExistsError(f"checkpoint already exists: {checkpoint.generation_id}")
        _atomic_write_bytes(
            target,
            canonical_json(checkpoint.model_dump(mode="json")),
            replace=not require_absent,
        )
        return target

    def claim_request(
        self,
        generation_request_fingerprint: str,
        generation_id: str,
    ) -> tuple[GenerationRequestClaim, bool]:
        """Atomically claim a semantic request across local processes."""

        if not _SHA256.fullmatch(generation_request_fingerprint):
            raise ValueError("generation request fingerprint must be SHA-256")
        _validate_generation_id(generation_id)
        claims_root = (self.root / "requests").resolve()
        claims_root.mkdir(parents=True, exist_ok=True)
        target = (claims_root / generation_request_fingerprint).resolve()
        if target.parent != claims_root:
            raise ValueError("request claim path escapes the checkpoint root")
        claim = GenerationRequestClaim(
            generation_request_fingerprint=generation_request_fingerprint,
            generation_id=generation_id,
        )
        temporary = claims_root / f".{generation_request_fingerprint}.{uuid4().hex}.tmp"
        temporary.mkdir()
        claim_file = temporary / "claim.json"
        try:
            _write_fsynced(claim_file, canonical_json(claim.model_dump(mode="json")))
            try:
                os.rename(temporary, target)
                return claim, True
            except OSError:
                if not target.is_dir():
                    raise
                return self.load_request_claim(generation_request_fingerprint), False
        finally:
            if claim_file.exists():
                claim_file.unlink()
            if temporary.exists():
                temporary.rmdir()

    def load_request_claim(
        self, generation_request_fingerprint: str
    ) -> GenerationRequestClaim:
        if not _SHA256.fullmatch(generation_request_fingerprint):
            raise ValueError("generation request fingerprint must be SHA-256")
        path = self.root / "requests" / generation_request_fingerprint / "claim.json"
        return GenerationRequestClaim.model_validate_json(path.read_text(encoding="utf-8"))

    def release_request_claim(
        self,
        generation_request_fingerprint: str,
        generation_id: str,
    ) -> None:
        """Release only a claim created by this exact failed initializer."""

        claim = self.load_request_claim(generation_request_fingerprint)
        if claim.generation_id != generation_id:
            return
        directory = self.root / "requests" / generation_request_fingerprint
        claim_path = directory / "claim.json"
        claim_path.unlink()
        directory.rmdir()


def replace_slot(
    checkpoint: GenerationCheckpoint,
    slot: SlotCheckpoint,
) -> GenerationCheckpoint:
    if slot.slot_id not in checkpoint.slots:
        raise KeyError(f"checkpoint contains no slot: {slot.slot_id}")
    slots = dict(checkpoint.slots)
    slots[slot.slot_id] = slot
    return checkpoint.model_copy(update={"slots": slots})


def replace_job_status(
    checkpoint: GenerationCheckpoint,
    status: GenerationJobStatus,
) -> GenerationCheckpoint:
    return checkpoint.model_copy(update={"job_status": status})


def _validate_generation_id(generation_id: str) -> None:
    if not _GENERATION_ID.fullmatch(generation_id) or generation_id in {".", ".."}:
        raise ValueError("generation_id must be a safe local identifier")


def _write_fsynced(path: Path, payload: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _replace_retry_delay_seconds(attempt: int) -> float:
    return min(
        _REPLACE_RETRY_BASE_SECONDS * (2 ** attempt),
        _REPLACE_RETRY_MAX_SECONDS,
    )


def _is_retryable_windows_access_denied(error: PermissionError) -> bool:
    return getattr(error, "winerror", None) == _RETRYABLE_WINERROR


def _atomic_write_bytes(target: Path, payload: bytes, *, replace: bool) -> None:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        _write_fsynced(temporary, payload)
        if not replace:
            # Hard-link creation is atomic and refuses an existing target. The
            # temporary inode is removed after its durable name is established.
            try:
                os.link(temporary, target)
            except FileExistsError:
                raise FileExistsError(f"checkpoint already exists: {target.stem}")
        else:
            # Windows scanners can briefly deny replacement of a writable file
            # with WinError 5. Retry the same already-fsynced inode only for
            # that case; never fall back to a non-atomic write.
            for attempt in range(_REPLACE_RETRY_ATTEMPTS):
                try:
                    os.replace(temporary, target)
                    break
                except PermissionError as error:
                    if (
                        not _is_retryable_windows_access_denied(error)
                        or attempt == _REPLACE_RETRY_ATTEMPTS - 1
                    ):
                        raise
                    sleep(_replace_retry_delay_seconds(attempt))
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except PermissionError:
            pass


__all__ = [
    "BaseGenerationConfigurationMismatch", "CheckpointStore",
    "GenerationCheckpoint", "GenerationJobStatus", "GenerationRequestClaim",
    "ProviderBudgetState", "ProviderCallDiagnostics", "ResumeConfigurationMismatch", "ResumeFingerprint",
    "SlotCheckpoint", "SlotCheckpointStatus", "build_resume_fingerprint", "input_hash",
    "prompt_policy_version", "replace_job_status", "replace_slot",
]
