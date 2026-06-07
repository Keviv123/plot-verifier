"""
Seed the jurisdiction_map table with Hyderabad-region mandals.

This tells the verifier which portal to hit for a given plot. Every verification
starts here: look up the mandal, route to the right authority.

This is v1 coverage focused on HMDA's 7-district footprint plus FCDA. It's
intentionally incomplete — you'll add mandals as you encounter them in real
verifications. When in doubt during early use, leave a mandal out and the
verifier will flag it as 'JURISDICTION_UNKNOWN' and prompt manual classification.

Sources to validate against (do this before trusting in production):
    - HMDA jurisdiction notification (latest amendment)
    - FCDA formation G.O. (Kandukur / Maheshwaram region)
    - DTCP circular on non-HMDA urban areas
    - GHMC core zones for municipal corporation areas

Authority values:
    HMDA        — Hyderabad Metropolitan Development Authority
    GHMC        — Greater Hyderabad Municipal Corp (core city, within HMDA)
    FCDA        — Future City Development Authority (Kandukur/Maheshwaram)
    DTCP        — Directorate of Town & Country Planning (outside HMDA)
    CANTONMENT  — Secunderabad Cantonment Board
"""

import sqlite3
import sys
from pathlib import Path

# Format: (mandal, district, authority, notes)
JURISDICTIONS = [
    # -------------------------------------------------------------------------
    # GHMC core (within HMDA area, but municipal approvals via GHMC)
    # -------------------------------------------------------------------------
    ("Kukatpally", "Medchal-Malkajgiri", "GHMC", "KPHB area. Our hospital catchment."),
    ("Quthbullapur", "Medchal-Malkajgiri", "GHMC", None),
    ("Balanagar", "Medchal-Malkajgiri", "GHMC", None),
    ("Malkajgiri", "Medchal-Malkajgiri", "GHMC", None),
    ("Uppal", "Medchal-Malkajgiri", "GHMC", None),
    ("Kapra", "Medchal-Malkajgiri", "GHMC", None),
    ("Alwal", "Medchal-Malkajgiri", "GHMC", None),
    ("Serilingampally", "Ranga Reddy", "GHMC", "High-value IT corridor area."),
    ("Rajendranagar", "Ranga Reddy", "GHMC", None),
    ("Saroornagar", "Ranga Reddy", "GHMC", None),
    ("LB Nagar", "Ranga Reddy", "GHMC", None),
    ("Charminar", "Hyderabad", "GHMC", None),
    ("Bahadurpura", "Hyderabad", "GHMC", None),
    ("Asifnagar", "Hyderabad", "GHMC", None),
    ("Amberpet", "Hyderabad", "GHMC", None),
    ("Himayatnagar", "Hyderabad", "GHMC", None),
    ("Khairatabad", "Hyderabad", "GHMC", None),
    ("Nampally", "Hyderabad", "GHMC", None),
    ("Secunderabad", "Hyderabad", "GHMC", "Some pockets are Cantonment jurisdiction."),
    ("Tirumalagiri", "Hyderabad", "GHMC", None),
    ("Musheerabad", "Hyderabad", "GHMC", None),
    ("Marredpally", "Hyderabad", "GHMC", "Verify Cantonment boundary at plot level."),

    # -------------------------------------------------------------------------
    # HMDA peripheral (within HMDA area, layout approvals via HMDA)
    # -------------------------------------------------------------------------
    ("Shamshabad", "Ranga Reddy", "HMDA", "Airport corridor. High activity."),
    ("Shamirpet", "Medchal-Malkajgiri", "HMDA", None),
    ("Medchal", "Medchal-Malkajgiri", "HMDA", None),
    ("Keesara", "Medchal-Malkajgiri", "HMDA", None),
    ("Ghatkesar", "Medchal-Malkajgiri", "HMDA", None),
    ("Hayathnagar", "Ranga Reddy", "HMDA", None),
    ("Abdullapurmet", "Ranga Reddy", "HMDA", None),
    ("Ibrahimpatnam", "Ranga Reddy", "HMDA", None),
    ("Moinabad", "Ranga Reddy", "HMDA", None),
    ("Shankarpally", "Ranga Reddy", "HMDA", None),
    ("Chevella", "Ranga Reddy", "HMDA", None),
    ("Manchal", "Ranga Reddy", "HMDA", None),
    ("Yacharam", "Ranga Reddy", "HMDA", None),
    ("Patancheru", "Sangareddy", "HMDA", None),
    ("Ramachandrapuram", "Sangareddy", "HMDA", None),
    ("Sangareddy", "Sangareddy", "HMDA", None),
    ("Jinnaram", "Sangareddy", "HMDA", None),
    ("Bhongir", "Yadadri Bhuvanagiri", "HMDA", None),
    ("Choutuppal", "Yadadri Bhuvanagiri", "HMDA", None),
    ("Toopran", "Medak", "HMDA", None),

    # -------------------------------------------------------------------------
    # FCDA (Future City Development Authority)
    # -------------------------------------------------------------------------
    ("Kandukur", "Ranga Reddy", "FCDA", "Future City. Different portal."),
    ("Maheshwaram", "Ranga Reddy", "FCDA", "Future City. Different portal."),
    ("Kothur", "Ranga Reddy", "FCDA", "Verify boundary with HMDA."),

    # -------------------------------------------------------------------------
    # Cantonment (specific Secunderabad Cantonment Board pockets)
    # -------------------------------------------------------------------------
    ("Secunderabad Cantonment", "Hyderabad", "CANTONMENT",
     "SCB jurisdiction. Separate approval process. Defence land rules apply."),
]


def seed_jurisdictions(db_path: str = "db/plot_verifier.db") -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.cursor()

        cur.execute("SELECT COUNT(*) FROM jurisdiction_map")
        existing = cur.fetchone()[0]
        if existing > 0:
            print(f"Jurisdiction map already has {existing} rows. Skipping.")
            print("To update, edit rows individually or clear and re-seed.")
            return

        for mandal, district, authority, notes in JURISDICTIONS:
            cur.execute(
                """
                INSERT INTO jurisdiction_map (mandal, district, authority, notes)
                VALUES (?, ?, ?, ?)
                """,
                (mandal, district, authority, notes),
            )
        conn.commit()
        print(f"Seeded {len(JURISDICTIONS)} mandals into jurisdiction map.")

        cur.execute(
            """
            SELECT authority, COUNT(*) AS n
            FROM jurisdiction_map
            GROUP BY authority
            ORDER BY n DESC
            """
        )
        print("\nBreakdown by authority:")
        for authority, count in cur.fetchall():
            print(f"  {authority:15s} {count}")

    finally:
        conn.close()


if __name__ == "__main__":
    db_path = sys.argv[1] if len(sys.argv) > 1 else "db/plot_verifier.db"
    if not Path(db_path).exists():
        print(f"Database not found at {db_path}. Run schema.sql first.")
        sys.exit(1)
    seed_jurisdictions(db_path)
