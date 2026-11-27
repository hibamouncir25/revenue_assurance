#!/usr/bin/env python3
"""FastAPI service for the Revenue Assurance PostgreSQL Gold warehouse.

Run from the repository root with:
    python -m uvicorn scripts.api:app --host 127.0.0.1 --port 8000

This service is intended for a local portfolio/demo environment. Do not expose it publicly
without authentication, authorization, TLS, and a secrets manager.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Generator, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass  # Environment variables can still be supplied directly by the shell/service.
SILVER_DIR = Path(os.getenv("RA_SILVER_DIR", str(ROOT / "silver_cleansed")))
TOLERANCE = Decimal(os.getenv("RA_TOLERANCE", "0.05"))
LOG = logging.getLogger("revenue_assurance_api")
SOURCE_META = {
    "crm": ("crm_export.csv", "CRM export", "Duplicate customer rows"),
    "billing": ("billing_system.csv", "Billing system", "Duplicate invoices"),
    "api": ("api_usage_logs.json", "API gateway", "Duplicate events"),
}


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Keep a bounded PostgreSQL connection pool for request handlers."""
    from psycopg2.pool import ThreadedConnectionPool

    application.state.pool = None
    try:
        application.state.pool = ThreadedConnectionPool(
            minconn=1,
            maxconn=int(os.getenv("PGPOOL_MAX", "10")),
            host=os.getenv("PGHOST", "localhost"),
            port=os.getenv("PGPORT", "5432"),
            dbname=os.getenv("PGDATABASE", "revenue_assurance"),
            user=os.getenv("PGUSER", "postgres"),
            password=os.getenv("PGPASSWORD"),
            connect_timeout=int(os.getenv("PGCONNECT_TIMEOUT", "5")),
            application_name="revenue_assurance_api",
        )
        LOG.info("PostgreSQL connection pool initialized")
    except Exception:
        LOG.exception("PostgreSQL unavailable during API startup; API will return 503 for data routes")
    try:
        yield
    finally:
        if application.state.pool is not None:
            application.state.pool.closeall()


app = FastAPI(
    title="Revenue Assurance API",
    version="2.0.0",
    description="Read reconciliation findings and persist investigation status in PostgreSQL Gold.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("RA_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
    allow_credentials=False,
    allow_methods=["GET", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class StatusUpdate(BaseModel):
    status: Literal["open", "investigating", "resolved"]
    note: str | None = Field(default=None, max_length=1000)
    actor: str = Field(default="dashboard_user", min_length=1, max_length=100)


def get_connection() -> Generator:
    pool = getattr(app.state, "pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="PostgreSQL connection pool is unavailable")
    try:
        connection = pool.getconn()
    except Exception as exc:
        LOG.exception("Unable to obtain PostgreSQL connection")
        raise HTTPException(status_code=503, detail="Warehouse is unavailable") from exc
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    finally:
        # Return pooled connections in a clean transaction state after read requests.
        try:
            connection.rollback()
        finally:
            pool.putconn(connection)


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _float(value) -> float:
    return float(value) if value is not None else 0.0


def _month_label(value: date) -> str:
    return value.strftime("%b %Y")


def _read_manifest() -> dict | None:
    path = SILVER_DIR / "_silver_run.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _finding_type(reason: str, in_crm: bool) -> str:
    if reason == "MISSING_BILL":
        return "unbilled_service"
    if reason == "UNDERBILLED":
        return "underbilling"
    if reason == "UNMATCHED_INVOICE" and not in_crm:
        return "orphan_invoice"
    return "overbilling" if reason in {"OVERBILLED", "UNMATCHED_INVOICE"} else "underbilling"


def _tier(classification: str) -> str:
    return {
        "VERIFIED_LEAKAGE": "verified",
        "ESTIMATED_EXPOSURE": "estimated",
        "DETECTED_ANOMALY": "anomaly",
    }.get(classification, "anomaly")


def _finding_text(reason: str, expected: float, billed: float, customer_status: str,
                  in_crm: bool, quantity: int, period: str) -> tuple[str, str, str, str]:
    gap = abs(expected - billed)
    usage = f"{quantity:,} API calls" if quantity else "API usage"
    if reason == "MISSING_BILL":
        title = "Usage recorded, no usage charge invoiced"
        explanation = f"{usage} in {period} generated an expected usage charge of {expected:,.2f}, but no usage charge was invoiced."
        cause = "The usage feed may not have reached the billing rating process, or the invoice run may have omitted the usage charge."
        action = "Check the rating and invoice-generation logs, then issue a supplementary invoice if the contract confirms the charge is due."
        if not in_crm or customer_status.strip().lower() != "active":
            explanation += f" The CRM account is not confirmed active ({customer_status}); treat the amount as an estimate until contract eligibility is confirmed."
        return title, explanation, cause, action
    if reason == "UNDERBILLED":
        title = "Invoiced below expected usage charges"
        explanation = f"Expected usage charges were {expected:,.2f}, while invoices contain {billed:,.2f}; the difference is {gap:,.2f}."
        cause = "The rating engine may have applied an incorrect rate, or one or more usage records may not have been invoiced."
        action = "Compare the applied rate card with the contracted rate and inspect the invoice line items before issuing an adjustment."
        return title, explanation, cause, action
    if reason == "UNMATCHED_INVOICE":
        title = "Invoice contains usage charges without matching usage"
        explanation = f"Billing contains {billed:,.2f} of usage charges in {period}, but Silver contains no expected usage charge for that customer-period."
        cause = "Usage events may be missing, or the invoice may be assigned to the wrong customer or commercial period."
        action = "Verify source completeness and invoice allocation before issuing a credit note."
        return title, explanation, cause, action
    title = "Invoiced above expected usage charges"
    explanation = f"Expected usage charges were {expected:,.2f}, while invoices contain {billed:,.2f}; the difference is {gap:,.2f}."
    cause = "The invoice may contain incorrectly rated usage or charges allocated to the wrong customer or billing period."
    action = "Inspect the invoice line items and rate-card application before issuing a credit."
    return title, explanation, cause, action


def _map_finding(row: dict, audits: list[dict]) -> dict:
    period_start = row["period_start"]
    if isinstance(period_start, str):
        period_start = date.fromisoformat(period_start[:10])
    expected = _float(row["expected_amount"])
    billed = _float(row["billed_amount"])
    discrepancy = _float(row["discrepancy_amount"])
    quantity = int(row["total_units"] or 0)
    status = str(row["customer_status"] or "UNKNOWN").lower()
    in_crm = bool(row["in_crm"])
    reason = row["discrepancy_reason"]
    finding_type = _finding_type(reason, in_crm)
    tier = _tier(row["defect_classification"])
    direction = "leakage" if discrepancy < 0 else ("overbilled" if in_crm else "unknown")
    period = _month_label(period_start)
    summary, explanation, likely_cause, next_step = _finding_text(
        reason, expected, billed, status, in_crm, quantity, period
    )
    detected_at = _iso(row["created_at"])
    invoice_ids = row["invoice_ids"] or []
    invoice_date = row["first_invoice_date"]
    invoice_date_text = _iso(invoice_date) if invoice_date else None
    rate = expected / quantity if quantity else 0.0

    history = [{"at": detected_at, "text": f"Detected by Gold reconciliation run {row['run_id']}"}]
    history.extend({
        "at": _iso(item["changed_at"]),
        "text": f"Status changed from {item['from_status'] or 'new'} to {item['to_status']} ({item['actor']})"
              + (f": {item['note']}" if item.get("note") else ""),
    } for item in audits)

    return {
        "id": f"RA-{row['reconciliation_id']}",
        "reconciliationId": int(row["reconciliation_id"]),
        "type": finding_type,
        "tier": tier,
        "direction": direction,
        "status": row["lifecycle_status"],
        "reasonCode": reason,
        "runId": row["run_id"],
        "customer": {
            "key": int(row["customer_key"]),
            "crmId": row["crm_customer_id"],
            "billingId": row["billing_customer_id"] or "",
            "name": row["customer_name"] or f"Customer {row['customer_key']}",
            "segment": row["plan"] or "Unknown plan",
            "city": row["country"] or "Unknown country",
        },
        "invoiceId": ", ".join(invoice_ids),
        "invoiceCount": int(row["invoice_count"] or 0),
        "invoiceDate": invoice_date_text,
        "period": period,
        "periodStart": period_start.isoformat(),
        "detectedAt": detected_at,
        "history": history,
        "exposure": round(abs(discrepancy), 2),
        "expectedAmount": expected,
        "billedAmount": billed,
        "plan": row["plan"] or "Unknown",
        "summary": summary,
        "explanation": explanation,
        "likelyCause": likely_cause,
        "nextStep": next_step,
        "compare": [
            {"label": "Customer ID", "crm": row["crm_customer_id"] or "No CRM record",
             "billing": row["billing_customer_id"] or "No billing mapping",
             "mismatch": not bool(row["crm_customer_id"] and row["billing_customer_id"])},
            {"label": "Account status", "crm": status.upper() if in_crm else "No CRM record",
             "billing": f"{int(row['invoice_count'] or 0)} invoice(s)" if invoice_ids else "No invoice for period",
             "mismatch": not in_crm or status != "active" or not invoice_ids},
            {"label": "Plan", "crm": row["plan"] or "Unknown", "billing": "Not provided on invoice export", "mismatch": False},
            {"label": "Expected usage charge", "crm": f"{expected:,.2f}", "billing": f"{billed:,.2f}",
             "mismatch": abs(discrepancy) > float(TOLERANCE)},
            {"label": "Invoice IDs", "crm": f"Billing period {period}",
             "billing": ", ".join(invoice_ids) if invoice_ids else "No invoice found",
             "mismatch": not bool(invoice_ids)},
            {"label": "Invoice issue date", "crm": "Compared by commercial billing period",
             "billing": invoice_date_text or "No invoice found", "mismatch": False},
        ],
        "usage": ({
            "metric": "API calls", "unit": "calls", "quantity": quantity,
            "rate": round(rate, 6), "expected": expected, "billedUsage": billed,
        } if quantity else None),
        "math": {"expectedLabel": "Expected usage charge", "expected": expected, "billed": billed},
    }


@app.get("/api/health")
def health(connection=Depends(get_connection)):
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            db_ok = cur.fetchone()[0] == 1
    except Exception as exc:
        LOG.exception("Health check database query failed")
        raise HTTPException(status_code=503, detail="Database readiness check failed") from exc
    manifest = _read_manifest()
    return {
        "ok": bool(db_ok and manifest),
        "database": "ready" if db_ok else "unavailable",
        "silver": "available" if manifest else "missing",
        "silver_run_id": manifest.get("run_id") if manifest else None,
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/findings")
def get_findings(
    limit: int = Query(default=500, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    connection=Depends(get_connection),
):
    sql = """
        SELECT r.reconciliation_id, r.run_id, r.customer_key, r.period_start,
               r.expected_amount, r.billed_amount, r.discrepancy_amount,
               r.discrepancy_reason, r.defect_classification, r.lifecycle_status,
               r.created_at, c.customer_name, c.crm_customer_id, c.billing_customer_id,
               c.country, c.plan, c.customer_status, c.in_crm,
               COALESCE(u.total_units, 0) AS total_units,
               inv.invoice_ids, inv.invoice_count, inv.first_invoice_date
          FROM fact_reconciliation r
          JOIN dim_customer c ON c.customer_key = r.customer_key
          LEFT JOIN fact_usage u
            ON u.customer_key = r.customer_key AND u.usage_period = r.period_start
          LEFT JOIN LATERAL (
              SELECT ARRAY_AGG(b.invoice_id ORDER BY b.invoice_date, b.invoice_id) AS invoice_ids,
                     COUNT(*)::INTEGER AS invoice_count,
                     MIN(b.invoice_date) AS first_invoice_date
                FROM fact_billing b
               WHERE b.customer_key = r.customer_key AND b.billing_period = r.period_start
          ) inv ON TRUE
         WHERE r.is_current = TRUE
           AND r.discrepancy_reason <> 'MATCHED'
           AND ABS(r.discrepancy_amount) > %s
         ORDER BY ABS(r.discrepancy_amount) DESC, r.period_start DESC
         LIMIT %s OFFSET %s
    """
    try:
        with connection.cursor() as cur:
            cur.execute(sql, (TOLERANCE, limit, offset))
            col_names = [d.name for d in cur.description]
            rows = [dict(zip(col_names, record)) for record in cur.fetchall()]
            ids = [int(row["reconciliation_id"]) for row in rows]
            audits_by_id: dict[int, list[dict]] = {rid: [] for rid in ids}
            if ids:
                cur.execute("""
                    SELECT reconciliation_id, changed_at, actor, from_status, to_status, note
                      FROM reconciliation_audit
                     WHERE reconciliation_id = ANY(%s)
                     ORDER BY audit_id
                """, (ids,))
                audit_cols = [d.name for d in cur.description]
                for record in cur.fetchall():
                    item = dict(zip(audit_cols, record))
                    audits_by_id[int(item["reconciliation_id"])].append(item)
        return {"findings": [_map_finding(row, audits_by_id[int(row["reconciliation_id"])]) for row in rows],
                "limit": limit, "offset": offset}
    except HTTPException:
        raise
    except Exception as exc:
        LOG.exception("Finding query failed")
        raise HTTPException(status_code=500, detail="Unable to read reconciliation findings") from exc


@app.patch("/api/findings/{reconciliation_id}/status")
def update_finding_status(reconciliation_id: int, payload: StatusUpdate,
                          connection=Depends(get_connection)):
    try:
        with connection:
            with connection.cursor() as cur:
                cur.execute("""
                    SELECT lifecycle_status
                      FROM fact_reconciliation
                     WHERE reconciliation_id = %s AND is_current = TRUE
                     FOR UPDATE
                """, (reconciliation_id,))
                record = cur.fetchone()
                if not record:
                    raise HTTPException(status_code=404, detail="Current finding not found")
                old_status = record[0]
                if old_status != payload.status:
                    cur.execute("""
                        UPDATE fact_reconciliation
                           SET lifecycle_status = %s, updated_at = CURRENT_TIMESTAMP
                         WHERE reconciliation_id = %s
                    """, (payload.status, reconciliation_id))
                    cur.execute("""
                        INSERT INTO reconciliation_audit
                            (reconciliation_id, actor, from_status, to_status, note)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (reconciliation_id, payload.actor, old_status, payload.status, payload.note))
        return {"reconciliation_id": reconciliation_id, "status": payload.status,
                "previous_status": old_status, "changed": old_status != payload.status}
    except HTTPException:
        raise
    except Exception as exc:
        LOG.exception("Finding status update failed")
        raise HTTPException(status_code=500, detail="Unable to update finding status") from exc


@app.get("/api/pipeline")
def get_pipeline(connection=Depends(get_connection)):
    manifest = _read_manifest()
    if not manifest:
        raise HTTPException(status_code=404, detail="No published Silver run manifest was found")

    sources = []
    for key, (filename, system, duplicate_label) in SOURCE_META.items():
        stats = manifest.get("sources", {}).get(key)
        if not stats:
            raise HTTPException(status_code=500, detail=f"Silver manifest is missing source '{key}'")
        raw = int(stats.get("raw_rows", 0))
        rejected = int(stats.get("rows_rejected", 0))
        duplicates = int(stats.get("duplicates_removed", 0))
        kept = int(stats.get("rows_out", 0))
        reasons = [[str(reason).capitalize(), int(count)] for reason, count in stats.get("rejects_by_reason", {}).items()]
        conflicts = int(stats.get("billing_conflicting_invoice_ids", 0) or
                        stats.get("api_event_id_reused_with_different_content", 0) or 0)
        extra = f" ({conflicts} conflicting source IDs)" if conflicts else ""
        sources.append({
            "key": key, "file": filename, "system": system,
            "raw": raw, "rejected": rejected, "duplicates": duplicates, "kept": kept,
            "reasons": reasons, "dupLabel": duplicate_label + extra,
            "gateFailed": (raw > 0 and rejected / raw > float(manifest.get("quality_gates", {}).get("max_reject_rate", 0.01))),
            "updatedAt": manifest.get("run_at_utc"),
        })

    gate_results = manifest.get("quality_gates", {}).get("results", [])
    gates = [{"name": str(g["gate"]).replace("_", " ").title(),
              "passed": bool(g["passed"]), "detail": g.get("detail", "")}
             for g in gate_results]
    gates_passed = sum(1 for gate in gates if gate["passed"])
    gates_total = len(gates)
    raw_total = sum(source["raw"] for source in sources)
    rejected_total = sum(source["rejected"] for source in sources)
    duplicate_total = sum(source["duplicates"] for source in sources)
    kept_total = sum(source["kept"] for source in sources)
    batch_id = next(iter(manifest.get("bronze_batches", {}).values()), "batch_unknown").replace("batch_", "")

    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT (SELECT COUNT(*) FROM dim_customer),
                       (SELECT COUNT(*) FROM fact_usage),
                       (SELECT COUNT(*) FROM fact_billing),
                       (SELECT COUNT(*) FROM fact_reconciliation WHERE is_current = TRUE),
                       (SELECT COUNT(DISTINCT customer_key) FROM fact_reconciliation WHERE is_current = TRUE),
                       (SELECT COUNT(DISTINCT customer_key) FROM fact_reconciliation
                         WHERE is_current = TRUE AND discrepancy_reason = 'MATCHED'),
                       (SELECT COALESCE(SUM(LEAST(expected_amount, billed_amount)), 0)
                          FROM fact_reconciliation
                         WHERE is_current = TRUE AND discrepancy_reason = 'MATCHED')
            """)
            counts = cur.fetchone()
            cur.execute("SELECT run_id, finished_at FROM gold_pipeline_runs ORDER BY finished_at DESC LIMIT 1")
            last_run = cur.fetchone()
            cur.execute("""
                SELECT period_start,
                       SUM(CASE WHEN discrepancy_amount < 0
                                      AND defect_classification = 'VERIFIED_LEAKAGE'
                                THEN -discrepancy_amount ELSE 0 END) AS leakage,
                       SUM(CASE WHEN discrepancy_amount < 0
                                      AND defect_classification = 'VERIFIED_LEAKAGE'
                                      AND lifecycle_status = 'resolved'
                                THEN -discrepancy_amount ELSE 0 END) AS resolved
                  FROM fact_reconciliation
                 WHERE is_current = TRUE
                 GROUP BY period_start ORDER BY period_start
            """)
            trend_rows = cur.fetchall()
    except Exception as exc:
        LOG.exception("Pipeline summary query failed")
        raise HTTPException(status_code=503, detail="Gold warehouse is not initialized or unavailable") from exc

    dim_count, usage_count, billing_count, recon_count, compared, matched, volume = counts
    latest_status = "healthy" if last_run else "stale"
    latest_at = _iso(last_run[1]) if last_run else manifest.get("run_at_utc")
    bronze_at = manifest.get("run_at_utc")
    silver_status = "healthy" if manifest.get("quality_gates", {}).get("passed") else "halted"
    gold_details = [
        {"label": "dim_customer", "value": f"{int(dim_count):,}"},
        {"label": "fact_usage", "value": f"{int(usage_count):,}"},
        {"label": "fact_billing", "value": f"{int(billing_count):,}"},
    ]
    stages = [
        {"id": "bronze", "step": 1, "name": "Bronze ingestion",
         "subtitle": "Immutable source batches with recorded checksums",
         "status": "healthy", "statusLabel": "Healthy", "updatedAt": bronze_at,
         "metric": {"value": f"{raw_total:,}", "label": "source rows landed"},
         "details": [{"label": "Source files", "value": "3 of 3"},
                     {"label": "SHA-256 manifests", "value": "Recorded"},
                     {"label": "Batch", "value": batch_id}],
         "footer": f"{raw_total:,} raw rows recorded in the published Silver manifest"},
        {"id": "silver", "step": 2, "name": "Silver cleansing",
         "subtitle": "Validated, deduplicated source records and quality gates",
         "status": silver_status, "statusLabel": "Healthy" if silver_status == "healthy" else "Halted",
         "updatedAt": bronze_at,
         "metric": {"value": f"{kept_total:,}", "label": "clean rows retained"},
         "details": [{"label": "Quality gates", "value": f"{gates_passed} of {gates_total} passed"},
                     {"label": "Silver run", "value": manifest.get("run_id", "unknown")}],
         "footer": f"{rejected_total:,} rejected and {duplicate_total:,} duplicate rows accounted for"},
        {"id": "gold", "step": 3, "name": "Gold star schema",
         "subtitle": "PostgreSQL dimensions and fact tables",
         "status": latest_status, "statusLabel": "Loaded" if last_run else "Not loaded",
         "updatedAt": latest_at,
         "metric": {"value": f"{int(dim_count):,}", "label": "customer dimension rows"},
         "details": gold_details,
         "footer": f"{int(billing_count):,} invoices and {int(usage_count):,} usage-period rows loaded"},
        {"id": "recon", "step": 4, "name": "Reconciliation findings",
         "subtitle": "Expected usage charges versus invoiced usage charges by commercial period",
         "status": latest_status, "statusLabel": "Loaded" if last_run else "Not loaded",
         "updatedAt": latest_at, "metric": {"value": f"{int(recon_count):,}", "label": "current customer-period comparisons"},
         "details": [], "footer": "Discrepancies and matched periods persisted in Gold"},
    ]
    alert = None
    if silver_status == "halted":
        alert = {"title": "Silver quality gates failed",
                 "body": "The latest Silver manifest indicates a failed quality gate. Gold must not be loaded from this run."}
    elif not last_run:
        alert = {"title": "Gold has not been loaded",
                 "body": "Run the Gold reconciliation script after confirming the latest Silver run passed its quality gates."}

    trend = [{"month": period.strftime("%b %Y"), "leakage": _float(leakage), "resolved": _float(resolved)}
             for period, leakage, resolved in trend_rows]
    return {
        "scenario": "live", "maxRejectRate": float(manifest.get("quality_gates", {}).get("max_reject_rate", 0.01)),
        "sources": sources, "gates": gates, "stages": stages,
        "batchId": batch_id, "runId": manifest.get("run_id"),
        "totals": {"rawRows": raw_total, "rejected": rejected_total,
                   "duplicates": duplicate_total, "kept": kept_total},
        "qualityScore": (kept_total / raw_total * 100) if raw_total else 0,
        "gatesPassed": gates_passed, "gatesTotal": gates_total, "alert": alert,
        "gold": {"dimCustomer": int(dim_count), "factUsage": int(usage_count),
                 "factBilling": int(billing_count), "factReconciliation": int(recon_count),
                 "accountsCompared": int(compared), "accountsMatched": int(matched),
                 "reconciledVolume": _float(volume), "runId": last_run[0] if last_run else None,
                 "updatedAt": latest_at},
        "trend": trend,
    }
