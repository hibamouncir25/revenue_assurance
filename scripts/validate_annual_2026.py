#!/usr/bin/env python3
#!/usr/bin/env python3
"""
validate_annual_2026.py
=======================
Read-only end-to-end validation of the annual 2026 simulation.

  A. FILES      simulation manifest (the answer key)  vs  Silver lineage and Silver CSVs
  B. DATABASE   the same answer key                   vs  the PostgreSQL Gold tables

Checks: customer / invoice / usage counts, every month's invoice count, usage total and invoiced
total, the annual totals, the March leakage (customer 4521: 12,000 calls x 0.002 = 24.00 expected,
0.00 invoiced, VERIFIED_LEAKAGE) and, from the manifest's planted list, that Gold holds EXACTLY the
planted discrepancies (same customer, month, reason and class) and nothing else, with every other
customer-month MATCHED. Also row-count traceability from Silver to Gold and absence of duplicates.

Nothing is written. Exit code 0 = every check passed, 1 = at least one failed.

Usage (repository root; the database part uses the same PG* settings as gold_reconciliation.py)
    python scripts/validate_annual_2026.py --silver-dir silver_annual_2026_full \
        --simulation-manifest simulation_staging/sim_2026_annual_full/_simulation_manifest.json
    python scripts/validate_annual_2026.py ... --skip-db        # files only
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ZERO = Decimal("0")
EPS = Decimal("0.000001")
TOLERANCE = Decimal("0.05")          # same as gold_reconciliation.py

RESULTS: list[tuple[bool, str, str]] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), label, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"   ({detail})" if detail else ""))
    return bool(ok)


def same(got, want) -> bool:
    return abs(Decimal(str(got)) - Decimal(str(want))) <= EPS


def dsum(values) -> Decimal:
    return sum((Decimal(str(v)) for v in values), ZERO)


# =============================================================== A. FILES
def validate_files(silver_dir: Path, manifest: dict) -> dict:
    exp = manifest["expected"]
    lineage = json.loads((silver_dir / "_silver_run.json").read_text(encoding="utf-8"))
    print("\n== A. Silver files vs simulation manifest ==")
    check(lineage["quality_gates"]["passed"], "Silver quality gates passed", f"run {lineage['run_id']}")
    check(sum(lineage["rows_rejected"].values()) == 0, "Silver rejected 0 rows", str(lineage["rows_rejected"]))

    dim = pd.read_csv(silver_dir / "dim_customer.csv", dtype=str)
    usage = pd.read_csv(silver_dir / "fact_usage_aggregated.csv", dtype=str)
    bill = pd.read_csv(silver_dir / "fact_billing.csv", dtype=str)
    check(len(dim) == exp["crm_customers"], "dim_customer rows == customers", f"{len(dim)} vs {exp['crm_customers']}")
    check(len(bill) == exp["invoices"], "fact_billing rows == customers x 12", f"{len(bill)} vs {exp['invoices']}")
    check(bill["invoice_id"].is_unique, "invoice_id unique")
    check(not bill.duplicated(["customer_key", "billing_month"]).any(), "one invoice per customer-month")
    check(int(usage["total_calls"].astype(int).sum()) == exp["api_events"], "SUM(total_calls) == API events",
          f"{int(usage['total_calls'].astype(int).sum()):,} vs {exp['api_events']:,}")
    check(same(dsum(usage["expected_usage_charge"]), exp["expected_usage_total"]), "annual expected usage total",
          f"{dsum(usage['expected_usage_charge'])} vs {exp['expected_usage_total']}")
    check(same(dsum(bill["usage_charge_invoiced"]), exp["invoiced_usage_total"]), "annual invoiced usage total",
          f"{dsum(bill['usage_charge_invoiced'])} vs {exp['invoiced_usage_total']}")

    print("\n  month    invoices   usage rows   expected usage   invoiced usage   status")
    for period, want in exp["monthly"].items():
        u = usage[usage["usage_month"] == period]
        b = bill[bill["billing_month"] == period]
        ok = (len(b) == want["invoices"] and len(u) == want["usage_rows"]
              and same(dsum(u["expected_usage_charge"]), want["expected_usage_total"])
              and same(dsum(b["usage_charge_invoiced"]), want["invoiced_usage_total"])
              and int(u["total_calls"].astype(int).sum()) == want["api_events"])
        RESULTS.append((ok, f"month {period}", ""))
        print(f"  {period}  {len(b):>8,}   {len(u):>10,}   {dsum(u['expected_usage_charge']):>14,.2f}   "
              f"{dsum(b['usage_charge_invoiced']):>14,.2f}   {'PASS' if ok else 'FAIL'}")

    key = str(manifest["leakage_customer_id"])
    period = manifest["leakage_month"]
    u = usage[(usage["customer_key"] == key) & (usage["usage_month"] == period)]
    b = bill[(bill["customer_key"] == key) & (bill["billing_month"] == period)]
    check(len(u) == 1 and int(u["total_calls"].iloc[0]) == manifest["leakage_calls"]
          and same(u["expected_usage_charge"].iloc[0], manifest["leakage_expected_usage"]),
          f"customer {key} {period}: {manifest['leakage_calls']:,} calls, expected {manifest['leakage_expected_usage']}")
    check(len(b) == 1 and same(b["usage_charge_invoiced"].iloc[0], manifest["leakage_invoiced_usage"]),
          f"customer {key} {period}: invoiced usage {manifest['leakage_invoiced_usage']}")

    # Independent check of the dataset itself: apply Gold's rules to the Silver files and compare with the plan.
    planted = exp.get("planted")
    status = {r.customer_key: (r.status or "").upper() for r in dim.itertuples()}
    expected_by = {(r.customer_key, r.usage_month): Decimal(r.expected_usage_charge) for r in usage.itertuples()}
    billed_by = {(r.customer_key, r.billing_month): Decimal(r.usage_charge_invoiced) for r in bill.itertuples()}
    found: dict[tuple[int, str], tuple[str, str]] = {}
    for k in set(expected_by) | set(billed_by):
        e, b = expected_by.get(k, ZERO), billed_by.get(k, ZERO)
        if abs(b - e) <= TOLERANCE:
            continue
        reason = ("MISSING_BILL" if e > TOLERANCE and b <= TOLERANCE else "UNDERBILLED" if e > b
                  else "UNMATCHED_INVOICE" if b > TOLERANCE and e <= TOLERANCE else "OVERBILLED")
        klass = ("VERIFIED_LEAKAGE" if status.get(k[0]) == "ACTIVE" else "ESTIMATED_EXPOSURE") if b < e else "DETECTED_ANOMALY"
        found[(int(k[0]), k[1])] = (reason, klass)
    if planted is None:  # manifest written by the controlled-only generator
        check(len(found) == 1 and (int(key), period) in found, "exactly one customer-month where usage and invoice differ", f"{len(found)} found")
    else:
        plan = {(p["customer_key"], p["period"]): (p["gold_reason"], p["gold_classification"]) for p in planted}
        check(found == plan, f"Gold's rules on the Silver files find exactly the {len(plan)} planted defects (same reason and class)",
              f"{len(found)} found, {len(set(found) ^ set(plan))} differences")
        by_month: dict[str, int] = {}
        for _, per in plan:
            by_month[per] = by_month.get(per, 0) + 1
        check(len(by_month) >= (12 if exp.get("scenario") == "distributed" else 1), f"planted defects fall in {len(by_month)} different months")
    return lineage


# =============================================================== B. DATABASE
def fetch(cur, query: str, params: tuple = ()):
    cur.execute(query, params)
    return cur.fetchall()


def validate_database(manifest: dict, lineage: dict) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gold_reconciliation import get_db_connection  # same PG* / .env handling as the loader

    exp = manifest["expected"]
    conn = get_db_connection()
    conn.set_session(readonly=True)
    try:
        cur = conn.cursor()
        (db_name,) = fetch(cur, "SELECT current_database()")[0]
        print(f"\n== B. PostgreSQL Gold ({db_name}) vs simulation manifest ==")

        n_dim = fetch(cur, "SELECT COUNT(*) FROM dim_customer")[0][0]
        n_usage = fetch(cur, "SELECT COUNT(*) FROM fact_usage")[0][0]
        n_bill = fetch(cur, "SELECT COUNT(*) FROM fact_billing")[0][0]
        check(n_dim == exp["crm_customers"], "dim_customer == customers", f"{n_dim} vs {exp['crm_customers']}")
        check(n_bill == exp["invoices"], "fact_billing == customers x 12", f"{n_bill:,} vs {exp['invoices']:,}")
        check(n_usage == lineage["rows_written"]["fact_usage_aggregated"], "fact_usage == Silver usage rows",
              f"{n_usage:,} vs {lineage['rows_written']['fact_usage_aggregated']:,}")
        check(fetch(cur, "SELECT COUNT(*) - COUNT(DISTINCT invoice_id) FROM fact_billing")[0][0] == 0, "no duplicate invoice_id in Gold")
        check(fetch(cur, "SELECT COUNT(*) - COUNT(DISTINCT (customer_key, usage_period)) FROM fact_usage")[0][0] == 0,
              "no duplicate customer-month in fact_usage")

        units = fetch(cur, "SELECT COALESCE(SUM(total_units), 0), COALESCE(SUM(expected_amount), 0) FROM fact_usage")[0]
        invoiced = fetch(cur, "SELECT COALESCE(SUM(usage_charge_invoiced), 0) FROM fact_billing")[0][0]
        check(int(units[0]) == exp["api_events"], "Gold SUM(total_units) == API events", f"{int(units[0]):,} vs {exp['api_events']:,}")
        check(same(units[1], exp["expected_usage_total"]), "Gold annual expected usage", f"{units[1]} vs {exp['expected_usage_total']}")
        check(same(invoiced, exp["invoiced_usage_total"]), "Gold annual invoiced usage", f"{invoiced} vs {exp['invoiced_usage_total']}")

        usage_m = {r[0]: r for r in fetch(cur, """SELECT to_char(usage_period, 'YYYY-MM'), COUNT(*), SUM(total_units), SUM(expected_amount)
                                                    FROM fact_usage GROUP BY 1""")}
        bill_m = {r[0]: r for r in fetch(cur, """SELECT to_char(billing_period, 'YYYY-MM'), COUNT(*), SUM(usage_charge_invoiced)
                                                   FROM fact_billing GROUP BY 1""")}
        print("\n  month    invoices   usage rows   expected usage   invoiced usage   status")
        for period, want in exp["monthly"].items():
            u, b = usage_m.get(period), bill_m.get(period)
            ok = bool(u and b and b[1] == want["invoices"] and u[1] == want["usage_rows"] and int(u[2]) == want["api_events"]
                      and same(u[3], want["expected_usage_total"]) and same(b[2], want["invoiced_usage_total"]))
            RESULTS.append((ok, f"db month {period}", ""))
            print(f"  {period}  {b[1] if b else 0:>8,}   {u[1] if u else 0:>10,}   {(u[3] if u else 0):>14,.2f}   "
                  f"{(b[2] if b else 0):>14,.2f}   {'PASS' if ok else 'FAIL'}")

        print()
        rows = fetch(cur, """
            SELECT r.customer_key, to_char(r.period_start, 'YYYY-MM'), r.expected_amount, r.billed_amount,
                   r.discrepancy_amount, r.discrepancy_reason, r.defect_classification, r.lifecycle_status
              FROM fact_reconciliation r
             WHERE r.is_current = TRUE AND r.discrepancy_reason <> 'MATCHED'""")
        planted = exp.get("planted")
        if planted is None:
            check(len(rows) == 1, "exactly one current discrepancy in the whole year", f"{len(rows)} found")
            plan_size = 1
        else:
            plan = {(p["customer_key"], p["period"]): (p["gold_reason"], p["gold_classification"]) for p in planted}
            got = {(r[0], r[1]): (r[5], r[6]) for r in rows}
            plan_size = len(plan)
            check(got == plan, f"Gold's {len(got)} current discrepancies are exactly the {len(plan)} planted defects (reason and class)",
                  f"{len(set(got) ^ set(plan))} differences")
            by_class = {}
            for r in rows:
                by_class[r[6]] = by_class.get(r[6], 0) + 1
            want_class = {}
            for _, (_, c) in plan.items():
                want_class[c] = want_class.get(c, 0) + 1
            check(by_class == want_class, "findings per evidence class match the plan", f"{by_class}")
            print("\n  month    planted   in Gold   status")
            for period in exp["monthly"]:
                want_n = sum(1 for (_, per) in plan if per == period)
                got_n = sum(1 for (_, per) in got if per == period)
                RESULTS.append((want_n == got_n, f"db findings {period}", ""))
                print(f"  {period}  {want_n:>7}   {got_n:>7}   {'PASS' if want_n == got_n else 'FAIL'}")
            print()
        golden = [r for r in rows if r[0] == manifest["leakage_customer_id"] and r[1] == manifest["leakage_month"]]
        check(len(golden) == 1, "customer 4521 in 2026-03 is a current discrepancy")
        if golden:
            _, _, e, b, d, reason, klass, _ = golden[0]
            check(same(e, manifest["leakage_expected_usage"]) and same(b, manifest["leakage_invoiced_usage"]) and same(d, "-24.00"),
                  "expected 24.00, billed 0.00, discrepancy -24.00", f"{e} / {b} / {d}")
            check(reason == "MISSING_BILL" and klass == "VERIFIED_LEAKAGE", "MISSING_BILL / VERIFIED_LEAKAGE", f"{reason} / {klass}")

        total_current = fetch(cur, "SELECT COUNT(*) FROM fact_reconciliation WHERE is_current = TRUE")[0][0]
        matched = fetch(cur, "SELECT COUNT(*) FROM fact_reconciliation WHERE is_current = TRUE AND discrepancy_reason = 'MATCHED'")[0][0]
        check(total_current == exp["invoices"], "one reconciliation row per customer-month", f"{total_current:,} vs {exp['invoices']:,}")
        check(matched == exp["invoices"] - plan_size, "every other customer-month is MATCHED", f"{matched:,} vs {exp['invoices'] - plan_size:,}")

        run = fetch(cur, """SELECT silver_run_id, customer_rows, usage_rows, invoice_rows, reconciliation_rows,
                                   expected_usage_total, invoiced_usage_total
                              FROM gold_pipeline_runs ORDER BY finished_at DESC LIMIT 1""")
        check(bool(run) and run[0][0] == lineage["run_id"], "latest Gold run loaded THIS Silver run",
              f"{run[0][0] if run else None} vs {lineage['run_id']}")
        if run:
            check(run[0][1] == n_dim and run[0][2] == n_usage and run[0][3] == n_bill and run[0][4] == total_current,
                  "gold_pipeline_runs counts match the tables")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the annual 2026 simulation end to end (read-only).")
    parser.add_argument("--silver-dir", type=Path, default=ROOT / "silver_annual_2026_full")
    parser.add_argument("--simulation-manifest", type=Path,
                        default=ROOT / "simulation_staging" / "sim_2026_annual_full" / "_simulation_manifest.json")
    parser.add_argument("--skip-db", action="store_true", help="validate the files only")
    args = parser.parse_args()

    manifest = json.loads(args.simulation_manifest.read_text(encoding="utf-8"))
    if "expected" not in manifest:
        parser.error("this manifest has no 'expected' block: regenerate the simulation with generate_annual_simulation.py")
    lineage = validate_files(args.silver_dir, manifest)
    if not args.skip_db:
        validate_database(manifest, lineage)

    failed = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} checks passed" + ("" if not failed else f"; FAILED: {', '.join(r[1] for r in failed)}"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())