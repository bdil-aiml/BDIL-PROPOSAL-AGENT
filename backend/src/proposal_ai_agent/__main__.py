"""Production CLI: register, inspect, generate, and validate compiled template packages."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .template_architecture import (
    CheckpointStore, CheckpointedGenerationJob, FactSelector,
    GeminiTextProvider, LocalOllamaTextProvider,
    RegenerationMode, TemplateRegistry, TemplateRuntime,
    ValidatedTemplateGenerationService,
)
from .template_architecture.package_runtime_policy import HistoricalPackageBlocked
from .proposal_generation.style_retriever_factory import create_approved_style_retriever


ROOT = Path(__file__).resolve().parents[2]
REGISTRY_ROOT = ROOT / "template_registry"


def _load_cli_facts(template_id: str, input_path: Path, *, package=None) -> dict:
    if template_id == "project_pru" and (package is None or package.requirements.input_contract is None):
        from .project_facts import load_project_facts

        facts, _ = load_project_facts(input_path)
        prepared = facts.model_dump(mode="json")
        # Backward-compatible PRU projection previously applied only by
        # ``generate``. Keep it in the PRU adapter so Gate 2 and generation
        # evaluate the same effective input without changing source facts.
        reps = (prepared.get("survey_facts") or {}).get("user_representatives")
        if isinstance(reps, list) and reps and all(
            isinstance(item, str) and item.strip() for item in reps
        ):
            prepared["survey_facts"]["user_representatives"] = "; ".join(
                item.strip() for item in reps
            )
        from .template_architecture.evidence_provenance import (
            EvidenceOrigin,
            collect_leaf_paths,
            stamp_facts_provenance,
        )

        stamp_facts_provenance(
            prepared,
            collect_leaf_paths(prepared),
            origin=EvidenceOrigin.USER_SUPPLIED,
            builder_id="cli.load_project_facts",
            overwrite=False,
        )
        return prepared
    if input_path.stat().st_size > 1_000_000:
        raise ValueError("input exceeds 1 MB")
    facts = json.loads(input_path.read_text(encoding="utf-8"),
                       parse_constant=lambda value: (_ for _ in ()).throw(ValueError("non-finite JSON number")))
    if not isinstance(facts, dict):
        raise ValueError("template input must be a JSON object")
    return facts


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m proposal_ai_agent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list-templates")

    register = commands.add_parser("register-template")
    register.add_argument("--template", required=True)
    register.add_argument("--version", default="1.0.0")
    register.add_argument("--source", required=True, type=Path)
    register.add_argument("--review", required=True, type=Path)
    register.add_argument("--approve", action="store_true")
    register.add_argument("--review-version", default=None)
    register.add_argument("--certification-ledger-hash", default=None)
    register.add_argument("--certified-at", default=None)
    register.add_argument("--reviewer", default=None)

    describe = commands.add_parser("describe-template")
    describe.add_argument("--template", required=True)
    describe.add_argument("--version", default="1.0.0")

    inspect_template = commands.add_parser("inspect-template")
    inspect_template.add_argument("--template", required=True)
    inspect_template.add_argument("--version", default="1.0.0")

    validate_input = commands.add_parser("validate-input")
    validate_input.add_argument("--template", required=True)
    validate_input.add_argument("--version", default="1.0.0")
    validate_input.add_argument("--input", required=True, type=Path)

    preview = commands.add_parser("preview-prompt")
    preview.add_argument("--template", required=True)
    preview.add_argument("--version", default="1.0.0")
    preview.add_argument("--slot", required=True)
    preview.add_argument("--input", required=True, type=Path)

    generate = commands.add_parser("generate")
    generate.add_argument("--template", required=True)
    generate.add_argument("--version", default="1.0.0")
    generate.add_argument("--input", required=True, type=Path)
    generate.add_argument("--output", type=Path)
    generate.add_argument("--manifest", type=Path)
    generate.add_argument(
        "--run-dir",
        type=Path,
        help=(
            "Canonical run directory (output/runs/<generation_id>). "
            "When set, stages facts/events/rag_trace/checkpoint/manifest/report/document "
            "and defaults --output/--manifest/--generation-id accordingly."
        ),
    )
    generate.add_argument(
        "--min-request-interval-seconds",
        type=float,
        default=0.0,
        help=(
            "Generic logical provider-call governor. "
            "Use ~5.0–6.0 for ~10–12 RPM under Gemini Free-tier."
        ),
    )
    generate.add_argument(
        "--max-attempts-per-job",
        type=int,
        help=(
            "Cumulative transport-attempt cap. Default: planned logical calls plus "
            "a four-attempt retry reserve (16 for the 12-block Technical plan)."
        ),
    )
    generate.add_argument("--execution-strategy", choices=("SINGLE_DESTINATION", "GENERATION_BLOCK"),
                          default="GENERATION_BLOCK")
    generate.add_argument("--block-plan", type=Path)
    generate.add_argument(
        "--retrieval-mode", choices=["USER_FACTS_ONLY"], default="USER_FACTS_ONLY",
    )
    generate.add_argument(
        "--enable-style-rag",
        action="store_true",
        help=(
            "Attach approved Style-RAG provider-safe contract to narrative prompts. "
            "Requires a StyleRetriever on the runtime; CLI default remains facts-only. "
            "Empty style → facts-only fallback."
        ),
    )
    generate.add_argument(
        "--allow-historical-package",
        action="store_true",
        help=(
            "Explicit regression access to HISTORICAL/HOLD registered packages. "
            "Normal generation refuses those packages."
        ),
    )
    generate.add_argument("--provider", choices=["ollama", "gemini"], default="ollama")
    generate.add_argument("--model")
    generate.add_argument("--generation-id")
    generate.add_argument("--resume", action="store_true")
    generate.add_argument(
        "--base-generation-id",
        help="Create a new revision reusing compatible validated slots from this generation ID.",
    )
    generate.add_argument(
        "--regeneration-mode",
        choices=["auto", "force-slot", "force-all"],
        default="auto",
    )
    generate.add_argument(
        "--force-slot",
        action="append",
        default=[],
        help="Exact narrative slot ID; repeat for multiple slots in force-slot mode.",
    )
    generate.add_argument(
        "--smoke-already-passed", action="store_true", help=argparse.SUPPRESS,
    )

    validate_output = commands.add_parser("validate-output")
    validate_output.add_argument("--template", required=True)
    validate_output.add_argument("--version", default="1.0.0")
    validate_output.add_argument("--document", required=True, type=Path)
    validate_output.add_argument("--manifest", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    registry = TemplateRegistry(REGISTRY_ROOT)
    runtime = TemplateRuntime(registry)
    try:
        if args.command == "list-templates":
            result = [
                {
                    "template_id": template_id,
                    "template_version": version,
                    "registration_status": registry.load(template_id, version).manifest.identity.registration_status.value,
                }
                for template_id, version in registry.list()
            ]
        elif args.command == "register-template":
            from .template_architecture.compiler import TemplateCompiler
            from .template_architecture.models import TemplateReview

            review = TemplateReview.model_validate_json(
                args.review.read_text(encoding="utf-8")
            )
            if (review.template_id, review.template_version) != (args.template, args.version):
                raise ValueError("CLI template coordinates differ from review artifact")
            result = TemplateCompiler().compile_review(
                source=args.source, registry_root=REGISTRY_ROOT,
                review=review, approve=args.approve,
                review_version=args.review_version,
                certification_ledger_hash=args.certification_ledger_hash,
                certified_at=args.certified_at,
                reviewer=args.reviewer,
                block_plan_root=ROOT / "runtime_plans",
            ).report()
        elif args.command in {"describe-template", "inspect-template"}:
            package = registry.load(args.template, args.version)
            result = {
                "template_id": package.manifest.identity.template_id,
                "version": package.manifest.identity.template_version,
                "template_hash": package.manifest.identity.template_hash,
                "detected_headings": [item.text for item in package.structural_ir.headings],
                "detected_tables": len(package.structural_ir.tables),
                "detected_writable_regions": len(package.structural_ir.writable_regions),
                "compiled_slots": [item.model_dump(mode="json") for item in package.slot_contracts],
                "registration_status": package.manifest.identity.registration_status.value,
            }
        elif args.command == "validate-input":
            package = registry.load(args.template, args.version)
            from .template_architecture.certification_gates import require_package_schema_satisfiable, evaluate_input_completeness
            require_package_schema_satisfiable(package)
            facts = _load_cli_facts(args.template, args.input, package=package)
            from .template_architecture.fingerprints import canonical_hash
            from datetime import datetime, timezone
            selector = FactSelector(application_metadata={
                "document_id": f"{args.template}-{canonical_hash(facts)[:12]}",
                "document_number": f"{args.template}-{canonical_hash(facts)[:12]}",
                "version_number": args.version, "issue": "1", "revision": "0",
                "date": datetime.now(timezone.utc).date().isoformat(),
            })
            gates = evaluate_input_completeness(package, facts, fact_selector=selector)
            result = {
                "status": "VALID" if gates["gate_2"]["status"] == "PASS" else gates["gate_2"]["status"],
                "template_id": args.template, "template_version": args.version,
                "missing_by_slot": gates["gate_2"]["missing_by_slot"],
                "three_gate_certification": gates,
            }
        elif args.command == "preview-prompt":
            package = registry.load(args.template, args.version)
            facts = _load_cli_facts(args.template, args.input, package=package)
            result = runtime.preview_prompt(
                args.template, args.version, args.slot, facts
            ).model_dump(mode="json")
        elif args.command == "generate":
            from datetime import datetime, timezone
            from .template_architecture.fingerprints import canonical_hash
            from .template_architecture.request_governor import RequestRateGovernor
            from .template_architecture.run_layout import (
                prepare_run_directory,
                write_run_report,
            )
            from .template_architecture.run_observability import RunObservability

            run_paths = None
            observability = RunObservability()
            if args.run_dir is not None:
                generation_id = args.generation_id or args.run_dir.name
                args.generation_id = generation_id
                review_candidates = [
                    args.input.with_name(args.input.stem + "_REVIEW.md"),
                    args.input.with_name(args.input.stem.replace("_DEMO_FACTS", "_DEMO_FACTS_REVIEW") + ".md")
                    if "_DEMO_FACTS" in args.input.stem
                    else None,
                    args.input.with_suffix(".review.md"),
                ]
                review_source = next(
                    (path for path in review_candidates if path is not None and path.is_file()),
                    None,
                )
                run_paths = prepare_run_directory(
                    ROOT,
                    generation_id,
                    facts_source=args.input,
                    facts_review_source=review_source,
                )
                # Prefer staged facts inside the run directory.
                args.input = run_paths["facts"]
                args.output = args.output or run_paths["document"]
                args.manifest = args.manifest or run_paths["manifest"]
                observability = RunObservability(
                    events_path=run_paths["events"],
                    rag_trace_path=run_paths["rag_trace"],
                )
            if args.output is None:
                raise ValueError("--output is required unless --run-dir is provided")

            package = runtime.load_package(args.template, args.version)
            facts = _load_cli_facts(args.template, args.input, package=package)
            runtime.fact_selector = FactSelector(application_metadata={
                "document_id": f"{args.template}-{canonical_hash(facts)[:12]}",
                "document_number": f"{args.template}-{canonical_hash(facts)[:12]}",
                "version_number": args.version,
                "issue": "1", "revision": "0",
                "date": datetime.now(timezone.utc).date().isoformat(),
            })
            if args.enable_style_rag:
                style_retriever = create_approved_style_retriever()
                if style_retriever is not None and observability.rag_trace is not None:
                    style_retriever._rag_trace = observability.emit_rag
                runtime.style_retriever = style_retriever
                diagnostic = getattr(
                    create_approved_style_retriever, "last_diagnostic", None
                )
                index_identity = getattr(
                    create_approved_style_retriever, "last_index_identity", None
                )
                if style_retriever is None:
                    observability.emit_event({
                        "event": "STYLE_RAG_UNAVAILABLE",
                        "detail": diagnostic or "factory returned None; continuing facts-only",
                        "index_identity": index_identity,
                    })
                elif index_identity is not None:
                    observability.emit_event({
                        "event": "STYLE_RAG_INDEX_IDENTITY",
                        "index_identity": index_identity,
                    })
            if args.resume and not args.generation_id:
                raise ValueError("--resume requires --generation-id")
            governor = RequestRateGovernor(
                min_interval_seconds=float(args.min_request_interval_seconds or 0.0)
            )
            if args.provider == "gemini":
                provider = GeminiTextProvider(
                    model=args.model or "gemini-3.7-flash",
                    rate_governor=governor,
                )
                smoke_test = (
                    {
                        "status": "PASS", "provider": "gemini",
                        "model": provider.model, "source": "PRECONFIRMED",
                    }
                    if args.smoke_already_passed
                    else {
                        "status": "NOT_RUN",
                        "provider": "gemini",
                        "model": provider.model,
                        "reason": "slot generation exclusively owns provider calls",
                    }
                )
            else:
                provider = LocalOllamaTextProvider(
                    model=args.model or "ministral-3:14b"
                )
                smoke_test = None
            from .template_architecture.generation_block_planner import (
                ApprovedBlockPlanRequired,
                GenerationBlockPlanStore,
                require_approved_production_plan,
            )
            package = runtime.load_package(args.template, args.version)
            if args.execution_strategy == "GENERATION_BLOCK":
                try:
                    block_plan = require_approved_production_plan(
                        package,
                        GenerationBlockPlanStore(ROOT / "runtime_plans"),
                        explicit_plan_path=args.block_plan,
                    )
                except ApprovedBlockPlanRequired as error:
                    raise ValueError(str(error)) from error
            elif args.block_plan is not None:
                raise ValueError("block plan requires GENERATION_BLOCK execution")
            else:
                block_plan = None

            class _ObservingProvider:
                """Thin provider wrapper that records logical PROVIDER_CALL events."""

                def __init__(self, inner, sink: RunObservability):
                    self._inner = inner
                    self._sink = sink

                def __getattr__(self, name):
                    return getattr(self._inner, name)

                def generate(self, provider_request):
                    self._sink.emit_event({
                        "event": "PROVIDER_CALL",
                        "logical_provider_call": True,
                        "generation_id": args.generation_id,
                        "template_id": getattr(provider_request, "template_id", None),
                        "template_version": getattr(provider_request, "template_version", None),
                        "destination_ids": [getattr(provider_request, "slot_id", None)],
                        "model": getattr(self._inner, "model", None),
                    })
                    response = self._inner.generate(provider_request)
                    failure = getattr(response, "provider_failure", None)
                    self._sink.emit_event({
                        "event": "PROVIDER_ATTEMPT_SUMMARY",
                        "logical_provider_call": True,
                        "transport_attempt": getattr(response, "provider_attempts", None),
                        "generation_id": args.generation_id,
                        "destination_ids": [getattr(provider_request, "slot_id", None)],
                        "model": getattr(response, "model", None),
                        "HTTP status": (
                            getattr(failure, "status_code", None) if failure else 200
                        ),
                        "latency": getattr(response, "request_duration_seconds", None),
                        "input_tokens": (response.metrics or {}).get("prompt_token_count")
                        if getattr(response, "metrics", None)
                        else None,
                        "output_tokens": (response.metrics or {}).get("candidate_token_count")
                        if getattr(response, "metrics", None)
                        else None,
                        "thinking_tokens": (response.metrics or {}).get("thoughts_token_count")
                        if getattr(response, "metrics", None)
                        else None,
                        "cached_tokens": (response.metrics or {}).get("cached_token_count")
                        if getattr(response, "metrics", None)
                        else None,
                        "retry_reason": getattr(failure, "code", None) if failure else None,
                        "validation outcome": getattr(response, "completion_status", None),
                    })
                    return response

            observed_provider = _ObservingProvider(provider, observability)
            checkpoint_root = (
                run_paths["run_dir"] if run_paths is not None else ROOT / "output" / "checkpoints"
            )
            checkpoint_kwargs = {"fixed_filename": "checkpoint.json"} if run_paths else {}
            observability.emit_event({
                "event": "GENERATION_START",
                "generation_id": args.generation_id,
                "template_id": args.template,
                "template_version": args.version,
                "style_rag": bool(args.enable_style_rag and runtime.style_retriever),
                "min_request_interval_seconds": governor.min_interval_seconds,
            })
            result = CheckpointedGenerationJob(
                runtime,
                observed_provider,
                checkpoint_store=CheckpointStore(checkpoint_root, **checkpoint_kwargs),
                generation_service=ValidatedTemplateGenerationService(
                    runtime,
                    observed_provider,
                    enable_style_rag=bool(getattr(args, "enable_style_rag", False)),
                ),
                allow_historical_package=bool(getattr(args, "allow_historical_package", False)),
                execution_strategy=args.execution_strategy,
                block_plan=block_plan,
                max_attempts_per_job=args.max_attempts_per_job,
            ).run(
                template_id=args.template,
                version=args.version,
                facts=facts,
                output_path=args.output,
                generation_id=args.generation_id,
                resume=args.resume,
                base_generation_id=args.base_generation_id,
                regeneration_mode={
                    "auto": RegenerationMode.AUTO_CHANGED_SLOTS,
                    "force-slot": RegenerationMode.FORCE_SLOT,
                    "force-all": RegenerationMode.FORCE_ALL,
                }[args.regeneration_mode],
                force_slot_ids=tuple(args.force_slot),
            )
            result["smoke_test"] = smoke_test
            manifest_path = (args.manifest or args.output.with_suffix(".manifest.json")).resolve()
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
            result["manifest_path"] = str(manifest_path)
            observability.emit_event({
                "event": "GENERATION_END",
                "generation_id": result.get("generation_id"),
                "status": result.get("status"),
                "READY_FOR_INTERNAL_DEMO": result.get("READY_FOR_INTERNAL_DEMO"),
                "FULL_E2E_PROVEN": result.get("FULL_E2E_PROVEN"),
            })
            if run_paths is not None:
                report = {
                    "generation_id": result.get("generation_id"),
                    "template_id": args.template,
                    "template_version": args.version,
                    "status": result.get("status"),
                    "three_gate_certification": result.get("three_gate_certification"),
                    "current_artifact_acceptance": result.get("current_artifact_acceptance"),
                    "document_acceptance_pass": result.get("document_acceptance_pass", False),
                    "release_eligibility": result.get("release_eligibility"),
                    "production_acceptance": result.get("production_acceptance"),
                    "READY_FOR_INTERNAL_DEMO": result.get("READY_FOR_INTERNAL_DEMO"),
                    "FULL_E2E_PROVEN": result.get("FULL_E2E_PROVEN"),
                    "CLIENT_DELIVERY_READY": bool(
                        (result.get("release_eligibility") or {}).get("eligible")
                    ),
                    "provider_calls": result.get("provider_calls"),
                    "provider_attempts": result.get("provider_attempts"),
                    "provider_usage": result.get("provider_usage"),
                    "document": str(run_paths["document"]),
                    "checkpoint": str(run_paths["checkpoint"]),
                    "manifest": str(run_paths["manifest"]),
                }
                write_run_report(run_paths["report"], report)
                result["run_dir"] = str(run_paths["run_dir"])
                result["report_path"] = str(run_paths["report"])
        elif args.command == "validate-output":
            package = registry.load(args.template, args.version)
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            valid = (
                manifest.get("template_id") == args.template
                and manifest.get("template_version") == args.version
                and manifest.get("source_template_hash") == package.manifest.identity.template_hash
                and args.document.is_file()
                and manifest.get("output_hash") == digest_file(args.document)
            )
            result = {
                "status": "VALID" if valid else "FAILED",
                "template_id": args.template, "template_version": args.version,
                "document": str(args.document), "manifest": str(args.manifest),
            }
        else:
            raise AssertionError("unreachable command")
    except HistoricalPackageBlocked as error:
        print(json.dumps({
            "status": "FAILED", "error_code": error.code,
            "message": str(error),
            "template_id": error.template_id,
            "template_version": error.version,
            "classification": error.classification,
        }, indent=2), file=sys.stderr)
        return 2
    except (FileNotFoundError, FileExistsError, ValueError, KeyError, RuntimeError, OSError) as error:
        print(json.dumps({
            "status": "FAILED", "error_code": getattr(error, "code", type(error).__name__),
            "message": str(error),
        }, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str))
    # SUCCESS / DELIVERY_READY → 0. REVIEW_REQUIRED is intentional incomplete
    # review publish and must not be confused with SUCCESS (exit 2).
    return 2 if result.get("status") in {
        "FAILED", "VALIDATION_FAILED", "MISSING_REQUIRED_FACTS", "PUBLISH_FAILED",
        "DUPLICATE_FAILED", "REVIEW_REQUIRED", "INVALID_INPUT_CONTRACT",
        "FACT_VALUE_CONTROL_METADATA_LEAK", "MISSING_REQUIRED_FACTS_AND_CONTROL_METADATA_LEAK",
    } else 0


if __name__ == "__main__":
    raise SystemExit(main())
