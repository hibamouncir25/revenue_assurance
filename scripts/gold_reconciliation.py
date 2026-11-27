#!/usr/bin/env python3
"""Load the validated Silver snapshot into PostgreSQL Gold and reconcile usage vs billing.

This implementation intentionally performs a transactional FULL SNAPSHOT replacement of
fact_usage and fact_billing. That makes the current Silver snapshot authoritative and removes
records that were deleted/corrected upstream. Dimension and reconciliation identities remain
stable. It is not an incremental CDC loader.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

LOG = logging.getLogger("gold_reconciliation")
ROOT = Path(__file__).resolve().parents[1]
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass  # Environment variables can still be supplied directly by the shell/service.
SILVER = ROOT / "silver_cleansed"
DDL = ROOT / "sql" / "02_Gold_Layer_Schema.sql"
TOLERANCE = Decimal(os.getenv("RA_TOLERANCE", "0.05"))
ZERO = Decimal("0.000000")

CUSTOMER_COLUMNS = {
    "customer_key", "crm_customer_id", "billing_customer_id", "api_key",
    "customer_name", "country", "plan", "status", "in_crm", "in_billing", "in_usage",
}
USAGE_COLUMNS = {
    "customer_key", "usage_month", "total_calls", "expected_usage_charge",
}
BILLING_COLUMNS = {
    "invoice_id", "customer_key", "billing_month", "invoice_date",
    "subscription_fee", "usage_charge_invoiced",
}


def get_db_connection():
    """Use PG* environment variables; never embed credentials in source code."""
    import psycopg2
    return psycopg2.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "revenue_assurance"),
        user=os.getenv("PGUSER", "postgres"),
        password=os.getenv("PGPASSWORD"),
        connect_timeout=int(os.getenv("PGCONNECT_TIMEOUT", "5")),
        application_name="revenue_assurance_gold",
    )


def _missing(value: Any) -> bool:
    return value is None or pd.isna(value) or str(value).strip() == ""


def _nullable_text(value: Any) -> str | None:
    return None if _missing(value) else str(value).strip()


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if _missing(value):
        return False
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _decimal(value: Any, field: str) -> Decimal:
    if _missing(value):
        raise ValueError(f"{field} is missing")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} is not a valid decimal: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"{field} must be finite")
    return number


def _customer_key(value: Any, field: str = "customer_key") -> int:
    if _missing(value):
        raise ValueError(f"{field} is missing")
    try:
        number = Decimal(str(value).strip())
        if number != number.to_integral_value():
            raise ValueError
        return int(number)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be an integer source key: {value!r}") from exc


def _month_start(value: Any, field: str) -> date:
    if _missing(value):
        raise ValueError(f"{field} is missing")
    raw = str(value).strip()
    try:
        if len(raw) == 7:
            return date.fromisoformat(f"{raw}-01")
        parsed = date.fromisoformat(raw[:10])
        return parsed.replace(day=1)
    except ValueError as exc:
        raise ValueError(f"{field} must be YYYY-MM or an ISO date: {value!r}") from exc


def _iso_date(value: Any, field: str) -> date:
    if _missing(value):
        raise ValueError(f"{field} is missing")
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date: {value!r}") from exc


def _require_columns(df: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"{label} is missing required Silver columns: {missing}. Found: {list(df.columns)}")


def read_silver_snapshot(silver_dir: Path = SILVER) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    manifest_path = silver_dir / "_silver_run.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Silver run manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("quality_gates", {}).get("passed") is not True:
        raise RuntimeError("Latest Silver run did not pass its quality gates; Gold load refused.")

    paths = {
        "customers": silver_dir / "dim_customer.csv",
        "usage": silver_dir / "fact_usage_aggregated.csv",
        "billing": silver_dir / "fact_billing.csv",
    }
    absent = [str(p) for p in paths.values() if not p.is_file()]
    if absent:
        raise FileNotFoundError(f"Silver snapshot is incomplete; missing files: {absent}")

    customers = pd.read_csv(paths["customers"], dtype={"customer_key": "string"})
    usage = pd.read_csv(paths["usage"], dtype={"customer_key": "string"})
    billing = pd.read_csv(paths["billing"], dtype={"customer_key": "string", "invoice_id": "string"})
    _require_columns(customers, CUSTOMER_COLUMNS, "dim_customer.csv")
    _require_columns(usage, USAGE_COLUMNS, "fact_usage_aggregated.csv")
    _require_columns(billing, BILLING_COLUMNS, "fact_billing.csv")

    expected_counts = manifest.get("rows_written", {})
    checks = {
        "dim_customer": len(customers),
        "fact_usage_aggregated": len(usage),
        "fact_billing": len(billing),
    }
    for name, actual in checks.items():
        expected = expected_counts.get(name)
        if expected is not None and int(expected) != actual:
            raise RuntimeError(f"Silver snapshot count mismatch for {name}: manifest={expected}, file={actual}")
    return manifest, customers, usage, billing


def prepare_customers(df: pd.DataFrame) -> list[tuple]:
    rows: list[tuple] = []
    keys: set[int] = set()
    for record in df.to_dict(orient="records"):
        key = _customer_key(record["customer_key"])
        if key in keys:
            raise ValueError(f"Duplicate customer_key in Silver dimension: {key}")
        keys.add(key)
        in_crm = _bool(record["in_crm"])
        status = _nullable_text(record["status"])
        status = status.upper() if in_crm and status else ("NO_CRM_RECORD" if not in_crm else "UNKNOWN")
        rows.append((
            key,
            _nullable_text(record["crm_customer_id"]),
            _nullable_text(record["billing_customer_id"]),
            _nullable_text(record["api_key"]),
            _nullable_text(record["customer_name"]) or f"Customer {key}",
            _nullable_text(record["country"]),
            _nullable_text(record["plan"]),
            status,
            in_crm,
            _bool(record["in_billing"]),
            _bool(record["in_usage"]),
        ))
    return rows


def prepare_usage(df: pd.DataFrame, valid_customer_keys: set[int]) -> list[tuple]:
    rows: list[tuple] = []
    seen: set[tuple[int, date]] = set()
    for record in df.to_dict(orient="records"):
        key = _customer_key(record["customer_key"])
        if key not in valid_customer_keys:
            raise ValueError(f"Usage row references customer_key {key}, absent from Silver dim_customer")
        period = _month_start(record["usage_month"], "usage_month")
        grain = (key, period)
        if grain in seen:
            raise ValueError(f"Duplicate usage grain in Silver: customer={key}, period={period}")
        seen.add(grain)
        units = _customer_key(record["total_calls"], "total_calls")
        if units < 0:
            raise ValueError(f"total_calls cannot be negative for customer={key}, period={period}")
        amount = _decimal(record["expected_usage_charge"], "expected_usage_charge")
        rows.append((key, period, units, amount))
    return rows


def prepare_billing(df: pd.DataFrame, valid_customer_keys: set[int]) -> list[tuple]:
    rows: list[tuple] = []
    seen_invoices: set[str] = set()
    for record in df.to_dict(orient="records"):
        invoice_id = _nullable_text(record["invoice_id"])
        if not invoice_id:
            raise ValueError("Billing row has a missing invoice_id")
        if invoice_id in seen_invoices:
            raise ValueError(f"Duplicate invoice_id in Silver: {invoice_id}")
        seen_invoices.add(invoice_id)
        key = _customer_key(record["customer_key"])
        if key not in valid_customer_keys:
            raise ValueError(f"Invoice {invoice_id} references customer_key {key}, absent from Silver dim_customer")
        period = _month_start(record["billing_month"], "billing_month")
        issued = _iso_date(record["invoice_date"], "invoice_date")
        subscription_fee = _decimal(record["subscription_fee"], "subscription_fee")
        usage_charge = _decimal(record["usage_charge_invoiced"], "usage_charge_invoiced")
        # IMPORTANT: expected_usage_charge in Silver is usage-only. Reconcile it against
        # usage_charge_invoiced, NOT subscription_fee + usage_charge_invoiced.
        rows.append((invoice_id, key, period, issued, subscription_fee, usage_charge))
    return rows


def _execute_values(cur, sql: str, rows: list[tuple]) -> None:
    if rows:
        from psycopg2.extras import execute_values
        execute_values(cur, sql, rows, page_size=1000)


def run_gold_reconciliation(*, init_db: bool = False, confirm_destructive: bool = False,
                             silver_dir: Path = SILVER) -> dict:
    if init_db and not confirm_destructive:
        raise RuntimeError("--init-db drops existing Gold tables. Add --confirm-destructive after taking a database backup.")

    manifest, customers_df, usage_df, billing_df = read_silver_snapshot(silver_dir)
    customer_rows = prepare_customers(customers_df)
    customer_keys = {row[0] for row in customer_rows}
    usage_rows = prepare_usage(usage_df, customer_keys)
    billing_rows = prepare_billing(billing_df, customer_keys)

    run_id = f"gold_{pd.Timestamp.now(tz='UTC').strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}"
    expected_total = sum((row[3] for row in usage_rows), ZERO)
    billed_usage_total = sum((row[5] for row in billing_rows), ZERO)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # Prevent two Gold snapshots from running concurrently against the same schema.
            cur.execute("SELECT pg_advisory_xact_lock(781204, 1)")
            if init_db:
                LOG.warning("Dropping and recreating Gold tables because --init-db was supplied.")
                cur.execute(DDL.read_text(encoding="utf-8"))

            # Stable business-key dimension upsert. API keys are nullable and are NOT join keys.
            _execute_values(cur, """
                INSERT INTO dim_customer (
                    customer_key, crm_customer_id, billing_customer_id, api_key,
                    customer_name, country, plan, customer_status,
                    in_crm, in_billing, in_usage
                ) VALUES %s
                ON CONFLICT (customer_key) DO UPDATE SET
                    crm_customer_id = EXCLUDED.crm_customer_id,
                    billing_customer_id = EXCLUDED.billing_customer_id,
                    api_key = EXCLUDED.api_key,
                    customer_name = EXCLUDED.customer_name,
                    country = EXCLUDED.country,
                    plan = EXCLUDED.plan,
                    customer_status = EXCLUDED.customer_status,
                    in_crm = EXCLUDED.in_crm,
                    in_billing = EXCLUDED.in_billing,
                    in_usage = EXCLUDED.in_usage,
                    updated_at = CURRENT_TIMESTAMP
            """, customer_rows)

            # The incoming Silver outputs are complete validated snapshots. Replace both facts
            # inside this single transaction so removed/corrected invoices cannot remain stale.
            cur.execute("DELETE FROM fact_usage")
            cur.execute("DELETE FROM fact_billing")
            _execute_values(cur, """
                INSERT INTO fact_usage (customer_key, usage_period, total_units, expected_amount)
                VALUES %s
            """, usage_rows)
            _execute_values(cur, """
                INSERT INTO fact_billing (
                    invoice_id, customer_key, billing_period, invoice_date,
                    subscription_fee, usage_charge_invoiced
                ) VALUES %s
            """, billing_rows)

            # Mark old periods absent from BOTH current fact snapshots as no longer current.
            cur.execute("""
                UPDATE fact_reconciliation r
                   SET is_current = FALSE, updated_at = CURRENT_TIMESTAMP
                 WHERE r.is_current = TRUE
                   AND NOT EXISTS (
                       SELECT 1 FROM fact_usage u
                        WHERE u.customer_key = r.customer_key AND u.usage_period = r.period_start
                   )
                   AND NOT EXISTS (
                       SELECT 1 FROM fact_billing b
                        WHERE b.customer_key = r.customer_key AND b.billing_period = r.period_start
                   )
            """)

            # Aggregate multiple invoices by customer + COMMERCIAL billing period. We reconcile
            # API usage charges only because Silver's expected_amount is usage-only.
            reconcile_sql = """
                WITH usage_by_period AS (
                    SELECT customer_key, usage_period AS period_start,
                           SUM(total_units)::BIGINT AS total_units,
                           SUM(expected_amount)::NUMERIC(18,6) AS expected_amount
                      FROM fact_usage
                     GROUP BY customer_key, usage_period
                ),
                billing_by_period AS (
                    SELECT customer_key, billing_period AS period_start,
                           SUM(usage_charge_invoiced)::NUMERIC(18,6) AS billed_amount,
                           COUNT(*)::INTEGER AS invoice_count
                      FROM fact_billing
                     GROUP BY customer_key, billing_period
                ),
                aligned AS (
                    SELECT COALESCE(u.customer_key, b.customer_key) AS customer_key,
                           COALESCE(u.period_start, b.period_start) AS period_start,
                           COALESCE(u.total_units, 0)::BIGINT AS total_units,
                           COALESCE(u.expected_amount, 0)::NUMERIC(18,6) AS expected_amount,
                           COALESCE(b.billed_amount, 0)::NUMERIC(18,6) AS billed_amount,
                           COALESCE(b.invoice_count, 0)::INTEGER AS invoice_count
                      FROM usage_by_period u
                      FULL OUTER JOIN billing_by_period b
                        ON b.customer_key = u.customer_key AND b.period_start = u.period_start
                ),
                classified AS (
                    SELECT a.*,
                           (a.billed_amount - a.expected_amount)::NUMERIC(18,6) AS discrepancy_amount,
                           CASE
                             WHEN ABS(a.billed_amount - a.expected_amount) <= %s THEN 'MATCHED'
                             WHEN a.expected_amount > %s AND a.billed_amount <= %s THEN 'MISSING_BILL'
                             WHEN a.expected_amount > a.billed_amount THEN 'UNDERBILLED'
                             WHEN a.billed_amount > %s AND a.expected_amount <= %s THEN 'UNMATCHED_INVOICE'
                             ELSE 'OVERBILLED'
                           END AS discrepancy_reason
                      FROM aligned a
                ),
                existing AS (
                    SELECT r.reconciliation_id, r.customer_key, r.period_start,
                           r.lifecycle_status, r.discrepancy_reason,
                           r.discrepancy_amount, r.is_current
                      FROM fact_reconciliation r
                      JOIN classified x
                        ON x.customer_key = r.customer_key AND x.period_start = r.period_start
                ),
                upserted AS (
                    INSERT INTO fact_reconciliation (
                        run_id, customer_key, period_start, expected_amount, billed_amount,
                        discrepancy_amount, discrepancy_reason, defect_classification,
                        lifecycle_status, is_current
                    )
                    SELECT %s, x.customer_key, x.period_start, x.expected_amount, x.billed_amount,
                           x.discrepancy_amount, x.discrepancy_reason,
                           CASE
                             WHEN x.discrepancy_reason = 'MATCHED' THEN 'NO_DEFECT'
                             WHEN x.discrepancy_amount < 0 AND c.in_crm = TRUE
                                  AND c.customer_status = 'ACTIVE' AND c.in_billing = TRUE
                                  AND c.billing_customer_id IS NOT NULL
                                  THEN 'VERIFIED_LEAKAGE'
                             WHEN x.discrepancy_amount < 0 THEN 'ESTIMATED_EXPOSURE'
                             ELSE 'DETECTED_ANOMALY'
                           END,
                           'open', TRUE
                      FROM classified x
                      JOIN dim_customer c ON c.customer_key = x.customer_key
                    ON CONFLICT (customer_key, period_start) DO UPDATE SET
                        run_id = EXCLUDED.run_id,
                        expected_amount = EXCLUDED.expected_amount,
                        billed_amount = EXCLUDED.billed_amount,
                        discrepancy_amount = EXCLUDED.discrepancy_amount,
                        discrepancy_reason = EXCLUDED.discrepancy_reason,
                        defect_classification = EXCLUDED.defect_classification,
                        lifecycle_status = CASE
                            WHEN EXCLUDED.discrepancy_reason = 'MATCHED'
                                THEN fact_reconciliation.lifecycle_status
                            WHEN fact_reconciliation.is_current = FALSE THEN 'open'
                            WHEN fact_reconciliation.discrepancy_reason = 'MATCHED' THEN 'open'
                            WHEN fact_reconciliation.lifecycle_status = 'resolved'
                                 AND (
                                     fact_reconciliation.discrepancy_reason IS DISTINCT FROM EXCLUDED.discrepancy_reason
                                     OR ABS(fact_reconciliation.discrepancy_amount - EXCLUDED.discrepancy_amount) > %s
                                 ) THEN 'open'
                            ELSE fact_reconciliation.lifecycle_status
                        END,
                        is_current = TRUE,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING reconciliation_id, customer_key, period_start, lifecycle_status
                ),
                audit_reopened AS (
                    INSERT INTO reconciliation_audit (
                        reconciliation_id, actor, from_status, to_status, note
                    )
                    SELECT e.reconciliation_id, 'gold_pipeline', e.lifecycle_status, 'open',
                           CASE
                             WHEN e.is_current = FALSE THEN 'Automatically reopened: finding returned in the current Gold snapshot.'
                             WHEN e.discrepancy_reason = 'MATCHED' THEN 'Automatically reopened: the customer-period is discrepant again.'
                             ELSE 'Automatically reopened: discrepancy reason or amount changed beyond tolerance in a new Gold run.'
                           END
                      FROM existing e
                      JOIN upserted u
                        ON u.customer_key = e.customer_key AND u.period_start = e.period_start
                     WHERE e.lifecycle_status = 'resolved'
                       AND u.lifecycle_status = 'open'
                    RETURNING audit_id
                )
                SELECT COUNT(*) FROM upserted
            """
            cur.execute(reconcile_sql, (TOLERANCE, TOLERANCE, TOLERANCE, TOLERANCE,
                                        TOLERANCE, run_id, TOLERANCE))

            cur.execute("SELECT COUNT(*) FROM dim_customer")
            dim_count = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM fact_usage")
            usage_count = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM fact_billing")
            billing_count = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM fact_reconciliation WHERE is_current = TRUE")
            reconciliation_count = int(cur.fetchone()[0])
            # Compute the two control totals independently (never join the fact tables here).
            cur.execute("SELECT COALESCE(SUM(expected_amount), 0) FROM fact_usage")
            db_expected = Decimal(str(cur.fetchone()[0]))
            cur.execute("SELECT COALESCE(SUM(usage_charge_invoiced), 0) FROM fact_billing")
            db_billed = Decimal(str(cur.fetchone()[0]))

            if (dim_count < len(customer_rows) or usage_count != len(usage_rows) or billing_count != len(billing_rows)):
                raise RuntimeError(
                    "Gold row-count control failed: "
                    f"dim={dim_count}/{len(customer_rows)}, usage={usage_count}/{len(usage_rows)}, "
                    f"billing={billing_count}/{len(billing_rows)}"
                )
            if abs(db_expected - expected_total) > Decimal("0.000001"):
                raise RuntimeError(f"Expected usage control-total mismatch: source={expected_total}, Gold={db_expected}")
            if abs(db_billed - billed_usage_total) > Decimal("0.000001"):
                raise RuntimeError(f"Invoiced usage control-total mismatch: source={billed_usage_total}, Gold={db_billed}")

            cur.execute("""
                INSERT INTO gold_pipeline_runs (
                    run_id, silver_run_id, customer_rows, usage_rows, invoice_rows,
                    reconciliation_rows, expected_usage_total, invoiced_usage_total
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (run_id, str(manifest["run_id"]), len(customer_rows), len(usage_rows),
                  len(billing_rows), reconciliation_count, expected_total, billed_usage_total))

        conn.commit()
        result = {
            "run_id": run_id,
            "silver_run_id": str(manifest["run_id"]),
            "customers": len(customer_rows),
            "usage_rows": len(usage_rows),
            "invoices": len(billing_rows),
            "current_reconciliation_rows": reconciliation_count,
            "expected_usage_total": str(expected_total),
            "invoiced_usage_total": str(billed_usage_total),
        }
        LOG.info("Gold snapshot committed: %s", result)
        return result
    except Exception:
        conn.rollback()
        LOG.exception("Gold load failed; transaction rolled back")
        raise
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Load Silver snapshots into the PostgreSQL Gold warehouse.")
    parser.add_argument("--init-db", action="store_true", help="Drop and recreate Gold tables before loading.")
    parser.add_argument("--confirm-destructive", action="store_true", help="Required with --init-db; confirms that a backup exists.")
    parser.add_argument("--silver-dir", type=Path, default=SILVER)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    try:
        run_gold_reconciliation(init_db=args.init_db, confirm_destructive=args.confirm_destructive,
                                silver_dir=args.silver_dir)
        return 0
    except Exception as exc:
        LOG.error("Gold pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
