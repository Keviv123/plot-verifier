-- =============================================================================
-- Plot Verifier: Schema Extension v2 — Survey-Number-Indexed Notifications
-- =============================================================================
-- The reference_geo table handles polygon-based geographic data. But the most
-- valuable HYDRAA/HMDA data (FTL notifications, 22-A prohibited list, forest
-- land survey lists) is published as LISTS OF SURVEY NUMBERS, not polygons.
--
-- These tables handle that survey-number-indexed data. A verification becomes
-- a simple indexed lookup: "is (mandal, village, survey_number) in the
-- notified_surveys table?" — fast, deterministic, audit-ready.
--
-- Design principles:
--   1. Lakes table is specific. notification_sources / notified_surveys are
--      generic so the pattern extends to 22-A, forest land, etc.
--   2. Every survey entry links back to the source document so a Red flag
--      can be substantiated in the report with a citation.
--   3. Both FTL-only survey numbers AND buffer-zone survey numbers are
--      tracked, with the zone type stored as a column.
--   4. Notification lifecycle (preliminary -> final) is modelled — a
--      "preliminary" match is Amber, a "final" match is Red.
-- =============================================================================

PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- lakes: one row per notified water body in HMDA jurisdiction
-- -----------------------------------------------------------------------------
-- Sourced from lakes.hmda.gov.in. Lake ID is the canonical identifier HMDA uses.
-- We scrape the master list once, then re-scrape periodically (monthly?) to
-- pick up new final notifications.

CREATE TABLE IF NOT EXISTS lakes (
    lake_id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    hmda_lake_id              TEXT NOT NULL UNIQUE,     -- e.g. "1825", "1000/53", "2700/E/19"
    lake_name                 TEXT NOT NULL,
    village                   TEXT NOT NULL,
    mandal                    TEXT NOT NULL,
    district                  TEXT NOT NULL,
    preliminary_notification_date DATE,
    final_notification_date   DATE,                     -- NULL if not finally notified yet
    -- Document references (filled in by the detail-scrape stage)
    ftl_document_path         TEXT,                     -- local path to downloaded FTL map
    cadastral_document_path   TEXT,                     -- local path to cadastral map
    buffer_zone_document_path TEXT,                     -- local path to survey numbers list
    ftl_document_url          TEXT,                     -- original URL (for re-fetch)
    cadastral_document_url    TEXT,
    buffer_zone_document_url  TEXT,
    -- Extracted metadata (optional, from FTL map document)
    lake_area_acres           REAL,
    bund_length_m             REAL,
    ftl_perimeter_m           REAL,
    centroid_lat              REAL,
    centroid_lng              REAL,
    -- Provenance + scrape state
    first_scraped_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_scraped_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    detail_scrape_status      TEXT NOT NULL DEFAULT 'PENDING' CHECK (detail_scrape_status IN (
        'PENDING',           -- master list only, details not yet fetched
        'DOCS_DOWNLOADED',   -- FTL/cadastral/buffer docs on disk, not yet parsed
        'PARSED',            -- survey numbers extracted successfully
        'PARSE_FAILED',      -- docs downloaded but parsing failed, needs manual help
        'NO_FINAL_NOTIF'     -- skipped because no final notification
    )),
    scrape_notes              TEXT
);

CREATE INDEX IF NOT EXISTS idx_lakes_location ON lakes (mandal, village);
CREATE INDEX IF NOT EXISTS idx_lakes_final ON lakes (final_notification_date) WHERE final_notification_date IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_lakes_scrape_status ON lakes (detail_scrape_status);

-- -----------------------------------------------------------------------------
-- notification_sources: generic registry of notification data sources
-- -----------------------------------------------------------------------------
-- This is the abstraction layer. Every batch of notified survey numbers we
-- ingest (from lakes.hmda.gov.in, from the 22-A portal, from a forest land
-- GO, etc.) gets a row here. notified_surveys references this.
--
-- Letting us extend beyond lakes without schema changes later.

CREATE TABLE IF NOT EXISTS notification_sources (
    source_id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type               TEXT NOT NULL CHECK (source_type IN (
        'HMDA_LAKE_FTL',         -- FTL of a notified lake
        'HMDA_LAKE_BUFFER_30M',  -- 30m buffer around FTL
        'HMDA_LAKE_BUFFER_OTHER',-- other buffers (100m, 200m, etc.)
        'PROHIBITED_22A',         -- Section 22-A prohibited properties list
        'FOREST_LAND',            -- notified forest land survey numbers
        'DEFENCE_LAND',           -- defence/cantonment notified survey numbers
        'ASSIGNED_LAND',          -- assigned/inam land
        'OTHER'
    )),
    -- What this source is a notification for
    lake_id                   INTEGER REFERENCES lakes(lake_id),  -- for lake-based sources
    -- Notification lifecycle
    notification_status       TEXT NOT NULL DEFAULT 'FINAL' CHECK (notification_status IN (
        'PRELIMINARY', 'FINAL', 'WITHDRAWN'
    )),
    notification_date         DATE,                      -- date of the notification itself
    go_number                 TEXT,                      -- Government Order reference
    -- Source document provenance
    source_url                TEXT,                      -- where we fetched this from
    source_document_path      TEXT,                      -- local cached copy
    source_document_sha256    TEXT,                      -- integrity hash
    -- Parsing provenance
    parser_used               TEXT,                      -- e.g. 'pdf_table_v1', 'html_table_v1'
    parser_confidence         TEXT CHECK (parser_confidence IN ('HIGH', 'MEDIUM', 'LOW', 'MANUAL')),
    parse_notes               TEXT,
    -- Lifecycle
    ingested_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    superseded_by             INTEGER REFERENCES notification_sources(source_id),
    is_active                 BOOLEAN NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_notsource_type ON notification_sources (source_type, is_active);
CREATE INDEX IF NOT EXISTS idx_notsource_lake ON notification_sources (lake_id);

-- -----------------------------------------------------------------------------
-- notified_surveys: the actual survey-number lookup table
-- -----------------------------------------------------------------------------
-- THIS IS THE HOT PATH. Every plot verification does an indexed lookup here.
-- The compound index on (mandal, village, survey_number) makes it O(log n).
--
-- Survey numbers in Telangana have messy formats: "123", "123/4", "123/4/A",
-- "123-P", "100/N/001". We store the raw string plus a normalized form.

CREATE TABLE IF NOT EXISTS notified_surveys (
    ns_id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id                 INTEGER NOT NULL REFERENCES notification_sources(source_id),
    -- Location keys (denormalized for fast lookup — avoids JOIN on hot path)
    district                  TEXT NOT NULL,
    mandal                    TEXT NOT NULL,
    village                   TEXT NOT NULL,
    -- The survey number in two forms
    survey_number_raw         TEXT NOT NULL,              -- exactly as published
    survey_number_normalized  TEXT NOT NULL,              -- canonical form for lookup
    -- Optional: how much of this survey is affected?
    extent_description        TEXT,                       -- "Full", "Partial", "0.25 acres"
    extent_area_acres         REAL,                       -- numeric if known
    -- Source provenance (redundant with source_id but speeds up reporting)
    source_type               TEXT NOT NULL,              -- copy of notification_sources.source_type
    notification_status       TEXT NOT NULL,              -- copy of notification_sources.notification_status
    -- Audit
    added_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    notes                     TEXT
);

-- The hot-path lookup index. Normalized survey number is used for matching.
CREATE INDEX IF NOT EXISTS idx_notsurvey_lookup ON notified_surveys (
    mandal, village, survey_number_normalized
);
CREATE INDEX IF NOT EXISTS idx_notsurvey_raw ON notified_surveys (
    mandal, village, survey_number_raw
);
CREATE INDEX IF NOT EXISTS idx_notsurvey_source ON notified_surveys (source_id);

-- -----------------------------------------------------------------------------
-- scraper_runs: audit log of every scrape job
-- -----------------------------------------------------------------------------
-- Because government portals break, get rate-limited, add captchas. Every
-- scrape run logs what happened. Lets us answer "when did we last sync the
-- HMDA lakes list?" and debug failures.

CREATE TABLE IF NOT EXISTS scraper_runs (
    run_id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    scraper_name              TEXT NOT NULL,              -- e.g. 'hmda_lakes_master'
    scraper_version           TEXT NOT NULL,
    started_at                TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at              TIMESTAMP,
    status                    TEXT NOT NULL DEFAULT 'RUNNING' CHECK (status IN (
        'RUNNING', 'SUCCESS', 'PARTIAL', 'FAILED', 'ABORTED'
    )),
    records_processed         INTEGER DEFAULT 0,
    records_added             INTEGER DEFAULT 0,
    records_updated           INTEGER DEFAULT 0,
    records_skipped           INTEGER DEFAULT 0,
    error_message             TEXT,
    run_parameters            TEXT,                       -- JSON of input params
    run_log_path              TEXT                        -- path to detailed log file
);

CREATE INDEX IF NOT EXISTS idx_scraper_runs_name ON scraper_runs (scraper_name, started_at DESC);

-- =============================================================================
-- Views for the hot path: plot -> matching notifications
-- =============================================================================

-- Given a survey number, find all active notifications affecting it.
-- Used by the verification engine when evaluating FTL flags.
--
-- Usage: SELECT * FROM v_active_notifications_for_survey
--        WHERE mandal = ? AND village = ? AND survey_number_normalized = ?
CREATE VIEW IF NOT EXISTS v_active_notifications_for_survey AS
SELECT
    ns.ns_id,
    ns.district,
    ns.mandal,
    ns.village,
    ns.survey_number_raw,
    ns.survey_number_normalized,
    ns.extent_description,
    ns.source_type,
    ns.notification_status,
    nsrc.source_id,
    nsrc.notification_date,
    nsrc.go_number,
    nsrc.source_url,
    nsrc.parser_confidence,
    l.hmda_lake_id,
    l.lake_name,
    l.final_notification_date AS lake_final_notification_date
FROM notified_surveys ns
JOIN notification_sources nsrc ON ns.source_id = nsrc.source_id
LEFT JOIN lakes l ON nsrc.lake_id = l.lake_id
WHERE nsrc.is_active = 1;

-- Summary of scrape state per data source type. Used by the dashboard to show
-- "HMDA Lakes: 847 lakes known, 312 with survey data extracted, last synced 2 days ago"
CREATE VIEW IF NOT EXISTS v_scrape_status_summary AS
SELECT
    'lakes_master' AS data_source,
    COUNT(*) AS total_records,
    SUM(CASE WHEN final_notification_date IS NOT NULL THEN 1 ELSE 0 END) AS finally_notified,
    SUM(CASE WHEN detail_scrape_status = 'PARSED' THEN 1 ELSE 0 END) AS fully_parsed,
    SUM(CASE WHEN detail_scrape_status = 'PARSE_FAILED' THEN 1 ELSE 0 END) AS parse_failed,
    MAX(last_scraped_at) AS last_sync
FROM lakes
UNION ALL
SELECT
    'notified_surveys' AS data_source,
    COUNT(*) AS total_records,
    SUM(CASE WHEN notification_status = 'FINAL' THEN 1 ELSE 0 END) AS finally_notified,
    0 AS fully_parsed,
    0 AS parse_failed,
    MAX(added_at) AS last_sync
FROM notified_surveys;
