#!/usr/bin/env python3
"""
generate_annual_simulation.py
=============================
Annual 2026 simulation: ONE CRM snapshot + 12 monthly API partitions + 12 monthly
billing partitions, written to a staging folder (never to Bronze).

Output layout
-------------
  <out-dir>/crm_export.csv
  <out-dir>/months/2026-MM/api_usage_logs.json
  <out-dir>/months/2026-MM/billing_system.csv
  <out-dir>/_simulation_manifest.json     <- the oracle: expected counts and totals per month

Business rules preserved from the validated March baseline
----------------------------------------------------------
* Customer population, CRM rows and March call volumes come from generate_mock_data.py
  (same seed, same RNG order).
* Rate card 0.002 per call; one invoice per customer per month (subscription 100.00 + usage).
* Controlled March leakage: customer 4521, 12,000 calls x 0.002 = 24.00 expected, 0.00 invoiced.
* Every other customer-month is billed exactly what the API usage says it should be.

Scenarios (--scenario)
----------------------
  controlled   (default) the clean year: ONE planted leakage, customer 4521 in March.
  distributed  the same clean year PLUS defects planted across all 12 months, with a story:
               a billing-system migration in June (spike), then fixes through Q4. It plants
               underbilling, unbilled usage, overbilling, invoices with no usage, and usage on
               inactive customers, so all three evidence tiers appear (VERIFIED_LEAKAGE,
               ESTIMATED_EXPOSURE, DETECTED_ANOMALY). Still 5,000 customers, one CRM snapshot and
               exactly one invoice per customer-month (60,000), so Silver stays green.
  Every planted defect is listed in the manifest (expected.planted) with the Gold reason and class
  it must produce, so Gold can be checked row by row.

Fixes versus the previous version
---------------------------------
* Billing `customer_id` is now written as `cust_<id>` (it was the bare number, which Silver
  rejected as unparseable: 100% of invoices).
* Counts and totals are written to the manifest so every later layer can be checked against it.
* `--calls-scale` shrinks the API volume for small machines (default 1.0 = baseline volume).
* Refuses to overwrite an existing simulation unless --overwrite is given.

Usage (from the repository root)
    python scripts/generate_annual_simulation.py --customers 5000 --out-dir simulation_staging/sim_2026_annual_full
"""
from __future__ import annotations

import argparse
import calendar
import csv
import json
import random
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from generate_mock_data import (
    ENDPOINTS,
    LEAKAGE_CALLS,
    LEAKAGE_CUSTOMER_ID,
    RATE_CARD,
    SEED,
    SUBSCRIPTION_FEE,
    build_crm_rows,
    build_profiles,
    customer_ids,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
YEAR = 2026
LEAKAGE_MONTH = "2026-03"

CRM_HEADER = ["crm_customer_id", "customer_name", "email", "country", "plan", "signup_date", "status"]
BILLING_HEADER = ["invoice_id", "customer_id", "month", "subscription_fee", "usage_charge_invoiced", "invoice_date"]

CENT = Decimal("0.01")
GOLD_TOLERANCE = Decimal("0.05")     # must equal TOLERANCE in gold_reconciliation.py

# --- distributed scenario: planted defects per month (counts at 5,000 customers, scaled for fewer) ---
BASE_PLAN = {"underbilled": 14, "unbilled": 8, "overbilled": 6, "billed_no_usage": 3, "inactive_leak": 4}
MONTH_PROFILE = {1: 0.8, 2: 0.9, 3: 1.0, 4: 1.1, 5: 1.2, 6: 2.2, 7: 1.8, 8: 1.2, 9: 0.9, 10: 0.7, 11: 0.5, 12: 0.5}
INACTIVE_BASE = 25                   # customers whose CRM status is not active
INACTIVE_STATUSES = ["inactive", "suspended", "cancelled"]


def usage_amount(calls: int) -> Decimal:
    """Expected usage charge for a call volume (rate x calls, 2 decimals)."""
    return (Decimal(calls) * RATE_CARD).quantize(CENT)


# ============================================================
# MONTHLY ACTIVITY
# ============================================================
def calculate_monthly_calls(month: str, profiles: dict, seed: int, calls_scale: float = 1.0) -> dict[int, int]:
    """
    March keeps the validated baseline volumes. Other months apply a deterministic
    per-customer variation of +/-25%. Customer 4521 only has activity in March.
    `calls_scale` shrinks every non-golden customer's volume (1.0 = baseline).
    """
    def scaled(base: int) -> int:
        return 0 if base <= 0 else max(1, round(base * calls_scale))

    if month == LEAKAGE_MONTH:
        return {cid: (p["calls"] if cid == LEAKAGE_CUSTOMER_ID else scaled(p["calls"])) for cid, p in profiles.items()}

    rng = random.Random(seed)
    monthly: dict[int, int] = {}
    for cid, profile in profiles.items():
        if cid == LEAKAGE_CUSTOMER_ID or profile["calls"] <= 0:
            monthly[cid] = 0
        else:
            monthly[cid] = max(1, round(scaled(profile["calls"]) * rng.uniform(0.75, 1.25)))
    return monthly


# ============================================================
# PLANTED DEFECTS (distributed scenario)
# ============================================================
def expected_gold(expected: Decimal, billed: Decimal, active: bool) -> tuple[str, str]:
    """The reason and class gold_reconciliation.py must assign (same rules as its SQL)."""
    diff = billed - expected
    if abs(diff) <= GOLD_TOLERANCE:
        return "MATCHED", "NO_DEFECT"
    if expected > GOLD_TOLERANCE and billed <= GOLD_TOLERANCE:
        reason = "MISSING_BILL"
    elif expected > billed:
        reason = "UNDERBILLED"
    elif billed > GOLD_TOLERANCE and expected <= GOLD_TOLERANCE:
        reason = "UNMATCHED_INVOICE"
    else:
        reason = "OVERBILLED"
    if diff < 0:
        return reason, ("VERIFIED_LEAKAGE" if active else "ESTIMATED_EXPOSURE")
    return reason, "DETECTED_ANOMALY"


def choose_inactive(profiles: dict, seed: int, total_customers: int) -> dict[int, str]:
    """Customers whose CRM status is inactive / suspended / cancelled. They keep consuming."""
    rng = random.Random(seed + 999)
    pool = sorted(c for c, p in profiles.items() if c != LEAKAGE_CUSTOMER_ID and p["calls"] > 0)
    k = min(len(pool), max(1, round(INACTIVE_BASE * total_customers / 5000)))
    return {cid: INACTIVE_STATUSES[i % 3] for i, cid in enumerate(sorted(rng.sample(pool, k)))}


def plan_month(month_number: int, monthly_calls: dict[int, int], inactive: dict[int, str], seed: int, total_customers: int) -> dict[int, dict]:
    """Pick, for one month, which customers carry which planted defect (disjoint, deterministic)."""
    rng = random.Random(seed + 5000 + month_number)
    factor = MONTH_PROFILE[month_number] * total_customers / 5000
    wanted = {kind: max(1, round(n * factor)) for kind, n in BASE_PLAN.items()}

    normal = sorted(c for c, calls in monthly_calls.items() if calls > 0 and c != LEAKAGE_CUSTOMER_ID and c not in inactive)
    idle = sorted(c for c, calls in monthly_calls.items() if calls == 0 and c != LEAKAGE_CUSTOMER_ID)
    dormant = sorted(c for c in inactive if monthly_calls.get(c, 0) > 0)

    plan: dict[int, dict] = {}
    take = min(len(normal), wanted["underbilled"] + wanted["unbilled"] + wanted["overbilled"])
    picked = rng.sample(normal, take)
    cursor = 0
    for kind in ("underbilled", "unbilled", "overbilled"):
        for cid in picked[cursor:cursor + wanted[kind]]:
            if kind == "underbilled":
                plan[cid] = {"type": kind, "extra_calls": rng.randint(1000, 6000), "factor": round(rng.uniform(0.30, 0.70), 2)}
            elif kind == "unbilled":
                plan[cid] = {"type": kind, "extra_calls": rng.randint(1500, 9000)}
            else:
                plan[cid] = {"type": kind, "extra_calls": 0, "amount": Decimal(rng.randint(100, 800)) / 100}
        cursor += wanted[kind]
    for cid in rng.sample(idle, min(len(idle), wanted["billed_no_usage"])):
        plan[cid] = {"type": "billed_no_usage", "extra_calls": 0, "amount": Decimal(rng.randint(50, 600)) / 100}
    for cid in rng.sample(dormant, min(len(dormant), wanted["inactive_leak"])):
        plan[cid] = {"type": "inactive_leak", "extra_calls": rng.randint(1500, 9000)}
    return plan


def planted_invoice(plan: dict, expected: Decimal) -> Decimal:
    """The invoiced usage that turns a customer-month into the planted defect."""
    kind = plan["type"]
    if kind in ("unbilled", "inactive_leak"):
        return Decimal("0.00")
    if kind == "underbilled":
        return (expected * Decimal(str(plan["factor"]))).quantize(CENT)
    return (expected + plan["amount"]).quantize(CENT) if kind == "overbilled" else Decimal(plan["amount"]).quantize(CENT)


# ============================================================
# ONE MONTH
# ============================================================
def generate_month(month: str, profiles: dict, output_dir: Path, seed: int, calls_scale: float = 1.0,
                   inactive: dict[int, str] | None = None, scenario: str = "controlled", plant_seed: int = 0) -> dict:
    """Write one API partition and one billing partition derived from the SAME call volumes."""
    year, month_number = int(month[:4]), int(month[5:7])
    days = calendar.monthrange(year, month_number)[1]
    rng = random.Random(seed)
    monthly_calls = calculate_monthly_calls(month, profiles, seed, calls_scale)
    inactive = inactive or {}
    plan: dict[int, dict] = {}
    if scenario == "distributed":
        plan = plan_month(month_number, monthly_calls, inactive, plant_seed, len(profiles))
        for cid, p in plan.items():
            monthly_calls[cid] += p["extra_calls"]          # planted usage bursts

    output_dir.mkdir(parents=True, exist_ok=True)
    api_path = output_dir / "api_usage_logs.json"
    billing_path = output_dir / "billing_system.csv"
    tag = month.replace("-", "")
    prefix = f"{year}-{month_number:02d}-"
    choice = rng.choice

    # ---- API partition (compact JSON, streamed in chunks to keep memory flat) ----
    total_events = sum(monthly_calls.values())
    event_counter = 0
    with open(api_path, "w", encoding="utf-8") as fh:
        fh.write('{"source_system":"api_gateway"')
        fh.write(f',"period":{json.dumps(month)}')
        fh.write(',"records":[')
        chunk: list[str] = []
        first = True
        for cid, calls in monthly_calls.items():
            key = f"api_key_{cid}"
            for _ in range(calls):
                event_counter += 1
                # RNG call order is identical to the previous version: day, hour, minute, second, endpoint.
                day = rng.randint(1, days)
                hour = rng.randint(0, 23)
                minute = rng.randint(0, 59)
                second = rng.randint(0, 59)
                chunk.append(
                    f'{{"event_id":"evt_{tag}_{event_counter:08d}","api_key":"{key}",'
                    f'"event_timestamp":"{prefix}{day:02d}T{hour:02d}:{minute:02d}:{second:02d}+00:00",'
                    f'"endpoint":"{choice(ENDPOINTS)}","rate_card":{float(RATE_CARD)}}}'
                )
                if len(chunk) >= 20000:
                    fh.write(("" if first else ",") + ",".join(chunk))
                    first, chunk = False, []
        if chunk:
            fh.write(("" if first else ",") + ",".join(chunk))
        fh.write("]}")
    if event_counter != total_events:
        raise RuntimeError(f"{month}: API event count mismatch. Expected {total_events}, generated {event_counter}")

    # ---- billing partition: ONE invoice per customer, usage billed exactly as consumed ----
    expected_total = Decimal("0.00")
    invoiced_total = Decimal("0.00")
    planted: list[dict] = []
    invoice_date = f"{month}-{min(28, days):02d}"
    with open(billing_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(BILLING_HEADER)
        for cid, calls in monthly_calls.items():
            expected = usage_amount(calls)
            is_golden = cid == LEAKAGE_CUSTOMER_ID and month == LEAKAGE_MONTH
            if is_golden:
                invoiced, kind = Decimal("0.00"), "unbilled"
            elif cid in plan:
                kind = plan[cid]["type"]
                invoiced = planted_invoice(plan[cid], expected)
            else:
                invoiced, kind = expected, None
            expected_total += expected
            invoiced_total += invoiced
            if kind:
                reason, klass = expected_gold(expected, invoiced, active=cid not in inactive)
                planted.append({"customer_key": cid, "period": month, "type": kind, "expected_usage": str(expected),
                                "invoiced_usage": str(invoiced), "gold_reason": reason, "gold_classification": klass})
            writer.writerow([f"INV_{tag}_{cid}", f"cust_{cid}", month, f"{SUBSCRIPTION_FEE:.2f}", f"{invoiced:.2f}", invoice_date])
    total_events = sum(monthly_calls.values())   # includes planted bursts

    if month == LEAKAGE_MONTH:
        golden_calls = monthly_calls.get(LEAKAGE_CUSTOMER_ID, 0)
        if golden_calls != LEAKAGE_CALLS or usage_amount(golden_calls) != Decimal("24.00"):
            raise RuntimeError(f"March leakage scenario broken: calls={golden_calls}, expected={usage_amount(golden_calls)}")

    stats = {
        "api_events": total_events,
        "invoices": len(monthly_calls),
        "usage_rows": sum(1 for c in monthly_calls.values() if c > 0),   # customer-months with usage
        "expected_usage_total": str(expected_total),
        "invoiced_usage_total": str(invoiced_total),
        "planted": planted,
    }
    print(f"{month}: {total_events:>10,} API events | {stats['invoices']:>6,} invoices | expected usage {expected_total:>12,.2f}")
    return stats


# ============================================================
# MAIN
# ============================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the annual 2026 simulation (12 months).")
    parser.add_argument("--customers", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--out-dir", type=str, default="simulation_staging/sim_2026_annual_full")
    parser.add_argument("--calls-scale", type=float, default=1.0,
                        help="multiply every non-golden customer's call volume (default 1.0 = baseline)")
    parser.add_argument("--scenario", choices=["controlled", "distributed"], default="controlled",
                        help="controlled = one March leakage (default) | distributed = defects planted across all 12 months")
    parser.add_argument("--overwrite", action="store_true",
                        help="allow writing into a folder that already holds a simulation manifest")
    args = parser.parse_args()
    if args.customers <= 0:
        parser.error("--customers must be greater than zero")
    if args.calls_scale <= 0:
        parser.error("--calls-scale must be greater than zero")

    output_root = REPO_ROOT / args.out_dir          # an absolute --out-dir is used as given
    manifest_path = output_root / "_simulation_manifest.json"
    if manifest_path.exists() and not args.overwrite:
        parser.error(f"{manifest_path} already exists. Choose another --out-dir or pass --overwrite.")
    months_dir = output_root / "months"
    months_dir.mkdir(parents=True, exist_ok=True)

    # ---- customer population + CRM snapshot (same RNG stream as the validated baseline) ----
    profile_rng = random.Random(args.seed)
    regular_ids, all_ids = customer_ids(args.customers)
    profiles = build_profiles(profile_rng, regular_ids)
    crm_rows = build_crm_rows(profile_rng, all_ids)
    inactive: dict[int, str] = {}
    if args.scenario == "distributed":          # some customers are no longer active in CRM but keep consuming
        inactive = choose_inactive(profiles, args.seed, len(all_ids))
        position = {cid: i for i, cid in enumerate(all_ids)}
        for cid, status in inactive.items():
            crm_rows[position[cid]][6] = status
    with open(output_root / "crm_export.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CRM_HEADER)
        writer.writerows(crm_rows)

    # ---- 12 monthly partitions ----
    monthly: dict[str, dict] = {}
    for month_number in range(1, 13):
        month = f"{YEAR}-{month_number:02d}"
        monthly[month] = generate_month(month, profiles, months_dir / month, args.seed + month_number, args.calls_scale,
                                        inactive, args.scenario, args.seed)

    annual_events = sum(m["api_events"] for m in monthly.values())
    annual_invoices = sum(m["invoices"] for m in monthly.values())
    annual_expected = sum((Decimal(m["expected_usage_total"]) for m in monthly.values()), Decimal("0.00"))
    annual_invoiced = sum((Decimal(m["invoiced_usage_total"]) for m in monthly.values()), Decimal("0.00"))

    planted = [row for m in monthly.values() for row in m["planted"]]
    by_class: dict[str, int] = {}
    for row in planted:
        by_class[row["gold_classification"]] = by_class.get(row["gold_classification"], 0) + 1

    manifest = {
        "simulation": "annual_2026",
        "scenario": args.scenario,
        "year": YEAR,
        "seed": args.seed,
        "regular_customers": args.customers,
        "total_customers": len(all_ids),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "months": 12,
        "profile": "monthly_variation_clean",
        "calls_scale": args.calls_scale,
        "annual_api_events": annual_events,
        "rate_card": str(RATE_CARD),
        "leakage_customer_id": LEAKAGE_CUSTOMER_ID,
        "leakage_month": LEAKAGE_MONTH,
        "leakage_calls": LEAKAGE_CALLS,
        "leakage_expected_usage": "24.00",
        "leakage_invoiced_usage": "0.00",
        # The oracle every later layer is checked against.
        "expected": {
            "crm_customers": len(all_ids),
            "invoices": annual_invoices,
            "api_events": annual_events,
            "expected_usage_total": str(annual_expected),
            "invoiced_usage_total": str(annual_invoiced),
            "leakage_total": str(annual_expected - annual_invoiced),
            "scenario": args.scenario,
            "planted": planted,                       # every planted customer-month with the Gold reason/class it must produce
            "planted_by_class": by_class,
            "inactive_customers": {str(k): v for k, v in inactive.items()},
            "monthly": monthly,
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if annual_invoices != len(all_ids) * 12:
        raise RuntimeError(f"Invoice count {annual_invoices} != customers x 12 ({len(all_ids) * 12})")
    print("\nAnnual simulation completed.")
    print(f"Customers: {len(all_ids):,} | invoices: {annual_invoices:,} | API events: {annual_events:,}")
    print(f"Expected usage {annual_expected:,.2f} | invoiced usage {annual_invoiced:,.2f} | net difference {annual_expected - annual_invoiced:,.2f}")
    print(f"Scenario: {args.scenario} | planted customer-months: {len(planted)} | by class: {by_class}")
    if args.scenario == "distributed":
        print("Planted per month: " + ", ".join(f"{p[-2:]}={len(m['planted'])}" for p, m in monthly.items()))
    print(f"Output directory: {output_root}")


if __name__ == "__main__":
    main()