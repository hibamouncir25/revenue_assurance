#!/usr/bin/env python3
"""
silver_transform.py  --  Silver Layer (Medallion Architecture)   [Phase 1: gated]
=================================================================================
Reads the LATEST batch of each source from `bronze_landing/` and produces
clean, standardized, de-duplicated datasets in `silver_cleansed/`.

Responsibilities of Silver (and ONLY these)
-------------------------------------------
  [x] Clean & standardize formats (whitespace, casing, separators, dates, numbers)
  [x] De-duplicate
  [x] Map fragmented customer IDs to ONE unified integer `customer_key`
  [x] Aggregate raw usage events and attach the price plan (rate card)
  [x] NEW  Refuse to publish data that fails its quality gates

NOT done here (belongs to other layers)
---------------------------------------
  [ ] Comparing expected vs billed, reason codes (missing_billing...) -> Gold
  [ ] Star-schema surrogate keys, loading to PostgreSQL              -> Gold
  [ ] Modifying Bronze files                                          -> never (read-only)

Publish protocol (what "halt before publishing" means)
------------------------------------------------------
  1. transform everything IN MEMORY
  2. evaluate the quality gates (reject rate, row conservation, control totals,
     referential integrity)
  3a. all gates pass  -> write to a staging directory, then swap it into
                         `silver_cleansed/` (previous Silver is replaced only
                         once the new one is completely written)
  3b. a gate fails    -> `--on-gate-failure fail` (default): publish NOTHING, keep
                         the last good Silver untouched, write diagnostics to
                         `silver_quarantine/<run_id>/`, exit code 3
                         `--on-gate-failure warn`: log CRITICAL, publish anyway and
                         record `published_with_gate_failures: true` in the lineage

Outputs (rebuilt from scratch on every run - Silver is fully re-derivable from Bronze)
-------------------------------------------------------------------------------------
  silver_cleansed/dim_customer.csv
  silver_cleansed/fact_usage_aggregated.csv
  silver_cleansed/fact_billing.csv
  silver_cleansed/_rejected_<dataset>.csv   (only if some rows could not be processed)
  silver_cleansed/_silver_run.json          (lineage, per-source counts, gate results)

Exit codes: 0 = published, 1 = unexpected error, 3 = quality gate failed (nothing published)

Usage (defaults are anchored on the repo root, so the cwd does not matter)
    python scripts/silver_transform.py
    python scripts/silver_transform.py --max-reject-rate 0.02
    python scripts/silver_transform.py --on-gate-failure warn
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

LOG = logging.getLogger("silver_transform")

REPO_ROOT = Path(__file__).resolve().parents[1]

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_GATE_FAILED = 3

DEFAULT_MAX_REJECT_RATE = 0.01      # 1 % of raw rows of ANY single source

# Source system -> (bronze folder, raw file name, accepted ID prefix)
SOURCES = {
    "crm":     {"folder": "crm",         "file": "crm_export.csv",      "id_prefix": "cust"},
    "billing": {"folder": "billing",     "file": "billing_system.csv",  "id_prefix": "cust"},
    "api":     {"folder": "api_gateway", "file": "api_usage_logs.json", "id_prefix": "api_key"},
}

# Reject reasons (mirrored in generate_mock_data.py -> _expected_defects.json)
REASON_CRM_ID = "unparseable crm_customer_id"
REASON_BILL_ID = "unparseable billing customer_id"
REASON_BILL_MONTH = "invalid billing month (expected YYYY-MM)"
REASON_BILL_DATE = "invalid invoice_date"
REASON_BILL_AMOUNT = "non-numeric billing amount"
REASON_API_KEY = "unparseable api_key"
REASON_API_TS = "invalid event_timestamp"
REASON_API_RATE = "missing/invalid rate_card"
REASON_API_EVENT_ID = "missing event_id"

NO_CRM_STATUS = "no_crm_record"
MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CENT = Decimal("0.01")


# =========================================================================== #
# 0. PER-SOURCE ACCOUNTING  (the raw material of the quality gates)
# =========================================================================== #
@dataclass
class SourceReport:
    """Everything counted about one source, measured at the moment it happens."""
    name: str
    raw_rows: int = 0
    duplicates_removed: int = 0
    rows_out: int = 0
    rejects_by_reason: dict = field(default_factory=dict)
    frames: list = field(default_factory=list)       # quarantined rows
    notes: dict = field(default_factory=dict)        # informational, non-blocking metrics

    @property
    def rejected(self) -> int:
        return int(sum(self.rejects_by_reason.values()))

    def rejects_frame(self) -> pd.DataFrame | None:
        return pd.concat(self.frames, ignore_index=True) if self.frames else None

    def summary(self) -> dict:
        return {"raw_rows": self.raw_rows, "rows_rejected": self.rejected,
                "duplicates_removed": self.duplicates_removed, "rows_out": self.rows_out,
                "rejects_by_reason": dict(self.rejects_by_reason), **self.notes}


# =========================================================================== #
# 1. BRONZE READING HELPERS
# =========================================================================== #
def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_latest_batch(bronze_dir: Path, folder: str, file_name: str) -> Path:
    """
    Return the path of `file_name` in the most recent batch of a source.
    Batch folders are named batch_<YYYYMMDDTHHMMSSZ>, so alphabetical order == chronological order.
    """
    source_dir = bronze_dir / folder
    batches = sorted(p for p in source_dir.glob("batch_*") if (p / file_name).is_file())
    if not batches:
        raise FileNotFoundError(f"No Bronze batch containing {file_name} under {source_dir}")
    return batches[-1] / file_name


def verify_against_manifest(path: Path) -> str | None:
    """Make sure the Bronze file is still exactly what was ingested. Returns the manifest sha256."""
    manifest_path = path.parent / "_manifest.json"
    if not manifest_path.is_file():
        LOG.warning("No manifest next to %s - integrity check skipped", path)
        return None
    expected = json.loads(manifest_path.read_text(encoding="utf-8"))["sha256"]
    if sha256_of(path) != expected:
        raise IOError(f"Checksum mismatch for {path}: Bronze file was modified after ingestion")
    return expected


def read_csv_raw(path: Path) -> pd.DataFrame:
    """Read everything as text so pandas never guesses types (e.g. '01005' -> 1005, '' -> NaN)."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def read_api_logs(path: Path) -> pd.DataFrame:
    """
    Read the gateway JSON. Floats are parsed as Decimal so a rate card of 0.002
    stays exactly 0.002 (binary floats would introduce 24.000000000000004-type errors).
    """
    with path.open(encoding="utf-8") as fh:
        payload = json.load(fh, parse_float=Decimal)
    records = payload["records"] if isinstance(payload, dict) else payload
    return pd.DataFrame.from_records(records)


# =========================================================================== #
# 2. GENERIC CLEANING HELPERS
# =========================================================================== #
def clean_text(series: pd.Series) -> pd.Series:
    """Trim whitespace, collapse inner whitespace, turn empty strings into proper nulls."""
    out = series.astype("string").str.strip().str.replace(r"\s+", " ", regex=True)
    return out.mask(out == "", pd.NA)


def extract_customer_key(series: pd.Series, prefix: str) -> pd.Series:
    """
    Map any fragmented ID format to a unified integer `customer_key`.

        'CUST-04521'    -> 4521      (CRM)
        'cust_4521'     -> 4521      (billing)
        ' cust_1022 '   -> 1022      (sloppy whitespace)
        'CUST_1021'     -> 1021      (sloppy casing / separator)
        'api_key_4521'  -> 4521      (API gateway)

    Values that do NOT match `<prefix><separator><digits>` (empty, wrong prefix,
    no digits, id 0) return <NA> and are quarantined by the caller, never guessed.
    """
    pattern = rf"(?:{prefix})[-_\s]?0*(\d+)"
    digits = (series.astype("string").str.strip().str.lower()
              .str.extract(f"^{pattern}$", expand=False))
    keys = pd.to_numeric(digits, errors="coerce").astype("Int64")
    return keys.mask(keys <= 0)


def canonical_native_id(series: pd.Series, prefix: str, sep: str, upper: bool = False) -> pd.Series:
    """
    Canonical spelling of a source-native ID (digits kept exactly as written):
        CRM      'cust_01021' / ' Cust-01021 ' -> 'CUST-01021'
        billing  'CUST-1022'  / ' cust 1022 '  -> 'cust_1022'
        API      'API_KEY-1022'                -> 'api_key_1022'
    Without this, spelling noise leaks into dim_customer (and breaks Gold look-ups by api_key).
    """
    digits = (series.astype("string").str.strip().str.lower()
              .str.extract(rf"^(?:{prefix})[-_\s]?(\d+)$", expand=False))
    out = digits.radd(f"{prefix}{sep}")
    return out.str.upper() if upper else out


def to_decimal(value) -> Decimal | None:
    """Parse a money/rate value into an exact, FINITE Decimal (None if empty, invalid, NaN or Infinity)."""
    if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        parsed = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None



def money(value: Decimal | None) -> Decimal | None:
    """
    Commercial rounding (half-up) to 2 decimals.

    Safely handles:
    - None
    - pandas.NA
    - pandas.NaT
    - NaN
    - Invalid numeric values
    - Decimal precision errors
    """
    if value is None or value is pd.NA or value is pd.NaT:
        return None

    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None

    if not isinstance(value, Decimal):
        value = to_decimal(value)

    if value is None:
        return None

    try:
        return value.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return None

    try:
        return value.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:          # e.g. 1E+40 exceeds the decimal context precision
        return None


def split_rejects(df: pd.DataFrame, bad_mask: pd.Series, reason: str, report: SourceReport) -> pd.DataFrame:
    """Move rows flagged by `bad_mask` to the quarantine; account for them; return the good rows."""
    if bad_mask.any():
        bad = df[bad_mask].copy()
        bad["reject_reason"] = reason
        report.frames.append(bad)
        report.rejects_by_reason[reason] = report.rejects_by_reason.get(reason, 0) + len(bad)
        LOG.warning("  quarantined %d row(s): %s", len(bad), reason)
    return df[~bad_mask].copy()


# =========================================================================== #
# 3. DATASET TRANSFORMS
# =========================================================================== #
def transform_crm(raw: pd.DataFrame, report: SourceReport) -> pd.DataFrame:
    """CRM -> one clean row per customer_key."""
    report.raw_rows = len(raw)
    LOG.info("CRM: %d raw rows", len(raw))
    df = raw.copy()
    for col in df.columns:
        df[col] = clean_text(df[col])

    df["customer_key"] = extract_customer_key(df["crm_customer_id"], SOURCES["crm"]["id_prefix"])
    df = split_rejects(df, df["customer_key"].isna(), REASON_CRM_ID, report)
    df["crm_customer_id"] = canonical_native_id(df["crm_customer_id"], SOURCES["crm"]["id_prefix"], "-", upper=True)

    df["email"] = df["email"].str.lower()
    df["country"] = df["country"].str.upper()
    df["plan"] = df["plan"].str.lower()
    df["status"] = df["status"].str.lower()
    df["signup_date"] = pd.to_datetime(df["signup_date"], errors="coerce", format="ISO8601").dt.date

    # Dedup step 1: exact duplicates AFTER standardization.
    before = len(df)
    df = df.drop_duplicates()
    # Dedup step 2: still several rows for the same customer? Keep the most complete one.
    df["_completeness"] = df.notna().sum(axis=1)
    df = (df.sort_values(["customer_key", "_completeness"], ascending=[True, False], kind="stable")
            .drop_duplicates(subset="customer_key", keep="first")
            .drop(columns="_completeness"))
    report.duplicates_removed = before - len(df)
    report.rows_out = len(df)
    LOG.info("CRM: removed %d duplicate row(s) -> %d customers", report.duplicates_removed, len(df))

    if df["customer_name"].isna().any():
        LOG.warning("  %d customer(s) have no name in CRM (kept as NULL, not invented)",
                    int(df["customer_name"].isna().sum()))
    return df


def transform_billing(raw: pd.DataFrame, report: SourceReport) -> pd.DataFrame:
    """Billing -> one clean row per invoice."""
    report.raw_rows = len(raw)
    LOG.info("Billing: %d raw rows", len(raw))
    df = raw.copy()
    for col in df.columns:
        df[col] = clean_text(df[col])

    df["customer_key"] = extract_customer_key(df["customer_id"], SOURCES["billing"]["id_prefix"])
    df = split_rejects(df, df["customer_key"].isna(), REASON_BILL_ID, report)
    df["billing_customer_id"] = canonical_native_id(df["customer_id"], SOURCES["billing"]["id_prefix"], "_")

    df["billing_month"] = df["month"]
    df = split_rejects(df, ~df["billing_month"].fillna("").str.match(MONTH_PATTERN), REASON_BILL_MONTH, report)

    # An unparseable invoice_date used to slip through as NULL and crash the Gold loader later.
    invoice_ts = pd.to_datetime(df["invoice_date"], errors="coerce", format="ISO8601")
    df = split_rejects(df, invoice_ts.isna(), REASON_BILL_DATE, report)
    df["invoice_date"] = invoice_ts[invoice_ts.notna()].dt.date

    df["subscription_fee"] = df["subscription_fee"].map(to_decimal).map(money)
    df["usage_charge_invoiced"] = df["usage_charge_invoiced"].map(to_decimal).map(money)
    bad_money = df["subscription_fee"].isna() | df["usage_charge_invoiced"].isna()
    df = split_rejects(df, bad_money, REASON_BILL_AMOUNT, report)

    # Dedup: (1) exact duplicates on business content, (2) same invoice_id with different content.
    before = len(df)
    df = df.drop_duplicates(subset=["invoice_id", "customer_key", "billing_month", "invoice_date",
                                    "subscription_fee", "usage_charge_invoiced"])
    n1 = len(df)
    df = df.drop_duplicates(subset="invoice_id", keep="first")
    conflicting = n1 - len(df)
    if conflicting:
        LOG.warning("  %d row(s) reused an invoice_id with DIFFERENT content - kept the first of each", conflicting)
    report.notes["billing_conflicting_invoice_ids"] = conflicting
    report.duplicates_removed = before - len(df)
    report.rows_out = len(df)
    LOG.info("Billing: removed %d duplicate row(s) -> %d invoices", report.duplicates_removed, len(df))

    return df[["invoice_id", "customer_key", "billing_customer_id", "billing_month",
               "invoice_date", "subscription_fee", "usage_charge_invoiced"]]


def transform_usage(raw: pd.DataFrame, report: SourceReport) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    API events -> (clean events, aggregated usage per customer & month).
    Returns the cleaned event-level frame too, because dim_customer needs the api_key mapping.
    """
    report.raw_rows = len(raw)
    LOG.info("API: %d raw events", len(raw))
    df = raw.copy()
    for col in ["event_id", "api_key", "event_timestamp", "endpoint"]:
        df[col] = clean_text(df[col])

    df["customer_key"] = extract_customer_key(df["api_key"], SOURCES["api"]["id_prefix"])
    df = split_rejects(df, df["customer_key"].isna(), REASON_API_KEY, report)
    df["api_key"] = canonical_native_id(df["api_key"], SOURCES["api"]["id_prefix"], "_")

    # format="ISO8601": accepts "…T…Z", "… …" and "+00:00" variants; anything else -> NaT -> quarantine.
    # (Without it pandas infers ONE format from the first row and silently rejects every valid variant.)
    df["event_ts"] = pd.to_datetime(df["event_timestamp"], errors="coerce", utc=True, format="ISO8601")
    df = split_rejects(df, df["event_ts"].isna(), REASON_API_TS, report)

    df["rate_card"] = df["rate_card"].map(to_decimal)
    df = split_rejects(df, df["rate_card"].isna(), REASON_API_RATE, report)
    df = split_rejects(df, df["event_id"].isna(), REASON_API_EVENT_ID, report)

    # Dedup: (1) exact duplicates (same instant), (2) gateway retries re-sending the same event_id.
    n0 = len(df)
    df = df.drop_duplicates(subset=["event_id", "api_key", "event_ts", "endpoint", "rate_card"])
    n1 = len(df)
    df = df.drop_duplicates(subset="event_id", keep="first")
    n2 = len(df)
    if n1 != n2:
        LOG.warning("  %d event(s) reused an event_id with DIFFERENT content - kept the first", n1 - n2)
    report.notes["api_event_id_reused_with_different_content"] = n1 - n2
    report.duplicates_removed = n0 - n2
    report.rows_out = n2
    LOG.info("API: removed %d duplicate event(s) -> %d valid events", n0 - n2, n2)

    # Control-total input: price of every valid event, summed BEFORE aggregation and rounding.
    report.notes["_event_rate_total"] = sum(df["rate_card"], Decimal("0"))

    df["usage_month"] = df["event_ts"].dt.strftime("%Y-%m")
    df["_rate_text"] = df["rate_card"].astype(str)
    grouped = df.groupby(["customer_key", "usage_month"], as_index=False).agg(
        api_key=("api_key", "first"),
        total_calls=("event_id", "count"),
        _expected_raw=("rate_card", lambda s: sum(s, Decimal("0"))),
        _distinct_rates=("_rate_text", "nunique"),
        _rate_first=("rate_card", "first"),
    )
    grouped["rate_card"] = grouped["_rate_first"].where(grouped["_distinct_rates"] == 1, other=None)
    grouped["expected_usage_charge"] = grouped["_expected_raw"].map(money)
    agg = grouped[["customer_key", "api_key", "usage_month", "total_calls",
                   "rate_card", "expected_usage_charge"]].sort_values(["customer_key", "usage_month"])
    return df, agg


def build_dim_customer(crm: pd.DataFrame, billing: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """
    One row per customer_key across ALL systems, carrying each system's native ID.
    Customers seen in billing/API but absent from CRM are kept (CRM columns NULL) and flagged
    via `in_crm` - a customer billed or consuming without a CRM record is itself a RA finding.
    """
    api_map = (events.groupby("customer_key")["api_key"]
                     .agg(lambda s: sorted(set(s))[0]).rename("api_key"))
    multi = events.groupby("customer_key")["api_key"].nunique()
    if (multi > 1).any():
        LOG.warning("  %d customer(s) use several api_keys; dim_customer keeps the first alphabetically",
                    int((multi > 1).sum()))
    bill_map = (billing.groupby("customer_key")["billing_customer_id"]
                       .agg(lambda s: sorted(set(s))[0]).rename("billing_customer_id"))

    keys = pd.DataFrame({"customer_key": sorted(set(crm["customer_key"]) | set(api_map.index) | set(bill_map.index))})
    keys["customer_key"] = keys["customer_key"].astype("Int64")

    dim = (keys.merge(crm, on="customer_key", how="left")
               .merge(bill_map.reset_index(), on="customer_key", how="left")
               .merge(api_map.reset_index(), on="customer_key", how="left"))
    dim["in_crm"] = dim["crm_customer_id"].notna()
    dim["in_billing"] = dim["billing_customer_id"].notna()
    dim["in_usage"] = dim["api_key"].notna()

    return dim[["customer_key", "crm_customer_id", "billing_customer_id", "api_key",
                "customer_name", "email", "country", "plan", "signup_date", "status",
                "in_crm", "in_billing", "in_usage"]]


def build_data_profile(dim: pd.DataFrame, billing: pd.DataFrame) -> dict:
    """Non-blocking facts about the data (anomaly *detection* inputs, not judgements)."""
    status = dim["status"].where(dim["in_crm"], NO_CRM_STATUS).fillna("unknown")
    inv_month = pd.to_datetime(billing["invoice_date"]).dt.strftime("%Y-%m")
    return {
        "dim_customer_in_crm_false": int((~dim["in_crm"]).sum()),
        "dim_customer_in_billing_false": int((~dim["in_billing"]).sum()),
        "dim_customer_in_usage_false": int((~dim["in_usage"]).sum()),
        "dim_customer_status_counts": {k: int(v) for k, v in sorted(status.value_counts().items())},
        "billing_invoice_date_outside_period": int((inv_month != billing["billing_month"]).sum()),
    }


# =========================================================================== #
# 4. QUALITY GATES
# =========================================================================== #
@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str

    def to_dict(self) -> dict:
        return {"gate": self.name, "passed": self.passed, "detail": self.detail}


def gate_reject_rate(reports: dict[str, SourceReport], max_rate: float) -> list[GateResult]:
    """Gate 1 - a source whose rejects exceed `max_rate` of its raw rows is not trustworthy."""
    results = []
    for name, r in reports.items():
        if r.raw_rows == 0:
            results.append(GateResult(f"reject_rate[{name}]", False, "source is empty (0 raw rows)"))
            continue
        rate = r.rejected / r.raw_rows
        results.append(GateResult(f"reject_rate[{name}]", rate <= max_rate,
                                  f"{r.rejected}/{r.raw_rows} rejected = {rate:.3%} (max {max_rate:.2%})"))
    return results


def gate_row_conservation(reports: dict[str, SourceReport]) -> list[GateResult]:
    """Gate 2 - every raw row is accounted for: raw = rejected + duplicates + kept."""
    results = []
    for name, r in reports.items():
        accounted = r.rejected + r.duplicates_removed + r.rows_out
        results.append(GateResult(
            f"row_conservation[{name}]", accounted == r.raw_rows,
            f"raw {r.raw_rows} = rejected {r.rejected} + duplicates {r.duplicates_removed} + kept {r.rows_out}"
            f" (accounted {accounted})"))
    return results


def gate_control_totals(api: SourceReport, usage_agg: pd.DataFrame) -> list[GateResult]:
    """
    Gate 3 - control totals between the event level and the aggregate level.
      a) every valid event is counted in the aggregate (a groupby on NULL keys would silently drop rows)
      b) sum of per-event prices == sum of aggregated, rounded charges (tolerance = half a cent per group)
    """
    calls = int(usage_agg["total_calls"].sum())
    event_total = api.notes["_event_rate_total"]
    agg_total = sum(usage_agg["expected_usage_charge"], Decimal("0"))
    tolerance = CENT / 2 * len(usage_agg) + CENT
    diff = abs(event_total - agg_total)
    return [
        GateResult("control_total[usage_events]", calls == api.rows_out,
                   f"valid events {api.rows_out} vs SUM(total_calls) {calls}"),
        GateResult("control_total[usage_amount]", diff <= tolerance,
                   f"sum(event prices) {event_total} vs sum(expected_usage_charge) {agg_total}; "
                   f"diff {diff} (tolerance {tolerance})"),
    ]


def gate_integrity(dim: pd.DataFrame, billing: pd.DataFrame, usage_agg: pd.DataFrame) -> list[GateResult]:
    """Gate 4 - non-empty outputs, unique grains, no fact row without a dimension row."""
    dim_keys = set(dim["customer_key"])
    problems = []
    for name, frame in (("dim_customer", dim), ("fact_billing", billing), ("fact_usage_aggregated", usage_agg)):
        if len(frame) == 0:
            problems.append(f"{name} is empty")
    if dim["customer_key"].duplicated().any():
        problems.append("dim_customer.customer_key is not unique")
    if billing["invoice_id"].duplicated().any():
        problems.append("fact_billing.invoice_id is not unique")
    if usage_agg.duplicated(subset=["customer_key", "usage_month"]).any():
        problems.append("fact_usage_aggregated (customer_key, usage_month) is not unique")
    orphan_b = set(billing["customer_key"]) - dim_keys
    orphan_u = set(usage_agg["customer_key"]) - dim_keys
    if orphan_b:
        problems.append(f"{len(orphan_b)} fact_billing customer_key(s) missing from dim_customer")
    if orphan_u:
        problems.append(f"{len(orphan_u)} fact_usage customer_key(s) missing from dim_customer")
    return [GateResult("integrity", not problems, "; ".join(problems) or "non-empty, unique grains, no orphan keys")]


def evaluate_gates(reports, dim, billing, usage_agg, max_reject_rate: float) -> list[GateResult]:
    results = (gate_reject_rate(reports, max_reject_rate)
               + gate_row_conservation(reports)
               + gate_control_totals(reports["api"], usage_agg)
               + gate_integrity(dim, billing, usage_agg))
    for g in results:
        (LOG.info if g.passed else LOG.critical)("GATE %-4s %-30s %s", "PASS" if g.passed else "FAIL", g.name, g.detail)
    return results


# =========================================================================== #
# 5. OUTPUT & ATOMIC PUBLISH
# =========================================================================== #
def write_csv(df: pd.DataFrame, path: Path) -> None:
    df.to_csv(path, index=False, encoding="utf-8")
    LOG.info("wrote %-28s %6d rows", path.name, len(df))


def write_rejects(reports: dict[str, SourceReport], target: Path) -> None:
    for name, r in reports.items():
        frame = r.rejects_frame()
        if frame is not None:
            write_csv(frame, target / f"_rejected_{name}.csv")


def publish_atomically(staging: Path, target: Path, run_id: str) -> None:
    """
    Replace `target` by `staging` only once staging is completely written.
    The old Silver is renamed (not deleted) first, so it can be restored if the swap fails.
    NOTE (Windows): the swap fails if another program holds a file of the old Silver open.
    """
    backup = target.parent / f".{target.name}.previous-{run_id}"
    had_previous = target.exists()
    if had_previous:
        target.rename(backup)
    try:
        staging.rename(target)
    except Exception:
        if had_previous:
            backup.rename(target)
        raise
    if had_previous:
        shutil.rmtree(backup, ignore_errors=True)


def build_lineage(run_id, paths, manifests, reports, gates, control_totals, data_profile,
                  dim, usage_agg, billing, max_reject_rate, mode, failed) -> dict:
    return {
        "run_id": run_id,
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "bronze_batches": {name: p.parent.name for name, p in paths.items()},
        "bronze_sha256": manifests,
        "stats": {  # legacy keys, kept for backward compatibility
            "crm_duplicates_removed": reports["crm"].duplicates_removed,
            "billing_duplicates_removed": reports["billing"].duplicates_removed,
            "api_duplicates_removed": reports["api"].duplicates_removed,
        },
        "sources": {n: r.summary() for n, r in reports.items()},
        "rows_written": {"dim_customer": len(dim), "fact_usage_aggregated": len(usage_agg),
                         "fact_billing": len(billing)},
        "rows_rejected": {n: r.rejected for n, r in reports.items()},
        "control_totals": control_totals,
        "data_profile": data_profile,
        "quality_gates": {"max_reject_rate": max_reject_rate, "on_failure": mode,
                          "passed": not failed, "results": [g.to_dict() for g in gates]},
        "published_with_gate_failures": bool(failed) and mode == "warn",
    }


# =========================================================================== #
# 6. ORCHESTRATION
# =========================================================================== #
def run(bronze_dir: Path, silver_dir: Path, quarantine_dir: Path, verify: bool,
        max_reject_rate: float, mode: str) -> int:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # --- locate & verify the latest Bronze batch of each source -------------
    paths = {name: find_latest_batch(bronze_dir, s["folder"], s["file"]) for name, s in SOURCES.items()}
    manifests: dict[str, str | None] = {}
    for name, p in paths.items():
        LOG.info("latest %-7s batch: %s", name, p.parent.name)
        manifests[name] = verify_against_manifest(p) if verify else None

    reports = {name: SourceReport(name) for name in SOURCES}

    # --- transform (in memory only) --------------------------------------------
    crm = transform_crm(read_csv_raw(paths["crm"]), reports["crm"])
    billing = transform_billing(read_csv_raw(paths["billing"]), reports["billing"])
    events, usage_agg = transform_usage(read_api_logs(paths["api"]), reports["api"])
    dim_customer = build_dim_customer(crm, billing, events)
    fact_billing = billing.drop(columns=["billing_customer_id"])
    data_profile = build_data_profile(dim_customer, billing)

    # --- quality gates: BEFORE anything is written to silver_cleansed/ -----------
    gates = evaluate_gates(reports, dim_customer, billing, usage_agg, max_reject_rate)
    failed = [g for g in gates if not g.passed]
    event_total = reports["api"].notes.pop("_event_rate_total")
    control_totals = {
        "api_events_raw": reports["api"].raw_rows,
        "api_events_valid": reports["api"].rows_out,
        "usage_calls_aggregated": int(usage_agg["total_calls"].sum()),
        "expected_charge_from_events": str(event_total),
        "expected_charge_aggregated": str(sum(usage_agg["expected_usage_charge"], Decimal("0"))),
    }
    lineage = build_lineage(run_id, paths, manifests, reports, gates, control_totals, data_profile,
                            dim_customer, usage_agg, fact_billing, max_reject_rate, mode, failed)

    if failed and mode == "fail":
        LOG.critical("QUALITY GATE FAILED (%d/%d) - NOTHING PUBLISHED. Previous Silver left untouched.",
                     len(failed), len(gates))
        diag = quarantine_dir / run_id
        diag.mkdir(parents=True, exist_ok=True)
        (diag / "_gate_report.json").write_text(json.dumps(lineage, indent=2, default=str), encoding="utf-8")
        write_rejects(reports, diag)
        LOG.critical("Diagnostics written to %s", diag)
        return EXIT_GATE_FAILED
    if failed:
        LOG.critical("QUALITY GATE FAILED (%d/%d) but --on-gate-failure=warn: PUBLISHING ANYWAY. "
                     "Downstream consumers must not trust this run.", len(failed), len(gates))

    # --- write to staging, then swap atomically ---------------------------------
    staging = silver_dir.parent / f".{silver_dir.name}.staging-{run_id}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        write_csv(dim_customer, staging / "dim_customer.csv")
        write_csv(usage_agg, staging / "fact_usage_aggregated.csv")
        write_csv(fact_billing, staging / "fact_billing.csv")
        write_rejects(reports, staging)
        (staging / "_silver_run.json").write_text(json.dumps(lineage, indent=2, default=str), encoding="utf-8")
        silver_dir.parent.mkdir(parents=True, exist_ok=True)
        publish_atomically(staging, silver_dir, run_id)
    finally:
        shutil.rmtree(staging, ignore_errors=True)   # no-op after a successful swap

    LOG.info("Silver transformation complete (run_id=%s).", run_id)
    return EXIT_OK


def main() -> None:
    parser = argparse.ArgumentParser(description="Silver layer: clean, standardize, dedupe, aggregate, gate.")
    parser.add_argument("--bronze-dir", type=Path, default=REPO_ROOT / "bronze_landing")
    parser.add_argument("--silver-dir", type=Path, default=REPO_ROOT / "silver_cleansed")
    parser.add_argument("--quarantine-dir", type=Path, default=REPO_ROOT / "silver_quarantine",
                        help="where diagnostics of a FAILED run are written (default: silver_quarantine/)")
    parser.add_argument("--max-reject-rate", type=float, default=DEFAULT_MAX_REJECT_RATE,
                        help="max share of rejected rows per source before the gate fails (default 0.01 = 1%%)")
    parser.add_argument("--on-gate-failure", choices=["fail", "warn"], default="fail",
                        help="fail = publish nothing, exit 3 (default) | warn = log CRITICAL and publish anyway")
    parser.add_argument("--skip-verify", action="store_true",
                        help="Skip the SHA-256 check of Bronze files against their manifest.")
    args = parser.parse_args()
    if not 0 <= args.max_reject_rate <= 1:
        parser.error("--max-reject-rate must be between 0 and 1")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    try:
        sys.exit(run(args.bronze_dir, args.silver_dir, args.quarantine_dir, verify=not args.skip_verify,
                     max_reject_rate=args.max_reject_rate, mode=args.on_gate_failure))
    except Exception as exc:  # fail loudly: a half-built Silver layer must not be consumed downstream
        LOG.error("Silver transformation FAILED: %s", exc)
        sys.exit(EXIT_ERROR)


if __name__ == "__main__":
    main()