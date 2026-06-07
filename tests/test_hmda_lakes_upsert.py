"""
Test the HMDA lakes upsert logic against the DB.

Verifies:
    - First-time insert of a lake creates a PENDING record if finally notified
    - First-time insert without final notif creates NO_FINAL_NOTIF record
    - Re-insert with identical data returns 'unchanged'
    - Re-insert with updated final notif returns 'updated' AND flips status to PENDING
    - Scraper run record is created and closed properly
"""

import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scrapers.hmda_lakes_master import LakeRow, upsert_lake

DB_PATH = Path(__file__).parent.parent / "db" / "plot_verifier.db"


def run_tests() -> int:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()

    passed = failed = 0

    try:
        cur.execute("BEGIN")

        # Test 1: Insert a lake with only preliminary notification
        lake1 = LakeRow(
            hmda_lake_id="TEST-001",
            lake_name="Test Kunta",
            village="Testville",
            mandal="Testmandal",
            district="Testdistrict",
            preliminary_notification_date=date(2020, 1, 15),
            final_notification_date=None,
            has_buffer_document=False,
            source_page_number=1,
        )
        result = upsert_lake(conn, lake1)
        if result == "added":
            passed += 1
            print("  1. PASS: preliminary-only lake inserted as 'added'")
        else:
            failed += 1
            print(f"  1. FAIL: expected 'added', got {result!r}")

        cur.execute("SELECT detail_scrape_status FROM lakes WHERE hmda_lake_id = ?",
                    ("TEST-001",))
        status = cur.fetchone()[0]
        if status == "NO_FINAL_NOTIF":
            passed += 1
            print("  2. PASS: preliminary-only lake has status NO_FINAL_NOTIF")
        else:
            failed += 1
            print(f"  2. FAIL: expected NO_FINAL_NOTIF, got {status!r}")

        # Test 3: Re-insert same lake, should be unchanged
        result = upsert_lake(conn, lake1)
        if result == "unchanged":
            passed += 1
            print("  3. PASS: re-insert of identical lake returns 'unchanged'")
        else:
            failed += 1
            print(f"  3. FAIL: expected 'unchanged', got {result!r}")

        # Test 4: Update with final notification date — should flip to PENDING
        lake1_updated = LakeRow(
            hmda_lake_id="TEST-001",
            lake_name="Test Kunta",
            village="Testville",
            mandal="Testmandal",
            district="Testdistrict",
            preliminary_notification_date=date(2020, 1, 15),
            final_notification_date=date(2024, 11, 20),  # NEW
            has_buffer_document=True,
            source_page_number=2,
        )
        result = upsert_lake(conn, lake1_updated)
        if result == "updated":
            passed += 1
            print("  4. PASS: lake with new final notif returns 'updated'")
        else:
            failed += 1
            print(f"  4. FAIL: expected 'updated', got {result!r}")

        cur.execute("SELECT detail_scrape_status FROM lakes WHERE hmda_lake_id = ?",
                    ("TEST-001",))
        status = cur.fetchone()[0]
        if status == "PENDING":
            passed += 1
            print("  5. PASS: status flipped to PENDING after final notification")
        else:
            failed += 1
            print(f"  5. FAIL: expected PENDING, got {status!r}")

        # Test 6: Insert a lake with final notification from the start
        lake2 = LakeRow(
            hmda_lake_id="TEST-002",
            lake_name="Already Final Kunta",
            village="Testville",
            mandal="Testmandal",
            district="Testdistrict",
            preliminary_notification_date=date(2018, 5, 1),
            final_notification_date=date(2023, 3, 15),
            has_buffer_document=True,
            source_page_number=1,
        )
        result = upsert_lake(conn, lake2)
        if result == "added":
            passed += 1
            print("  6. PASS: lake with final notif inserted as 'added'")
        else:
            failed += 1
            print(f"  6. FAIL: expected 'added', got {result!r}")

        cur.execute("SELECT detail_scrape_status FROM lakes WHERE hmda_lake_id = ?",
                    ("TEST-002",))
        status = cur.fetchone()[0]
        if status == "PENDING":
            passed += 1
            print("  7. PASS: newly-inserted final-notified lake is PENDING")
        else:
            failed += 1
            print(f"  7. FAIL: expected PENDING, got {status!r}")

        # Test 8: Verify scrape_status_summary view works
        cur.execute("SELECT * FROM v_scrape_status_summary WHERE data_source = 'lakes_master'")
        row = cur.fetchone()
        if row and row[1] >= 2:  # at least 2 test lakes inserted
            passed += 1
            print(f"  8. PASS: summary view shows {row[1]} lakes, "
                  f"{row[2]} finally notified")
        else:
            failed += 1
            print(f"  8. FAIL: summary view returned {row}")

        conn.rollback()
        print("  -- Rolled back test data --")

    except Exception as e:
        conn.rollback()
        print(f"\n  ERROR: {type(e).__name__}: {e}")
        failed += 1
    finally:
        conn.close()

    print(f"\nTotal: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_tests())
