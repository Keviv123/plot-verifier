"""
Bootstrap the plot verifier database from scratch.

Usage:
    python3 bootstrap.py                      # Build if missing, skip if exists
    python3 bootstrap.py --reset              # Drop and rebuild from scratch

This is a development convenience. In production you'd never drop the DB —
it contains your accumulated verification history. The --reset flag is
deliberately verbose to make accidents hard.
"""

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent / "db" / "plot_verifier.db"
SCHEMA_PATHS = [
    Path(__file__).parent / "db" / "schema.sql",
    Path(__file__).parent / "db" / "schema_v2_notifications.sql",
]
SEED_FLAGS_PATH = Path(__file__).parent / "db" / "seed_flags.py"
SEED_JURISDICTIONS_PATH = Path(__file__).parent / "db" / "seed_jurisdictions.py"


def apply_schema(db_path: Path, schema_paths: list[Path]) -> None:
    for schema_path in schema_paths:
        print(f"Applying schema from {schema_path.name}...")
        conn = sqlite3.connect(db_path)
        try:
            with open(schema_path) as f:
                conn.executescript(f.read())
            conn.commit()
        finally:
            conn.close()
    print("  Schemas applied.")


def run_seed(script_path: Path, db_path: Path) -> None:
    print(f"Running seed: {script_path.name}...")
    result = subprocess.run(
        [sys.executable, str(script_path), str(db_path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"  FAILED: {result.stderr}")
        sys.exit(1)
    # Indent the seed script's output for readability
    for line in result.stdout.splitlines():
        print(f"  {line}")


def verify_foundation(db_path: Path) -> bool:
    """Quick integrity checks after bootstrap."""
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()

        # Expected table counts
        expected = {
            # Foundation tables
            "plots": 0,
            "plot_observations": 0,
            "verifications": 0,
            "clients": 0,
            "followups": 0,
            "alerts": 0,
            "verification_flags": 0,
            "flags_catalog": 40,
            "jurisdiction_map": 40,
            "reference_geo": 0,
            # Notification tables (v2)
            "lakes": 0,
            "notification_sources": 0,
            "notified_surveys": 0,
            "scraper_runs": 0,
        }

        all_ok = True
        print("\nIntegrity check:")
        for table, min_count in expected.items():
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            actual = cur.fetchone()[0]
            status = "OK" if actual >= min_count else "FAIL"
            if status == "FAIL":
                all_ok = False
            print(f"  {table:25s} {actual:5d} rows  [{status}]")

        # Verify views exist and are queryable
        for view in ["v_latest_observations", "v_verifications_enriched",
                     "v_pending_followups", "v_active_notifications_for_survey",
                     "v_scrape_status_summary"]:
            try:
                cur.execute(f"SELECT COUNT(*) FROM {view}")
                cur.fetchone()
                print(f"  {view:25s} queryable  [OK]")
            except sqlite3.OperationalError as e:
                print(f"  {view:25s} ERROR: {e}  [FAIL]")
                all_ok = False

        return all_ok
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap plot verifier DB")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="DESTRUCTIVE: drop existing DB and rebuild. Type YES to confirm.",
    )
    args = parser.parse_args()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    if args.reset and DB_PATH.exists():
        print(f"!! About to delete {DB_PATH}")
        print("!! All verification history will be lost.")
        confirm = input("Type YES (uppercase) to confirm: ").strip()
        if confirm != "YES":
            print("Aborted.")
            sys.exit(0)
        DB_PATH.unlink()
        # Also remove WAL / SHM sidecars
        for suffix in ["-wal", "-shm"]:
            sidecar = DB_PATH.with_name(DB_PATH.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
        print("Removed existing database.")

    if not DB_PATH.exists():
        apply_schema(DB_PATH, SCHEMA_PATHS)
    else:
        print(f"Database exists at {DB_PATH}. Skipping schema (use --reset to rebuild).")

    run_seed(SEED_FLAGS_PATH, DB_PATH)
    run_seed(SEED_JURISDICTIONS_PATH, DB_PATH)

    if verify_foundation(DB_PATH):
        print("\nFoundation ready.")
    else:
        print("\nFoundation has issues. Review above.")
        sys.exit(1)


if __name__ == "__main__":
    main()
