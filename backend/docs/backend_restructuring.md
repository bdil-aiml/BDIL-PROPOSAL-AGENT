> Historical relocation report. Current completion results supersede its test/API/rollback status: [FINAL_REPORT.md](final_completion/FINAL_REPORT.md).

# Backend relocation and acceptance

Relocation is complete. Production and full regression acceptance are BLOCKED.
No milestone source was modified. No frontend was created. No template activation, paid provider call, commit, push or deployment occurred.

## Source protection and organization

{
  "backend": "C:\\HITANSHU\\BDIL_PROPOSAL_AGENT\\backend",
  "snapshot": "C:\\HITANSHU\\BDIL_PROPOSAL_AGENT\\_rollback\\20261023_113519",
  "snapshot_file_count": 390,
  "moved_top_level_entries": [
    ".env.example",
    ".gitignore",
    "artifacts",
    "deploy",
    "docs",
    "examples",
    "pyproject.toml",
    "README.md",
    "requirements.lock",
    "requirements.txt",
    "runtime_plans",
    "scripts",
    "src",
    "template_registry",
    "tests"
  ],
  "changed_snapshot_files": [
    {
      "path": "pyproject.toml",
      "status": "changed"
    },
    {
      "path": "docs/smoke.json",
      "status": "changed"
    },
    {
      "path": "scripts/verify_checkout.py",
      "status": "changed"
    },
    {
      "path": "tests/test_backend_interfaces.py",
      "status": "changed"
    },
    {
      "path": "tests/test_destination_aware_released_download.py",
      "status": "changed"
    },
    {
      "path": "tests/test_json_review_csrf.py",
      "status": "changed"
    },
    {
      "path": "tests/test_submission_idempotency.py",
      "status": "changed"
    },
    {
      "path": "src/proposal_ai_agent/api/app.py",
      "status": "changed"
    },
    {
      "path": "src/proposal_ai_agent/api/auth_middleware.py",
      "status": "changed"
    }
  ],
  "immutable_template_files_verified": 28,
  "baseline": {
    "passed": 434,
    "skipped": 33
  },
  "full_regression": {
    "passed": 415,
    "failed": 19,
    "skipped": 33,
    "errors": 0
  },
  "focused_security_tests": {
    "passed": 3,
    "failed": 0
  },
  "historical_skip_map_unchanged": true,
  "imports": [
    "C:\\HITANSHU\\BDIL_PROPOSAL_AGENT\\backend\\src\\proposal_ai_agent"
  ],
  "api_operations": 19,
  "endpoints": [
    "GET /api/health",
    "GET /api/templates",
    "GET /api/templates/{template_id}/{version}/input-contract",
    "POST /api/proposals/analyze",
    "POST /api/proposals",
    "GET /api/proposals/{job_id}",
    "GET /api/proposals/{job_id}/artifact",
    "GET /api/proposals/{job_id}/review",
    "POST /api/proposals/{job_id}/review/slots/{slot_id}/approve",
    "POST /api/proposals/{job_id}/review/slots/{slot_id}/rewrite",
    "POST /api/proposals/{job_id}/review/approve-document",
    "POST /api/proposals/{job_id}/review/reject-document",
    "GET /api/proposals/{job_id}/review/preview",
    "GET /api/proposals/{job_id}/review/revisions",
    "POST /api/proposals/{job_id}/review/revisions/{revision_id}/rollback",
    "POST /api/proposals/{job_id}/review/slots/{slot_id}/manual-edit",
    "POST /api/proposals/{job_id}/review/slots/{slot_id}/correct-fact",
    "GET /api/usage",
    "GET /api/admin/templates"
  ],
  "production_ready": false,
  "paid_provider_calls": 0
}

The original standalone consolidated directory had no .git repository/index. No secret file is tracked because there is no index; ignore rules cover .env and rollback snapshots. No credential values were printed. Root .venv is retained but its obsolete editable installation was unregistered; backend/.venv was freshly created and independently installed from requirements.lock. Snapshot excludes reproducible virtual environments, egg metadata and bytecode but includes all discovered source/configuration/state entries. The source initially had no output database directory or actual .env file. Snapshot stays available until acceptance; do not delete it.

## Confirmed defects and focused repairs

1. RED: application import raised ModuleNotFoundError for proposal_ai_agent.web. Removed deleted web router import, Jinja startup setup, missing static mount and obsolete web package-data declaration. JSON routes and underlying services remain.
2. RED: loopback dev homepage bypass served an unprotected missing page, and protected non-API resources redirected to nonexistent HTML login. Removed the preview bypass and legacy public login/signup/static exceptions. Backend auth rejection now returns JSON 401. Three focused regression checks pass: exact backend editable import, no legacy redirect/bypass, signed-session authentication with CSRF and tamper rejection.
3. Test authentication fixtures depended on deleted HTML login. Shared fixtures now call existing authenticate_user with real test passwords and sign test-only sessions via existing session helpers. No application auth bypass or new endpoint was introduced. All backend workflow expectations remain intact. One initial tamper test had duplicate cookies; clearing its test cookie jar before tampering corrected the harness.

## Test evidence and exclusions

The initial unchanged relocated selection was 408 passed / 26 failed / 33 skipped. After fixture adaptation the full same selection is 415 passed / 19 failed / 33 skipped / 0 errors. Separately, 3 new relocation/security checks pass. The 33-case historical skip map is byte-identical to the snapshot; no new skip or xfail was added. All 19 full-selection failures depend on intentionally deleted HTML auth/account pages, a deleted UI accounting file or HTML registration flow. They remain failing and are recorded in legacy_ui_failures.json. This is not a green full-suite claim. The 434-pass baseline depended on those deleted UI surfaces and cannot be reproduced under the backend-only endpoint contract. Full test stdout and JUnit evidence are retained.

## Engines and verified scope

VERIFIED_WORKING (offline scope): package imports/editable installation; SQLite startup; FastAPI 19 OpenAPI operations; signed sessions, CSRF, ownership/service security checks; known-label and structured intake; FactSelector and PromptEngine through independent synthetic generation; compiler/registry and all four exact DRAFT loads; DOCX publishing; nested/repeat tables; review preview/manual edit/revisions/rollback; interrupted-send resume, idempotency, prompt cache contracts, provider-specific recorded accounting and INR45 per-job consent/reservation tests. See original components.json for source ownership, backend_regression_final.xml for actual cases, and smoke.json for runtime paths/endpoints.

IMPLEMENTED_UNVERIFIED: general semantic prose extraction accuracy, complete narrative repair acceptance without historical checkpoints, real-provider prose quality/non-repetition, live style-only retrieval, complete Word layout/TOC/header/footer/page-number/END quality across all four filled proposals. Natural-language support remains deterministic known-label extraction and preservation of freeform evidence; missing specifications are never synthesized. No semantic-extraction model or new architecture was added. Anthropic integration uses urllib with bounded application retries, not an SDK retry layer.

INCOMPLETE: HTTP login/signup/session issuance, account administration and the complete upload/inspect/mapping/approve/activate registration workflow have no equivalent existing JSON routes after HTML deletion. Password authentication, signed sessions, user administration and template registration/review services are retained and directly testable. Current API exposure is only the 19 listed routes; no JSON endpoints were invented. Existing signed-cookie clients can access them, but a fresh external client has no HTTP login endpoint. Approval and explicit activation remain separate in services; all four candidate packages are DRAFT and not selectable production templates.

BLOCKED: final full-suite acceptance and production readiness; human candidate approval/activation; reviewed real-provider acceptance; full document-quality certification. The INR45 per-job advisory threshold with explicit over-target consent is retained. A cumulative USD8 live-test ceiling and USD2 credit-reserve enforcement were not found in the existing backend source; they must not be claimed implemented. No live testing is authorized by this work, and no live requests were made. Introducing that policy requires a defined ledger/balance authority before live tests.

## Shipping Central pagination

Word COM was available. The exact shipping_policy_central/2.0.2 template was opened read-only, repaginated and closed without saving. It has 14 pages; pages 6, 9 and 13 have zero body-text characters. This is evidence of empty-body pagination, not proof that no drawings exist on those pages or a complete visual certification. Structural inspection found seven standalone empty paragraphs containing explicit manual page breaks and no explicit odd/even section types. Those breaks warrant reviewed template/layout remediation, but causation was not conclusively established. No frozen package bytes were changed and no publisher workaround was applied merely to obtain PASS. See shipping_word_pagination.json and shipping_break_structure.json.

## Configuration and paths

Startup loads backend/.env before importing application services using python-dotenv with override=False. Existing process environment wins over .env; explicit provider constructor arguments win over provider environment defaults. Effective default Anthropic model in the isolated configuration check is claude-sonnet-5; APPLICATION_ANTHROPIC_MODEL can override through the provider factory. Credentials stay external or in ignored local .env files; no global environment changes were made.

By default ROOT is the backend directory, registry is backend/template_registry, runtime plans are backend/runtime_plans, jobs and storage are backend/output/application_jobs and backend/output/application_storage, and database is backend/output/application/app.db. PROPOSAL_APP_ROOT and PROPOSAL_APP_DB_PATH override those defaults. Verification used explicitly isolated output databases. No production database/job/checkpoint migration was performed. Existing state, if later configured externally, must be migrated separately. User/server state must never be deleted as test cleanup.

## Backend startup

```powershell
cd C:\HITANSHU\BDIL_PROPOSAL_AGENT\backend
.\.venv\Scripts\python.exe -m uvicorn proposal_ai_agent.api.app:app --host 127.0.0.1 --port 8000
```

Health: http://127.0.0.1:8000/api/health . Protected schema: /openapi.json ; interactive API docs: /docs (requires an existing authenticated session). There is no HTML login route. Set a private session secret via your local environment before any deployment. No server is left running by verification.

Repeat tests with `python -m pytest -q` in backend; known legacy UI failures remain intentionally visible. New focused checks: `python -m pytest tests/test_backend_relocation.py -q`. A short Windows --basetemp path is required for deeply nested checkpoint filenames; test invocations used the root _t directory with unique subdirectories. Do not rerun the old root environment.
