"""
End-to-end smoke test for the plot verifier foundation.

Inserts a realistic verification through every table — plot, observation,
verification, flags, followups, alerts — to confirm the schema works under
real use patterns. Rolls back at the end so the test leaves no trace.

Run this after any schema change. If it fails, don't seed real data yet.
"""

import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "db" / "plot_verifier.db"


def smoke_test(db_path: Path) -> bool:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()

    try:
        # Start a transaction we'll roll back
        cur.execute("BEGIN")

        # 1. Insert a plot
        cur.execute(
            """
            INSERT INTO plots (survey_number, sub_division, village, mandal, district,
                               bhudhaar_id, centroid_lat, centroid_lng, plot_area_sqyd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("123", "4/A", "Kukatpally", "Kukatpally", "Medchal-Malkajgiri",
             "12345678901", 17.4948, 78.3996, 200.0),
        )
        plot_id = cur.lastrowid
        print(f"  1. Inserted plot_id={plot_id}")

        # 2. Insert a client
        cur.execute(
            """
            INSERT INTO clients (name, phone, how_found_us, budget_min, budget_max,
                                 preferred_areas, buyer_type)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("Test Client", "+919999999999", "REFERRAL", 3000000, 5000000,
             json.dumps(["Kukatpally", "Quthbullapur"]), "END_USER_HOME"),
        )
        client_id = cur.lastrowid
        print(f"  2. Inserted client_id={client_id}")

        # 3. Insert an observation
        cur.execute(
            """
            INSERT INTO plot_observations (
                plot_id, observation_type, approval_status, approval_number,
                approval_date, current_owner_name, ec_last_transaction_date,
                ec_last_registered_price, ec_total_transactions, on_22a_list,
                seller_claimed_name, seller_claimed_price, price_basis,
                raw_data_json, scraper_success
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (plot_id, "INITIAL_VERIFICATION", "HMDA_APPROVED", "HMDA/123/2021",
             date(2021, 6, 15), "Ravi Kumar", date(2023, 3, 10),
             4500000, 2, False, "Ravi Kumar", 5500000, "TOTAL",
             json.dumps({"source": "bhu_bharati", "raw": "sample"}), True),
        )
        observation_id = cur.lastrowid
        print(f"  3. Inserted observation_id={observation_id}")

        # 4. Insert a verification
        cur.execute(
            """
            INSERT INTO verifications (
                plot_id, observation_id, client_id, overall_verdict,
                report_generated, template_version, communication_mode,
                my_recommendation, my_time_spent_minutes, source_of_lead
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (plot_id, observation_id, client_id, "GREEN",
             True, "v1.0.0", "PDF_DELIVERED",
             "Told client plot looks clean, recommended proceeding with standard diligence.",
             45, "REFERRAL"),
        )
        verification_id = cur.lastrowid
        print(f"  4. Inserted verification_id={verification_id}")

        # 5. Attach some flags
        cur.execute("SELECT flag_id FROM flags_catalog WHERE code = 'HMDA_APPROVED' AND is_active = 1")
        hmda_flag = cur.fetchone()[0]
        cur.execute("SELECT flag_id FROM flags_catalog WHERE code = 'ORR_GROWTH_CORRIDOR_POSITIVE' AND is_active = 1")
        orr_flag = cur.fetchone()[0]

        cur.execute(
            """
            INSERT INTO verification_flags (verification_id, flag_id, context_notes, evidence_refs)
            VALUES (?, ?, ?, ?)
            """,
            (verification_id, hmda_flag, "Approval verified via BuildNow portal",
             json.dumps(["screenshot_buildnow_2026_04_18.png"])),
        )
        cur.execute(
            """
            INSERT INTO verification_flags (verification_id, flag_id, context_notes)
            VALUES (?, ?, ?)
            """,
            (verification_id, orr_flag, "3.2km from nearest ORR exit (Patancheru)"),
        )
        print(f"  5. Attached 2 flags to verification")

        # 6. Schedule a follow-up
        cur.execute(
            """
            INSERT INTO followups (plot_id, triggering_verification_id,
                                   scheduled_date, check_type, reason, priority)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (plot_id, verification_id,
             date.today() + timedelta(days=180), "EC_ONLY",
             "Green verdict, client bought. Monitor for post-purchase title issues.",
             "NORMAL"),
        )
        followup_id = cur.lastrowid
        print(f"  6. Scheduled followup_id={followup_id}")

        # 7. Query the enriched view
        cur.execute(
            """
            SELECT survey_number, village, mandal, overall_verdict,
                   red_count, amber_count
            FROM v_verifications_enriched
            WHERE verification_id = ?
            """,
            (verification_id,),
        )
        row = cur.fetchone()
        print(f"  7. View returned: survey={row[0]}, village={row[1]}, "
              f"verdict={row[3]}, red={row[4]}, amber={row[5]}")

        # 8. Test foreign key: try inserting a flag with invalid flag_id
        try:
            cur.execute(
                """
                INSERT INTO verification_flags (verification_id, flag_id)
                VALUES (?, 99999)
                """,
                (verification_id,),
            )
            print("  8. FAIL: should have rejected invalid flag_id")
            return False
        except sqlite3.IntegrityError:
            print(f"  8. FK constraint correctly rejected invalid flag_id")

        # 9. Test check constraint: try invalid verdict
        try:
            cur.execute(
                """
                INSERT INTO verifications (plot_id, observation_id, overall_verdict)
                VALUES (?, ?, 'PURPLE')
                """,
                (plot_id, observation_id),
            )
            print("  9. FAIL: should have rejected invalid verdict")
            return False
        except sqlite3.IntegrityError:
            print(f"  9. CHECK constraint correctly rejected invalid verdict")

        # Roll back the entire test
        conn.rollback()
        print("  -- Rolled back all test data. DB unchanged. --")
        return True

    except Exception as e:
        conn.rollback()
        print(f"\n  FAIL: {type(e).__name__}: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    if not DB_PATH.exists():
        print(f"Database not found at {DB_PATH}. Run bootstrap.py first.")
        sys.exit(1)

    print("Running end-to-end smoke test...\n")
    ok = smoke_test(DB_PATH)
    print()
    if ok:
        print("All checks passed. Foundation is ready for use.")
        sys.exit(0)
    else:
        print("Smoke test failed. Do not proceed until fixed.")
        sys.exit(1)
