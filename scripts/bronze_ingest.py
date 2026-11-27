#!/usr/bin/env python3
"""
bronze_ingest.py  --  Bronze Layer (Medallion Architecture)
===========================================================
Extract & Load ONLY. This script copies the raw source files into the
`bronze_landing/` directory EXACTLY as they are.

STRICT RULES (architecture constraint)
--------------------------------------
* ZERO transformation: no parsing, no cleaning, no dedup, no ID mapping,
  no encoding change, no type casting. Files are copied byte-for-byte.
  (We never even open them as CSV/JSON, so nothing can be altered by accident.)
* Raw data is immutable: each run lands in a NEW batch folder and never
  overwrites a previous one. If a Silver/Gold bug is found later, we can
  reprocess from any historical batch.
* Integrity is proven by SHA-256: source checksum == landed checksum.

Landing layout
--------------
bronze_landing/
  <source_system>/
    batch_<YYYYMMDDTHHMMSSZ>/
      <original_file_name>          <- byte-identical copy
      _manifest.json                <- ingestion METADATA only (not business data)

Usage
-----
    python bronze_ingest.py
    python bronze_ingest.py --source-dir raw_sources --landing-dir bronze_landing
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger("bronze_ingest")


@dataclass(frozen=True)
class SourceSpec:
    """Describes one source system and the raw file it exports."""
    system: str      # folder name inside bronze_landing/
    file_name: str   # file expected in the source directory


SOURCES: list[SourceSpec] = [
    SourceSpec(system="crm",         file_name="crm_export.csv"),
    SourceSpec(system="api_gateway", file_name="api_usage_logs.json"),
    SourceSpec(system="billing",     file_name="billing_system.csv"),
]


def sha256_of(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Stream the file in chunks so large exports never have to fit in memory."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ingest_source(spec: SourceSpec, source_dir: Path, landing_dir: Path, batch_id: str) -> dict:
    """
    Land one source file untouched and return its manifest entry.
    Raises on any problem: a partial/corrupt Bronze load must never go unnoticed.
    """
    src = source_dir / spec.file_name
    if not src.is_file():
        raise FileNotFoundError(f"[{spec.system}] source file not found: {src}")
    if src.stat().st_size == 0:
        # An empty export is almost certainly an upstream failure; do not land silently.
        raise ValueError(f"[{spec.system}] source file is empty: {src}")

    batch_dir = landing_dir / spec.system / f"batch_{batch_id}"
    batch_dir.mkdir(parents=True, exist_ok=False)   # exist_ok=False -> never overwrite a batch
    dest = batch_dir / spec.file_name

    # Byte-for-byte copy (copyfile = content only, no parsing, no re-encoding).
    shutil.copyfile(src, dest)

    # Integrity check: landed bytes must be identical to the source bytes.
    src_hash, dest_hash = sha256_of(src), sha256_of(dest)
    if src_hash != dest_hash:
        raise IOError(f"[{spec.system}] checksum mismatch after copy ({src_hash} != {dest_hash})")

    entry = {
        "source_system": spec.system,
        "file_name": spec.file_name,
        "source_path": str(src.resolve()),
        "landed_path": str(dest.resolve()),
        "size_bytes": dest.stat().st_size,
        "sha256": dest_hash,
        "batch_id": batch_id,
        "ingested_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    # Manifest = metadata ABOUT the file, stored next to it. The data file itself is untouched.
    (batch_dir / "_manifest.json").write_text(json.dumps(entry, indent=2), encoding="utf-8")

    LOG.info("[%s] landed %s (%d bytes, sha256=%s...)",
             spec.system, spec.file_name, entry["size_bytes"], dest_hash[:12])
    return entry


def run(source_dir: Path, landing_dir: Path) -> int:
    """Ingest all sources under one shared batch id. Returns a process exit code."""
    batch_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    landing_dir.mkdir(parents=True, exist_ok=True)
    LOG.info("Starting Bronze ingestion | batch=%s | source=%s | landing=%s",
             batch_id, source_dir, landing_dir)

    landed, failures = [], []
    for spec in SOURCES:
        try:
            landed.append(ingest_source(spec, source_dir, landing_dir, batch_id))
        except Exception as exc:  # keep going so one bad source doesn't hide the others
            LOG.error("[%s] ingestion FAILED: %s", spec.system, exc)
            failures.append(spec.system)

    if failures:
        LOG.error("Batch %s finished WITH FAILURES: %s", batch_id, ", ".join(failures))
        return 1

    LOG.info("Batch %s finished OK: %d/%d sources landed.", batch_id, len(landed), len(SOURCES))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Bronze ingestion: land raw files as-is.")
    parser.add_argument("--source-dir", type=Path, default=Path("raw_sources"))
    parser.add_argument("--landing-dir", type=Path, default=Path("bronze_landing"))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    sys.exit(run(args.source_dir, args.landing_dir))


if __name__ == "__main__":
    main()
