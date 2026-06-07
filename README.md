# Plot Verifier

Personal tool for verifying Hyderabad plot purchases. Not a SaaS, not a
product — a private instrument for honest advisory work.

See `PLANNING.md` for the full design rationale and roadmap.

## Status

- [x] Phase 1: Foundation schema + flag taxonomy + jurisdiction map
- [x] Phase 2a: Notification schema extension (lakes, notified_surveys)
- [x] Phase 2b: HMDA Lakes master scraper (needs live-portal run)
- [ ] Phase 2c: HMDA Lakes detail scraper (per-lake documents)
- [ ] Phase 3: Geo-only verdict CLI
- [ ] Phase 4: Bhu Bharati scraper
- [ ] Phase 5: BuildNow scraper
- [ ] Phase 6: Report generator
- [ ] Phase 7: Follow-up scheduler + diff engine

## Quick start

```bash
# Build the foundation (schema + seed data)
python3 bootstrap.py

# Run all tests (no network required)
python3 tests/smoke_test.py
python3 tests/test_hmda_lakes_parser.py
python3 tests/test_hmda_lakes_upsert.py
python3 scrapers/survey_normalize.py

# See current DB status
python3 status.py
```

To rebuild the DB from scratch (destructive — wipes all verification history):

```bash
python3 bootstrap.py --reset
```

## Running the HMDA Lakes scraper

The scraper needs Playwright. On your Bazzite machine:

```bash
# One-time setup
pip install playwright beautifulsoup4 lxml
playwright install chromium

# First run — headful so you can watch it work and intervene if needed
python3 scrapers/hmda_lakes_master.py

# Subsequent runs — headless is fine
python3 scrapers/hmda_lakes_master.py --headless

# Re-parse cached HTML without re-scraping (useful after parser updates)
python3 scrapers/hmda_lakes_master.py --from-cache

# Dry run — scrape but don't write to DB
python3 scrapers/hmda_lakes_master.py --dry-run
```

The scraper caches every page's raw HTML to
`reference_data/hmda_lakes_cache/`. If parsing fails or the portal
structure changes, the cached files let you fix the parser without
re-hitting the server.

### What to expect on first run

The HMDA portal has ~20-30 pages of lakes. At 2 seconds per page, a full
scrape takes a few minutes. You'll see each page cached as
`page_001.html`, `page_002.html`, etc.

After completion, `python3 status.py` shows how many lakes are in the DB
and how many have final notifications (the ones with survey number
documents ready for the detail scrape in Phase 2c).

## Directory layout

```
plot_verifier/
├── bootstrap.py                    # One-command DB setup
├── status.py                       # DB status dashboard
├── PLANNING.md                     # Design rationale
├── db/
│   ├── schema.sql                  # Phase 1: foundation (10 tables)
│   ├── schema_v2_notifications.sql # Phase 2: lakes + surveys (4 tables)
│   ├── seed_flags.py               # Flag taxonomy (45 flags)
│   ├── seed_jurisdictions.py       # Mandal → authority map
│   └── plot_verifier.db            # SQLite database (gitignored)
├── scrapers/
│   ├── survey_normalize.py         # Survey number canonicalisation
│   └── hmda_lakes_master.py        # HMDA lakes portal scraper
├── reference_data/
│   └── hmda_lakes_cache/           # Cached scrape HTML (gitignored)
├── reports/                        # Generated PDFs (gitignored)
├── logs/                           # Scrape logs (gitignored)
└── tests/
    ├── smoke_test.py               # Foundation constraint test
    ├── test_hmda_lakes_parser.py   # Parser against fixture HTML
    └── test_hmda_lakes_upsert.py   # DB upsert logic test
```

## Next steps

**Run the master scraper first.** Get the full list of HMDA-notified lakes
into your local DB.

**Then inspect one lake's documents.** Pick a lake in your target area
(e.g. something in Medchal or Serilingampally) that has a final
notification date. Manually download its FTL, Cadastral, and Synos (buffer
zone) documents via the portal. Note what format they come in — PDF, HTML
table, or scanned image. That determines the Phase 2c parser design.

When you come back with the scrape done and a sample document inspected,
we'll build the detail scraper with the right parser for whatever format
HMDA actually uses.
