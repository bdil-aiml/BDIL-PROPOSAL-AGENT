"""Recorded Claude accounting regressions; never opens application storage."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
# Prefer explicit tree arg; fall back to sibling proposed/ when launched from this folder.
if not (ROOT / "src").is_dir():
    ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proposal_ai_agent.application.anthropic_pricing import (  # noqa: E402
    compute_anthropic_call_cost as cost,
)

PAYLOAD = dict(
    input_tokens=10000,
    output_tokens=1000,
    cache_creation_input_tokens=4000,
    cache_read_input_tokens=2000,
    cache_creation={
        "ephemeral_5m_input_tokens": 3000,
        "ephemeral_1h_input_tokens": 1000,
    },
)


def diag(provider="anthropic", model="claude-sonnet-5", m=None, i=10000, o=1000, t=None):
    return NS(
        provider=provider,
        model=model,
        provider_metrics=m or {},
        prompt_token_count=i,
        candidate_token_count=o,
        total_token_count=t,
    )


class Correction(unittest.TestCase):
    def test_anthropic_uncached(self):
        c = cost(usage=PAYLOAD)
        self.assertEqual(c.standard_input_tokens, 10000)
        self.assertAlmostEqual(c.total_cost_usd, 0.0419)
        self.assertEqual(c.usage_state, "MEASURED")

    def test_unknown(self):
        self.assertIsNone(cost(usage={}).total_cost_usd)

    def test_partial(self):
        c = cost(usage={"input_tokens": 10000})
        self.assertIsNone(c.total_cost_usd)
        self.assertEqual(c.usage_state, "PARTIAL")
        self.assertEqual(c.known_cost_subtotal_usd, 0.02)

    def test_reported_zero(self):
        c = cost(
            usage=dict(
                input_tokens=0,
                output_tokens=0,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
            )
        )
        self.assertEqual(c.total_cost_usd, 0)
        self.assertEqual(c.usage_state, "MEASURED")

    def test_split_conflict(self):
        self.assertIsNone(cost(usage={**PAYLOAD, "cache_creation_input_tokens": 5000}).total_cost_usd)

    def test_unknown_ttl(self):
        p = {k: v for k, v in PAYLOAD.items() if k != "cache_creation"}
        self.assertIsNone(cost(usage=p).total_cost_usd)

    def test_invalid_count(self):
        self.assertIsNone(cost(usage={**PAYLOAD, "input_tokens": True}).total_cost_usd)

    def test_non_claude_never_priced_with_claude_rates(self):
        from proposal_ai_agent.application.provider_accounting import diagnostic_usage

        row = diagnostic_usage(
            diag(
                "gemini",
                "gemini-2.5-pro",
                {"cached_token_count": 4000, "total_token_count": 11500},
                t=11500,
            )
        )
        self.assertIsNone(row["estimated_total_cost_usd"])
        self.assertEqual(row["pricing_status"], "NON_CLAUDE_UNPRICED")
        self.assertNotEqual(row.get("pricing_status"), "COMPLETE")

    def test_unknown_model_unpriced(self):
        from proposal_ai_agent.application.provider_accounting import diagnostic_usage

        self.assertIsNone(
            diagnostic_usage(diag(model="unconfigured-model", m=PAYLOAD))[
                "estimated_total_cost_usd"
            ]
        )

    def test_partial_job_keeps_subtotal(self):
        from proposal_ai_agent.application.provider_accounting import summarize_diagnostics

        r = summarize_diagnostics([diag(m=PAYLOAD), diag(i=None, o=None)])
        self.assertIsNone(r["estimated_total_cost_usd"])
        self.assertAlmostEqual(r["known_cost_subtotal_usd"], 0.0419)
        self.assertEqual(r["usage_state"], "PARTIAL")
        self.assertEqual(r["pricing_status"], "PARTIAL")

    def test_service_never_defaults_unknown_cost_to_zero(self):
        from proposal_ai_agent.application.provider_accounting import summarize_diagnostics
        summary=summarize_diagnostics([])
        self.assertIsNone(summary['estimated_total_cost_usd'])

    def test_legacy_total_semantics_unchanged(self):
        from proposal_ai_agent.application.services.usage_service import _aggregate_events

        row = dict(
            job_id="j",
            input_tokens=40,
            output_tokens=20,
            total_tokens=60,
            estimated_cost=0.12,
            currency="USD",
        )
        r = _aggregate_events([row])
        self.assertEqual(r.total_tokens, 60)
        self.assertEqual(r.estimated_cost, 0.12)

    def test_partial_ledger_subtotal(self):
        from proposal_ai_agent.application.services.usage_service import _aggregate_events

        a = dict(
            job_id="j",
            input_tokens=40,
            output_tokens=20,
            total_tokens=60,
            estimated_cost=0.12,
            currency="USD",
        )
        b = {**a, "estimated_cost": None}
        r = _aggregate_events([a, b])
        self.assertIsNone(r.estimated_cost)
        self.assertEqual(r.known_cost_subtotal, 0.12)


class Ledger(unittest.TestCase):
    def setUp(self):
        from proposal_ai_agent.application.services import usage_service as u

        self.u = u
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE usage_events(id TEXT,user_id TEXT,proposal_id TEXT,job_id TEXT,"
            "provider TEXT,model TEXT,input_tokens INTEGER,output_tokens INTEGER,"
            "total_tokens INTEGER,estimated_cost REAL,currency TEXT,attempt_ref TEXT UNIQUE,"
            "created_at TEXT,cache_creation_input_tokens INTEGER,cache_read_input_tokens INTEGER,"
            "provider_request_id TEXT,metadata_json TEXT)"
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "j").mkdir()
        (self.root / "j2").mkdir()
        self.calls = [
            dict(
                slot_id="slot",
                ordinal=0,
                provider="anthropic",
                model="claude-sonnet-5",
                input_tokens=10000,
                output_tokens=1000,
                total_tokens=17000,
                thinking_tokens=None,
                duration=1,
                provider_request_id="req1",
                provider_attempt_count=1,
                completion_status="COMPLETE",
                stop_reason="stop",
                provider_metrics={**PAYLOAD, "usage_finalized": True},
                cache_creation_input_tokens=4000,
                cache_read_input_tokens=2000,
            )
        ]

        @contextmanager
        def tx():
            yield self.db

        self.patches = [
            patch.object(u, "ensure_usage_schema", lambda: None),
            patch.object(u, "get_generation_job", lambda _: NS(user_id="user", proposal_id="prop")),
            patch.object(u, "transaction", tx),
            patch.object(u, "_extract_calls_from_checkpoint", lambda *args: list(self.calls)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.db.close()
        self.tmp.cleanup()

    def harvest(self, j="j"):
        return self.u.harvest_job_usage(job_id=j, jobs_root=self.root)

    def _boom_insert(self, message: str):
        class BoomConn:
            def __init__(self, inner, msg):
                self._inner = inner
                self._msg = msg

            def execute(self, sql, params=None):
                if isinstance(sql, str) and "INSERT INTO usage_events" in sql:
                    raise sqlite3.IntegrityError(self._msg)
                return (
                    self._inner.execute(sql, params)
                    if params is not None
                    else self._inner.execute(sql)
                )

            def __getattr__(self, name):
                return getattr(self._inner, name)

        @contextmanager
        def tx():
            yield BoomConn(self.db, message)

        return patch.object(self.u, "transaction", tx)

    def test_repeated_harvest(self):
        self.assertEqual(self.harvest(), 1)
        self.assertEqual(self.harvest(), 0)

    def test_new_request_same_slot(self):
        self.harvest()
        self.calls = [{**self.calls[0], "provider_request_id": "req2"}]
        self.assertEqual(self.harvest(), 1)

    def test_two_jobs_distinct_requests(self):
        self.harvest()
        self.calls = [{**self.calls[0], "provider_request_id": "req2"}]
        self.assertEqual(self.harvest("j2"), 1)

    def test_historical_cost_not_overwritten(self):
        self.harvest()
        self.db.execute("UPDATE usage_events SET estimated_cost=123.0,metadata_json='{}'")
        self.assertEqual(self.harvest(), 0)
        self.assertEqual(self.db.execute("SELECT estimated_cost FROM usage_events").fetchone()[0], 123)

    def test_duplicate_attempt_ref_is_narrow(self):
        self.harvest()
        # Simulate race: SELECT miss then UNIQUE(attempt_ref) hit — must not raise.
        with self._boom_insert("UNIQUE constraint failed: usage_events.attempt_ref"):
            self.assertEqual(self.harvest(), 0)

    def test_unrelated_integrity_error_surfaces(self):
        with self._boom_insert("FOREIGN KEY constraint failed"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.harvest()

    def test_unique_on_other_column_surfaces(self):
        with self._boom_insert("UNIQUE constraint failed: usage_events.id"):
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                self.harvest()
        self.assertNotIn("attempt_ref", str(ctx.exception).casefold())

    def test_check_constraint_surfaces(self):
        with self._boom_insert("CHECK constraint failed: estimated_cost"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.harvest()

    def test_not_null_constraint_surfaces(self):
        with self._boom_insert("NOT NULL constraint failed: usage_events.user_id"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.harvest()


class UnresolvedDedup(Ledger):
    def test_same_request_copied_slot(self):
        self.harvest()
        self.calls = [{**self.calls[0], "slot_id": "other"}]
        self.assertEqual(self.harvest(), 0)

    def test_same_request_refined_stream_usage(self):
        self.harvest()
        self.calls = [
            {
                **self.calls[0],
                "output_tokens": 1001,
                "provider_metrics": {
                    **PAYLOAD,
                    "output_tokens": 1001,
                    "usage_finalized": True,
                },
            }
        ]
        self.assertEqual(self.harvest(), 0)
        row = self.db.execute("SELECT output_tokens, estimated_cost FROM usage_events").fetchone()
        self.assertEqual(row["output_tokens"], 1001)
        self.assertIsNotNone(row["estimated_cost"])

    def test_same_request_copied_job(self):
        self.harvest()
        self.assertEqual(self.harvest("j2"), 0)
        owners = {
            r["job_id"]
            for r in self.db.execute(
                "SELECT job_id FROM usage_events WHERE provider_request_id='req1'"
            )
        }
        self.assertEqual(owners, {"j"})

    def test_missing_request_id_stream_refine_same_ordinal(self):
        self.calls = [
            {
                **self.calls[0],
                "provider_request_id": None,
                "output_tokens": 1000,
                "provider_metrics": {**PAYLOAD, "usage_finalized": False},
            }
        ]
        self.assertEqual(self.harvest(), 1)
        self.calls = [
            {
                **self.calls[0],
                "provider_request_id": None,
                "output_tokens": 1001,
                "provider_metrics": {
                    **PAYLOAD,
                    "output_tokens": 1001,
                    "usage_finalized": True,
                },
            }
        ]
        self.assertEqual(self.harvest(), 0)
        self.assertEqual(
            self.db.execute("SELECT output_tokens FROM usage_events").fetchone()[0],
            1001,
        )

    def test_force_revision_appended_ordinal_counts(self):
        self.calls = [
            {**self.calls[0], "ordinal": 0, "provider_request_id": "req-old"},
        ]
        self.assertEqual(self.harvest(), 1)
        self.calls = [
            {**self.calls[0], "ordinal": 0, "provider_request_id": "req-old"},
            {**self.calls[0], "ordinal": 1, "provider_request_id": "req-new"},
        ]
        self.assertEqual(self.harvest(), 1)


class CrossJobAttribution(Ledger):
    def test_copied_response_excluded_from_foreign_job_summary(self):
        from proposal_ai_agent.application.provider_accounting import summarize_diagnostics

        self.harvest()
        owned_j = {"req1"}
        owned_j2: set[str] = set()
        copied = diag(m={**PAYLOAD, "provider_request_id": "req1"})
        independent = diag(m={**PAYLOAD, "provider_request_id": "req2"}, o=500)

        def billable(diags, owned):
            keep = []
            for d in diags:
                rid = (d.provider_metrics or {}).get("provider_request_id")
                if rid is None or rid in owned:
                    keep.append(d)
            return summarize_diagnostics(keep)

        j_summary = billable([copied], owned_j)
        j2_summary = billable([copied], owned_j2)
        self.assertAlmostEqual(j_summary["estimated_total_cost_usd"], 0.0419)
        self.assertIsNone(j2_summary["estimated_total_cost_usd"])
        self.assertEqual(j2_summary["provider_calls"], 0)

        # Independent request on j2 remains billable for j2.
        j2_own = billable([independent], {"req2"})
        self.assertEqual(j2_own["provider_calls"], 1)


class CheckpointIdentity(unittest.TestCase):
    def test_anthropic_response_id_survives_checkpoint_roundtrip(self):
        from proposal_ai_agent.template_architecture.checkpoint import (
            CheckpointStore,
            GenerationCheckpoint,
            GenerationJobStatus,
            ProviderCallDiagnostics,
            ResumeFingerprint,
            SlotCheckpoint,
            SlotCheckpointStatus,
        )
        from proposal_ai_agent.template_architecture.fingerprints import (
            RegenerationMode,
            SlotFingerprintStatus,
            SlotValueOrigin,
        )
        from proposal_ai_agent.template_architecture.generation_job import (
            _safe_provider_metrics,
        )
        from proposal_ai_agent.template_architecture.provider_contracts import (
            CompletionStatus,
        )

        raw_metrics = {
            "provider_request_id": "msg_stable_abc",
            "stop_reason": "end_turn",
            "usage_finalized": True,
            "cache_creation_input_tokens": 4000,
            "cache_read_input_tokens": 2000,
            "cache_creation_5m_input_tokens": 3000,
            "cache_creation_1h_input_tokens": 1000,
            "input_tokens": 10000,  # stripped as common field key
        }
        safe = _safe_provider_metrics(raw_metrics)
        self.assertEqual(safe.get("provider_request_id"), "msg_stable_abc")
        self.assertNotIn("local:", str(safe.get("provider_request_id")))

        diag_row = ProviderCallDiagnostics(
            provider="anthropic",
            model="claude-sonnet-5",
            prompt_token_count=10000,
            candidate_token_count=1000,
            total_token_count=17000,
            completion_status=CompletionStatus.COMPLETE,
            provider_attempt_count=1,
            provider_metrics=safe,
        )
        # Direct model roundtrip (restart without filesystem).
        restored = ProviderCallDiagnostics.model_validate(diag_row.model_dump(mode="json"))
        self.assertEqual(
            restored.provider_metrics.get("provider_request_id"), "msg_stable_abc"
        )

        fingerprint = ResumeFingerprint(
            template_id="demo",
            template_version="1.0.0",
            template_hash="a" * 64,
            input_hash="b" * 64,
            prompt_policy_version="v1",
            provider="anthropic",
            model="claude-sonnet-5",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp))
            checkpoint = GenerationCheckpoint(
                generation_id="gen1",
                job_status=GenerationJobStatus.RUNNING,
                regeneration_mode=RegenerationMode.AUTO_CHANGED_SLOTS,
                fingerprint=fingerprint,
                slots={
                    "slot_a": SlotCheckpoint(
                        slot_id="slot_a",
                        status=SlotCheckpointStatus.VALIDATED,
                        origin=SlotValueOrigin.GENERATED,
                        fingerprint_status=SlotFingerprintStatus.DIRTY,
                        accepted_value="hello",
                        provider_diagnostics=(diag_row,),
                    )
                },
            )
            store.save_atomic(checkpoint)
            loaded = store.load("gen1")
        metrics = loaded.slots["slot_a"].provider_diagnostics[0].provider_metrics
        self.assertEqual(metrics.get("provider_request_id"), "msg_stable_abc")
        self.assertTrue(metrics.get("usage_finalized"))

    def test_missing_anthropic_id_does_not_mint_local_uuid(self):
        from proposal_ai_agent.template_architecture.anthropic import AnthropicTextProvider

        provider = AnthropicTextProvider(
            api_key="test-key",
            generation_authorized=True,
        )
        response = provider._parse_response(
            envelope={
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
            },
            attempts=1,
            duration=0.1,
            visible_budget=100,
            execution_budget=100,
        )
        self.assertNotIn("provider_request_id", response.metrics)
        self.assertTrue(response.metrics.get("usage_finalized"))
        self.assertNotIn("local:", json.dumps(response.metrics))


if __name__ == "__main__":
    unittest.main(verbosity=2)
