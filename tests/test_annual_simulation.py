"""
Annual 2026 simulation: generator -> Bronze -> Silver -> Gold mapping, at a small scale.

    python -m pytest tests/test_annual_simulation.py -v

300 customers + the golden customer 4521 = 301 customers, 12 months, reduced call volume.
Everything runs in temporary folders: no project data and no database are touched.
"""
from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
import types
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CUSTOMERS = 300
TOTAL = CUSTOMERS + 1          # 300 regular customers + customer 4521 (outside 1001..1300)
ARGS = ["--customers", str(CUSTOMERS), "--calls-scale", "0.2"]


def run(script: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(f"{script} exited {proc.returncode}\n{proc.stdout[-1500:]}\n{proc.stderr[-2500:]}")
    return proc


@pytest.fixture(scope="module")
def annual(tmp_path_factory):
    base = tmp_path_factory.mktemp("annual")
    source, bronze, silver, quarantine = base / "source", base / "bronze", base / "silver", base / "quarantine"
    run("generate_annual_simulation.py", *ARGS, "--out-dir", source)
    manifest_path = source / "_simulation_manifest.json"
    run("bronze_ingest_annual.py", "--source-dir", source, "--landing-dir", bronze)
    run("silver_transform_annual_2026.py", "--bronze-dir", bronze, "--silver-dir", silver,
        "--quarantine-dir", quarantine, "--simulation-manifest", manifest_path)
    return {
        "base": base, "source": source, "bronze": bronze, "silver": silver, "quarantine": quarantine,
        "manifest": json.loads(manifest_path.read_text(encoding="utf-8")), "manifest_path": manifest_path,
        "lineage": json.loads((silver / "_silver_run.json").read_text(encoding="utf-8")),
    }


# ------------------------------------------------------------------ generator
def test_twelve_billing_and_twelve_api_partitions_with_one_invoice_per_customer(annual):
    for month in range(1, 13):
        folder = annual["source"] / "months" / f"2026-{month:02d}"
        assert (folder / "api_usage_logs.json").is_file()
        with (folder / "billing_system.csv").open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == TOTAL
        assert all(re.fullmatch(r"cust_\d+", r["customer_id"]) for r in rows), "billing IDs must use the cust_<id> format"
        assert {r["month"] for r in rows} == {f"2026-{month:02d}"}
    assert annual["manifest"]["expected"]["invoices"] == TOTAL * 12
    assert (annual["source"] / "crm_export.csv").is_file()


def test_generator_refuses_to_overwrite_an_existing_simulation(annual):
    proc = run("generate_annual_simulation.py", *ARGS, "--out-dir", annual["source"], check=False)
    assert proc.returncode != 0 and "already exists" in proc.stderr


# ------------------------------------------------------------------ Bronze
def test_bronze_refuses_an_incomplete_simulation_before_landing_anything(annual, tmp_path):
    broken = tmp_path / "broken"
    run("generate_annual_simulation.py", *ARGS, "--out-dir", broken)
    victim = broken / "months" / "2026-05" / "billing_system.csv"
    lines = victim.read_text(encoding="utf-8").splitlines()
    victim.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")          # drop one invoice
    landing = tmp_path / "landing"
    proc = run("bronze_ingest_annual.py", "--source-dir", broken, "--landing-dir", landing, check=False)
    assert proc.returncode != 0
    assert "do not match their manifest" in (proc.stdout + proc.stderr)
    assert not landing.exists() or not any(landing.rglob("batch_*"))


# ------------------------------------------------------------------ Silver
def test_silver_publishes_with_all_gates_green_and_no_rejects(annual):
    gates = annual["lineage"]["quality_gates"]
    assert gates["passed"] is True, [g for g in gates["results"] if not g["passed"]]
    names = {g["gate"] for g in gates["results"]}
    assert {"bronze_to_silver", "monthly_control_totals", "annual_oracle"} <= names
    assert sum(annual["lineage"]["rows_rejected"].values()) == 0
    assert annual["lineage"]["rows_written"] == {
        "dim_customer": TOTAL, "fact_usage_aggregated": annual["lineage"]["rows_written"]["fact_usage_aggregated"],
        "fact_billing": TOTAL * 12,
    }


def test_monthly_totals_in_the_lineage_match_the_simulation_manifest(annual):
    expected = annual["manifest"]["expected"]["monthly"]
    got = annual["lineage"]["monthly"]
    assert set(got) == set(expected)
    for period, want in expected.items():
        assert got[period]["api_events_valid"] == want["api_events"], period
        assert got[period]["invoices"] == want["invoices"], period
        assert got[period]["usage_rows"] == want["usage_rows"], period
        assert got[period]["expected_usage_total"] == want["expected_usage_total"], period
        assert got[period]["invoiced_usage_total"] == want["invoiced_usage_total"], period


def test_annual_totals_match_the_simulation_manifest(annual):
    usage = pd.read_csv(annual["silver"] / "fact_usage_aggregated.csv", dtype=str)
    bill = pd.read_csv(annual["silver"] / "fact_billing.csv", dtype=str)
    exp = annual["manifest"]["expected"]
    assert int(usage["total_calls"].astype(int).sum()) == exp["api_events"]
    assert sum(Decimal(v) for v in usage["expected_usage_charge"]) == Decimal(exp["expected_usage_total"])
    assert sum(Decimal(v) for v in bill["usage_charge_invoiced"]) == Decimal(exp["invoiced_usage_total"])
    assert Decimal(exp["expected_usage_total"]) - Decimal(exp["invoiced_usage_total"]) == Decimal("24.00")


def test_exactly_one_customer_month_differs_and_it_is_the_march_leakage(annual):
    usage = pd.read_csv(annual["silver"] / "fact_usage_aggregated.csv", dtype=str)
    bill = pd.read_csv(annual["silver"] / "fact_billing.csv", dtype=str)
    expected = {(r.customer_key, r.usage_month): Decimal(r.expected_usage_charge) for r in usage.itertuples()}
    billed = {(r.customer_key, r.billing_month): Decimal(r.usage_charge_invoiced) for r in bill.itertuples()}
    differing = {k: expected.get(k, Decimal(0)) - billed.get(k, Decimal(0))
                 for k in set(expected) | set(billed)
                 if abs(expected.get(k, Decimal(0)) - billed.get(k, Decimal(0))) > Decimal("0.05")}
    assert differing == {("4521", "2026-03"): Decimal("24.00")}
    row = usage[(usage["customer_key"] == "4521") & (usage["usage_month"] == "2026-03")].iloc[0]
    assert int(row["total_calls"]) == 12000


def test_silver_halts_and_publishes_nothing_when_the_oracle_disagrees(annual, tmp_path):
    bad = json.loads(annual["manifest_path"].read_text(encoding="utf-8"))
    bad["expected"]["invoices"] += 1
    bad_path = tmp_path / "bad_manifest.json"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")
    silver, quarantine = tmp_path / "silver", tmp_path / "quarantine"
    proc = run("silver_transform_annual_2026.py", "--bronze-dir", annual["bronze"], "--silver-dir", silver,
               "--quarantine-dir", quarantine, "--simulation-manifest", bad_path, check=False)
    assert proc.returncode == 3
    assert not silver.exists()
    reports = list(quarantine.glob("*/_gate_report.json"))
    assert len(reports) == 1
    failed = [g["gate"] for g in json.loads(reports[0].read_text(encoding="utf-8"))["quality_gates"]["results"] if not g["passed"]]
    assert failed == ["annual_oracle"]


# ------------------------------------------------------------------ Gold compatibility (no database)
def test_gold_loader_maps_every_annual_silver_row(annual):
    try:
        import psycopg2  # noqa: F401
    except ImportError:  # the mapping functions never touch the database
        stub = types.ModuleType("psycopg2")
        stub.extras = types.ModuleType("psycopg2.extras")
        stub.extras.execute_values = lambda *a, **k: None
        sys.modules.setdefault("psycopg2", stub)
        sys.modules.setdefault("psycopg2.extras", stub.extras)
    sys.path.insert(0, str(ROOT))
    from scripts.gold_reconciliation import prepare_billing, prepare_customers, prepare_usage, read_silver_snapshot

    manifest, customers, usage, billing = read_silver_snapshot(annual["silver"])
    customer_rows = prepare_customers(customers)
    keys = {r[0] for r in customer_rows}
    assert manifest["run_id"] == annual["lineage"]["run_id"]
    assert len(customer_rows) == TOTAL
    assert len(prepare_usage(usage, keys)) == len(usage)
    assert len(prepare_billing(billing, keys)) == TOTAL * 12


# ================================================================== distributed scenario
@pytest.fixture(scope="module")
def distributed(tmp_path_factory):
    base = tmp_path_factory.mktemp("distributed")
    source, bronze, silver, quarantine = base / "source", base / "bronze", base / "silver", base / "quarantine"
    run("generate_annual_simulation.py", *ARGS, "--scenario", "distributed", "--out-dir", source)
    manifest_path = source / "_simulation_manifest.json"
    run("bronze_ingest_annual.py", "--source-dir", source, "--landing-dir", bronze)
    run("silver_transform_annual_2026.py", "--bronze-dir", bronze, "--silver-dir", silver,
        "--quarantine-dir", quarantine, "--simulation-manifest", manifest_path)
    return {"silver": silver, "manifest": json.loads(manifest_path.read_text(encoding="utf-8")),
            "lineage": json.loads((silver / "_silver_run.json").read_text(encoding="utf-8"))}


def _gold_rules_on_silver(silver: Path) -> dict:
    """Apply gold_reconciliation.py's reason/class rules (tolerance 0.05) to the Silver files."""
    dim = pd.read_csv(silver / "dim_customer.csv", dtype=str)
    usage = pd.read_csv(silver / "fact_usage_aggregated.csv", dtype=str)
    bill = pd.read_csv(silver / "fact_billing.csv", dtype=str)
    status = {r.customer_key: (r.status or "").upper() for r in dim.itertuples()}
    expected = {(r.customer_key, r.usage_month): Decimal(r.expected_usage_charge) for r in usage.itertuples()}
    billed = {(r.customer_key, r.billing_month): Decimal(r.usage_charge_invoiced) for r in bill.itertuples()}
    tol, found = Decimal("0.05"), {}
    for k in set(expected) | set(billed):
        e, b = expected.get(k, Decimal(0)), billed.get(k, Decimal(0))
        if abs(b - e) <= tol:
            continue
        reason = ("MISSING_BILL" if e > tol and b <= tol else "UNDERBILLED" if e > b
                  else "UNMATCHED_INVOICE" if b > tol and e <= tol else "OVERBILLED")
        klass = ("VERIFIED_LEAKAGE" if status[k[0]] == "ACTIVE" else "ESTIMATED_EXPOSURE") if b < e else "DETECTED_ANOMALY"
        found[(int(k[0]), k[1])] = (reason, klass)
    return found


def test_distributed_scenario_keeps_silver_green_and_the_invoice_count(distributed):
    assert distributed["manifest"]["scenario"] == "distributed"
    assert distributed["lineage"]["quality_gates"]["passed"] is True
    assert sum(distributed["lineage"]["rows_rejected"].values()) == 0
    assert distributed["lineage"]["rows_written"]["fact_billing"] == TOTAL * 12
    assert distributed["lineage"]["rows_written"]["dim_customer"] == TOTAL


def test_planted_defects_cover_every_month_and_all_three_evidence_classes(distributed):
    planted = distributed["manifest"]["expected"]["planted"]
    assert {p["period"] for p in planted} == {f"2026-{m:02d}" for m in range(1, 13)}
    assert {p["gold_classification"] for p in planted} == {"VERIFIED_LEAKAGE", "ESTIMATED_EXPOSURE", "DETECTED_ANOMALY"}
    assert any(p["customer_key"] == 4521 and p["period"] == "2026-03" and p["invoiced_usage"] == "0.00" for p in planted)
    per_month = {}
    for p in planted:
        per_month[p["period"]] = per_month.get(p["period"], 0) + 1
    assert per_month["2026-06"] == max(per_month.values()) > per_month["2026-12"], "story: June spike, fixes by year end"


def test_gold_rules_applied_to_silver_find_exactly_the_planted_defects(distributed):
    planted = {(p["customer_key"], p["period"]): (p["gold_reason"], p["gold_classification"])
               for p in distributed["manifest"]["expected"]["planted"]}
    assert _gold_rules_on_silver(distributed["silver"]) == planted


def test_inactive_customers_are_written_to_the_crm_snapshot(distributed):
    dim = pd.read_csv(distributed["silver"] / "dim_customer.csv", dtype=str).set_index("customer_key")
    for key, status in distributed["manifest"]["expected"]["inactive_customers"].items():
        assert dim.loc[key, "status"] == status