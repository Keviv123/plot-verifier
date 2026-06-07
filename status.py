"""
Quick status dashboard for the plot verifier.

Shows at a glance:
    - DB health (table counts)
    - HMDA lakes scrape state (how many lakes known, how many parsed)
    - Recent scraper runs
    - Recent verifications
    - Pending followups
    - Open alerts

Run this anytime to see where the system is:
    python3 status.py
"""

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent / "db" / "plot_verifier.db"


def header(title: str) -> None:
    print(f"\n=== {title} ===")


def format_count(n: int) -> str:
    return f"{n:>6,}"


def main() -> int:
    if not DB_PATH.exists():
        print(f"Database not found at {DB_PATH}. Run bootstrap.py first.")
        return 1

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    header("Foundation")
    cur.execute("""
        SELECT
            (SELECT COUNT(*) FROM plots) AS plots,
            (SELECT COUNT(*) FROM plot_observations) AS observations,
            (SELECT COUNT(*) FROM verifications) AS verifications,
            (SELECT COUNT(*) FROM clients WHERE is_deleted = 0) AS clients,
            (SELECT COUNT(*) FROM flags_catalog WHERE is_active = 1) AS active_flags,
            (SELECT COUNT(*) FROM jurisdiction_map) AS mandals_mapped
    """)
    row = cur.fetchone()
    print(f"  Plots:              {format_count(row['plots'])}")
    print(f"  Observations:       {format_count(row['observations'])}")
    print(f"  Verifications:      {format_count(row['verifications'])}")
    print(f"  Clients:            {format_count(row['clients'])}")
    print(f"  Active flags:       {format_count(row['active_flags'])}")
    print(f"  Mandals mapped:     {format_count(row['mandals_mapped'])}")

    header("HMDA Lakes Ingestion")
    cur.execute("""
        SELECT
            COUNT(*) AS total_lakes,
            SUM(CASE WHEN final_notification_date IS NOT NULL THEN 1 ELSE 0 END)
                AS finally_notified,
            SUM(CASE WHEN detail_scrape_status = 'PENDING' THEN 1 ELSE 0 END)
                AS pending_detail,
            SUM(CASE WHEN detail_scrape_status = 'PARSED' THEN 1 ELSE 0 END)
                AS parsed,
            SUM(CASE WHEN detail_scrape_status = 'PARSE_FAILED' THEN 1 ELSE 0 END)
                AS parse_failed,
            MAX(last_scraped_at) AS last_sync
        FROM lakes
    """)
    row = cur.fetchone()
    print(f"  Total lakes known:  {format_count(row['total_lakes'] or 0)}")
    print(f"  Finally notified:   {format_count(row['finally_notified'] or 0)}")
    print(f"  Detail PENDING:     {format_count(row['pending_detail'] or 0)}")
    print(f"  Detail PARSED:      {format_count(row['parsed'] or 0)}")
    print(f"  Detail FAILED:      {format_count(row['parse_failed'] or 0)}")
    print(f"  Last master sync:   {row['last_sync'] or '(never)'}")

    header("Notified Surveys")
    cur.execute("""
        SELECT
            COUNT(*) AS total_surveys,
            COUNT(DISTINCT source_type) AS source_types,
            SUM(CASE WHEN notification_status = 'FINAL' THEN 1 ELSE 0 END) AS final,
            SUM(CASE WHEN notification_status = 'PRELIMINARY' THEN 1 ELSE 0 END)
                AS preliminary
        FROM notified_surveys
    """)
    row = cur.fetchone()
    print(f"  Total survey entries:     {format_count(row['total_surveys'] or 0)}")
    print(f"  Distinct source types:    {format_count(row['source_types'] or 0)}")
    print(f"  Final notifications:      {format_count(row['final'] or 0)}")
    print(f"  Preliminary:              {format_count(row['preliminary'] or 0)}")

    header("Recent Scraper Runs (last 5)")
    cur.execute("""
        SELECT scraper_name, started_at, status, records_added, records_updated,
               records_skipped, error_message
        FROM scraper_runs
        ORDER BY started_at DESC
        LIMIT 5
    """)
    runs = cur.fetchall()
    if not runs:
        print("  (no scraper runs yet)")
    else:
        for r in runs:
            print(f"  [{r['status']:8s}] {r['started_at']} {r['scraper_name']}")
            if r['records_added'] or r['records_updated']:
                print(f"              +{r['records_added']} "
                      f"~{r['records_updated']} skip={r['records_skipped']}")
            if r['error_message']:
                print(f"              ERROR: {r['error_message'][:80]}")

    header("Pending Followups")
    cur.execute("""
        SELECT COUNT(*) AS n,
               SUM(CASE WHEN scheduled_date <= DATE('now') THEN 1 ELSE 0 END) AS due
        FROM followups WHERE status = 'PENDING'
    """)
    row = cur.fetchone()
    print(f"  Total pending:      {format_count(row['n'] or 0)}")
    print(f"  Due today/overdue:  {format_count(row['due'] or 0)}")

    header("Open Alerts")
    cur.execute("""
        SELECT COUNT(*) AS n,
               SUM(CASE WHEN severity = 'HIGH' THEN 1 ELSE 0 END) AS high
        FROM alerts WHERE reviewed = 0
    """)
    row = cur.fetchone()
    print(f"  Unreviewed:         {format_count(row['n'] or 0)}")
    print(f"  High severity:      {format_count(row['high'] or 0)}")

    conn.close()
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
