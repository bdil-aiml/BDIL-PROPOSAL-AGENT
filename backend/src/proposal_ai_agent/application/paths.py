"""Filesystem roots for the application layer (no production DB)."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("PROPOSAL_APP_ROOT") or Path(__file__).resolve().parents[3]).resolve()
REGISTRY_ROOT = ROOT / "template_registry"
RUNTIME_PLANS_ROOT = ROOT / "runtime_plans"
APPLICATION_JOBS_ROOT = ROOT / "output" / "application_jobs"
APPLICATION_STORAGE_ROOT = ROOT / "output" / "application_storage"
TEMPLATE_WORKSPACE_ROOT = APPLICATION_STORAGE_ROOT / "templates"
TEMP_UPLOADS_ROOT = APPLICATION_STORAGE_ROOT / "temp" / "uploads"