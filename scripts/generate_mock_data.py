#!/usr/bin/env python3
"""
generate_mock_data.py  (Phase 1 - adversarial edition)
======================================================
Generates the three raw sources (CRM CSV, billing CSV, API gateway JSON) and,
optionally, injects *controlled* data defects so that every downstream layer
can be tested against a known answer.

Three defect families (and who is expected to react to them):

  1. RECOVERABLE NOISE   -> Silver must normalise it, NOT reject it
       whitespace / casing / separator variants of IDs, ISO-8601 timestamp
       variants, inactive-status spelling variants.
  2. TECHNICAL DEFECTS   -> Silver must remove (duplicates) or quarantine (rejects)
       exact + conflicting duplicates, unparseable IDs, invalid months / dates /
       amounts / timestamps, missing rate_card / event_id.
  3. BUSINESS DEFECTS    -> Silver must PRESERVE them; Gold must classify them
       missing invoice, orphan invoices, next-month invoice dates, usage with no
       CRM record, usage on inactive customers (incl. big "spikes").

Everything injected is counted and written to `_expected_defects.json`
(next to the raw files by default). That file is the test oracle:
`expected_silver` is directly comparable to `silver_cleansed/_silver_run.json`.

Reproducibility guarantees
--------------------------
* Baseline data uses the original RNG stream. With `--profile clean` the three
  files are byte-identical to the pre-Phase-1 generator output.
* Defects use a separate RNG stream (seed + 1), so toggling defects never
  changes the baseline customers.
* The golden customer (4521, the 24.00 USD leakage scenario) is never mutated.

Usage (from anywhere; defaults are anchored on the repo root):
    python scripts/generate_mock_data.py                       # standard defects
    python scripts/generate_mock_data.py --profile clean       # original data
    python scripts/generate_mock_data.py --profile stress      # trips Silver gates
    python scripts/generate_mock_data.py --customers 400 --out-dir /tmp/raw
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
SEED = 42
PERIOD = "2026-03"
NEXT_PERIOD = "2026-04"
RATE_CARD = Decimal("0.002")
SUBSCRIPTION_FEE = Decimal("100.00")

BASELINE_CUSTOMERS = 5000          # profile counts below are defined for this size
LEAKAGE_CUSTOMER_ID = 4521         # golden record: never mutated
LEAKAGE_CALLS = 12_000

# IDs of the additive cohorts (never collide with 1001..~6000)
SPIKE_INACTIVE_BASE = 7001         # in CRM but inactive; huge usage; invoice of 0.00
SPIKE_NO_CRM_BASE = 7101           # not in CRM; huge usage; no invoice at all
ORPHAN_INVOICE_BASE = 8001         # invoice only: no CRM, no usage
SPIKE_CALLS_RANGE = (15_000, 30_000)

ENDPOINTS = ["/v1/search", "/v1/translate", "/v1/classify", "/v1/embed", "/v1/summarize"]
NAME_PREFIXES = ["Atlas", "Nova", "Sahara", "Medina", "Cedar", "Orion", "Argan", "Zellij", "Global", "Tech", "Data", "Cloud"]
NAME_SUFFIXES = ["Digital", "Logistics", "Retail", "Systems", "Consulting", "Labs", "Solutions", "Networks"]

# Reject reasons: MUST stay identical to the constants in silver_transform.py
R_CRM_ID = "unparseable crm_customer_id"
R_BILL_ID = "unparseable billing customer_id"
R_BILL_MONTH = "invalid billing month (expected YYYY-MM)"
R_BILL_DATE = "invalid invoice_date"
R_BILL_AMOUNT = "non-numeric billing amount"
R_API_KEY = "unparseable api_key"
R_API_TS = "invalid event_timestamp"
R_API_RATE = "missing/invalid rate_card"
R_API_EVENT_ID = "missing event_id"

NO_CRM_STATUS = "no_crm_record"   # label Silver uses for customers absent from CRM


def money(value: Decimal) -> Decimal:
    """Round to 2 decimals with commercial rounding (half up)."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# --------------------------------------------------------------------------- #
# Defect plans
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DefectPlan:
    """Number of defects to inject (defined for BASELINE_CUSTOMERS customers)."""
    name: str
    # --- 1. recoverable noise -------------------------------------------- #
    crm_id_noise: int = 0              # rows whose CRM id has spaces/case/separator noise
    billing_id_noise: int = 0
    api_key_noise: int = 0             # events whose api_key is noisy
    api_ts_format_variants: int = 0    # valid ISO-8601 variants ("... 10:11:12", "+00:00")
    # --- 2a. duplicates ---------------------------------------------------- #
    crm_duplicates: int = 0
    billing_exact_duplicates: int = 0
    billing_conflicting_duplicates: int = 0   # same invoice_id, different amount (appended AFTER original)
    api_exact_duplicates: int = 0
    api_retry_duplicates: int = 0             # same event_id, timestamp +1..30s
    # --- 2b. rejects -------------------------------------------------------- #
    crm_unparseable_id: int = 0
    billing_unparseable_id: int = 0
    billing_invalid_month: int = 0
    billing_invalid_invoice_date: int = 0
    billing_non_numeric_amount: int = 0
    api_unparseable_key: int = 0
    api_invalid_timestamp: int = 0
    api_missing_rate: int = 0
    api_missing_event_id: int = 0
    # --- 3. business cohorts taken from baseline 'correct' customers --------- #
    missing_invoice: int = 0           # usage + CRM, but NO invoice row at all
    next_month_invoice: int = 0        # invoice_date in April for a March invoice
    crm_missing: int = 0               # usage + invoice, but absent from CRM
    inactive_with_usage: int = 0       # CRM status inactive/suspended/cancelled, still billed + used
    # --- 3b. additive cohorts (brand-new customer ids) ----------------------- #
    spike_inactive: int = 0
    spike_no_crm: int = 0
    orphan_invoices: int = 0


CLEAN = DefectPlan(name="clean")

STANDARD = DefectPlan(
    name="standard",
    crm_id_noise=120, billing_id_noise=120, api_key_noise=600, api_ts_format_variants=300,
    crm_duplicates=25, billing_exact_duplicates=15, billing_conflicting_duplicates=5,
    api_exact_duplicates=400, api_retry_duplicates=100,
    crm_unparseable_id=20,
    billing_unparseable_id=6, billing_invalid_month=12, billing_invalid_invoice_date=6,
    billing_non_numeric_amount=8,
    api_unparseable_key=60, api_invalid_timestamp=40, api_missing_rate=30, api_missing_event_id=20,
    missing_invoice=30, next_month_invoice=60, crm_missing=25, inactive_with_usage=25,
    spike_inactive=3, spike_no_crm=3, orphan_invoices=10,
)  # reject rates stay < 1% per source -> default Silver gates PASS

# Same as standard but reject volumes well above the 1% gate -> Silver must HALT.
STRESS = replace(
    STANDARD, name="stress",
    crm_unparseable_id=160,
    billing_unparseable_id=40, billing_invalid_month=80, billing_invalid_invoice_date=40,
    billing_non_numeric_amount=60,
    api_unparseable_key=8_000, api_invalid_timestamp=6_000, api_missing_rate=4_000,
    api_missing_event_id=2_000,
)

PROFILES = {p.name: p for p in (CLEAN, STANDARD, STRESS)}


def scale_plan(plan: DefectPlan, n_customers: int) -> DefectPlan:
    """Scale every non-zero count proportionally (min 1) for smaller/larger datasets."""
    factor = n_customers / BASELINE_CUSTOMERS
    values = {
        key: (value if key == "name" else (0 if value == 0 else max(1, round(value * factor))))
        for key, value in asdict(plan).items()
    }
    return DefectPlan(**values)


# --------------------------------------------------------------------------- #
# BASELINE generation (RNG consumption order is identical to the original script)
# --------------------------------------------------------------------------- #
def customer_ids(n_customers: int) -> tuple[list[int], list[int]]:
    regular = [i for i in range(1001, 1001 + n_customers) if i != LEAKAGE_CUSTOMER_ID]
    return regular, regular + [LEAKAGE_CUSTOMER_ID]


def build_profiles(rng: random.Random, regular_ids: list[int]) -> dict:
    """Return {customer_number: {'calls': int, 'error_type': str}}."""
    profiles = {}
    for cid in regular_ids:
        # 85% correct, 8% missing_billing, 5% amount_mismatch, 2% unexpected_billing
        error_type = rng.choices(
            ["correct", "missing_billing", "amount_mismatch", "unexpected_billing"],
            weights=[85, 8, 5, 2], k=1,
        )[0]
        calls = 0 if error_type == "unexpected_billing" else rng.randint(20, 600)
        profiles[cid] = {"calls": calls, "error_type": error_type}
    profiles[LEAKAGE_CUSTOMER_ID] = {"calls": LEAKAGE_CALLS, "error_type": "missing_billing"}
    return profiles


def build_crm_rows(rng: random.Random, all_ids: list[int]) -> list[list[str]]:
    rows: list[list[str]] = []
    for cid in all_ids:
        name = ("Atlas Digital Services" if cid == LEAKAGE_CUSTOMER_ID
                else f"{rng.choice(NAME_PREFIXES)} {rng.choice(NAME_SUFFIXES)} {cid}")
        email = f"contact{cid}@example.com".lower()
        signup = datetime(2024, 1, 1) + timedelta(days=rng.randint(0, 600))
        rows.append([
            f"CUST-{cid:05d}", name, email,
            rng.choice(["MA", "FR", "ES", "AE"]),
            rng.choice(["starter", "pro", "enterprise"]),
            signup.strftime("%Y-%m-%d"),
            "active",
        ])
    return rows


def month_start() -> datetime:
    return datetime.strptime(PERIOD, "%Y-%m")


MONTH_SECONDS = 31 * 24 * 3600


def build_api_events(rng: random.Random, profiles: dict) -> tuple[list[dict], int]:
    start = month_start()
    events: list[dict] = []
    counter = 0
    for cid, profile in profiles.items():
        for _ in range(profile["calls"]):
            counter += 1
            ts = start + timedelta(seconds=rng.randrange(MONTH_SECONDS))
            events.append({
                "event_id": f"evt_{counter:07d}",
                "api_key": f"api_key_{cid}",
                "event_timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endpoint": rng.choice(ENDPOINTS),
                "rate_card": float(RATE_CARD),
            })
    events.sort(key=lambda e: e["event_timestamp"])
    return events, counter


def build_billing_rows(rng: random.Random, all_ids: list[int], profiles: dict) -> list[list[str]]:
    rows: list[list[str]] = []
    for n, cid in enumerate(all_ids, start=1):
        profile = profiles[cid]
        expected = money(Decimal(profile["calls"]) * RATE_CARD)
        if profile["error_type"] == "missing_billing":
            billed = Decimal("0.00")
        elif profile["error_type"] == "amount_mismatch":
            billed = money(expected * (Decimal(rng.randint(20, 50)) / Decimal("100")))
        elif profile["error_type"] == "unexpected_billing":
            billed = money(Decimal(rng.randint(5, 50)))
        else:
            billed = expected
        rows.append([f"INV-{PERIOD.replace('-', '')}-{n:04d}", f"cust_{cid}", PERIOD,
                     f"{SUBSCRIPTION_FEE:.2f}", f"{billed:.2f}", f"{PERIOD}-31"])
    return rows


# --------------------------------------------------------------------------- #
# Noise helpers (every variant must still be recoverable by Silver)
# --------------------------------------------------------------------------- #
def _swap_last_sep(s: str, new: str) -> str:
    sep = "-" if "-" in s else "_"
    head, tail = s.rsplit(sep, 1)
    return f"{head}{new}{tail}"


def noisy_crm_id(s: str, drng: random.Random) -> str:      # "CUST-01022"
    return drng.choice([
        lambda x: f"  {x}  ", lambda x: x.lower(),
        lambda x: _swap_last_sep(x, "_"), lambda x: f"\t{x.lower()} ",
    ])(s)


def noisy_billing_id(s: str, drng: random.Random) -> str:  # "cust_1022"
    return drng.choice([
        lambda x: f" {x} ", lambda x: x.upper(),
        lambda x: _swap_last_sep(x, "-").title(), lambda x: _swap_last_sep(x, " "),
    ])(s)


def noisy_api_key(s: str, drng: random.Random) -> str:     # "api_key_1022"
    return drng.choice([
        lambda x: f" {x.upper()} ", lambda x: x.title(),
        lambda x: _swap_last_sep(x, "-"), lambda x: f"{x}  ",
    ])(s)


INACTIVE_STATUS_VARIANTS = [
    "inactive", "Inactive", " SUSPENDED ", "suspended", "CANCELLED", "cancelled",
]


def normalise_status(raw: str) -> str:
    return raw.strip().lower()


# --------------------------------------------------------------------------- #
# Defect injection
# --------------------------------------------------------------------------- #
class Cohorts:
    """Customer ids affected by business-level defects (kept for the oracle)."""
    def __init__(self) -> None:
        self.missing_invoice: list[int] = []
        self.next_month_invoice: list[int] = []
        self.crm_missing: list[int] = []
        self.inactive_with_usage: list[int] = []
        self.spike_inactive: list[dict] = []
        self.spike_no_crm: list[dict] = []
        self.orphan_invoices: list[int] = []


def allocate_cohorts(plan: DefectPlan, profiles: dict, drng: random.Random) -> Cohorts:
    """Pick DISJOINT baseline 'correct' customers for each business cohort."""
    pool = sorted(c for c, p in profiles.items() if p["error_type"] == "correct")
    need = plan.missing_invoice + plan.next_month_invoice + plan.crm_missing + plan.inactive_with_usage
    if need > len(pool):
        raise ValueError(f"business cohorts need {need} 'correct' customers, only {len(pool)} available; "
                         "use more --customers or a lighter profile")
    picked = drng.sample(pool, need)
    c = Cohorts()
    i = 0
    for attr, k in (("missing_invoice", plan.missing_invoice), ("next_month_invoice", plan.next_month_invoice),
                    ("crm_missing", plan.crm_missing), ("inactive_with_usage", plan.inactive_with_usage)):
        setattr(c, attr, sorted(picked[i:i + k]))
        i += k
    c.orphan_invoices = [ORPHAN_INVOICE_BASE + k for k in range(plan.orphan_invoices)]
    return c


def inject_crm(rows: list[list[str]], plan: DefectPlan, cohorts: Cohorts, spike_calls: dict,
               drng: random.Random, status_by_cid: dict[int, str]) -> list[list[str]]:
    golden = f"CUST-{LEAKAGE_CUSTOMER_ID:05d}"
    by_cid = {int(r[0].split("-")[1]): r for r in rows}

    # business: usage + invoice but no CRM record
    drop = set(cohorts.crm_missing)
    rows = [r for r in rows if int(r[0].split("-")[1]) not in drop]

    # business: inactive customers that still consume + get billed
    for cid in cohorts.inactive_with_usage:
        raw = drng.choice(INACTIVE_STATUS_VARIANTS)
        by_cid[cid][6] = raw
        status_by_cid[cid] = normalise_status(raw)

    # additive: dormant accounts with a usage spike
    for entry in cohorts.spike_inactive:
        cid = entry["customer_key"]
        raw = drng.choice(INACTIVE_STATUS_VARIANTS)
        status_by_cid[cid] = normalise_status(raw)
        rows.append([f"CUST-{cid:05d}", f"Dormant Account {cid}", f"contact{cid}@example.com",
                     drng.choice(["MA", "FR", "ES", "AE"]), drng.choice(["starter", "pro", "enterprise"]),
                     "2024-02-15", raw])

    # recoverable noise on the id column
    eligible = [i for i, r in enumerate(rows) if r[0] != golden]
    for i in drng.sample(eligible, plan.crm_id_noise):
        rows[i][0] = noisy_crm_id(rows[i][0], drng)

    unique_rows = list(rows)
    # duplicates: verbatim copy with an upper-cased e-mail (identical after standardisation)
    eligible = [i for i, r in enumerate(unique_rows) if r[0].strip().upper().replace("_", "-") != golden]
    for i in drng.sample(eligible, plan.crm_duplicates):
        dup = list(unique_rows[i])
        dup[2] = dup[2].upper()
        rows.append(dup)

    # rejects: junk ids (additive rows, never tied to a real customer)
    bad_ids = ["N/A", "", "CUST-ABC", "CUSTOMER 12", "CUST-00000", "#REF!"]
    for k in range(plan.crm_unparseable_id):
        rows.append([bad_ids[k % len(bad_ids)], f"Unknown Account {k}", f"junk{k}@example.com",
                     "MA", "starter", "2025-01-01", "active"])
    return rows


def inject_api(events: list[dict], counter: int, plan: DefectPlan, cohorts: Cohorts,
               profiles: dict, drng: random.Random) -> tuple[list[dict], int]:
    start = month_start()
    last_second = start + timedelta(seconds=MONTH_SECONDS - 1)
    golden_key = f"api_key_{LEAKAGE_CUSTOMER_ID}"
    TS = "%Y-%m-%dT%H:%M:%SZ"

    def rand_ts() -> datetime:
        return start + timedelta(seconds=drng.randrange(MONTH_SECONDS))

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"evt_{counter:07d}"

    # additive: usage spikes (valid, canonical events)
    for entry in cohorts.spike_inactive + cohorts.spike_no_crm:
        for _ in range(entry["calls"]):
            events.append({"event_id": next_id(), "api_key": f"api_key_{entry['customer_key']}",
                           "event_timestamp": rand_ts().strftime(TS),
                           "endpoint": drng.choice(ENDPOINTS), "rate_card": float(RATE_CARD)})

    eligible = [i for i, e in enumerate(events) if e["api_key"] != golden_key]

    # recoverable noise: api_key spelling
    for i in drng.sample(eligible, plan.api_key_noise):
        events[i]["api_key"] = noisy_api_key(events[i]["api_key"], drng)

    # recoverable noise: valid ISO-8601 variants (kept sortable through a private key `_k`)
    for i in drng.sample(eligible, plan.api_ts_format_variants):
        e = events[i]
        dt = datetime.strptime(e["event_timestamp"], TS)
        e["_k"] = e["event_timestamp"]
        e["event_timestamp"] = drng.choice([dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")])

    extra: list[dict] = []
    # duplicates: exact copy (kept right after the original by the stable sort)
    for i in drng.sample(eligible, plan.api_exact_duplicates):
        extra.append(dict(events[i]))
    # duplicates: gateway retry -> same event_id, later timestamp
    for i in drng.sample(eligible, plan.api_retry_duplicates):
        e = events[i]
        base = datetime.strptime(e.get("_k", e["event_timestamp"]), TS)
        later = min(base + timedelta(seconds=drng.randint(1, 30)), last_second).strftime(TS)
        extra.append({**{k: v for k, v in e.items() if k != "_k"}, "event_timestamp": later})

    # rejects (every junk event trips exactly ONE rule)
    usage_customers = sorted(c for c, p in profiles.items() if p["calls"] > 0 and c != LEAKAGE_CUSTOMER_ID)
    bad_keys = ["unknown", "", "svc_internal", "test_key", "api_key_", "API-KEY-XYZ"]
    bad_ts = ["not-a-timestamp", "2026-13-45T99:99:99Z", "", "yesterday", "2026-02-30T10:00:00Z"]

    def junk(**override) -> dict:
        ts = rand_ts().strftime(TS)
        ev = {"event_id": next_id(), "api_key": f"api_key_{drng.choice(usage_customers)}",
              "event_timestamp": ts, "endpoint": drng.choice(ENDPOINTS), "rate_card": float(RATE_CARD)}
        if "event_timestamp" in override:
            ev["_k"] = ts                      # sort position only; stripped before writing
        ev.update(override)
        return ev

    for k in range(plan.api_unparseable_key):
        extra.append(junk(api_key=bad_keys[k % len(bad_keys)]))
    for k in range(plan.api_invalid_timestamp):
        extra.append(junk(event_timestamp=bad_ts[k % len(bad_ts)]))
    for _ in range(plan.api_missing_rate):
        extra.append(junk(rate_card=None))
    for k in range(plan.api_missing_event_id):
        extra.append(junk(event_id=None if k % 2 == 0 else ""))

    events.extend(extra)
    events.sort(key=lambda e: e.get("_k", e["event_timestamp"]))   # stable
    for e in events:
        e.pop("_k", None)
    return events, counter


def inject_billing(rows: list[list[str]], all_ids: list[int], plan: DefectPlan, cohorts: Cohorts,
                   drng: random.Random) -> tuple[list[list[str]], int]:
    """Returns (final rows, number of UNIQUE valid invoices)."""
    idx = {cid: i for i, cid in enumerate(all_ids)}
    golden_invoice = rows[idx[LEAKAGE_CUSTOMER_ID]][0]

    # business: invoice dated in the NEXT month while `month` stays March
    for cid in cohorts.next_month_invoice:
        rows[idx[cid]][5] = f"{NEXT_PERIOD}-{drng.randint(1, 10):02d}"

    # business: invoice record missing altogether (invoice-number gap stays visible)
    drop = {idx[c] for c in cohorts.missing_invoice}
    rows = [r for i, r in enumerate(rows) if i not in drop]

    n = len(all_ids)
    # additive: dormant (inactive) accounts: invoice exists but nothing is charged
    for entry in cohorts.spike_inactive:
        n += 1
        rows.append([f"INV-{PERIOD.replace('-', '')}-{n:04d}", f"cust_{entry['customer_key']}", PERIOD,
                     "0.00", "0.00", f"{PERIOD}-31"])
    # additive: orphan invoices (no CRM, no usage)
    for cid in cohorts.orphan_invoices:
        n += 1
        usage = money(Decimal(drng.randint(100, 2500)) / Decimal(100))
        rows.append([f"INV-{PERIOD.replace('-', '')}-{n:04d}", f"cust_{cid}", PERIOD,
                     f"{SUBSCRIPTION_FEE:.2f}", f"{usage:.2f}", f"{PERIOD}-31"])
    unique_valid = len(rows)

    # recoverable noise on customer_id
    eligible = [i for i, r in enumerate(rows) if r[0] != golden_invoice]
    for i in drng.sample(eligible, plan.billing_id_noise):
        rows[i][1] = noisy_billing_id(rows[i][1], drng)

    # duplicates appended at the end (a late re-export): the ORIGINAL always comes first
    base = list(rows)
    eligible = [i for i, r in enumerate(base) if r[0] != golden_invoice]
    for i in drng.sample(eligible, plan.billing_exact_duplicates):
        rows.append(list(base[i]))
    for i in drng.sample(eligible, plan.billing_conflicting_duplicates):
        dup = list(base[i])
        dup[4] = f"{money(Decimal(dup[4]) + Decimal('1.00')):.2f}"
        rows.append(dup)

    # rejects: additive junk rows that reference real customers but are individually broken
    def junk_row(tag: str, k: int, **override) -> list[str]:
        cid = all_ids[drng.randrange(len(all_ids))]
        row = {"invoice_id": f"INV-JUNK-{tag}{k:04d}", "customer_id": f"cust_{cid}", "month": PERIOD,
               "subscription_fee": f"{SUBSCRIPTION_FEE:.2f}", "usage_charge_invoiced": "1.00",
               "invoice_date": f"{PERIOD}-31"}
        row.update(override)
        return list(row.values())

    bad_ids = ["UNKNOWN", "", "cust_", "CUST-ABC", "#N/A"]
    bad_months = ["2026-13", "03/2026", "March 2026", "2026-3", "", "2026-00"]
    bad_dates = ["31/13/2026", "not a date", "", "2026-02-30"]
    bad_amounts = ["N/A", "TBD", "", "NaN", "-", "12,5x", "Infinity"]
    for k in range(plan.billing_unparseable_id):
        rows.append(junk_row("A", k, customer_id=bad_ids[k % len(bad_ids)]))
    for k in range(plan.billing_invalid_month):
        rows.append(junk_row("B", k, month=bad_months[k % len(bad_months)]))
    for k in range(plan.billing_invalid_invoice_date):
        rows.append(junk_row("C", k, invoice_date=bad_dates[k % len(bad_dates)]))
    for k in range(plan.billing_non_numeric_amount):
        rows.append(junk_row("D", k, usage_charge_invoiced=bad_amounts[k % len(bad_amounts)]))
    return rows, unique_valid


# --------------------------------------------------------------------------- #
# Oracle
# --------------------------------------------------------------------------- #
def build_expected(plan: DefectPlan, args, all_ids, profiles, cohorts, status_by_cid,
                   n_crm_rows, n_billing_rows, n_events, n_unique_invoices) -> dict:
    ids = set(all_ids)
    spike_inactive = {e["customer_key"] for e in cohorts.spike_inactive}
    spike_no_crm = {e["customer_key"] for e in cohorts.spike_no_crm}
    orphans = set(cohorts.orphan_invoices)

    crm_keys = (ids - set(cohorts.crm_missing)) | spike_inactive
    billing_keys = (ids - set(cohorts.missing_invoice)) | spike_inactive | orphans
    usage_keys = {c for c, p in profiles.items() if p["calls"] > 0} | spike_inactive | spike_no_crm
    dim_keys = crm_keys | billing_keys | usage_keys

    status_counts = Counter(status_by_cid.get(c, "active") for c in crm_keys)
    status_counts[NO_CRM_STATUS] = len(dim_keys - crm_keys)

    dups = {
        "crm": plan.crm_duplicates,
        "billing": plan.billing_exact_duplicates + plan.billing_conflicting_duplicates,
        "api": plan.api_exact_duplicates + plan.api_retry_duplicates,
    }
    rejects = {
        "crm": {R_CRM_ID: plan.crm_unparseable_id},
        "billing": {R_BILL_ID: plan.billing_unparseable_id, R_BILL_MONTH: plan.billing_invalid_month,
                    R_BILL_DATE: plan.billing_invalid_invoice_date, R_BILL_AMOUNT: plan.billing_non_numeric_amount},
        "api": {R_API_KEY: plan.api_unparseable_key, R_API_TS: plan.api_invalid_timestamp,
                R_API_RATE: plan.api_missing_rate, R_API_EVENT_ID: plan.api_missing_event_id},
    }
    rejects = {s: {r: n for r, n in d.items() if n} for s, d in rejects.items()}
    total_rejects = {s: sum(d.values()) for s, d in rejects.items()}
    raw_rows = {"crm": n_crm_rows, "billing": n_billing_rows, "api": n_events}
    expected_reject_rate = {s: round(total_rejects[s] / raw_rows[s], 6) for s in raw_rows}

    return {
        "generator": {"profile": plan.name, "seed": args.seed, "customers": args.customers, "period": PERIOD,
                      "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        "plan": asdict(plan),
        "raw_rows": raw_rows,
        "expected_silver": {
            "rejects_by_reason": rejects,
            "rows_rejected": total_rejects,
            "reject_rate": expected_reject_rate,
            "duplicates_removed": dups,
            "rows_out": {"crm_unique_customers": len(crm_keys), "billing_invoices": n_unique_invoices,
                         "api_valid_events": n_events - sum(total_rejects[s] for s in ("api",)) - dups["api"]},
            "rows_written": {"dim_customer": len(dim_keys), "fact_billing": n_unique_invoices,
                             "fact_usage_aggregated": len(usage_keys)},
            "data_profile": {
                "dim_customer_in_crm_false": len(dim_keys - crm_keys),
                "dim_customer_in_billing_false": len(dim_keys - billing_keys),
                "dim_customer_in_usage_false": len(dim_keys - usage_keys),
                "dim_customer_status_counts": dict(sorted(status_counts.items())),
                "billing_invoice_date_outside_period": plan.next_month_invoice,
                "billing_conflicting_invoice_ids": plan.billing_conflicting_duplicates,
                "api_event_id_reused_with_different_content": plan.api_retry_duplicates,
            },
        },
        "business_cohorts": {
            "missing_invoice": cohorts.missing_invoice,
            "next_month_invoice": cohorts.next_month_invoice,
            "crm_missing_with_activity": cohorts.crm_missing,
            "inactive_with_usage": cohorts.inactive_with_usage,
            "orphan_invoices": cohorts.orphan_invoices,
            "spike_inactive": cohorts.spike_inactive,
            "spike_no_crm": cohorts.spike_no_crm,
        },
        "golden_customer": {"customer_key": LEAKAGE_CUSTOMER_ID, "calls": LEAKAGE_CALLS,
                            "expected_usage_charge": f"{money(Decimal(LEAKAGE_CALLS) * RATE_CARD):.2f}",
                            "note": "never mutated by any defect"},
    }


# --------------------------------------------------------------------------- #
# Validation of the golden record on the FINAL files
# --------------------------------------------------------------------------- #
def validate_leakage_scenario(out_dir: Path) -> None:
    with (out_dir / "api_usage_logs.json").open(encoding="utf-8") as fh:
        records = json.load(fh)["records"]
    calls = [r for r in records if r["api_key"] == f"api_key_{LEAKAGE_CUSTOMER_ID}"]
    assert len(calls) == LEAKAGE_CALLS, f"expected {LEAKAGE_CALLS} calls, got {len(calls)}"
    assert Decimal(len(calls)) * RATE_CARD == Decimal("24.000"), "expected charge must be 24.00"

    with (out_dir / "billing_system.csv").open(newline="", encoding="utf-8") as fh:
        billed = [r for r in csv.DictReader(fh) if r["customer_id"] == f"cust_{LEAKAGE_CUSTOMER_ID}"]
    assert len(billed) == 1 and Decimal(billed[0]["usage_charge_invoiced"]) == Decimal("0.00"), \
        "golden customer must have exactly one invoice with usage_charge_invoiced = 0.00"


# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser(description="Generate raw mock source data (optionally adversarial).")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "raw_sources")
    parser.add_argument("--profile", choices=sorted(PROFILES), default="standard",
                        help="clean = original data | standard = defects below Silver gate | stress = trips the gate")
    parser.add_argument("--customers", type=int, default=BASELINE_CUSTOMERS)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--expected-out", type=Path, default=None,
                        help="oracle path (default: <out-dir>/_expected_defects.json)")
    args = parser.parse_args()
    if not 100 <= args.customers <= 5900:
        parser.error("--customers must be between 100 and 5900 (additive cohorts use ids 7001+)")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    plan = scale_plan(PROFILES[args.profile], args.customers)

    # ---- baseline: identical RNG stream to the original generator ----------- #
    rng = random.Random(args.seed)
    regular_ids, all_ids = customer_ids(args.customers)
    profiles = build_profiles(rng, regular_ids)
    crm_rows = build_crm_rows(rng, all_ids)
    events, counter = build_api_events(rng, profiles)
    billing_rows = build_billing_rows(rng, all_ids, profiles)

    # ---- defects: separate RNG stream --------------------------------------- #
    drng = random.Random(args.seed + 1)
    cohorts = allocate_cohorts(plan, profiles, drng)
    for k in range(plan.spike_inactive):
        cohorts.spike_inactive.append({"customer_key": SPIKE_INACTIVE_BASE + k})
    for k in range(plan.spike_no_crm):
        cohorts.spike_no_crm.append({"customer_key": SPIKE_NO_CRM_BASE + k})
    scale = args.customers / BASELINE_CUSTOMERS
    for entry in cohorts.spike_inactive + cohorts.spike_no_crm:
        entry["calls"] = max(1_000, int(drng.randint(*SPIKE_CALLS_RANGE) * scale))
        entry["expected_charge"] = f"{money(Decimal(entry['calls']) * RATE_CARD):.2f}"

    status_by_cid: dict[int, str] = {}
    crm_rows = inject_crm(crm_rows, plan, cohorts, {}, drng, status_by_cid)
    events, _ = inject_api(events, counter, plan, cohorts, profiles, drng)
    billing_rows, n_unique_invoices = inject_billing(billing_rows, all_ids, plan, cohorts, drng)

    # ---- write -------------------------------------------------------------- #
    with (args.out_dir / "crm_export.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["crm_customer_id", "customer_name", "email", "country", "plan", "signup_date", "status"])
        w.writerows(crm_rows)
    with (args.out_dir / "api_usage_logs.json").open("w", encoding="utf-8") as fh:
        json.dump({"source_system": "api_gateway", "period": PERIOD, "records": events}, fh, indent=1)
    with (args.out_dir / "billing_system.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["invoice_id", "customer_id", "month", "subscription_fee", "usage_charge_invoiced", "invoice_date"])
        w.writerows(billing_rows)

    validate_leakage_scenario(args.out_dir)

    expected = build_expected(plan, args, all_ids, profiles, cohorts, status_by_cid,
                              len(crm_rows), len(billing_rows), len(events), n_unique_invoices)
    expected_path = args.expected_out or (args.out_dir / "_expected_defects.json")
    expected_path.write_text(json.dumps(expected, indent=2, ensure_ascii=False), encoding="utf-8")

    es = expected["expected_silver"]
    print(f"Generated raw sources in '{args.out_dir}/' (profile={plan.name}, customers={args.customers}):")
    print(f"  crm_export.csv       {len(crm_rows):>9,} rows")
    print(f"  api_usage_logs.json  {len(events):>9,} events")
    print(f"  billing_system.csv   {len(billing_rows):>9,} rows")
    print(f"Expected defects  -> {expected_path}")
    print(f"  duplicates removed : {es['duplicates_removed']}")
    print(f"  rows rejected      : {es['rows_rejected']}   (rate: {es['reject_rate']})")
    print(f"  dim_customer rows  : {es['rows_written']['dim_customer']}")


if __name__ == "__main__":
    main()