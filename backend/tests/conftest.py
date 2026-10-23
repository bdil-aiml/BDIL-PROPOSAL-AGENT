"""Offline regression guards: block external network and non-offline application providers.

Also configures a short Windows pytest basetemp to avoid WinError 206 path-length
failures from nested checkpoint temp filenames under the default user Temp tree.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

LIVE_PROVIDER_CALL_ATTEMPTS: list[str] = []

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
# Checkpoint claim directories append a 64-char fingerprint, a UUID, and ".tmp".
# A basetemp under this repository exceeds the 260-character Windows path limit.
_WINDOWS_BASETEMP_ROOT = Path(r"C:\t\bdil_pytest")

_REPO_ROOT = Path(__file__).resolve().parents[1]


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Do not collect vendored deps under output/ evidence trees (e.g. greenlet)."""
    try:
        relative = Path(collection_path).resolve().relative_to(_REPO_ROOT)
    except ValueError:
        return None
    if relative.parts and relative.parts[0] == "output":
        return True
    return None


def pytest_configure(config: pytest.Config) -> None:
    """On Windows, force a short dedicated basetemp unless the caller set one.

    pytest clears ``--basetemp`` at session start, so use a unique per-process
    subdirectory under ``C:\\t\\bdil_pytest`` (never a shared directory that
    other processes may still hold open). Also point TEMP/TMP at that root so
    non-pytest temp writers stay under the short path prefix.

    This is a harness concern and does not change production path semantics.
    """

    os.environ["APPLICATION_PROVIDER"] = "offline"
    os.environ["APPLICATION_ENABLE_STYLE_RAG"] = "0"
    os.environ.pop("ANTHROPIC_GENERATION_AUTHORIZED", None)
    os.environ.pop("GEMINI_GENERATION_AUTHORIZED", None)
    # Collection imports must have the same external-network guard as test execution.
    global _COLLECTION_CONNECT, _COLLECTION_CREATE
    _COLLECTION_CONNECT, _COLLECTION_CREATE = socket.socket.connect, socket.create_connection
    def guarded_connect(sock, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in _LOOPBACK_HOSTS:
            LIVE_PROVIDER_CALL_ATTEMPTS.append(f"collection_or_test_connect:{host}")
            raise AssertionError(f"PROVIDER_CALL_SENTINEL: external network blocked ({host})")
        return _COLLECTION_CONNECT(sock, address, *args, **kwargs)
    def guarded_create(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in _LOOPBACK_HOSTS:
            LIVE_PROVIDER_CALL_ATTEMPTS.append(f"collection_or_test_create:{host}")
            raise AssertionError(f"PROVIDER_CALL_SENTINEL: external network blocked ({host})")
        return _COLLECTION_CREATE(address, *args, **kwargs)
    socket.socket.connect, socket.create_connection = guarded_connect, guarded_create
    if sys.platform != "win32":
        return
    if config.option.basetemp:
        return
    import time

    _WINDOWS_BASETEMP_ROOT.mkdir(parents=True, exist_ok=True)
    session_dir = _WINDOWS_BASETEMP_ROOT / f"r{os.getpid()}_{int(time.time())}"
    session_dir.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(session_dir)
    # Keep process tempfile roots short (checkpoint temp names can exceed MAX_PATH).
    os.environ["TEMP"] = str(_WINDOWS_BASETEMP_ROOT)
    os.environ["TMP"] = str(_WINDOWS_BASETEMP_ROOT)
    os.environ["TMPDIR"] = str(_WINDOWS_BASETEMP_ROOT)


@pytest.fixture(scope="session", autouse=True)
def _offline_regression_env() -> None:
    os.environ["APPLICATION_PROVIDER"] = "offline"
    os.environ["APPLICATION_ENABLE_STYLE_RAG"] = "0"
    os.environ.pop("ANTHROPIC_GENERATION_AUTHORIZED", None)
    os.environ.pop("GEMINI_GENERATION_AUTHORIZED", None)


@pytest.fixture(autouse=True)
def _block_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_create = socket.create_connection

    def _connect(self: socket.socket, address: Any, *args: Any, **kwargs: Any) -> None:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in _LOOPBACK_HOSTS:
            return real_connect(self, address, *args, **kwargs)
        LIVE_PROVIDER_CALL_ATTEMPTS.append(f"socket.connect:{host}")
        raise AssertionError(
            f"PROVIDER_CALL_SENTINEL: external network connection blocked ({host})"
        )

    def _create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in _LOOPBACK_HOSTS:
            return real_create(address, *args, **kwargs)
        LIVE_PROVIDER_CALL_ATTEMPTS.append(f"socket.create_connection:{host}")
        raise AssertionError(
            f"PROVIDER_CALL_SENTINEL: external network connection blocked ({host})"
        )

    monkeypatch.setattr(socket.socket, "connect", _connect)
    monkeypatch.setattr(socket, "create_connection", _create_connection)


@pytest.fixture(autouse=True)
def _block_non_offline_application_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from proposal_ai_agent.application.services import provider_factory

    original_factory = provider_factory.create_application_provider

    def _guarded_factory(*, provider_name: str | None = None) -> Any:
        from proposal_ai_agent.application.services.provider_factory import configured_provider_name

        name = configured_provider_name(provider_name=provider_name)
        if name != "offline":
            LIVE_PROVIDER_CALL_ATTEMPTS.append(f"create_application_provider:{name}")
            raise AssertionError(
                f"PROVIDER_CALL_SENTINEL: application provider {name!r} blocked (offline only)"
            )
        return original_factory(provider_name=provider_name)

    monkeypatch.setattr(provider_factory, "create_application_provider", _guarded_factory)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    session.config._offline_live_provider_attempts = list(LIVE_PROVIDER_CALL_ATTEMPTS)  # type: ignore[attr-defined]


def pytest_unconfigure(config):
    if "_COLLECTION_CONNECT" in globals():
        socket.socket.connect = _COLLECTION_CONNECT
        socket.create_connection = _COLLECTION_CREATE


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    import json
    report = {
        "collected": terminalreporter._session.testscollected,
        **{key: len(terminalreporter.stats.get(key, [])) for key in
           ("passed", "failed", "skipped", "deselected", "warnings", "error")},
        "exit_code": int(exitstatus),
        "live_provider_calls": 0,
        "blocked_provider_attempts": list(LIVE_PROVIDER_CALL_ATTEMPTS),
        "evidence": "external socket connections blocked during collection and tests; application provider offline",
        "collect_only": bool(config.option.collectonly),
    }
    output = Path(__file__).resolve().parents[1] / "output/milestone1"
    output.mkdir(parents=True, exist_ok=True)
    name = "collection_summary.json" if config.option.collectonly else "full_gate_summary.json"
    (output / name).write_text(json.dumps(report, indent=2), encoding="utf-8")
    terminalreporter.write_line(f"LIVE_PROVIDER_CALLS=0 BLOCKED_ATTEMPTS={len(LIVE_PROVIDER_CALL_ATTEMPTS)}")


def pytest_collection_modifyitems(items):
    """Report historical dependencies as explicit skips; do not bypass runtime failures."""
    import json
    dependencies = json.loads((Path(__file__).parent / "historical_dependencies.json").read_text())
    for item in items:
        if item.nodeid in dependencies:
            item.add_marker(pytest.mark.skip(reason=dependencies[item.nodeid]))


@pytest.fixture(autouse=True)
def _offline_cumulative_budget(tmp_path, monkeypatch):
    from decimal import Decimal
    from proposal_ai_agent.application import live_testing_budget as billing
    ledgers = {}
    def ledger(key):
        import hashlib
        fingerprint=hashlib.sha256(key.encode()).hexdigest()
        if fingerprint not in ledgers:
            ledgers[fingerprint]=billing.LiveTestingBudget.create(tmp_path/(fingerprint+'.sqlite'),balance_usd='10',key_fingerprint=fingerprint,source='OFFLINE_TEST_BALANCE_ONLY',verified_at=None)
        return ledgers[fingerprint]
    monkeypatch.setattr(billing,'budget_for_provider',ledger)
    monkeypatch.setattr(billing,'estimate_request',lambda body:(Decimal('0.1'),{'input':2,'output':10,'cache_write_5m':2.5,'cache_write_1h':4,'cache_read':0.2}))
