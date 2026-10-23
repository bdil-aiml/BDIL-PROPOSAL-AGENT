# BDIL Proposal Agent backend

Backend only. Current verified results and API inventory: [final report](docs/final_completion/FINAL_REPORT.md).

```powershell
cd C:\HITANSHU\BDIL_PROPOSAL_AGENT\backend
.\.venv\Scripts\python.exe -m uvicorn proposal_ai_agent.api.app:app --host 127.0.0.1 --port 8000
```

Recreate with Python 3.12: `python -m venv .venv`, install `requirements.lock`, then `pip install -e . --no-deps`.
Copy `.env.example` to ignored `.env` when needed. Existing process variables take precedence; the inherited Anthropic key was stale during verification. Set a private session secret before deployment.

Health: `/api/health`. JSON authentication: GET `/api/auth/csrf`, then POST `/api/auth/login` with cookie and `X-CSRF-Token`; use its rotated token for mutations. Signup is pending until administrator approval. Protected OpenAPI: `/openapi.json`.

Repeat the full relevant suite including new regression modules:

```powershell
.\.venv\Scripts\python.exe scripts/verify_final_backend.py
```

Verified: **440 passed, 0 failed, 33 historical skips, 0 errors**. The 17 retired deleted-HTML test functions and their replacements are explicitly archived/mapped in docs. No discovery or skip-map changes.

All four current candidate templates remain DRAFT and cannot be selected in production. Paid Claude calls: zero. Production readiness is BLOCKED pending human approval, live generation acceptance, extraction review labels and Word quality certification. The audited `_rollback` was deleted after direct user confirmation; `_t` is test working space.

Docker: `docker build --target offline-verification -t bdil-backend:offline-verification .` builds the tested offline startup target. The default production target retains strict approval admission; no credentials are copied into either image.
