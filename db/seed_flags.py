"""
Seed the flags_catalog table with the v1 flag taxonomy.

Each flag is a tuple of:
    (code, category, default_severity, data_source, evaluation_cost,
     short_label, verbal_template, mitigation_notes)

Severities: RED, AMBER, INFORMATIONAL, POSITIVE
Data sources: LOCAL_GEO, BHU_BHARATI, BUILDNOW, IGRS, LRS_LIST, MANUAL, DERIVED
Evaluation costs: CHEAP (local only), MEDIUM (one portal), EXPENSIVE (multi-source + interpretation)

To re-seed with updated wording, bump the version in flags_catalog and insert
new rows rather than overwriting — historical reports reference specific versions.
"""

import sqlite3
import sys
from pathlib import Path

FLAGS = [
    # =========================================================================
    # GEOGRAPHIC — evaluated against local reference_geo data. Cheap and fast.
    # =========================================================================
    (
        "FTL_BUFFER_FULL", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "Inside water body boundary",
        "This plot overlaps with the notified Full Tank Level of a water body. "
        "Construction here carries a serious risk of demolition by HYDRAA. "
        "This status cannot be cured.",
        "None. FTL boundaries are not changeable by landowners.",
    ),
    (
        "FTL_BUFFER_30M", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "In 30m FTL buffer zone",
        "This plot falls within the 30-metre protected buffer around a notified "
        "water body. Construction is prohibited and structures are subject to "
        "demolition.",
        "None. Buffer zones are notified and not subject to relaxation for private plots.",
    ),
    (
        "FTL_BUFFER_NEAR", "GEOGRAPHIC", "AMBER", "LOCAL_GEO", "CHEAP",
        "Near FTL buffer (within 100m)",
        "This plot is close to a water body buffer zone. While currently outside "
        "the restricted area, future expansion of buffer regulations is a live risk "
        "given the current enforcement direction.",
        "None, but worth monitoring policy direction before long-term commitment.",
    ),
    (
        "NALA_ENCROACHMENT", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "On notified nala alignment",
        "This plot overlaps with a notified stormwater drain (nala) alignment. "
        "Such plots have been actively demolished by HYDRAA.",
        "None.",
    ),
    (
        "BIOCON_ZONE", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "In Bio-Conservation Zone",
        "This plot falls within a Bio-Conservation Zone under the HMDA master plan. "
        "Construction permissions are extremely restricted and effectively unavailable "
        "for most residential development.",
        "Zone change is theoretically possible but takes years and is not under buyer's control.",
    ),
    (
        "GREEN_ZONE", "GEOGRAPHIC", "AMBER", "LOCAL_GEO", "CHEAP",
        "In Green/Recreational zone",
        "This plot is in a Green or Recreational zone under the master plan. "
        "Residential construction is not currently permitted.",
        "Zone changes have happened over time for some green zone areas but are slow and uncertain.",
    ),
    (
        "FOREST_LAND_BUFFER", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "In/near notified forest land",
        "This plot is within or directly adjacent to notified forest land. "
        "Title and construction issues are recurring for such plots.",
        "None.",
    ),
    (
        "DEFENCE_BUFFER", "GEOGRAPHIC", "RED", "LOCAL_GEO", "CHEAP",
        "In cantonment / defence restriction zone",
        "This plot falls within a cantonment or defence land buffer. "
        "Construction approvals are heavily restricted by defence authorities.",
        "Depends on specific zone. Usually not viable for residential development.",
    ),
    (
        "RRR_ALIGNMENT_CORRIDOR", "GEOGRAPHIC", "AMBER", "LOCAL_GEO", "CHEAP",
        "In Regional Ring Road acquisition corridor",
        "This plot lies within the probable acquisition corridor of the upcoming "
        "Regional Ring Road. The land may be acquired by government, with compensation "
        "determined by prevailing rates at time of acquisition.",
        "Outcome depends on buyer intent: adverse for end-users, potentially favourable for speculators.",
    ),
    (
        "ORR_GROWTH_CORRIDOR_POSITIVE", "GEOGRAPHIC", "POSITIVE", "LOCAL_GEO", "CHEAP",
        "In high-appreciation corridor",
        "This plot is within an established high-appreciation corridor — close to "
        "ORR exits, IT infrastructure, or planned metro extensions.",
        None,
    ),
    (
        "HIGH_TENSION_LINE", "GEOGRAPHIC", "AMBER", "LOCAL_GEO", "CHEAP",
        "Under/near HT power line",
        "This plot lies under or within the restriction corridor of a high-tension "
        "power line. Construction is restricted under Electricity Act provisions.",
        "Line re-routing by the electricity board is theoretically possible but rare.",
    ),

    # =========================================================================
    # LEGAL_TITLE — hits EC, 22-A list, litigation databases
    # =========================================================================
    (
        "ON_22A_LIST", "LEGAL_TITLE", "RED", "IGRS", "MEDIUM",
        "On Section 22-A prohibited list",
        "This property appears on the Section 22-A prohibited properties list. "
        "The Sub-Registrar will not register a sale of this property.",
        "Government delisting is possible but rare and not under buyer's control.",
    ),
    (
        "EC_ENCUMBRANCE_ACTIVE", "LEGAL_TITLE", "AMBER", "IGRS", "MEDIUM",
        "Active encumbrance on EC",
        "The Encumbrance Certificate shows an active mortgage, charge, or lien "
        "against this property.",
        "Seller should clear the encumbrance before or at the time of registration. Verifiable.",
    ),
    (
        "EC_MULTIPLE_REGISTRATIONS", "LEGAL_TITLE", "RED", "IGRS", "MEDIUM",
        "Conflicting registrations in EC",
        "The Encumbrance Certificate shows multiple sale registrations for the same "
        "survey number in overlapping periods. This is a classic indicator of title fraud.",
        "Sometimes explainable (legitimate subdivision, joint ownership); usually a deal-breaker.",
    ),
    (
        "EC_MISSING_CHAIN", "LEGAL_TITLE", "AMBER", "IGRS", "MEDIUM",
        "Gap in ownership chain",
        "There is a gap in the ownership chain over the standard 13-year EC window. "
        "This could be innocuous (pre-digital records) or could hide a disputed transfer.",
        "Extended 30-year title search, ideally with legal review.",
    ),
    (
        "LITIGATION_ACTIVE", "LEGAL_TITLE", "RED", "MANUAL", "EXPENSIVE",
        "Active litigation on property or seller",
        "A court case involving this property or the seller is currently pending. "
        "Proceeding before resolution carries significant title risk.",
        "Wait for resolution, which can take years.",
    ),
    (
        "LITIGATION_RESOLVED_RECENT", "LEGAL_TITLE", "AMBER", "MANUAL", "EXPENSIVE",
        "Recent litigation (resolved within 5 years)",
        "Litigation involving this property or seller was resolved within the last "
        "five years. Worth understanding the nature of the dispute and final outcome.",
        "Review the final order and confirm no appeals are pending.",
    ),
    (
        "SELLER_NAME_MISMATCH", "LEGAL_TITLE", "RED", "BHU_BHARATI", "MEDIUM",
        "Seller is not the recorded owner",
        "The person offering this plot does not match the current owner name in "
        "the Record of Rights or latest registered transaction.",
        "Legitimate explanations possible (GPA, legal heir); requires document verification.",
    ),
    (
        "GPA_BASED_SALE", "LEGAL_TITLE", "AMBER", "MANUAL", "MEDIUM",
        "Sale via General Power of Attorney",
        "The seller is transferring via a General Power of Attorney rather than as "
        "the direct owner. GPA-based sales have carried weaker title standing since "
        "the 2011 Supreme Court Suraj Lamp judgment.",
        "Preferable to insist on direct sale from owner. Additional legal review advised if proceeding.",
    ),
    (
        "MINOR_IN_OWNERSHIP", "LEGAL_TITLE", "AMBER", "MANUAL", "MEDIUM",
        "Minor involved in ownership",
        "The ownership record involves a minor. Sale of a minor's interest requires "
        "court permission.",
        "Court order. Typically adds 2-6 months to the timeline.",
    ),
    (
        "FOREIGN_NATIONAL_IN_CHAIN", "LEGAL_TITLE", "AMBER", "MANUAL", "MEDIUM",
        "Foreign national in ownership chain",
        "A current or prior owner is an OCI, NRI, or foreign national. FEMA compliance "
        "considerations apply, particularly for agricultural land.",
        "FEMA clearance documentation; review by a FEMA-aware lawyer.",
    ),
    (
        "INAM_OR_ASSIGNED_LAND", "LEGAL_TITLE", "RED", "BHU_BHARATI", "MEDIUM",
        "Inam or assigned land",
        "This plot originates from land granted as Inam or assigned to specific "
        "beneficiaries. Sale is typically restricted by the original grant conditions.",
        "Depends on specific grant terms. Usually restrictive.",
    ),

    # =========================================================================
    # REGULATORY_APPROVAL — hits BuildNow, HMDA approvals, LRS lists
    # =========================================================================
    (
        "UNAPPROVED_NO_LRS", "REGULATORY_APPROVAL", "RED", "LRS_LIST", "MEDIUM",
        "Unapproved layout, no regularization",
        "This plot is in an unapproved layout with no Layout Regularization Scheme "
        "application on record. Obtaining construction permissions will be very difficult "
        "until regularization is achieved.",
        "Apply for LRS when the next regularization window opens. Cost and timeline uncertain.",
    ),
    (
        "UNAPPROVED_LRS_PENDING", "REGULATORY_APPROVAL", "AMBER", "LRS_LIST", "MEDIUM",
        "LRS application pending",
        "The layout has filed for regularization under LRS but approval is still pending.",
        "Wait for LRS outcome before major commitment.",
    ),
    (
        "UNAPPROVED_LRS_APPROVED", "REGULATORY_APPROVAL", "POSITIVE", "LRS_LIST", "MEDIUM",
        "LRS-regularized layout",
        "This layout was originally unapproved but has been successfully regularized "
        "through the Layout Regularization Scheme.",
        None,
    ),
    (
        "HMDA_APPROVED", "REGULATORY_APPROVAL", "POSITIVE", "BUILDNOW", "MEDIUM",
        "HMDA-approved layout",
        "This layout holds a valid HMDA approval.",
        None,
    ),
    (
        "DTCP_APPROVED", "REGULATORY_APPROVAL", "POSITIVE", "BUILDNOW", "MEDIUM",
        "DTCP-approved layout",
        "This layout holds a valid DTCP approval.",
        None,
    ),
    (
        "APPROVAL_LAPSED", "REGULATORY_APPROVAL", "AMBER", "BUILDNOW", "MEDIUM",
        "Prior approval has lapsed",
        "This layout previously held approval that has since expired or been withdrawn.",
        "Renewal may be possible depending on current rules.",
    ),
    (
        "MASTER_PLAN_ZONE_MISMATCH", "REGULATORY_APPROVAL", "RED", "LOCAL_GEO", "CHEAP",
        "Use does not match master plan zone",
        "The master plan designates this area for a use that does not support the "
        "seller's stated purpose. Intended construction may not be permitted.",
        "Zone change — slow and not guaranteed.",
    ),
    (
        "ROAD_WIDTH_INSUFFICIENT", "REGULATORY_APPROVAL", "AMBER", "MANUAL", "MEDIUM",
        "Access road below minimum width",
        "The access road to this plot is below the minimum width required for "
        "building approvals. Future construction permissions will be affected.",
        "Often no practical remedy.",
    ),
    (
        "FCDA_JURISDICTION", "REGULATORY_APPROVAL", "INFORMATIONAL", "LOCAL_GEO", "CHEAP",
        "Under Future City Development Authority",
        "This plot falls under FCDA jurisdiction (Kandukur / Maheshwaram area), which "
        "uses a different approval process than HMDA.",
        None,
    ),

    # =========================================================================
    # OWNERSHIP_CHAIN — patterns across the EC history
    # =========================================================================
    (
        "RAPID_FLIP_PATTERN", "OWNERSHIP_CHAIN", "AMBER", "DERIVED", "EXPENSIVE",
        "Multiple rapid transfers (3+ in 5 years)",
        "This plot has been transferred three or more times in the last five years. "
        "This can indicate legitimate speculation or can be an attempt to obscure prior "
        "title issues.",
        "Investigate each transaction individually.",
    ),
    (
        "CIRCULAR_TRANSFER", "OWNERSHIP_CHAIN", "RED", "DERIVED", "EXPENSIVE",
        "Circular transfers between related parties",
        "This plot has been transferred between related parties (same family or same "
        "company) and back. This is a known pattern for apparent chain-resetting.",
        "None. Treat as a title fraud signal.",
    ),
    (
        "PRICE_ANOMALY_IN_CHAIN", "OWNERSHIP_CHAIN", "AMBER", "DERIVED", "EXPENSIVE",
        "Price anomaly in transaction history",
        "A recent registered transaction price is dramatically out of line with market "
        "(either far below, suggesting a sham transaction, or far above, suggesting "
        "non-standard settlement).",
        "Understand the specific context of the anomalous transaction.",
    ),
    (
        "REGISTRATION_GAP_LONG", "OWNERSHIP_CHAIN", "POSITIVE", "DERIVED", "MEDIUM",
        "Stable long-term ownership (20+ years)",
        "This plot has remained under the same ownership for 20 or more years — "
        "typically a favourable indicator.",
        None,
    ),
    (
        "POWER_OF_ATTORNEY_CHAIN", "OWNERSHIP_CHAIN", "AMBER", "DERIVED", "EXPENSIVE",
        "Multiple GPA-based links in chain",
        "Multiple links in this plot's ownership chain are GPA-based rather than "
        "direct registered sales. Cumulative title weakness.",
        "Deep legal review; prefer direct sale from current owner.",
    ),

    # =========================================================================
    # TRANSACTION_SIGNALS — about the current offer, not the plot's past
    # =========================================================================
    (
        "SELLER_PRICE_ABOVE_MARKET_2X", "TRANSACTION_SIGNALS", "AMBER", "DERIVED", "MEDIUM",
        "Asking price 2x+ above local median",
        "The seller's asking price is more than twice the median per-square-yard rate "
        "for comparable plots in this micro-market.",
        "Negotiate aggressively or look at comparable alternatives.",
    ),
    (
        "SELLER_PRICE_BELOW_MARKET_50", "TRANSACTION_SIGNALS", "AMBER", "DERIVED", "MEDIUM",
        "Asking price suspiciously low",
        "The asking price is less than half the local median. Such pricing often hides "
        "title issues, zoning problems, or non-standard sale structures.",
        "Deep due diligence on title, zoning, and sale structure before proceeding.",
    ),
    (
        "SRO_VALUE_GAP_HIGH", "TRANSACTION_SIGNALS", "INFORMATIONAL", "IGRS", "MEDIUM",
        "Market price well above SRO notified value",
        "The seller's asking price is substantially higher than the SRO notified market "
        "value. This is common and affects stamp duty calculation.",
        None,
    ),
    (
        "CASH_COMPONENT_EXPECTED", "TRANSACTION_SIGNALS", "AMBER", "MANUAL", "MEDIUM",
        "Significant cash component expected",
        "The transaction is likely to involve a significant unregistered cash component. "
        "This reduces the buyer's legitimate cost basis for future capital gains and "
        "carries compliance risk.",
        "Insist on full registration at actual consideration.",
    ),
    (
        "STAMP_DUTY_EVASION_PATTERN", "TRANSACTION_SIGNALS", "RED", "MANUAL", "EXPENSIVE",
        "Transaction structured to evade stamp duty",
        "The proposed transaction structure appears designed to evade stamp duty. "
        "This exposes the buyer to future legal and tax action.",
        "Restructure as a normal registered sale at full consideration.",
    ),

    # =========================================================================
    # MARKET_CONTEXT — context flags, positive/informational
    # =========================================================================
    (
        "APPRECIATION_TREND_POSITIVE", "MARKET_CONTEXT", "POSITIVE", "DERIVED", "MEDIUM",
        "Positive appreciation trend in area",
        "Comparable plots in this mandal have shown positive price appreciation in our "
        "verification history.",
        None,
    ),
    (
        "INFRASTRUCTURE_PIPELINE_POSITIVE", "MARKET_CONTEXT", "POSITIVE", "MANUAL", "CHEAP",
        "Notable infrastructure upcoming nearby",
        "Notable upcoming infrastructure (metro, flyover, IT park, institutional) "
        "within five kilometres of this plot.",
        None,
    ),
    (
        "LIQUIDITY_INDICATOR_LOW", "MARKET_CONTEXT", "AMBER", "DERIVED", "MEDIUM",
        "Low liquidity indicators for area",
        "Comparable plots in this area show extended time-on-market or frequent price "
        "reductions, indicating potential exit difficulty.",
        "Price to move; accept longer hold horizon.",
    ),
    (
        "COMPARABLE_VERIFIED_COUNT", "MARKET_CONTEXT", "INFORMATIONAL", "DERIVED", "CHEAP",
        "Comparable verifications available",
        "This plot's verification draws on a growing database of comparable plots "
        "verified in the same area.",
        None,
    ),
]


def seed_flags(db_path: str = "db/plot_verifier.db") -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.cursor()

        # Check if already seeded
        cur.execute("SELECT COUNT(*) FROM flags_catalog")
        existing = cur.fetchone()[0]
        if existing > 0:
            print(f"Flags catalog already has {existing} rows. Skipping seed.")
            print("To re-seed, clear the table first or bump the version manually.")
            return

        for flag in FLAGS:
            cur.execute(
                """
                INSERT INTO flags_catalog (
                    code, version, category, default_severity, data_source,
                    evaluation_cost, short_label, verbal_template, mitigation_notes,
                    is_active
                ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                flag,
            )
        conn.commit()
        print(f"Seeded {len(FLAGS)} flags into catalog.")

        # Summary by category
        cur.execute(
            """
            SELECT category, default_severity, COUNT(*) AS n
            FROM flags_catalog
            GROUP BY category, default_severity
            ORDER BY category, default_severity
            """
        )
        print("\nBreakdown:")
        for category, severity, count in cur.fetchall():
            print(f"  {category:25s} {severity:15s} {count}")

    finally:
        conn.close()


if __name__ == "__main__":
    db_path = sys.argv[1] if len(sys.argv) > 1 else "db/plot_verifier.db"
    if not Path(db_path).exists():
        print(f"Database not found at {db_path}. Run schema.sql first.")
        sys.exit(1)
    seed_flags(db_path)
