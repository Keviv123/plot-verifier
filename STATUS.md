# Plot Verifier — Project Status

Last updated: April 19, 2026 (resumed June 2026)

## Quick orientation

This is a personal plot verification tool for Hyderabad real estate. Single-user,
runs on your local hardware. Data sources scraped from HMDA / Bhu Bharati /
BuildNow. Vision-model extraction is local-only via LM Studio (Gemma 4 26B A4B
or equivalent on your 7900 XTX).

Trust-arbitrage business model: free verification for sellers (commission-only),
honest advice to buyers, build proprietary dataset over 12-18 months.

## Where you left off

You were validating Phase 2d (SyNo PDF extraction) against the Pellavani Kunta
test lake. Progress sequence on that one PDF:

  1. First run: 9/15 rows, garbage content (lake/village swapped, hallucinated
     abstract). Cause: pdf2image rendered the document sideways and the model
     was trying to read rotated text.

  2. After rotation fix: 15/15 rows extracted, accurate content, but zone
     classification drifted partway down — 5 FTL rows ended up in BUFFER.

  3. After prompt patch (current state): identification fields perfect
     (PELLAVANI KUNTA / DUNDIGAL / GANDIMAISAMMA DUNDIGAL), abstract perfect
     (all 6 fields match ground truth), but 3 FTL rows still drift into BUFFER:

         356 | 0-06 | Patta              ← should be FTL
         325 | 1-09 | Govt Land(Ceiling) ← should be FTL
         324 | 0-30 | Govt Land(Ceiling) ← should be FTL

     Sum-check delta is exactly 2.125 acres on both sides — mathematical
     confirmation those 3 rows are the only remaining bug.

  4. NEXT STEP: one more prompt iteration targeting the residual zone drift,
     OR test on the 7900 XTX with a larger/better model (Gemma 4 26B A4B at
     Q8, or Qwen 2.5 VL 32B).

## Current architecture

- **db/plot_verifier.db** — SQLite, 10 tables, 45 flags, 46 mandals mapped.
  Has 2,949 HMDA lakes from master scrape, 1,283 finally-notified.

- **scrapers/hmda_lakes_master.py** — Phase 2b, EXECUTED. Playwright-based.
- **scrapers/hmda_lakes_detail.py** — Phase 2c, EXECUTED on sample lakes.
  Direct HTTP GETs against the discovered URL pattern. No Playwright needed.

- **extraction/** — Phase 2d, IN PROGRESS.
    - schema.py        : SyNoExtraction dataclasses, acres-guntas math
    - prompt.py        : extraction prompt (current version has all patches)
    - backends.py      : LMStudio + Anthropic pluggable backends
    - validate.py      : objective confidence (sum-check, format, completeness)
    - pipeline.py      : orchestrator with manifest-based resumability
    - ground_truth.py  : hand-transcription comparison tool
    - check_lmstudio.py: LM Studio sanity check (run this first)

## To resume

On your Windows machine:

    # 1. Verify your LM Studio setup
    python3 -m extraction.check_lmstudio

    # 2. Make sure the manifest doesn't have stale state
    Remove-Item reference_data\hmda_lakes_extractions\manifest.json

    # 3. Run extraction on the test lake
    python3 -m extraction.pipeline --lake-ids "2800/EN/04"

    # 4. Inspect the extraction.json
    cat reference_data\hmda_lakes_extractions\2800-EN-04\extraction.json

Success looks like:
  - n_surveys_ftl: 10
  - n_surveys_buffer: 5
  - validation.confidence: "HIGH"
  - SUM_CHECK_FTL passes (computed_ftl_sum ≈ 18.625, abstract_ftl_sum = 18.625)

## Phases pending after 2d

- Phase 3: Geo-only verdict CLI — verify a plot against lake data offline
- Phase 4: Bhu Bharati scraper (title/EC)
- Phase 5: BuildNow scraper (approvals/zoning)
- Phase 6: Report generator (Jinja + WeasyPrint, positive-framing only)
- Phase 7: Follow-up scheduler + diff engine + alerts

## Important locked decisions

- SQLite + local files, NOT Postgres/cloud
- Append-only plot_observations table (diffs are the signal)
- Two-tier auto-accept: HIGH/MEDIUM → DB, LOW/REVIEW_REQUIRED → JSON for review
- Verbal-first for bad plots (only Green PDFs leave the machine)
- Tier-based scraping: Tier 1 = ~400 high-catchment lakes, then Tier 2 = ~200
- No ML until 100+ labelled verifications accumulated
- Local-only inference; Anthropic API code present but unused by your choice
