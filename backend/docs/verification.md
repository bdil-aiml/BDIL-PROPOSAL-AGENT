# Consolidation verification

{
  "baseline": {
    "passed": 462,
    "failed": 0,
    "skipped": 0,
    "error": 5,
    "blocked_provider_attempts": []
  },
  "portable_target": {
    "passed": 434,
    "failed": 0,
    "skipped": 33,
    "error": 0,
    "blocked_provider_attempts": []
  },
  "copied_source_file_count": 407,
  "excluded_git_visible_source_files": 748,
  "excluded_categories": {
    "duplicate_secondary_source": 524,
    "unselected_tests_or_fixtures": 80,
    "historical_artifacts_docs_or_tools": 57,
    "unreachable_or_legacy_source": 17,
    "historical_templates": 70
  },
  "original_repositories_preserved": [
    {
      "root": "C:\\HITANSHU\\proposal_ai_agent_milestone1",
      "head_before": "4ae0388f1eea0d5ece52667b5ec12f5277de2fd1",
      "head_after": "4ae0388f1eea0d5ece52667b5ec12f5277de2fd1",
      "changed_original_files": []
    },
    {
      "root": "C:\\HITANSHU\\proposal_ai_agent_milestone2",
      "head_before": "77e8f70b2197cfe3c836a19c487b6e1b2f6f6bea",
      "head_after": "77e8f70b2197cfe3c836a19c487b6e1b2f6f6bea",
      "changed_original_files": []
    }
  ],
  "paid_provider_calls": 0,
  "runnable_scope": "Backend/UI startup and synthetic offline workflows. Four DRAFT candidate families are not approved/active production generation templates."
}

Baseline is a disposable copy of the exact M2 working tree with original registry history and manifest dependencies. Both final suites used the target environment dependencies, short Windows test paths and external-network guards. Original repositories were never tested in place. The baseline retains errors for five historical checkpoint tests; these are missing external runtime artifacts, not passing regressions. Raw initial tests are preserved separately.

The clean suite explicitly skips 33 exact historical test cases recorded in tests/historical_dependencies.json. These require excluded older approved packages or recorded output checkpoints. Skips do not certify those behaviors. No current-workflow failure is converted to a skip. Tests imported solely as fixtures/helpers are retained but not added to the default selected acceptance testpaths.

Selection: M2 working-tree implementations are authoritative throughout. M1 has no Python modules absent from M2. Seven existing Git worktrees were inspected; MAIN-only alternate document-authoring/planning modules were not imported or merged because they are outside the selected M2 runtime graph and were not proven compatible. Duplicate M1 source files were excluded. Older fixed_templates/proposal_generation helpers remain where actual runtime/test imports require them; removing them would require an architecture refactor. One authoritative application package and one selected TemplateRuntime/checkpoint/publisher workflow are retained.

Included counts distinguish copied source files from newly written configuration/documentation. Excluded counts cover Git-tracked and nonignored untracked files from the two source inventories only. Ignored secrets, virtual environments, output/state and inaccessible temporary directories are excluded from both copied bytes and those count denominators. A complete count inside inaccessible/ignored directories is NOT_VERIFIED.

No live provider requests or Word rendering were run. No human template approval, browser visual certification, production activation, state migration, commit or push occurred. Optional extraction/RAG/content repair scopes and visual UI limitations remain explicitly unverified. Local .env loading was moved before service imports in the new entrypoint; inherited process variables take precedence. No credential files were copied.

## Input Normalizer and Extractor — IMPLEMENTED_UNVERIFIED

Known-label/structured text tests passed; full PDF/DOCX extraction not separately exercised.

src/proposal_ai_agent/user_input.py, src/proposal_ai_agent/application/brief_input.py, src/proposal_ai_agent/ingestion/parser.py, src/proposal_ai_agent/ingestion/pdf_parser.py

## ProjectFacts and FactSelector — VERIFIED_WORKING

Synthetic generation and known-label tests; no claim of real-content factual certification.

src/proposal_ai_agent/project_facts.py, src/proposal_ai_agent/template_architecture/runtime.py

## GenerationBlockPlanner and PromptEngine — VERIFIED_WORKING

Synthetic independent compiler/planner/runtime generation acceptance.

src/proposal_ai_agent/template_architecture/generation_block_planner.py, src/proposal_ai_agent/template_architecture/runtime.py, src/proposal_ai_agent/template_architecture/prompt_engine/renderer.py

## Claude provider integration — VERIFIED_WORKING

Configuration, mocked bounded failure contracts, token accounting and authorization gates only; live API unverified.

src/proposal_ai_agent/template_architecture/anthropic.py, src/proposal_ai_agent/template_architecture/provider_retry.py

## Optional RAG — IMPLEMENTED_UNVERIFIED

Offline status/fallback/cache firewall tests passed; no live Qdrant/corpus retrieval.

src/proposal_ai_agent/proposal_generation/style_retriever_factory.py, src/proposal_ai_agent/proposal_generation/style_rag_runtime.py, src/proposal_ai_agent/template_architecture/style_authoring.py

## Grounding and Validation — VERIFIED_WORKING

Offline grounding/contract tests and synthetic generation only.

src/proposal_ai_agent/template_architecture/benchmark.py, src/proposal_ai_agent/template_architecture/quantitative_provenance.py, src/proposal_ai_agent/template_architecture/validated_generation.py

## Content Repair — IMPLEMENTED_UNVERIFIED

Repair code retained; recorded checkpoint repair regression depends on excluded runtime history; full repair workflow not certified.

src/proposal_ai_agent/template_architecture/validated_generation.py

## DOCX Publisher — VERIFIED_WORKING

Synthetic DOCX publication, slot editing and byte-preserving rollback tests passed; Word visual rendering unverified.

src/proposal_ai_agent/template_architecture/publisher.py, src/proposal_ai_agent/proposal_generation/publishing/openxml_editor.py

## Dynamic and nested tables — VERIFIED_WORKING

Synthetic 1/3/50-row generation and PRU DRAFT nested-row/invalid-input tests.

src/proposal_ai_agent/template_architecture/repeat_rows.py, src/proposal_ai_agent/template_architecture/section_groups.py

## TemplateCompiler and TemplateRegistry — VERIFIED_WORKING

Synthetic compilation/onboarding; all four exact DRAFTs hash-load and analyze.

src/proposal_ai_agent/template_architecture/compiler.py, src/proposal_ai_agent/template_architecture/registry.py

## Human Review — VERIFIED_WORKING

Offline approval atomicity, CSRF, manual editing and revision tests.

src/proposal_ai_agent/application/services/proposal_human_review_service.py

## Document preview and targeted editing — VERIFIED_WORKING

Published-DOCX preview, one-slot manual edit, stale edit rejection and released-byte rollback tests; browser visual UI unverified.

src/proposal_ai_agent/application/services/proposal_human_review_service.py, src/proposal_ai_agent/api/routes/proposals.py

## Application caches and checkpoint/resume — VERIFIED_WORKING

Offline interruption/resume guards, prompt cache and idempotency tests; separate embedding cache paths remain unverified.

src/proposal_ai_agent/template_architecture/checkpoint.py, src/proposal_ai_agent/template_architecture/anthropic_prompt_cache.py, src/proposal_ai_agent/application/services/idempotency_service.py

## Token usage and spending guard — VERIFIED_WORKING

Recorded usage tests and offline reservations/consent/ambiguous-send/concurrency checks. Advisory spend target requires explicit consent above target; not an unconditional hard ceiling.

src/proposal_ai_agent/application/anthropic_pricing.py, src/proposal_ai_agent/application/provider_accounting.py, src/proposal_ai_agent/application/services/usage_service.py, src/proposal_ai_agent/application/services/spend_budget.py

## SQLite persistence — VERIFIED_WORKING

Independent database startup and application integration tests. Existing databases not migrated.

src/proposal_ai_agent/application/persistence/db.py

## Authentication and security — VERIFIED_WORKING

Tested login/account lifecycle, ownership, CSRF and approval boundaries; scoped regression evidence, not comprehensive security certification.

src/proposal_ai_agent/application/auth/service.py, src/proposal_ai_agent/application/auth/csrf.py, src/proposal_ai_agent/application/auth/users.py, src/proposal_ai_agent/api/auth_middleware.py

## FastAPI — VERIFIED_WORKING

TestClient startup/health/schema/auth and workflow route integration; import root verified.

src/proposal_ai_agent/api/app.py, src/proposal_ai_agent/api/routes/proposals.py, src/proposal_ai_agent/api/routes/templates.py, src/proposal_ai_agent/api/routes/operations.py

## Existing working UI — IMPLEMENTED_UNVERIFIED

Existing Jinja/static assets retained and login HTTP verified; browser rendering and interactive visual flows not tested.

src/proposal_ai_agent/web/routes.py, src/proposal_ai_agent/web/templates/human_review_workspace.html

## Future-template onboarding — VERIFIED_WORKING

Independent synthetic template upload/review/compile/generate; never activates four candidate packages.

src/proposal_ai_agent/application/services/template_admin_service.py, src/proposal_ai_agent/application/services/guided_review_service.py, src/proposal_ai_agent/template_architecture/registration_inspector.py

## Essential tests and sample inputs — VERIFIED_WORKING

Portable offline suite with explicit historical dependency skips; examples/synthetic_project_facts.json is synthetic input, not approved BOM authority.



