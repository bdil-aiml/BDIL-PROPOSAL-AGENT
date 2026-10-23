"""Per-job advisory target with explicit over-target consent and durable exposure.

Reservations are conservative bounds, never measured costs. Unknown usage and
ambiguous sends retain their entire reservation; historical usage is untouched.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import sqlite3


def positive(value):
    if isinstance(value, bool):
        raise ValueError('invalid monetary configuration')
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError('invalid monetary configuration') from error
    if not result.is_finite() or result <= 0:
        raise ValueError('invalid monetary configuration')
    return result


@dataclass(frozen=True)
class SpendPolicy:
    model: str
    input_usd_per_m: Decimal
    output_usd_per_m: Decimal
    max_cache_write_usd_per_m: Decimal
    inr_per_usd: Decimal
    fx_date: str
    fx_source: str
    price_source: str
    target_inr: Decimal = Decimal('45')
    max_input_tokens: int = 200000
    cache_write_5m_usd_per_m: Decimal = Decimal('2.5')
    cache_write_1h_usd_per_m: Decimal = Decimal('4')
    cache_read_usd_per_m: Decimal = Decimal('.2')

    def __post_init__(self):
        for key in ('input_usd_per_m','output_usd_per_m','max_cache_write_usd_per_m','inr_per_usd','target_inr','cache_write_5m_usd_per_m','cache_write_1h_usd_per_m','cache_read_usd_per_m'):
            object.__setattr__(self,key,positive(getattr(self,key)))
        if not self.model or not self.fx_source.startswith('https://') or not self.price_source.startswith('https://'):
            raise ValueError('sourced model pricing and FX required')
        if self.max_cache_write_usd_per_m < max(self.cache_write_5m_usd_per_m,self.cache_write_1h_usd_per_m,self.cache_read_usd_per_m):
            raise ValueError('reservation rate must cover every configured input/cache rate')
        date.fromisoformat(self.fx_date)
        if type(self.max_input_tokens) is not int or self.max_input_tokens <= 0:
            raise ValueError('invalid pricing input limit')

    def snapshot(self):
        return {key:str(value) if isinstance(value,Decimal) else value for key,value in vars(self).items()}

    def reserve_inr(self, input_tokens, output_tokens, attempts):
        if any(type(v) is not int or v < 0 for v in (input_tokens,output_tokens,attempts)) or not 1 <= attempts <= 3:
            raise ValueError('verified token count and attempt bound required')
        if input_tokens > self.max_input_tokens:
            raise ValueError('request exceeds configured pricing tier')
        rate=max(self.input_usd_per_m,self.max_cache_write_usd_per_m)
        return (Decimal(input_tokens)*rate+Decimal(output_tokens)*self.output_usd_per_m)*attempts*self.inr_per_usd/1000000


def load_spend_policy(model, *, today=None):
    today=today or datetime.now(timezone.utc).date()
    fx_date=os.environ.get('APPLICATION_USD_INR_RATE_DATE','')
    try:
        age=(today-date.fromisoformat(fx_date)).days
    except ValueError as error:
        raise ValueError('dated FX configuration required') from error
    if not 0 <= age <= 7:
        raise ValueError('FX configuration must be dated within the last seven days')
    price_file=os.environ.get('APPLICATION_CLAUDE_PRICE_FILE')
    if price_file:
        try:
            prices=json.loads(Path(price_file).read_text(encoding='utf-8'))[model]
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError('model-specific pricing configuration unavailable') from None
    elif model=='claude-sonnet-5':
        prices={'input_usd_per_m':'2','output_usd_per_m':'10','max_cache_write_usd_per_m':'4','price_source':'https://platform.claude.com/docs/en/about-claude/pricing','max_input_tokens':200000}
    else:
        raise ValueError('model-specific pricing configuration required')
    if set(prices) - {'input_usd_per_m','output_usd_per_m','max_cache_write_usd_per_m','price_source','max_input_tokens','cache_write_5m_usd_per_m','cache_write_1h_usd_per_m','cache_read_usd_per_m'}:
        raise ValueError('pricing configuration cannot override spend consent or target')
    if price_file and not {'cache_write_5m_usd_per_m','cache_write_1h_usd_per_m','cache_read_usd_per_m'} <= set(prices):
        raise ValueError('complete configured cache rate card required')
    return SpendPolicy(model=model, inr_per_usd=positive(os.environ.get('APPLICATION_USD_INR_RATE','')),fx_date=fx_date,fx_source=os.environ.get('APPLICATION_USD_INR_RATE_SOURCE',''),**prices)


class JobSpendLedger:
    def __init__(self, path, *, job_id, policy, authorize_above_target=False):
        if type(authorize_above_target) is not bool or not job_id:
            raise ValueError('explicit job consent required')
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.job_id=job_id;self.policy=policy;self.authorized=authorize_above_target
        self.identity=json.dumps({'job_id':job_id,'policy':policy.snapshot(),'authorize_above_target':authorize_above_target},sort_keys=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS spend_policy (singleton INTEGER PRIMARY KEY CHECK(singleton=1), identity TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS spend_reservations (id INTEGER PRIMARY KEY, request_hash TEXT NOT NULL, reserved_inr TEXT NOT NULL, recorded_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS spend_reconciliations (reservation_id INTEGER PRIMARY KEY, actual_inr TEXT NOT NULL, provider_request_id TEXT UNIQUE NOT NULL, recorded_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS document_spend_limit (singleton INTEGER PRIMARY KEY CHECK(singleton=1), limit_inr TEXT NOT NULL, authorization TEXT, recorded_at TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO document_spend_limit VALUES (1,?,NULL,?)',('80',datetime.now(timezone.utc).isoformat()))
            db.execute('INSERT OR IGNORE INTO spend_policy VALUES (1,?)',(self.identity,))
            if db.execute('SELECT identity FROM spend_policy WHERE singleton=1').fetchone()[0]!=self.identity:
                raise ValueError('spend policy identity mismatch')

    def connect(self):
        return sqlite3.connect(self.path,timeout=30)

    @staticmethod
    def _exposure(db):
        return sum((Decimal(row[0]) for row in db.execute('SELECT coalesce(c.actual_inr,r.reserved_inr) FROM spend_reservations r LEFT JOIN spend_reconciliations c ON c.reservation_id=r.id')),Decimal(0))

    def exposure_inr(self):
        with self.connect() as db:return self._exposure(db)

    def authorize_document_limit(self,limit_inr,*,authorization):
        limit=positive(limit_inr)
        if limit>80 or not isinstance(authorization,str) or not authorization.strip():
            raise ValueError('Explicit document consent within INR80 is required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing=db.execute('SELECT limit_inr,authorization FROM document_spend_limit WHERE singleton=1').fetchone()
            if existing[1] is not None and existing!=(str(limit),authorization):
                raise ValueError('Document consent already recorded; cannot replace its authority')
            if self._exposure(db)>limit:raise ValueError('Document exposure already exceeds proposed cap')
            db.execute('UPDATE document_spend_limit SET limit_inr=?,authorization=?,recorded_at=? WHERE singleton=1',(str(limit),authorization,datetime.now(timezone.utc).isoformat()))

    def reconcile_known_response(self,request_hash,*,actual_inr,provider_request_id):
        actual=Decimal(str(actual_inr))
        if not actual.is_finite() or actual<0 or not provider_request_id:
            raise ValueError('Measured finite usage and provider identity required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT c.actual_inr,r.request_hash FROM spend_reconciliations c JOIN spend_reservations r ON r.id=c.reservation_id WHERE c.provider_request_id=?',(provider_request_id,)).fetchone()
            if prior is not None:
                if Decimal(prior[0])!=actual or prior[1]!=request_hash:raise ValueError('Measured response identity conflict')
                return
            row=db.execute('SELECT r.id FROM spend_reservations r LEFT JOIN spend_reconciliations c ON c.reservation_id=r.id WHERE r.request_hash=? AND c.reservation_id IS NULL ORDER BY r.id LIMIT 1',(request_hash,)).fetchone()
            if row is None:raise ValueError('No matching unreconciled send reservation')
            db.execute('INSERT INTO spend_reconciliations VALUES (?,?,?,?)',(row[0],str(actual),provider_request_id,datetime.now(timezone.utc).isoformat()))

    def reserve(self, request_hash, amount):
        amount=positive(amount)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT identity FROM spend_policy WHERE singleton=1').fetchone()[0]!=self.identity:
                raise ValueError('spend policy identity mismatch')
            prior=self._exposure(db)
            total=prior+amount
            cap,consent=db.execute('SELECT limit_inr,authorization FROM document_spend_limit WHERE singleton=1').fetchone()
            if total>Decimal(cap) or (total>self.policy.target_inr and not self.authorized and consent is None):
                return False,total
            db.execute('INSERT INTO spend_reservations(request_hash,reserved_inr,recorded_at) VALUES (?,?,?)',(request_hash,str(amount),datetime.now(timezone.utc).isoformat()))
            return True,total


class JobSpendAdmissionError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class SpendGuardedProvider:
    def __init__(self, provider, ledger):
        if provider.provider_id!='anthropic' or provider.model!=ledger.policy.model:
            raise ValueError('provider/model differs from spend policy')
        self.provider=provider;self.ledger=ledger

    @property
    def provider_id(self): return self.provider.provider_id
    @property
    def model(self): return self.provider.model
    @property
    def execution_policy_version(self): return self.provider.execution_policy_version
    @property
    def attempt_observer(self): return self.provider.attempt_observer
    @attempt_observer.setter
    def attempt_observer(self,value): self.provider.attempt_observer=value

    def generation_fingerprint_settings(self):
        return {**self.provider.generation_fingerprint_settings(),'spend_policy':self.ledger.policy.snapshot(),'authorize_above_target':self.ledger.authorized,'spend_guard_version':'advisory_target_v1'}

    def blocked(self,code):
        raise JobSpendAdmissionError(code)

    def generate(self,request):
        if getattr(self.provider, "generation_authorized", False) is not True:
            return self.blocked("ANTHROPIC_GENERATION_NOT_AUTHORIZED")
        try:
            counted=self.provider.count_tokens(request)
            tokens=counted['input_tokens']
            amount=self.ledger.policy.reserve_inr(tokens,request.visible_output_budget,request.max_provider_attempts or 3)
        except Exception:  # Counting failure must never authorize a paid send.
            return self.blocked('SPEND_ESTIMATE_UNAVAILABLE')
        body=self.provider.build_messages_body(request)
        digest=hashlib.sha256(json.dumps({'body':body,'output_budget':request.visible_output_budget},sort_keys=True).encode()).hexdigest()
        allowed,total=self.ledger.reserve(digest,amount)
        if not allowed:
            return self.blocked('OVER_TARGET_AUTHORIZATION_REQUIRED')
        # Persist BEFORE any billable send. Do not refund unknown/ambiguous usage.
        response = self.provider.generate(request)
        metrics = dict(response.metrics)
        # Only final, identity-bound measured usage settles an exposure bound.
        # Unknown/partial usage and transport interruption retain every reservation.
        if metrics.get('usage_finalized') is True and metrics.get('provider_request_id'):
            from proposal_ai_agent.application.anthropic_pricing import compute_anthropic_call_cost
            p=self.ledger.policy
            cost=compute_anthropic_call_cost(input_tokens=response.input_tokens,output_tokens=response.visible_output_tokens,cache_creation_input_tokens=metrics.get('cache_creation_input_tokens'),cache_read_input_tokens=metrics.get('cache_read_input_tokens'),usage=metrics,rates_usd_per_m={'input':p.input_usd_per_m,'output':p.output_usd_per_m,'cache_write_5m':p.cache_write_5m_usd_per_m,'cache_write_1h':p.cache_write_1h_usd_per_m,'cache_read':p.cache_read_usd_per_m})
            if cost.total_cost_usd is not None:
                self.ledger.reconcile_known_response(digest,actual_inr=Decimal(str(cost.total_cost_usd))*p.inr_per_usd,provider_request_id=metrics['provider_request_id'])
        policy = self.ledger.policy
        metrics["pricing_snapshot"] = {"model": policy.model, "source": policy.price_source, "rates_usd_per_m": {
            "input": str(policy.input_usd_per_m), "output": str(policy.output_usd_per_m),
            "cache_write_5m": str(policy.cache_write_5m_usd_per_m), "cache_write_1h": str(policy.cache_write_1h_usd_per_m),
            "cache_read": str(policy.cache_read_usd_per_m)}}
        metrics["fx_snapshot"] = {"inr_per_usd": str(policy.inr_per_usd), "date": policy.fx_date, "source": policy.fx_source}
        return response.model_copy(update={"metrics": metrics})


def guard_job_provider(provider, *, job_dir, job_id, metadata):
    """Initial execution and all review revisions share one job's consent/exposure."""
    actual = str(getattr(provider, "provider_id", "")).casefold()
    expected = str(metadata.get("provider", "")).casefold()
    if actual != "anthropic":
        if expected in {"anthropic", "claude"}:
            raise JobSpendAdmissionError("PROVIDER_IDENTITY_MISMATCH")
        return provider
    if expected not in {"anthropic", "claude"}:
        raise JobSpendAdmissionError("PROVIDER_IDENTITY_MISMATCH")
    consent = metadata.get("authorize_above_target", False)
    if type(consent) is not bool:
        raise JobSpendAdmissionError("JOB_SPEND_CONSENT_INVALID")
    try:
        policy = load_spend_policy(provider.model)
        ledger = JobSpendLedger(Path(job_dir) / "spend_budget.sqlite", job_id=job_id,
                                policy=policy, authorize_above_target=consent)
    except (OSError, ValueError, TypeError, KeyError):
        raise JobSpendAdmissionError("SPEND_POLICY_UNAVAILABLE") from None
    return SpendGuardedProvider(provider, ledger)
