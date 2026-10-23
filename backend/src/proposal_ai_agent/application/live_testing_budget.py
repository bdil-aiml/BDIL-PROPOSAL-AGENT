"""Atomic cumulative live-testing exposure; unknown sends fail closed across jobs."""
from __future__ import annotations
from contextlib import contextmanager
from decimal import Decimal,InvalidOperation,ROUND_CEILING
import hashlib,json,sqlite3,time,uuid
from pathlib import Path

class BudgetBlocked(RuntimeError):pass

def micro(value,allow_zero=False):
    try:
        d=Decimal(str(value))
        if not d.is_finite() or d<0 or (not allow_zero and d==0):raise ValueError()
        return int((d*1000000).to_integral_value(rounding=ROUND_CEILING))
    except (ValueError,InvalidOperation,OverflowError):raise BudgetBlocked('Invalid monetary amount') from None

class LiveTestingBudget:
    def __init__(self,path,key_fingerprint):
        self.path=Path(path);self.key=key_fingerprint
    @classmethod
    def create(cls,path,*,balance_usd,key_fingerprint,source,verified_at):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(path,timeout=30,isolation_level=None) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY CHECK(id=1), balance INTEGER NOT NULL, key_hash TEXT NOT NULL, source TEXT NOT NULL, verified REAL NOT NULL)')
            if db.execute('SELECT 1 FROM policy').fetchone():raise BudgetBlocked('Budget already initialized; never reset cumulative history')
            if not source or not key_fingerprint:raise BudgetBlocked('Verified balance provenance required')
            db.execute('INSERT INTO policy VALUES (1,?,?,?,?)',(micro(balance_usd),key_fingerprint,source,time.time() if verified_at is None else verified_at))
            db.execute('CREATE TABLE claims (id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, reserve INTEGER NOT NULL, actual INTEGER, state TEXT NOT NULL, request_id TEXT UNIQUE, created REAL NOT NULL)')
            db.execute('COMMIT')
        return cls(path,key_fingerprint)
    @contextmanager
    def transaction(self):
        if not self.path.is_file():raise BudgetBlocked('Verified provider balance and cumulative ledger required')
        with sqlite3.connect(self.path,timeout=30,isolation_level=None) as db:
            db.row_factory=sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            try:
                policy=db.execute('SELECT * FROM policy WHERE id=1').fetchone()
                if not policy or policy['key_hash']!=self.key:raise BudgetBlocked('Budget credential binding mismatch')
                yield db,policy
                db.execute('COMMIT')
            except BaseException:
                db.execute('ROLLBACK');raise
    def refresh_balance(self,*,balance_usd,source,verified_at):
        """Renew observed credit without resetting a single cumulative claim."""
        if not str(source).startswith('https://platform.claude.com/'):
            raise BudgetBlocked('Provider-console balance provenance required')
        if not 0 <= time.time()-verified_at <= 60:
            raise BudgetBlocked('A fresh provider balance observation is required')
        observed=micro(balance_usd,allow_zero=True)
        with self.transaction() as (db,policy):
            # Observed credit already reflects measured charges. Retain unmeasured
            # reservations in exposure; never add those back to available credit.
            measured=db.execute('SELECT coalesce(sum(actual),0) FROM claims').fetchone()[0]
            db.execute('CREATE TABLE IF NOT EXISTS balance_observations (observed INTEGER NOT NULL, source TEXT NOT NULL, verified REAL NOT NULL)')
            db.execute('INSERT INTO balance_observations VALUES (?,?,?)',(observed,source,verified_at))
            db.execute('UPDATE policy SET balance=?,source=?,verified=? WHERE id=1',(observed+measured,source,verified_at))

    def remaining_admissible_usd(self):
        with self.transaction() as (db,policy):
            stale=not 0 <= time.time()-policy['verified'] <= 3600
            unknown=db.execute("SELECT 1 FROM claims WHERE state IN ('SENT','UNKNOWN')").fetchone()
            used=db.execute('SELECT coalesce(sum(coalesce(actual,reserve)),0) FROM claims').fetchone()[0]
            remaining=0 if stale or unknown else max(0,min(8000000,policy['balance']-2000000)-used)
        return format(Decimal(remaining)/1000000,'.6f')

    def reserve(self,amount,payload_hash):
        amount=micro(amount)
        with self.transaction() as (db,policy):
            if not 0<=time.time()-policy['verified']<=3600:raise BudgetBlocked('Provider balance proof is missing, future-dated or older than one hour')
            if db.execute("SELECT 1 FROM claims WHERE state IN ('SENT','UNKNOWN')").fetchone():
                raise BudgetBlocked('Unconfirmed provider send/usage; no automatic resend or further spending')
            used=db.execute('SELECT coalesce(sum(coalesce(actual,reserve)),0) FROM claims').fetchone()[0]
            if used+amount>min(8000000,policy['balance']-2000000):raise BudgetBlocked('Cumulative USD8 cap or protected USD2 reserve would be exceeded')
            claim=uuid.uuid4().hex
            db.execute("INSERT INTO claims VALUES (?,?,?,NULL,'SENT',NULL,?)",(claim,payload_hash,amount,time.time()))
        return claim
    def finish(self,claim,*,actual_usd,request_id=None,rejected=False):
        actual=micro(actual_usd,allow_zero=True) if actual_usd is not None else None
        with self.transaction() as (db,policy):
            row=db.execute('SELECT * FROM claims WHERE id=?',(claim,)).fetchone()
            if row is None:raise BudgetBlocked('Unknown provider claim')
            if row['state']=='MEASURED':
                if row['actual']!=actual or row['request_id']!=request_id:raise BudgetBlocked('Reconciliation identity conflict')
                return
            if actual is not None and not request_id:actual=None
            db.execute('UPDATE claims SET actual=?,request_id=?,state=? WHERE id=?',(actual,request_id,'REJECTED' if rejected else 'MEASURED' if actual is not None else 'UNKNOWN',claim))
    def exposure_usd(self):
        with self.transaction() as (db,policy):
            used=db.execute('SELECT coalesce(sum(coalesce(actual,reserve)),0) FROM claims').fetchone()[0]
        return format(Decimal(used)/1000000,'.6f')

def budget_for_provider(api_key):
    from .paths import ROOT
    return LiveTestingBudget(ROOT/'output/live_testing/budget.sqlite',hashlib.sha256(api_key.encode()).hexdigest())

def estimate_request(body):
    # A byte-per-token bound includes serialized prompts/schema and cache-write premiums.
    # Rates must be an explicitly reviewed model-specific snapshot, never inferred.
    from .paths import ROOT
    path=ROOT/'output/live_testing/pricing.json'
    try:prices=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):raise BudgetBlocked('Verified live-test pricing snapshot required') from None
    if prices.get('model')!=body.get('model') or not str(prices.get('source','')).startswith('https://platform.claude.com/'):
        raise BudgetBlocked('Live-test model/pricing identity mismatch')
    rates=prices['rates_usd_per_m']
    inp=max(Decimal(str(rates[k])) for k in ('input','cache_write_5m','cache_write_1h','cache_read'))
    out=Decimal(str(rates['output']))
    if inp<=0 or out<=0 or not inp.is_finite() or not out.is_finite():raise BudgetBlocked('Invalid pricing rates')
    estimate=(len(json.dumps(body,ensure_ascii=False).encode('utf-8'))*inp+int(body['max_tokens'])*out)/1000000
    return estimate,rates

def measured_cost(parsed,rates):
    from .anthropic_pricing import compute_anthropic_call_cost
    usage=parsed.get('usage') if isinstance(parsed,dict) else None
    if not isinstance(usage,dict):return None
    # Preserve provider-specific cache arithmetic and unknown/partial usage semantics.
    result=compute_anthropic_call_cost(input_tokens=usage.get('input_tokens'),output_tokens=usage.get('output_tokens'),cache_creation_input_tokens=usage.get('cache_creation_input_tokens'),cache_read_input_tokens=usage.get('cache_read_input_tokens'),usage=usage,rates_usd_per_m=rates)
    return result.total_cost_usd


class Admission:
    def __init__(self,budget,claim,rates):self.budget,self.claim,self.rates=budget,claim,rates
    def finish(self,parsed,request_id):
        self.budget.finish(self.claim,actual_usd=measured_cost(parsed,self.rates),request_id=request_id)
    def reject(self,request_id=None):
        self.budget.finish(self.claim,actual_usd=None,request_id=request_id,rejected=True)

def admit_provider_request(body,api_key):
    amount,rates=estimate_request(body)
    budget=budget_for_provider(api_key)
    claim=budget.reserve(amount,hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest())
    return Admission(budget,claim,rates)
