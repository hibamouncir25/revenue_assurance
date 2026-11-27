#!/usr/bin/env python3
"""
create_database.py
==================
Create an EMPTY PostgreSQL database for the annual simulation. It never drops, truncates or
alters anything: if the database already exists it says so and exits successfully.

It uses the same PG* settings as gold_reconciliation.py (shell variables win over .env).

Usage
    python scripts/create_database.py --name revenue_assurance_annual_2026
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an empty PostgreSQL database (non-destructive).")
    parser.add_argument("--name", default="revenue_assurance_annual_2026")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,62}", args.name):
        parser.error("--name must be lowercase letters, digits and underscores (3 to 63 characters, starting with a letter)")

    import psycopg2
    from psycopg2 import sql

    conn = psycopg2.connect(
        host=os.getenv("PGHOST", "localhost"), port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGMAINTENANCE_DB", "postgres"), user=os.getenv("PGUSER", "postgres"),
        password=os.getenv("PGPASSWORD"), connect_timeout=int(os.getenv("PGCONNECT_TIMEOUT", "5")),
    )
    conn.autocommit = True  # CREATE DATABASE cannot run inside a transaction
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (args.name,))
            if cur.fetchone():
                print(f"Database '{args.name}' already exists. Nothing was changed.")
                return 0
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(args.name)))
            print(f"Database '{args.name}' created (empty).")
            return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
