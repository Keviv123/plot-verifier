-- =============================================================================
-- Plot Verifier: Core Schema
-- =============================================================================
-- Design principles:
--   1. Append-only for observations (never overwrite history)
--   2. Client PII isolated in one table for easy deletion (DPDP compliance)
--   3. Flag catalog is versioned so historical reports can be reconstructed
--   4. Every verification captures both facts and our judgment separately
--   5. Follow-up scheduler is first-class, not an afterthought
-- =============================================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- -----------------------------------------------------------------------------
-- Layer 1: Immutable facts about plots
-- -----------------------------------------------------------------------------
-- One row per unique plot ever encountered. Keep this thin.
-- A plot is identified by (survey_number, village, mandal) OR bhudhaar_id.
-- We enforce uniqueness via a composite key; bhudhaar_id is added later.

CREATE TABLE IF NOT EXISTS plots (
    plot_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_number     TEXT NOT NULL,
    sub_division      TEXT,                    -- e.g. "123/4/A"
    village           TEXT NOT NULL,
    mandal            TEXT NOT NULL,
    district          TEXT NOT NULL DEFAULT 'Hyderabad',
    bhudhaar_id       TEXT UNIQUE,              -- 11-digit land Aadhaar
    centroid_lat      REAL,                     -- plot centroid latitude
    centroid_lng      REAL,                     -- plot centroid longitude
    plot_area_sqyd    REAL,                     -- area in square yards
    created_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (survey_number, sub_division, village, mandal)
);

CREATE INDEX IF NOT EXISTS idx_plots_location ON plots (mandal, village);
CREATE INDEX IF NOT EXISTS idx_plots_coords ON plots (centroid_lat, centroid_lng);

-- -----------------------------------------------------------------------------
-- Jurisdiction map: mandal -> approval authority
-- -----------------------------------------------------------------------------
-- Static-ish reference data. Tells us which portal to hit for a given plot.
-- Updated when jurisdictional boundaries change (rare but it happens).

CREATE TABLE IF NOT EXISTS jurisdiction_map (
    mandal            TEXT PRIMARY KEY,
    district          TEXT NOT NULL,
    authority         TEXT NOT NULL CHECK (authority IN ('HMDA', 'DTCP', 'FCDA', 'GHMC', 'CANTONMENT')),
    notes             TEXT,
    updated_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- Reference geography: cached polygons for local geo checks
-- -----------------------------------------------------------------------------
-- This is what lets us evaluate 40% of flags without hitting any portal.
-- Store geometry as GeoJSON text; Shapely parses it on read.
-- Update these quarterly.

CREATE TABLE IF NOT EXISTS reference_geo (
    geo_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    layer_type        TEXT NOT NULL CHECK (layer_type IN (
        'FTL_BOUNDARY',           -- Full Tank Level of lakes/tanks
        'FTL_BUFFER_30M',         -- 30m protected buffer around FTL
        'BIOCON_ZONE',            -- Bio-Conservation zones
        'GREEN_ZONE',             -- Green/Recreational zones
        'FOREST_LAND',            -- Notified forest land
        'DEFENCE_BUFFER',         -- Cantonment/defence restriction
        'RRR_CORRIDOR',           -- Regional Ring Road alignment
        'ORR_GROWTH',             -- ORR growth corridor (positive zone)
        'NALA_ALIGNMENT',         -- Stormwater drain alignments
        'HT_LINE_CORRIDOR',       -- High-tension power line corridors
        'MASTER_PLAN_ZONE'        -- HMDA master plan zone polygons
    )),
    name              TEXT NOT NULL,            -- e.g. "Hussain Sagar FTL"
    sub_type          TEXT,                     -- e.g. zone code for master plan
    geometry_geojson  TEXT NOT NULL,            -- GeoJSON geometry
    source            TEXT,                     -- where we got this data
    source_date       DATE,                     -- when the source was published
    ingested_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    notes             TEXT
);

CREATE INDEX IF NOT EXISTS idx_refgeo_layer ON reference_geo (layer_type);

-- -----------------------------------------------------------------------------
-- Flags catalog: the taxonomy of what we check for
-- -----------------------------------------------------------------------------
-- Versioned. When we update a flag's wording or severity, increment version
-- and keep the old row. Historical reports reference the version they used.

CREATE TABLE IF NOT EXISTS flags_catalog (
    flag_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code              TEXT NOT NULL,            -- e.g. 'FTL_BUFFER_FULL'
    version           INTEGER NOT NULL DEFAULT 1,
    category          TEXT NOT NULL CHECK (category IN (
        'GEOGRAPHIC', 'LEGAL_TITLE', 'REGULATORY_APPROVAL',
        'OWNERSHIP_CHAIN', 'TRANSACTION_SIGNALS', 'MARKET_CONTEXT'
    )),
    default_severity  TEXT NOT NULL CHECK (default_severity IN (
        'RED', 'AMBER', 'INFORMATIONAL', 'POSITIVE'
    )),
    data_source       TEXT NOT NULL,            -- 'LOCAL_GEO', 'BHU_BHARATI', etc.
    evaluation_cost   TEXT NOT NULL CHECK (evaluation_cost IN ('CHEAP', 'MEDIUM', 'EXPENSIVE')),
    short_label       TEXT NOT NULL,            -- human-readable name
    verbal_template   TEXT NOT NULL,            -- what we say to the client
    mitigation_notes  TEXT,                     -- can this flag be cured?
    is_active         BOOLEAN NOT NULL DEFAULT 1,
    created_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (code, version)
);

CREATE INDEX IF NOT EXISTS idx_flags_active ON flags_catalog (code, is_active);

-- -----------------------------------------------------------------------------
-- Layer 2: Observations (append-only)
-- -----------------------------------------------------------------------------
-- Every time we look at a plot, a new row goes here. Never update, never delete.
-- The diffs between observations are the signal.

CREATE TABLE IF NOT EXISTS plot_observations (
    observation_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    plot_id                INTEGER NOT NULL REFERENCES plots(plot_id),
    observed_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    observation_type       TEXT NOT NULL CHECK (observation_type IN (
        'INITIAL_VERIFICATION', 'SCHEDULED_RECHECK', 'MANUAL_RECHECK', 'ALERT_TRIGGERED'
    )),
    -- Approval status fields
    approval_status        TEXT,                -- 'HMDA_APPROVED', 'DTCP_APPROVED', 'LRS_APPROVED', 'UNAPPROVED', etc.
    approval_number        TEXT,
    approval_date          DATE,
    -- Title / EC fields
    current_owner_name     TEXT,
    ec_last_transaction_date DATE,
    ec_last_registered_price REAL,
    ec_total_transactions  INTEGER,
    on_22a_list            BOOLEAN,
    -- Transaction context
    seller_claimed_name    TEXT,
    seller_claimed_price   REAL,                -- per sq yd or total; store in notes
    price_basis            TEXT CHECK (price_basis IN ('PER_SQYD', 'TOTAL', 'PER_ACRE')),
    -- Raw data + provenance
    raw_data_json          TEXT,                -- full scraped/input payload
    screenshot_paths       TEXT,                -- JSON array of file paths
    data_sources_used      TEXT,                -- JSON array of portals queried
    scraper_success        BOOLEAN,             -- did automated fetch succeed?
    manual_override_fields TEXT,                -- JSON array of fields filled manually
    notes                  TEXT
);

CREATE INDEX IF NOT EXISTS idx_obs_plot ON plot_observations (plot_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_obs_date ON plot_observations (observed_at DESC);

-- -----------------------------------------------------------------------------
-- Layer 3: Verifications (our judgments)
-- -----------------------------------------------------------------------------
-- One row per verification run. Links a plot observation to our verdict and
-- optionally a client and an output report.

CREATE TABLE IF NOT EXISTS verifications (
    verification_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    plot_id                INTEGER NOT NULL REFERENCES plots(plot_id),
    observation_id         INTEGER NOT NULL REFERENCES plot_observations(observation_id),
    client_id              INTEGER REFERENCES clients(client_id),
    verified_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    overall_verdict        TEXT NOT NULL CHECK (overall_verdict IN ('RED', 'AMBER', 'GREEN')),
    -- Output artifact
    report_generated       BOOLEAN NOT NULL DEFAULT 0,
    report_pdf_path        TEXT,
    report_sha256          TEXT,
    template_version       TEXT,                -- which Jinja template version
    -- Communication tracking (critical for verbal-first workflow)
    communication_mode     TEXT CHECK (communication_mode IN (
        'PDF_DELIVERED', 'VERBAL_ONLY', 'NOT_COMMUNICATED', 'PDF_AND_VERBAL'
    )),
    my_recommendation      TEXT,                -- what I actually told the client
    client_decision        TEXT CHECK (client_decision IN (
        'PROCEEDED', 'WALKED_AWAY', 'DEFERRED', 'CHOSE_ALTERNATIVE', 'UNKNOWN'
    )),
    -- Meta
    my_time_spent_minutes  INTEGER,             -- for cost-per-report analysis
    source_of_lead         TEXT,                -- 'AGENT', 'DIRECT', 'LISTING_SITE', 'REFERRAL'
    internal_notes         TEXT                 -- private notes, never in report
);

CREATE INDEX IF NOT EXISTS idx_verif_plot ON verifications (plot_id, verified_at DESC);
CREATE INDEX IF NOT EXISTS idx_verif_client ON verifications (client_id);
CREATE INDEX IF NOT EXISTS idx_verif_verdict ON verifications (overall_verdict, verified_at DESC);

-- -----------------------------------------------------------------------------
-- Verification flags: which flags fired in each verification
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS verification_flags (
    vflag_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    verification_id        INTEGER NOT NULL REFERENCES verifications(verification_id) ON DELETE CASCADE,
    flag_id                INTEGER NOT NULL REFERENCES flags_catalog(flag_id),
    severity_override      TEXT CHECK (severity_override IN ('RED', 'AMBER', 'INFORMATIONAL', 'POSITIVE')),
    context_notes          TEXT,                -- flag-specific details (e.g. which bank for encumbrance)
    evidence_refs          TEXT                 -- JSON array of screenshot paths / portal URLs
);

CREATE INDEX IF NOT EXISTS idx_vflags_verification ON verification_flags (verification_id);
CREATE INDEX IF NOT EXISTS idx_vflags_flag ON verification_flags (flag_id);

-- -----------------------------------------------------------------------------
-- Clients: PII isolated here for DPDP compliance
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS clients (
    client_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name                   TEXT NOT NULL,
    phone                  TEXT,
    email                  TEXT,
    how_found_us           TEXT,                -- 'REFERRAL', 'AGENT', 'WALK_IN', etc.
    budget_min             REAL,
    budget_max             REAL,
    preferred_areas        TEXT,                -- JSON array of mandals
    buyer_type             TEXT CHECK (buyer_type IN (
        'END_USER_HOME', 'INVESTOR_SHORT', 'INVESTOR_LONG', 'SPECULATOR', 'CORPORATE'
    )),
    created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    notes                  TEXT,
    -- DPDP: support soft-delete so historical plot data isn't orphaned
    is_deleted             BOOLEAN NOT NULL DEFAULT 0,
    deleted_at             TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_clients_phone ON clients (phone) WHERE is_deleted = 0;

-- -----------------------------------------------------------------------------
-- Followups: the scheduler's worklist
-- -----------------------------------------------------------------------------
-- A daily job reads this table and fires rechecks. The engine of the moat.

CREATE TABLE IF NOT EXISTS followups (
    followup_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plot_id                INTEGER NOT NULL REFERENCES plots(plot_id),
    triggering_verification_id INTEGER REFERENCES verifications(verification_id),
    scheduled_date         DATE NOT NULL,
    check_type             TEXT NOT NULL CHECK (check_type IN (
        'FULL_RESCRAPE', 'EC_ONLY', 'APPROVAL_ONLY', '22A_ONLY', 'GEO_ONLY'
    )),
    reason                 TEXT NOT NULL,       -- why we're rechecking
    priority               TEXT NOT NULL DEFAULT 'NORMAL' CHECK (priority IN ('HIGH', 'NORMAL', 'LOW')),
    status                 TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'DONE', 'SKIPPED', 'FAILED'
    )),
    completed_at           TIMESTAMP,
    completed_observation_id INTEGER REFERENCES plot_observations(observation_id),
    created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_followups_due ON followups (status, scheduled_date) WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS idx_followups_plot ON followups (plot_id);

-- -----------------------------------------------------------------------------
-- Alerts: triggered by diff engine when observations change materially
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alerts (
    alert_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    plot_id                INTEGER NOT NULL REFERENCES plots(plot_id),
    previous_observation_id INTEGER NOT NULL REFERENCES plot_observations(observation_id),
    current_observation_id  INTEGER NOT NULL REFERENCES plot_observations(observation_id),
    alert_type             TEXT NOT NULL,       -- e.g. 'NEW_EC_ENTRY', 'STATUS_CHANGED', '22A_ADDED'
    severity               TEXT NOT NULL CHECK (severity IN ('HIGH', 'MEDIUM', 'LOW')),
    summary                TEXT NOT NULL,
    details_json           TEXT,                -- full diff payload
    reviewed               BOOLEAN NOT NULL DEFAULT 0,
    reviewed_at            TIMESTAMP,
    action_taken           TEXT,
    created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_alerts_unreviewed ON alerts (reviewed, created_at DESC) WHERE reviewed = 0;

-- =============================================================================
-- Views for common queries
-- =============================================================================

-- Latest observation per plot
CREATE VIEW IF NOT EXISTS v_latest_observations AS
SELECT o.*
FROM plot_observations o
INNER JOIN (
    SELECT plot_id, MAX(observed_at) AS max_observed
    FROM plot_observations
    GROUP BY plot_id
) latest ON o.plot_id = latest.plot_id AND o.observed_at = latest.max_observed;

-- Verifications with flag counts
CREATE VIEW IF NOT EXISTS v_verifications_enriched AS
SELECT
    v.*,
    p.survey_number, p.village, p.mandal,
    (SELECT COUNT(*) FROM verification_flags vf
     JOIN flags_catalog fc ON vf.flag_id = fc.flag_id
     WHERE vf.verification_id = v.verification_id
       AND COALESCE(vf.severity_override, fc.default_severity) = 'RED') AS red_count,
    (SELECT COUNT(*) FROM verification_flags vf
     JOIN flags_catalog fc ON vf.flag_id = fc.flag_id
     WHERE vf.verification_id = v.verification_id
       AND COALESCE(vf.severity_override, fc.default_severity) = 'AMBER') AS amber_count
FROM verifications v
JOIN plots p ON v.plot_id = p.plot_id;

-- Pending followups with plot context
CREATE VIEW IF NOT EXISTS v_pending_followups AS
SELECT
    f.followup_id, f.scheduled_date, f.check_type, f.reason, f.priority,
    p.plot_id, p.survey_number, p.village, p.mandal,
    v.overall_verdict AS last_verdict,
    v.verified_at AS last_verified_at
FROM followups f
JOIN plots p ON f.plot_id = p.plot_id
LEFT JOIN verifications v ON f.triggering_verification_id = v.verification_id
WHERE f.status = 'PENDING'
ORDER BY
    CASE f.priority WHEN 'HIGH' THEN 1 WHEN 'NORMAL' THEN 2 ELSE 3 END,
    f.scheduled_date;
