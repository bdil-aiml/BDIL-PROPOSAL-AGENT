# Final backend verification ? 23 October 2026

Backend: `C:\HITANSHU\BDIL_PROPOSAL_AGENT\backend`

**Release verdict: BLOCKED. Offline acceptance: VERIFIED_WORKING.**

## Results

- Full relevant selection: **440 passed, 0 failed, 33 skipped, 0 errors**; one upstream FastAPI/HTTPX deprecation warning. See full_acceptance.log/xml. No paid/network attempts in pytest.
- Original comparison: 415 passed + 19 failed = 434 active cases. Directly approved retirement removed 17 deleted-HTML test functions; two remaining obsolete expectations were adapted to the current JSON/service contracts. Added 23 cases (3 relocation, 7 JSON client, 9 cumulative budget, 4 prose intake): 434 - 17 + 23 = 440. Original test sources are archived under docs/retired_tests_before_json. Discovery and the 33-entry historical skip map were not changed.
- The 33 skips still require excluded historical approved packages/recorded runtime checkpoints. They remain unavailable coverage, not passes. No additional skip/xfail was introduced.
- `_rollback`: audited 392-file snapshot deleted after direct user confirmation; no database/credential/job/checkpoint candidates or reparse points found. See rollback_deletion_audit.json. Original milestone repositories were not changed.
- Backend imports exclusively from `backend/src/proposal_ai_agent`; editable installation points to backend. A test metadata ambiguity caused the first full run to fail (439 pass); it now checks installed metadata in the active interpreter site-packages explicitly, plus the exact namespace path. RED log retained.
- Docker offline-verification image rebuilt from current source: health 200, protected route 401, UID 10001, signup 201/PENDING. Temporary container removed. Default production stage retains strict approved-package/session-secret admission; this is no deployment.

## Engines and acceptance limits

- VERIFIED_WORKING, offline: structured JSON and conservative explicit-prose intake; provenance spans, quantities/units, requested-target modality, conflicts and absent facts; ProjectFacts/FactSelector/planning/prompt contracts; grounding/repair regression contracts; DOCX publisher/OOXML/nested tables; all four exact current DRAFT input contracts/structural acceptance; existing preview, manual edit, validation, dependent update, revision diff/history, stale revision, rollback and approval/release policy regressions; SQLite, owner isolation, authentication, sessions, CSRF, idempotency, caches/checkpoints, interruption reservations and recorded accounting. Passed regression assertions do not certify filled real-provider documents.
- IMPLEMENTED_UNVERIFIED: general freeform semantic extraction accuracy and live Claude prose/repair/rewrite quality. Intake supports explicit grammatical relations, not arbitrary engineering inference. The original fictional 24 cases were copied byte-identically with review metadata: 18 development, six held-out, all PENDING_HUMAN_REVIEW. Parser evaluation completed, but no semantic accuracy claim or invented labels.
- Human Review: offline API/service regressions pass; manual edits make zero provider calls and preserve unrelated content. Targeted rewrites use the existing slot service and shared guarded provider transport. Preview is the existing content/outline preview, not a newly implemented Word/PDF editor. Real Claude rewrite E2E and full rendered-document review remain unverified.
- Cache evidence covers job-scoped fingerprints/invalidation/resume/idempotency and application isolation. Anthropic prompt-prefix cache reads remain separately accounted in recorded provider usage; application cache hits are not reported as provider cache reads.
- Security tests cover signed sessions, CSRF, role/owner isolation, last-admin safety, DRAFT rejection, transaction integrity, secure artifact access and spend consent. No production security certification or blanket absence-of-vulnerabilities claim.

## Fixed backend defects and additions

- Added JSON CSRF/login/signup/me/logout endpoints reusing existing password and account services. Login rotates session CSRF, generic errors and durable SQLite throttling; auth responses no-store. Signup cannot choose ADMIN and remains inactive/PENDING.
- Exposed existing account administration and template upload/inspection/guided mapping/validation/compile/approval/explicit activation services through typed authenticated JSON routes. Isolated fictional upload-to-activation regression passes; current four DRAFTs were never approved or activated.
- Fixed freeform input loss and incidental-colon misclassification with conservative prose extraction and exact provenance. Missing specifications and BOM data remain missing.
- Added atomic durable cumulative live-test exposure admission to each physical Claude Messages attempt: USD8 cap, USD2 protected reserve, verified balance/key/model/pricing binding, one-hour balance-proof freshness, integer monetary accounting, conservative reservation, actual provider usage reconciliation, request-ID deduplication, and fail-closed unknown/interrupted sends. INR45 job authorization remains independent. Timeout/ambiguous transport errors cannot automatically resend. HTTP error retries retain conservative reservation.
- Replaced only the directly approved obsolete HTML assertions with JSON/service coverage and retained four account service regressions and the complete onboarding lifecycle assertions. No validator weakened.

## Claude, sample and spending evidence

- `backend/.env` credential passed the non-generating Models API (HTTP 200); configured model `claude-sonnet-5` was returned. The inherited process key returned 401 and takes precedence under dotenv override=False. No credential is printed and no Windows/global variable changed. Use a shell with the intended credential explicitly configured; do not assume .env overrides an inherited key.
- Billing page observation was USD19.28, separately recorded from the zero-exposure local ledger. This is a point-in-time observation, not a live guarantee about other account users. New admissions fail closed on stale proof; renewing proof must preserve cumulative claims/history, never reset the ledger.
- Paid Claude calls: **0**; generated live tokens: **0**; new paid-test cost: **USD0.00**. No real generation request IDs, live-generated DOCX hashes or quality PASS are invented. The successful Models API request ID is in file_credential_discovery.json.
- Eligible fictional input: `examples/pru_2_0_10_fictional_qa.json`, SHA-256 `0f1b2dc2ba457c489a776af89eb433dd5ae05aeed1e505128bed63898f18171d`. Gate 1 and current PRU 2.0.10 Gate 2 pass; all 50 required selector paths and explicit synthetic application metadata are recorded in authorized_pru_sample.json. The original synthetic_project_facts.json fails current required-fact preflight. No values were invented to repair it.
- Production generation preflight remains BLOCKED_DRAFT_NOT_APPROVED. The valid sample does not authorize bypassing template governance. Historical tactical UAV data was not sent.

## Shipping Central pagination

- Read-only Word baseline has 14 pages. Rendered page 6 is a large vessel illustration; page 13 is an illustration with whitespace. Neither is an empty page. Page 9 is visibly empty apart from header/footer. Word page range 9038?9040 contains only form-feed plus paragraph mark; OOXML identifies standalone manual-page-break paragraph 123 immediately before Phase I.
- Prepared `output/final_completion/shipping_render/layout_correction_proposal.docx` as an **unregistered review proposal**, not an active/certified package. It removes that one empty break paragraph. Word then reports 13 pages with Phase I on page 9; proposal_page9.png was inspected. ZIP comparison changes only word/document.xml; all text nodes/table counts and all other members are preserved.
- Existing shipping_policy_central/2.0.2 bytes remain unchanged. Successor mapping/compilation, complete layout/TOC/header/footer review and human approval are still required before a registered correction can enter production. Full-document PDF export stalled, but bounded page-specific Word exports succeeded; the earlier export blocker is superseded for the three investigated pages only.

## Current candidate package hashes

- `project_pru/2.0.10` ? **DRAFT** ? `b64ddd01c1075b7df2c32daf0a5405484aa13182371040c05fe8f26397f731c2`
- `technical_proposal/2.0.2` ? **DRAFT** ? `be5981c7a151e38cf2adbb0731b03ced18c267ba93ca47e282a6bf602c0d9500`
- `shipping_policy_central/2.0.2` ? **DRAFT** ? `74205a62c6b91a5dbe7ec949462422d86f36b7b06dba6a16185b45045ff4ee37`
- `shipping_policy_state/2.0.2` ? **DRAFT** ? `2f0fbbe653ec088a0365b86bbb61dab06e6c587cf20d4ee28224b920cd7cb59e`

All 28 selected package files match the original consolidation inventory byte-for-byte; template_byte_integrity.json contains individual hashes. No successor package was registered.

## Current API operations (30)

- `GET /api/health`
- `GET /api/templates`
- `GET /api/templates/{template_id}/{version}/input-contract`
- `POST /api/proposals/analyze`
- `POST /api/proposals`
- `GET /api/proposals/{job_id}`
- `GET /api/proposals/{job_id}/artifact`
- `GET /api/proposals/{job_id}/review`
- `POST /api/proposals/{job_id}/review/slots/{slot_id}/approve`
- `POST /api/proposals/{job_id}/review/slots/{slot_id}/rewrite`
- `POST /api/proposals/{job_id}/review/approve-document`
- `POST /api/proposals/{job_id}/review/reject-document`
- `GET /api/proposals/{job_id}/review/preview`
- `GET /api/proposals/{job_id}/review/revisions`
- `POST /api/proposals/{job_id}/review/revisions/{revision_id}/rollback`
- `POST /api/proposals/{job_id}/review/slots/{slot_id}/manual-edit`
- `POST /api/proposals/{job_id}/review/slots/{slot_id}/correct-fact`
- `GET /api/usage`
- `GET /api/admin/templates`
- `GET /api/auth/csrf`
- `POST /api/auth/login`
- `POST /api/auth/signup`
- `GET /api/auth/me`
- `POST /api/auth/logout`
- `GET /api/admin/users`
- `POST /api/admin/users/{user_id}/{action}`
- `POST /api/admin/templates/upload`
- `GET /api/admin/templates/{template_id}/{version}/mapping`
- `PATCH /api/admin/templates/{template_id}/{version}/mapping/{slot_id}`
- `POST /api/admin/templates/{template_id}/{version}/{action}`

Account action: approve/reject/activate/deactivate/promote/demote. Template action: inspect/start-review/validate-review/save-review/compile/validate/approve/activate. Approval and activation are separate operations.

## Files and paths

Implementation/test/configuration files changed or added in this completion:

- `src/proposal_ai_agent/api/app.py`
- `src/proposal_ai_agent/api/auth_middleware.py`
- `src/proposal_ai_agent/api/routes/clients.py`
- `src/proposal_ai_agent/application/brief_input.py`
- `src/proposal_ai_agent/application/contracts.py`
- `src/proposal_ai_agent/application/prose_intake.py`
- `src/proposal_ai_agent/application/live_testing_budget.py`
- `src/proposal_ai_agent/template_architecture/anthropic.py`
- `tests/conftest.py`
- `tests/test_backend_interfaces.py`
- `tests/test_backend_relocation.py`
- `tests/test_json_client_api.py`
- `tests/test_cumulative_live_budget.py`
- `tests/test_freeform_intake.py`
- `tests/test_auth_account_lifecycle.py`
- `tests/test_signup_public_route.py`
- `tests/test_recorded_accounting.py`
- `tests/test_safe_structural_onboarding_e2e.py`
- `tests/test_brief_supplement_preservation.py`
- `tests/fixtures/intake_evaluation/DRAFT_PROMPT_EXPECTED_FACTS.json`
- `tests/fixtures/intake_evaluation/HUMAN_REVIEW.md`
- `examples/pru_2_0_10_fictional_qa.json`
- `Dockerfile`
- `.dockerignore`
- `scripts/verify_final_backend.py`
- `README.md`
- `docs/backend_restructuring.md`

Evidence and archived test sources are under docs/final_completion and docs/retired_tests_before_json. Generated Word/PDF/page-image review artifacts are under output/final_completion/shipping_render. Existing stateful output/database/job/checkpoint files were retained. `_t` remains disposable test working space; it is not an engine or production data store.

The consolidated root has no Git metadata, so tracked-secret status cannot be independently established by git ls-files. Local .env remains outside image context and the ignore rules exclude secrets; no secret was deliberately copied into source or reports. No commit/push occurred.

Default DB: backend/output/application/app.db; jobs: backend/output/application_jobs; storage: backend/output/application_storage; registry: backend/template_registry; runtime plans: backend/runtime_plans. Configuration can override these paths. Verification used isolated databases.

## Repeat verification and start backend

```powershell
cd C:\HITANSHU\BDIL_PROPOSAL_AGENT\backend
.\.venv\Scripts\python.exe scripts/verify_final_backend.py
.\.venv\Scripts\python.exe -m uvicorn proposal_ai_agent.api.app:app --host 127.0.0.1 --port 8000
```

Use a private session secret from the local environment. GET /api/auth/csrf first, retain its signed cookie, send X-CSRF-Token for login and subsequent mutations, and use the rotated token after login. Public signup requires separate administrator approval. See existing bootstrap-admin command for first administrator; no insecure login shortcut was introduced.

## Remaining release blockers

- **BLOCKED:** All current candidates are DRAFT; no approved/active production generation path
- **BLOCKED:** Real Claude generation, repair and rewrite quality acceptance not performed
- **BLOCKED:** 24-case semantic intake evaluation lacks human labels, including six held-out cases
- **BLOCKED:** Shipping layout correction is unregistered and requires successor mapping/compilation and separate human review
- **BLOCKED:** Full filled-document Word quality certification pending

No commits, pushes, deployment, frontend, global credential changes, paid generation or current-template activation were performed. Offline green regressions do not establish production readiness.
