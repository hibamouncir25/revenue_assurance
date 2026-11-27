"""
Phase 1 contract tests: generator oracle  <->  Silver lineage.

    pytest tests/test_phase1_pipeline.py -v

What is proven here
-------------------
* every injected defect is detected with EXACTLY the injected count (per reason),
* recoverable noise is normalised (not rejected) and never leaks into dim_customer,
* business defects survive Silver untouched (Gold needs them),
* the quality gates halt the pipeline, leave the previous Silver untouched, and
  `--on-gate-failure warn` publishes with an explicit marker.

Uses 400 customers (~140k events) so the whole file runs in well under a minute.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
CUSTOMERS = "400"


def run(script: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                          capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(f"{script} exited {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


def build_bronze(base: Path, profile: str) -> dict:
    raw, bronze = base / "raw", base / "bronze"
    run("generate_mock_data.py", "--profile", profile, "--customers", CUSTOMERS, "--out-dir", str(raw))
    run("bronze_ingest.py", "--source-dir", str(raw), "--landing-dir", str(bronze))
    return {"raw": raw, "bronze": bronze,
            "expected": json.loads((raw / "_expected_defects.json").read_text(encoding="utf-8"))}


def silver(base: Path, *extra: str, silver_name: str = "silver", check: bool = True):
    return run("silver_transform.py", "--bronze-dir", str(base / "bronze"),
               "--silver-dir", str(base / silver_name), "--quarantine-dir", str(base / "quarantine"),
               *extra, check=check)


@pytest.fixture(scope="module")
def standard(tmp_path_factory):
    base = tmp_path_factory.mktemp("standard")
    ctx = build_bronze(base, "standard")
    silver(base)
    ctx["base"] = base
    ctx["lineage"] = json.loads((base / "silver" / "_silver_run.json").read_text(encoding="utf-8"))
    return ctx


@pytest.fixture(scope="module")
def stress(tmp_path_factory):
    base = tmp_path_factory.mktemp("stress")
    ctx = build_bronze(base, "stress")
    ctx["base"] = base
    return ctx


# --------------------------------------------------------------------------- #
# Oracle <-> Silver
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("source", ["crm", "billing", "api"])
def test_rejects_match_injected_defects_per_reason(standard, source):
    expected = standard["expected"]["expected_silver"]["rejects_by_reason"][source]
    assert standard["lineage"]["sources"][source]["rejects_by_reason"] == expected


@pytest.mark.parametrize("source", ["crm", "billing", "api"])
def test_duplicates_match_injected_defects(standard, source):
    expected = standard["expected"]["expected_silver"]["duplicates_removed"][source]
    assert standard["lineage"]["sources"][source]["duplicates_removed"] == expected


def test_rows_written_and_data_profile_match(standard):
    exp = standard["expected"]["expected_silver"]
    got = standard["lineage"]
    assert got["rows_written"] == exp["rows_written"]
    for key, value in exp["data_profile"].items():
        if key in got["data_profile"]:
            assert got["data_profile"][key] == value, key
    assert got["sources"]["billing"]["billing_conflicting_invoice_ids"] == exp["data_profile"]["billing_conflicting_invoice_ids"]
    assert got["sources"]["api"]["api_event_id_reused_with_different_content"] == \
        exp["data_profile"]["api_event_id_reused_with_different_content"]


def test_all_quality_gates_pass_on_standard_profile(standard):
    gates = standard["lineage"]["quality_gates"]
    assert gates["passed"] is True, [g for g in gates["results"] if not g["passed"]]
    assert standard["lineage"]["published_with_gate_failures"] is False


# --------------------------------------------------------------------------- #
# Recoverable noise is normalised; business defects are preserved
# --------------------------------------------------------------------------- #
def test_native_ids_are_canonical_in_dim_customer(standard):
    dim = pd.read_csv(standard["base"] / "silver" / "dim_customer.csv", dtype=str)
    assert dim["crm_customer_id"].dropna().map(lambda s: bool(re.fullmatch(r"CUST-\d{5}", s))).all()
    assert dim["billing_customer_id"].dropna().map(lambda s: bool(re.fullmatch(r"cust_\d+", s))).all()
    assert dim["api_key"].dropna().map(lambda s: bool(re.fullmatch(r"api_key_\d+", s))).all()


def test_business_cohorts_survive_silver(standard):
    dim = pd.read_csv(standard["base"] / "silver" / "dim_customer.csv").set_index("customer_key")
    bill = pd.read_csv(standard["base"] / "silver" / "fact_billing.csv")
    cohorts = standard["expected"]["business_cohorts"]

    assert not dim.loc[cohorts["missing_invoice"], "in_billing"].any()
    assert not dim.loc[cohorts["crm_missing_with_activity"], "in_crm"].any()
    assert dim.loc[cohorts["inactive_with_usage"], "status"].isin(["inactive", "suspended", "cancelled"]).all()
    orphans = dim.loc[cohorts["orphan_invoices"]]
    assert orphans["in_billing"].all() and not orphans["in_crm"].any() and not orphans["in_usage"].any()
    for spike in cohorts["spike_no_crm"]:
        row = dim.loc[spike["customer_key"]]
        assert row["in_usage"] and not row["in_crm"] and not row["in_billing"]
    nm = bill[bill["customer_key"].isin(cohorts["next_month_invoice"])]
    assert len(nm) == len(cohorts["next_month_invoice"])
    assert (nm["invoice_date"].str[:7] == "2026-04").all() and (nm["billing_month"] == "2026-03").all()


def test_golden_record_is_untouched(standard):
    golden = standard["expected"]["golden_customer"]
    usage = pd.read_csv(standard["base"] / "silver" / "fact_usage_aggregated.csv", dtype=str)
    bill = pd.read_csv(standard["base"] / "silver" / "fact_billing.csv", dtype=str)
    key = str(golden["customer_key"])
    assert float(usage.loc[usage["customer_key"] == key, "expected_usage_charge"].iloc[0]) == float(golden["expected_usage_charge"])
    assert float(bill.loc[bill["customer_key"] == key, "usage_charge_invoiced"].iloc[0]) == 0.0


# --------------------------------------------------------------------------- #
# Gates halt the pipeline
# --------------------------------------------------------------------------- #
def test_stress_profile_halts_and_preserves_previous_silver(stress):
    base = stress["base"]
    # a "last good" Silver already published by an earlier run:
    last_good = base / "silver"
    last_good.mkdir()
    marker = last_good / "dim_customer.csv"
    marker.write_text("customer_key\n1\n", encoding="utf-8")
    before = hashlib.sha256(marker.read_bytes()).hexdigest()

    proc = silver(base, check=False)

    assert proc.returncode == 3, proc.stderr
    assert hashlib.sha256(marker.read_bytes()).hexdigest() == before, "failed run must not touch published Silver"
    assert not (last_good / "_silver_run.json").exists()
    reports = list((base / "quarantine").glob("*/_gate_report.json"))
    assert len(reports) == 1
    failed = [g["gate"] for g in json.loads(reports[0].read_text(encoding="utf-8"))["quality_gates"]["results"] if not g["passed"]]
    assert any(name.startswith("reject_rate[") for name in failed)
    assert not list(base.glob(".silver.staging-*")), "no staging leftovers"


def test_warn_mode_publishes_with_explicit_marker(stress):
    silver(stress["base"], "--on-gate-failure", "warn", silver_name="silver_warn")
    lineage = json.loads((stress["base"] / "silver_warn" / "_silver_run.json").read_text(encoding="utf-8"))
    assert lineage["published_with_gate_failures"] is True
    assert lineage["quality_gates"]["passed"] is False


def test_threshold_is_configurable(stress):
    proc = silver(stress["base"], "--max-reject-rate", "0.10", silver_name="silver_relaxed", check=False)
    assert proc.returncode == 0, proc.stderr
