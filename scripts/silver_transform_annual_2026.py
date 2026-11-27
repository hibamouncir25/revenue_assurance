#!/usr/bin/env python3
"""
silver_transform_annual_2026.py
===============================
Silver adapter for the annual 2026 simulation (1 CRM snapshot + 12 API + 12 billing partitions).

It reuses the validated transformation and quality-gate functions of scripts/silver_transform.py
UNCHANGED (cleaning rules, reject reasons, canonical IDs, gates). What this adapter adds:

* MEMORY-BOUNDED: API partitions are transformed ONE MONTH AT A TIME. Only the small monthly
  aggregates and a customer->api_key map are kept, never 12 months of raw events (about 19M
  events at 5,000 customers).
* PARTITION CONTROLS: per-month event counts, per-month usage totals and invoice totals are
  computed and written to the lineage (`monthly`).
* BRONZE -> SILVER CONTROL: row counts parsed here must equal the counts recorded by the Bronze
  ingestion summary.
* OPTIONAL ORACLE GATE (--simulation-manifest): compares every month and the annual totals with
  the expectations written by generate_annual_simulation.py, including the March leakage
  (customer 4521: 24.00 expected, 0.00 invoiced).
* Publishes atomically to --silver-dir (never to silver_cleansed/). Bronze is read-only.

Known limitation: de-duplication of API events is applied inside each monthly partition. An
event_id repeated in two different months would not be detected.

Usage (repository root)
    python scripts/silver_transform_annual_2026.py --bronze-dir bronze_landing_annual_full \
        --silver-dir silver_annual_2026_full --quarantine-dir silver_quarantine_annual_full \
        --simulation-manifest simulation_staging/sim_2026_annual_full/_simulation_manifest.json
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import logging
import shutil
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

import silver_transform as st  # the validated Silver implementation (same directory)

LOG = logging.getLogger("silver_annual_2026")
REPO_ROOT = Path(__file__).resolve().parents[1]
ZERO = Decimal("0")
LEAKAGE_CUSTOMER_KEY = 4521
LEAKAGE_PERIOD = "2026-03"


# ============================================================ Bronze access
def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path: Path) -> str | None:
    """Re-hash the Bronze file and compare it with the hash recorded when it was landed."""
    manifest_path = path.parent / "_manifest.json"
    if not manifest_path.is_file():
        LOG.warning("No manifest next to %s: integrity check skipped", path)
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = data.get("sha256") or data.get("sha256_landed") or data.get("sha256_source") or data.get("checksum")
    if not expected:
        raise ValueError(f"Manifest has no hash: {manifest_path}")
    if sha256_of(path) != expected:
        raise IOError(f"Checksum mismatch for {path}: Bronze file changed after ingestion")
    return expected


def locate_batch(parent: Path, filename: str) -> Path:
    batches = sorted(p for p in parent.glob("batch_*") if p.is_dir() and (p / filename).is_file())
    if not batches:
        raise FileNotFoundError(f"No batch containing {filename} under {parent}")
    if len(batches) != 1:
        raise RuntimeError(
            f"Expected exactly one annual batch under {parent}; found {len(batches)}. "
            "Refusing to choose silently (use a clean --bronze-dir for this simulation)."
        )
    return batches[0] / filename


def load_api(path: Path) -> pd.DataFrame:
    """Parse one monthly API partition. Floats stay exact (Decimal)."""
    with path.open(encoding="utf-8") as fh:
        payload = json.load(fh, parse_float=Decimal)
    records = payload["records"] if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise ValueError(f"Expected a JSON list or records[] in {path}")
    frame = pd.DataFrame.from_records(records)
    del payload, records
    return frame


def bronze_summary_counts(year_root: Path) -> dict | None:
    """Counts recorded by the newest Bronze ingestion summary (None if there is none)."""
    summaries = sorted(year_root.glob("_annual_ingestion_summary_*.json"))
    if not summaries:
        return None
    return json.loads(summaries[-1].read_text(encoding="utf-8")).get("counts")


# ============================================================ small helpers
def merge_report(total: st.SourceReport, part: st.SourceReport) -> None:
    total.raw_rows += part.raw_rows
    total.duplicates_removed += part.duplicates_removed
    total.rows_out += part.rows_out
    for reason, count in part.rejects_by_reason.items():
        total.rejects_by_reason[reason] = total.rejects_by_reason.get(reason, 0) + count
    total.frames.extend(part.frames)
    for key, value in part.notes.items():
        if not key.startswith("_") and isinstance(value, (int, float)):
            total.notes[key] = total.notes.get(key, 0) + value


def dsum(values) -> Decimal:
    return sum(values, ZERO)


def regroup_usage(usage: pd.DataFrame) -> pd.DataFrame:
    """Late events can put the same customer-month in two partitions: sum them into one row."""
    grouped = usage.groupby(["customer_key", "usage_month"], as_index=False).agg(
        api_key=("api_key", "first"),
        total_calls=("total_calls", "sum"),
        rate_card=("rate_card", "first"),
        expected_usage_charge=("expected_usage_charge", dsum),
    )
    return grouped[["customer_key", "api_key", "usage_month", "total_calls", "rate_card", "expected_usage_charge"]]


# ============================================================ annual gates
def gate_bronze_to_silver(counts: dict | None, crm_rows: int, monthly: dict) -> st.GateResult:
    """Rows parsed by Silver must equal rows counted when the files were landed in Bronze."""
    if not counts:
        return st.GateResult("bronze_to_silver", True, "no Bronze ingestion summary found: check skipped")
    problems = []
    if crm_rows != counts["crm_customers"]:
        problems.append(f"crm {crm_rows} vs Bronze {counts['crm_customers']}")
    for period, m in monthly.items():
        b = counts["monthly"].get(period)
        if not b:
            problems.append(f"{period}: no Bronze counts")
            continue
        if m["api_events_raw"] != b["api_events"]:
            problems.append(f"{period} api {m['api_events_raw']} vs Bronze {b['api_events']}")
        if m["invoices_raw"] != b["invoices"]:
            problems.append(f"{period} invoices {m['invoices_raw']} vs Bronze {b['invoices']}")
    return st.GateResult("bronze_to_silver", not problems,
                         "; ".join(problems) or f"CRM and all {len(monthly)} monthly partitions match the Bronze counts")


def gate_monthly_controls(monthly: dict) -> st.GateResult:
    """Inside every month: valid events must equal the calls aggregated into usage rows."""
    bad = [f"{p}: valid events {m['api_events_valid']} vs aggregated calls {m['usage_calls']}"
           for p, m in monthly.items() if m["api_events_valid"] != m["usage_calls"]]
    return st.GateResult("monthly_control_totals", not bad, "; ".join(bad) or f"{len(monthly)} months: events == aggregated calls")


def gate_oracle(manifest_path: Path, monthly: dict, usage: pd.DataFrame, billing: pd.DataFrame) -> st.GateResult:
    """Compare Silver with the expectations written by the generator (the simulation's answer key)."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    exp = manifest.get("expected")
    if not exp:
        return st.GateResult("annual_oracle", False, f"{manifest_path} has no 'expected' block (regenerate the simulation)")
    problems, checks = [], 0

    def check(label: str, got, want) -> None:
        nonlocal checks
        checks += 1
        if got != want:
            problems.append(f"{label}: got {got}, expected {want}")

    check("invoices (annual)", int(sum(m["invoices"] for m in monthly.values())), exp["invoices"])
    check("api events (annual)", int(sum(m["api_events_valid"] for m in monthly.values())), exp["api_events"])
    check("expected usage (annual)", str(dsum(Decimal(m["expected_usage_total"]) for m in monthly.values())), exp["expected_usage_total"])
    check("invoiced usage (annual)", str(dsum(Decimal(m["invoiced_usage_total"]) for m in monthly.values())), exp["invoiced_usage_total"])
    for period, want in exp["monthly"].items():
        got = monthly.get(period, {})
        check(f"{period} api events", got.get("api_events_valid"), want["api_events"])
        check(f"{period} invoices", got.get("invoices"), want["invoices"])
        check(f"{period} usage rows", got.get("usage_rows"), want["usage_rows"])
        check(f"{period} expected usage", got.get("expected_usage_total"), want["expected_usage_total"])
        check(f"{period} invoiced usage", got.get("invoiced_usage_total"), want["invoiced_usage_total"])

    key = int(manifest.get("leakage_customer_id", LEAKAGE_CUSTOMER_KEY))
    period = manifest.get("leakage_month", LEAKAGE_PERIOD)
    u = usage[(usage["customer_key"] == key) & (usage["usage_month"] == period)]
    b = billing[(billing["customer_key"] == key) & (billing["billing_month"] == period)]
    check(f"leakage {key} {period} expected usage", str(u["expected_usage_charge"].iloc[0]) if len(u) == 1 else None, manifest["leakage_expected_usage"])
    check(f"leakage {key} {period} calls", int(u["total_calls"].iloc[0]) if len(u) == 1 else None, int(manifest["leakage_calls"]))
    check(f"leakage {key} {period} invoiced usage", str(b["usage_charge_invoiced"].iloc[0]) if len(b) == 1 else None, manifest["leakage_invoiced_usage"])
    return st.GateResult("annual_oracle", not problems, "; ".join(problems[:8]) or f"{checks} checks match the simulation manifest")


# ============================================================ main run
def run(bronze_root: Path, silver_dir: Path, quarantine_dir: Path, year: int, max_reject_rate: float,
        mode: str, oracle_path: Path | None) -> int:
    started = time.time()
    run_id = datetime.now(timezone.utc).strftime(f"silver_{year}_%Y%m%dT%H%M%SZ")
    LOG.info("Starting annual Silver for %s; run_id=%s", year, run_id)
    year_root = bronze_root / "annual_simulation" / str(year)
    if not year_root.is_dir():
        raise FileNotFoundError(f"Annual Bronze directory not found: {year_root}")

    reports = {name: st.SourceReport(name) for name in st.SOURCES}
    hashes: dict[str, str | None] = {}

    # ---- CRM: one snapshot ----
    crm_path = locate_batch(year_root / "crm", "crm_export.csv")
    hashes["crm"] = verify_file(crm_path)
    crm_raw = st.read_csv_raw(crm_path)
    crm_rows = len(crm_raw)
    crm = st.transform_crm(crm_raw, reports["crm"])
    del crm_raw

    # ---- 12 monthly partitions, one at a time ----
    api_paths, billing_paths = [], []
    billing_frames, usage_frames, key_frames = [], [], []
    monthly: dict[str, dict] = {}
    event_rate_total = ZERO
    for month in range(1, 13):
        mm, period = f"{month:02d}", f"{year}-{month:02d}"
        t0 = time.time()
        api_path = locate_batch(year_root / "api_gateway" / str(year) / mm, "api_usage_logs.json")
        billing_path = locate_batch(year_root / "billing" / str(year) / mm, "billing_system.csv")
        hashes[f"api_{period}"] = verify_file(api_path)
        hashes[f"billing_{period}"] = verify_file(billing_path)
        api_paths.append(api_path)
        billing_paths.append(billing_path)

        billing_raw = st.read_csv_raw(billing_path)
        billing_frames.append(billing_raw)

        api_raw = load_api(api_path)
        raw_events = len(api_raw)
        part = st.SourceReport("api")
        events, usage_m = st.transform_usage(api_raw, part)
        del api_raw
        event_rate_total += part.notes.pop("_event_rate_total")
        key_frames.append(events[["customer_key", "api_key"]].drop_duplicates())
        del events
        usage_frames.append(usage_m)
        merge_report(reports["api"], part)
        monthly[period] = {
            "api_events_raw": raw_events, "api_events_valid": part.rows_out,
            "api_duplicates_removed": part.duplicates_removed, "api_rejected": part.rejected,
            "usage_rows": len(usage_m), "usage_calls": int(usage_m["total_calls"].sum()),
            "invoices_raw": len(billing_raw),
        }
        LOG.info("%s: %s events (%s valid) -> %s usage rows in %.1fs", period, f"{raw_events:,}", f"{part.rows_out:,}", f"{len(usage_m):,}", time.time() - t0)
        gc.collect()
    reports["api"].notes["_event_rate_total"] = event_rate_total

    # ---- billing (small: one row per customer-month) and the customer dimension ----
    billing = st.transform_billing(pd.concat(billing_frames, ignore_index=True), reports["billing"])
    del billing_frames
    usage_agg = pd.concat(usage_frames, ignore_index=True)
    if usage_agg.duplicated(subset=["customer_key", "usage_month"]).any():
        LOG.warning("A customer-month appears in several partitions (late events): summing them")
        usage_agg = regroup_usage(usage_agg)
    usage_agg = usage_agg.sort_values(["customer_key", "usage_month"]).reset_index(drop=True)
    api_keys = pd.concat(key_frames, ignore_index=True).drop_duplicates()
    dim = st.build_dim_customer(crm, billing, api_keys)
    fact_billing = billing.drop(columns=["billing_customer_id"])
    data_profile = st.build_data_profile(dim, billing)

    # ---- per-month usage and invoice totals (exact Decimal sums) ----
    usage_totals = {p: dsum(g["expected_usage_charge"]) for p, g in usage_agg.groupby("usage_month")}
    invoice_totals = {p: dsum(g["usage_charge_invoiced"]) for p, g in billing.groupby("billing_month")}
    invoice_counts = billing.groupby("billing_month").size().to_dict()
    for period, m in monthly.items():
        m["invoices"] = int(invoice_counts.get(period, 0))
        m["expected_usage_total"] = str(usage_totals.get(period, ZERO))
        m["invoiced_usage_total"] = str(invoice_totals.get(period, ZERO))

    # ---- quality gates: the standard ones plus the annual ones ----
    gates = st.evaluate_gates(reports, dim, billing, usage_agg, max_reject_rate)
    extra = [gate_bronze_to_silver(bronze_summary_counts(year_root), crm_rows, monthly), gate_monthly_controls(monthly)]
    if oracle_path is not None:
        extra.append(gate_oracle(oracle_path, monthly, usage_agg, billing))
    for gate in extra:
        (LOG.info if gate.passed else LOG.critical)("GATE %-4s %-30s %s", "PASS" if gate.passed else "FAIL", gate.name, gate.detail)
    gates = gates + extra
    failed = [g for g in gates if not g.passed]

    event_total = reports["api"].notes.pop("_event_rate_total")
    control_totals = {
        "api_events_raw": reports["api"].raw_rows,
        "api_events_valid": reports["api"].rows_out,
        "usage_calls_aggregated": int(usage_agg["total_calls"].sum()),
        "expected_charge_from_events": str(event_total),
        "expected_charge_aggregated": str(dsum(usage_agg["expected_usage_charge"])),
        "invoiced_usage_total": str(dsum(billing["usage_charge_invoiced"])),
    }
    lineage = {
        "run_id": run_id,
        "simulation_year": year,
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": round(time.time() - started, 1),
        "bronze_files": {"crm": str(crm_path), "api": [str(p) for p in api_paths], "billing": [str(p) for p in billing_paths]},
        "bronze_batches": {"crm": crm_path.parent.name, "api": api_paths[0].parent.name, "billing": billing_paths[0].parent.name},
        "bronze_sha256": hashes,
        "sources": {name: report.summary() for name, report in reports.items()},
        "monthly": monthly,
        "rows_written": {"dim_customer": len(dim), "fact_usage_aggregated": len(usage_agg), "fact_billing": len(fact_billing)},
        "rows_rejected": {name: report.rejected for name, report in reports.items()},
        "control_totals": control_totals,
        "data_profile": data_profile,
        "quality_gates": {
            "max_reject_rate": max_reject_rate, "on_failure": mode, "passed": not failed,
            "results": [g.to_dict() for g in gates],
        },
        "published_with_gate_failures": bool(failed) and mode == "warn",
    }

    if failed and mode == "fail":
        LOG.critical("Gates failed (%d/%d); NOTHING published.", len(failed), len(gates))
        diag = quarantine_dir / run_id
        diag.mkdir(parents=True, exist_ok=False)
        (diag / "_gate_report.json").write_text(json.dumps(lineage, indent=2, default=str), encoding="utf-8")
        st.write_rejects(reports, diag)
        LOG.critical("Diagnostics: %s", diag)
        return st.EXIT_GATE_FAILED
    if failed:
        LOG.critical("Gates failed but --on-gate-failure warn was given: publishing flagged output.")

    staging = silver_dir.parent / f".{silver_dir.name}.staging-{run_id}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=False)
    try:
        st.write_csv(dim, staging / "dim_customer.csv")
        st.write_csv(usage_agg, staging / "fact_usage_aggregated.csv")
        st.write_csv(fact_billing, staging / "fact_billing.csv")
        st.write_rejects(reports, staging)
        (staging / "_silver_run.json").write_text(json.dumps(lineage, indent=2, default=str), encoding="utf-8")
        silver_dir.parent.mkdir(parents=True, exist_ok=True)
        st.publish_atomically(staging, silver_dir, run_id)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    LOG.info("Annual Silver published to %s in %.1fs", silver_dir, time.time() - started)
    return st.EXIT_OK


def main() -> None:
    parser = argparse.ArgumentParser(description="Annual Silver: 12 monthly partitions, one month in memory at a time.")
    parser.add_argument("--bronze-dir", type=Path, default=REPO_ROOT / "bronze_landing")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--silver-dir", type=Path, default=REPO_ROOT / "silver_annual_2026")
    parser.add_argument("--quarantine-dir", type=Path, default=REPO_ROOT / "silver_quarantine_annual")
    parser.add_argument("--max-reject-rate", type=float, default=st.DEFAULT_MAX_REJECT_RATE)
    parser.add_argument("--on-gate-failure", choices=["fail", "warn"], default="fail")
    parser.add_argument("--simulation-manifest", type=Path, default=None,
                        help="_simulation_manifest.json written by generate_annual_simulation.py (adds the oracle gate)")
    args = parser.parse_args()
    if not 0 <= args.max_reject_rate <= 1:
        parser.error("--max-reject-rate must be between 0 and 1")
    if args.simulation_manifest is not None and not args.simulation_manifest.is_file():
        parser.error(f"--simulation-manifest not found: {args.simulation_manifest}")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    try:
        sys.exit(run(args.bronze_dir, args.silver_dir, args.quarantine_dir, args.year,
                     args.max_reject_rate, args.on_gate_failure, args.simulation_manifest))
    except Exception as exc:
        LOG.exception("Annual Silver FAILED: %s", exc)
        sys.exit(st.EXIT_ERROR)


if __name__ == "__main__":
    main()