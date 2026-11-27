#!/usr/bin/env python3
"""Immutable, checksum-verified, idempotent Bronze ingestion for annual simulation data.

Expected counts come from the simulation manifest (no hard-coded fixture totals), so the same
script ingests the 100-customer fixture and the 5,000-customer annual simulation. Existing Bronze
batches are never modified: new files land in new batch folders, identical files are skipped."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger("bronze_ingest_annual")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_batch_id() -> str:
    return utc_now().strftime("%Y%m%dT%H%M%S%fZ") + "_" + uuid.uuid4().hex[:6]


def sha256_of(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def init_registry(registry_path: Path) -> sqlite3.Connection:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(registry_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ingestion_registry (
            source_system TEXT NOT NULL,
            period TEXT NOT NULL,
            source_relative_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            landed_path TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            batch_id TEXT NOT NULL,
            ingested_at_utc TEXT NOT NULL,
            PRIMARY KEY (source_system, period, source_relative_path, sha256)
        )
    """)
    conn.commit()
    return conn


def preflight(source_root: Path, year: int) -> None:
    expected = [
        source_root / "crm_export.csv",
        source_root / "_simulation_manifest.json",
    ]
    for month in range(1, 13):
        period = f"{year}-{month:02d}"
        expected.extend([
            source_root / "months" / period / "api_usage_logs.json",
            source_root / "months" / period / "billing_system.csv",
        ])

    missing = [path for path in expected if not path.is_file()]
    empty = [path for path in expected if path.is_file() and path.stat().st_size == 0]
    if missing:
        raise FileNotFoundError("Missing annual files:\\n" + "\\n".join(map(str, missing)))
    if empty:
        raise ValueError("Empty annual files:\\n" + "\\n".join(map(str, empty)))

    with (source_root / "_simulation_manifest.json").open(encoding="utf-8") as fh:
        simulation_manifest = json.load(fh)
    manifest_year = simulation_manifest.get("year")
    if manifest_year is not None and int(manifest_year) != year:
        raise ValueError(f"Manifest year {manifest_year} != requested year {year}")


def csv_data_rows(path: Path) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return max(sum(1 for _ in csv.reader(fh)) - 1, 0)


def json_record_count(path: Path) -> int:
    """
    Count records in an API partition WITHOUT parsing it (a full month is hundreds of MB).
    Every record carries exactly one "event_id" key. The file must open as an object with a
    "records" array; full JSON parsing happens later, in Silver.
    """
    token = b'"event_id"'
    count, tail, head = 0, b"", b""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(8 * 1024 * 1024)
            if not chunk:
                break
            if not head:
                head = chunk[:512]
            data = tail + chunk
            count += data.count(token)
            tail = data[-(len(token) - 1):]
    if not head.lstrip().startswith(b"{") or b'"records"' not in head:
        raise ValueError(f"{path}: expected an object containing a records[] array")
    return count


def collect_counts(source_root: Path, year: int) -> dict:
    monthly = {}
    api_total = 0
    invoice_total = 0
    for month in range(1, 13):
        period = f"{year}-{month:02d}"
        folder = source_root / "months" / period
        events = json_record_count(folder / "api_usage_logs.json")
        invoices = csv_data_rows(folder / "billing_system.csv")
        monthly[period] = {"api_events": events, "invoices": invoices}
        api_total += events
        invoice_total += invoices

    return {
        "year": year,
        "crm_customers": csv_data_rows(source_root / "crm_export.csv"),
        "api_events": api_total,
        "invoices": invoice_total,
        "monthly": monthly,
    }


def verify_against_manifest(source_root: Path, counts: dict) -> None:
    """
    Compare what is on disk with what the generator promised (_simulation_manifest.json).
    Files are checked BEFORE anything is copied, so a wrong or partial simulation never reaches Bronze.
    """
    manifest = json.loads((source_root / "_simulation_manifest.json").read_text(encoding="utf-8"))
    expected = manifest.get("expected")
    if not expected:  # older fixture without an oracle: only structural sanity checks
        customers = counts["crm_customers"]
        if customers <= 0 or counts["api_events"] <= 0:
            raise ValueError("CRM or API data is empty")
        bad = {p: m["invoices"] for p, m in counts["monthly"].items() if m["invoices"] != customers}
        if bad:
            raise ValueError(f"Every month must hold one invoice per CRM customer ({customers}); found {bad}")
        LOG.warning("Manifest has no 'expected' block: only structural checks were applied.")
        return

    problems = []
    for key in ("crm_customers", "api_events", "invoices"):
        if counts[key] != expected[key]:
            problems.append(f"{key}: expected {expected[key]}, found {counts[key]}")
    for period, exp in expected["monthly"].items():
        got = counts["monthly"].get(period)
        if got is None:
            problems.append(f"{period}: partition missing")
            continue
        if got["api_events"] != exp["api_events"]:
            problems.append(f"{period} api_events: expected {exp['api_events']}, found {got['api_events']}")
        if got["invoices"] != exp["invoices"]:
            problems.append(f"{period} invoices: expected {exp['invoices']}, found {got['invoices']}")
    if problems:
        raise ValueError("Simulation files do not match their manifest:\n  " + "\n  ".join(problems))
    LOG.info("Manifest check passed: %d customers, %d invoices, %d API events",
             expected["crm_customers"], expected["invoices"], expected["api_events"])


def copy_verified(
    source: Path,
    destination_parent: Path,
    *,
    system: str,
    period: str,
    batch_id: str,
    relative_source: str,
    registry: sqlite3.Connection,
) -> dict:
    if not source.is_file():
        raise FileNotFoundError(f"Source file not found: {source}")
    if source.stat().st_size == 0:
        raise ValueError(f"Source file is empty: {source}")

    source_hash_before = sha256_of(source)
    existing = registry.execute("""
        SELECT *
        FROM ingestion_registry
        WHERE source_system = ?
          AND period = ?
          AND source_relative_path = ?
          AND sha256 = ?
    """, (system, period, relative_source, source_hash_before)).fetchone()

    # Exact source version already registered and landed intact: skip copying.
    if existing:
        existing_path = Path(existing["landed_path"])
        if existing_path.is_file() and sha256_of(existing_path) == source_hash_before:
            LOG.info("Skipped %-10s %-7s %s (already ingested)",
                     system, period, source.name)
            return {
                "source_system": system,
                "period": period,
                "file_name": source.name,
                "source_path": str(source.resolve()),
                "source_relative_path": relative_source,
                "landed_path": str(existing_path.resolve()),
                "size_bytes": existing["size_bytes"],
                "sha256_source": source_hash_before,
                "sha256_landed": source_hash_before,
                "checksum_verified": True,
                "batch_id": existing["batch_id"],
                "ingested_at_utc": existing["ingested_at_utc"],
                "already_ingested": True,
            }
        LOG.warning("Registry entry exists but landed file is missing/corrupt; re-ingesting %s",
                    source.name)

    # Copy to a unique immutable batch directory. Temporary file + atomic rename
    # prevents consumers from seeing a partially copied final data file.
    batch_dir = destination_parent / f"batch_{batch_id}"
    batch_dir.mkdir(parents=True, exist_ok=False)
    landed = batch_dir / source.name
    temporary = batch_dir / f".{source.name}.part"

    try:
        shutil.copyfile(source, temporary)
        source_hash_after = sha256_of(source)
        landed_hash = sha256_of(temporary)

        if source_hash_before != source_hash_after:
            raise IOError(f"Source changed during ingestion: {source}")
        if source_hash_after != landed_hash:
            raise IOError(f"SHA-256 mismatch: {source_hash_after} != {landed_hash}")

        temporary.replace(landed)
        ingested_at = utc_now().isoformat()
        entry = {
            "source_system": system,
            "period": period,
            "file_name": source.name,
            "source_path": str(source.resolve()),
            "source_relative_path": relative_source,
            "landed_path": str(landed.resolve()),
            "size_bytes": landed.stat().st_size,
            "sha256_source": source_hash_after,
            "sha256_landed": landed_hash,
            "checksum_verified": True,
            "batch_id": batch_id,
            "ingested_at_utc": ingested_at,
            "already_ingested": False,
        }

        manifest_path = batch_dir / "_manifest.json"
        manifest_tmp = batch_dir / "._manifest.json.part"
        manifest_tmp.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        manifest_tmp.replace(manifest_path)

        # Registry insertion is atomic at the database transaction level.
        with registry:
            registry.execute("""
                INSERT INTO ingestion_registry (
                    source_system, period, source_relative_path, file_name,
                    sha256, landed_path, size_bytes, batch_id, ingested_at_utc
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (
                    source_system, period, source_relative_path, sha256
                ) DO NOTHING
            """, (
                system, period, relative_source, source.name, landed_hash,
                str(landed.resolve()), entry["size_bytes"], batch_id, ingested_at,
            ))

        LOG.info("Landed %-10s %-7s %s (%s bytes; sha256=%s...)",
                 system, period, source.name, entry["size_bytes"], landed_hash[:12])
        return entry

    except Exception:
        # Preserve the failed batch for forensic inspection; never silently delete evidence.
        LOG.exception("Failed while landing %s; partial batch retained at %s",
                     source.name, batch_dir)
        raise


def run(source_root: Path, landing_root: Path, year: int) -> int:
    source_root = source_root.resolve()
    landing_root = landing_root.resolve()

    preflight(source_root, year)
    counts = collect_counts(source_root, year)

    verify_against_manifest(source_root, counts)

    annual = landing_root / "annual_simulation" / str(year)
    registry = init_registry(landing_root / "_ingestion_registry.sqlite3")
    entries = []

    try:
        crm_batch = utc_batch_id()
        entries.append(copy_verified(
            source_root / "crm_export.csv", annual / "crm",
            system="crm", period=str(year), batch_id=crm_batch,
            relative_source="crm_export.csv", registry=registry,
        ))

        for month in range(1, 13):
            period = f"{year}-{month:02d}"
            source_month = source_root / "months" / period

            entries.append(copy_verified(
                source_month / "api_usage_logs.json",
                annual / "api_gateway" / str(year) / f"{month:02d}",
                system="api_gateway", period=period, batch_id=utc_batch_id(),
                relative_source=f"months/{period}/api_usage_logs.json",
                registry=registry,
            ))
            entries.append(copy_verified(
                source_month / "billing_system.csv",
                annual / "billing" / str(year) / f"{month:02d}",
                system="billing", period=period, batch_id=utc_batch_id(),
                relative_source=f"months/{period}/billing_system.csv",
                registry=registry,
            ))

        run_id = utc_batch_id()
        files_landed = sum(not entry["already_ingested"] for entry in entries)
        files_skipped = sum(entry["already_ingested"] for entry in entries)

        summary = {
            "run_id": run_id,
            "ingested_at_utc": utc_now().isoformat(),
            "source_root": str(source_root),
            "landing_root": str(annual),
            "counts": counts,
            "files_processed": len(entries),
            "files_landed": files_landed,
            "files_skipped": files_skipped,
            "all_checksums_verified": all(entry["checksum_verified"] for entry in entries),
            "entries": entries,
        }

        summary_path = annual / f"_annual_ingestion_summary_{run_id}.json"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_tmp = summary_path.with_suffix(".json.part")
        summary_tmp.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        summary_tmp.replace(summary_path)

        LOG.info("Annual Bronze ingestion completed.")
        LOG.info("Files processed: %d", len(entries))
        LOG.info("Newly landed: %d | Already ingested: %d",
                 files_landed, files_skipped)
        LOG.info("CRM customers: %d | API events: %d | invoices: %d",
                 counts["crm_customers"], counts["api_events"], counts["invoices"])
        LOG.info("All checksums verified: %s", summary["all_checksums_verified"])
        LOG.info("Run summary: %s", summary_path)
        return 0
    finally:
        registry.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Immutable, checksum-verified, idempotent annual simulation Bronze ingestion"
    )
    parser.add_argument("--source-dir", type=Path,
                        default=Path("simulation_staging/sim_2026_annual"))
    parser.add_argument("--landing-dir", type=Path, default=Path("bronze_landing"))
    parser.add_argument("--year", type=int, default=2026)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )
    try:
        sys.exit(run(args.source_dir, args.landing_dir, args.year))
    except Exception as exc:
        LOG.exception("Annual Bronze ingestion failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()