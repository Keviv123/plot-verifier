# Plot Verifier — Planning Document

**Last updated:** 18 April 2026
**Status:** Phase 2a (schema extension) + Phase 2b (master scraper) complete.
Pre-detail-scrape — waiting on live master-list run + sample document inspection.

---

## Purpose

This document captures *why* the plot verifier is built the way it is. Code
tells you what; this tells you why. Update it whenever a design decision
changes so future-you can reconstruct the reasoning.

---

## Strategic context

The tool exists to support a specific business strategy: **trust arbitrage
in the Hyderabad plot market.** The Hyderabad plot market runs on information
asymmetry — sellers, agents, and document writers profit from buyers not
knowing what they're buying. The strategy is to be the honest advisor who
will tell a buyer "this plot is shit, walk away" even when it costs the
commission, backed by real data and verification capability.

The software is the artifact that makes this credible. Without verification
reports, an honest advisor is just a guy with opinions. With signed, branded,
data-backed reports, he's the guy who *proves* things.

**Business model:** No SaaS. Personal use only, hosted on local hardware.
Clients are Viv's own future real estate clients.

**Runway:** Viv has full financial independence, so the strategy is insulated
from income pressure — a necessary condition for the strategy's integrity to
hold long-term.

---

## Architectural decisions and their reasoning

### Why SQLite, not PostgreSQL

Single-user tool with no concurrent writers. SQLite is simpler to back up
(one file), simpler to move between machines, and completely sufficient for
the data volumes expected (thousands of verifications over years, not
millions). The WAL journal mode gives us safe concurrent reads during a
write. If scale ever demands it, migrating from SQLite to Postgres is a
bounded project — but it probably never will.

### Why append-only observations

Every time a plot is looked at, a new row goes into `plot_observations`.
Never update, never delete. The diffs between observations are the signal —
"this plot changed status between March and September" is often more
valuable than the current status alone. Append-only also means we can
reconstruct *exactly* what was known at the time of any past verification,
which matters when defending a past judgment or calibrating future ones.

Same pattern as medical records: a prior diagnosis is not deleted when a new
one is added.

### Why client PII is isolated in one table

DPDP Act compliance and operational sanity. If a client ever requests their
data be deleted, it's one row to nullify — the plot and verification data
stays (the plot data is *ours*, not theirs; it's just de-linked from client
identity). Avoids retrofit work later.

### Why flags are versioned

Flag wording and severity assignments will evolve as judgment improves.
Historical reports reference a specific (code, version) pair, so they can
always be reconstructed with their original wording. New flag wordings
don't invalidate old reports.

### Why a separate `verification_flags` table with `severity_override`

Default severity is a property of the flag. But the same flag might warrant
different severity for different buyer profiles — `RRR_ALIGNMENT_CORRIDOR`
is Red for a family building a home, Informational-positive for a
speculator. `severity_override` lets us adjust per-verification without
losing the default.

### Why `reference_geo` lives locally as GeoJSON

Spatial queries are rare and small-scale for our use case. Loading polygons
on demand with Shapely is fine. This avoids bringing in SpatiaLite as a
dependency and keeps the database portable. If spatial query volume ever
grows, SpatiaLite is a drop-in addition.

### Why the follow-up scheduler is first-class

The follow-up system is the engine of the long-term data moat. Every
verification automatically schedules rechecks. Over time, this produces a
longitudinal dataset of how plots evolve that nobody else has. Building this
into the schema from day one (rather than retrofitting later) means it
accumulates data from the first verification onwards.

### Why we track `my_recommendation` as a free-text field on every verification

The verbal-first workflow means most of the value we deliver to clients is
*not* in the PDF — it's in what we tell them face-to-face, especially for
Red-verdict plots where no report gets generated. Without logging verbal
advice, we'd have no way to audit or calibrate our own judgment over time.
Fill this in immediately after client meetings, before rationalisation
sets in.

---

## Flag taxonomy — v1 design notes

**Count:** 45 flags across 6 categories.

**Categories and rationale:**

1. **GEOGRAPHIC** — evaluated against local cached polygons. Cheap, fast,
   and often decisive. This is the "offline brain" — we can flag roughly
   40% of risk factors without touching any portal.

2. **LEGAL_TITLE** — EC, 22-A list, litigation. Medium cost (one or two
   portal scrapes). Most deal-breakers live here.

3. **REGULATORY_APPROVAL** — BuildNow, HMDA layout approvals, LRS status.
   Medium cost. Positive flags (HMDA_APPROVED, etc.) live here too.

4. **OWNERSHIP_CHAIN** — patterns across EC history. Expensive because it
   requires interpreting multiple registered transactions. Includes
   stability signals (`REGISTRATION_GAP_LONG` is POSITIVE) as well as
   fraud patterns.

5. **TRANSACTION_SIGNALS** — about the current offer, not the plot itself.
   Price anomalies, cash components, stamp duty structures.

6. **MARKET_CONTEXT** — positive and informational framing drawn from our
   accumulated verification history. Starts sparse; gets stronger as the
   database grows.

**Severity philosophy:**

- **RED** = "I would not let a client proceed without extraordinary
  justification." Reserved for deal-breakers, not concerns.
- **AMBER** = "Proceed with specific mitigations or deeper diligence."
- **INFORMATIONAL** = "Worth knowing, doesn't change the decision."
- **POSITIVE** = Explicit positive signal. Important for report balance —
  without positive flags, reports feel one-sidedly alarmist.

**Severities explicitly locked for v1.** Revisit after 20-30 real
verifications. Specific severities that are likely to need adjustment:

- `GPA_BASED_SALE` (currently AMBER) — may be too strong in sub-markets
  where GPA sales are the norm. Consider mandal-specific overrides.
- `UNAPPROVED_NO_LRS` (currently RED) — may be too strong for long-hold
  investors. Consider splitting by whether LRS path is viable.
- `RRR_ALIGNMENT_CORRIDOR` (currently AMBER) — severity should depend on
  buyer type (handled via `severity_override` in practice).

---

## What's built so far

### Phase 1 (foundation)

- `db/schema.sql` — 10 tables, 3 views, all indexes
- `db/seed_flags.py` — 45 flags seeded with full verbal templates
- `db/seed_jurisdictions.py` — 46 mandals mapped to HMDA/GHMC/FCDA/DTCP/Cantonment
- `bootstrap.py` — idempotent setup script with `--reset` option
- `tests/smoke_test.py` — end-to-end insert test exercising all tables

### Phase 2a (schema extension — notification tables)

- `db/schema_v2_notifications.sql` — 4 new tables, 2 new views
  - `lakes` — HMDA-notified water bodies with full lifecycle tracking
  - `notification_sources` — generic, extensible to 22-A, forest land, etc.
  - `notified_surveys` — hot-path indexed on `(mandal, village, survey_normalized)`
  - `scraper_runs` — audit log of every scrape job
- **Key insight that shaped the design:** the HMDA Lakes Portal
  (`lakes.hmda.gov.in`) publishes survey-number lists as the authoritative
  data, not polygons. Original plan to OCR HYDRAA PDFs is unnecessary. FTL
  flag evaluation becomes a single indexed SQL lookup.

### Phase 2b (HMDA Lakes master scraper)

- `scrapers/survey_normalize.py` — canonical form for messy survey numbers
  (33/33 tests pass covering formats like `1000/N/005`, `2700/EN/19`)
- `scrapers/hmda_lakes_master.py` — Playwright-based scraper for the master
  list. Two-stage design (shallow list first, per-lake details later on
  demand). Respectful rate-limiting. Resumable via HTML caching.
- `tests/test_hmda_lakes_parser.py` — 25 checks against realistic fixture
- `tests/test_hmda_lakes_upsert.py` — 8 checks covering insert/update/unchanged
  paths plus the critical "new final notification flips status to PENDING"
- `status.py` — dashboard showing DB health and scrape state

---

## What's next (in order)

### Phase 2c: HMDA Lakes detail scraper

**Blocking on fieldwork.** Before writing this, we need to know what
format HMDA publishes the per-lake documents in:

- FTL map — likely a PDF or image of a boundary map
- Cadastral map — likely a PDF showing survey numbers overlaid on the lake
- Synos & Area Effecting — THE critical one. Could be a PDF table, HTML
  table, or scanned image. The scraper we build depends entirely on this.

**Workflow:** run the master scraper, then manually click through to one
lake's three documents in your browser, note what you see, share back.
We then design the appropriate parser (`pdfplumber` for PDF tables,
`beautifulsoup` for HTML, or `pytesseract` for scanned images).

For the survey-number extraction, regardless of source format, the
pipeline will be: raw document → extract text → `split_survey_list()` →
per-number: `expand_range()` if applicable → `normalize_survey_number()`
→ upsert to `notified_surveys` with link back to `notification_sources`.

### Phase 3: Geo-only verdict CLI

With the lakes data loaded, build a CLI that:

1. Takes survey number + mandal + village (or Bhudhaar ID)
2. Looks up jurisdiction
3. Runs all GEOGRAPHIC-category flags, starting with FTL lookups
4. Writes a plot + observation + verification row
5. Outputs an internal verdict view (terminal / local HTML)

This alone is useful — roughly 40% of flags covered offline. Validate the
overall pipeline before adding more scrapers.

### Phase 4: Bhu Bharati scraper

Playwright-based. Manual captcha fallback (pop browser, solve, continue).
Writes to `plot_observations`.

**Key constraint:** build manual-override paths for every field. Some
days the portal will fail, and we need to produce the report anyway.
Same philosophy as clinical workflow fallbacks.

### Phase 5: BuildNow scraper

Same pattern. Zone lookups, approval status.

### Phase 6: Report generator

Jinja + WeasyPrint. Positive-framing template only (verbal-first workflow
means no Red reports ever get generated as PDFs). SHA-256 hash signing.
Branded layout.

### Phase 7: Follow-up scheduler + diff engine

Daily cron reads `followups`, fires rechecks, diffs against previous
observation, writes to `alerts` on material changes. This is when the
data moat activates.

### Phase 8 (later, not soon): ML liquidity scoring

Only after 100+ verifications with known outcomes. Skip entirely until
the training data exists.

---

## Open questions to resolve with real-world input

These need either a land lawyer consultation or field experience to settle:

1. **LRS current status:** is there an active regularization window?
   Recently closed? Expected to reopen? Affects severity of
   `UNAPPROVED_NO_LRS`.

2. **22-A list access:** is the current 22-A list publicly scrapable, or
   does it require SRO visit? Affects automation feasibility.

3. **Bhudhaar ID adoption:** is it mandatory yet? If so, for which
   transaction types? Affects whether we prioritise Bhudhaar-based lookups.

4. **HYDRAA enforcement patterns:** which flags are they actively enforcing
   in 2026? FTL is clear; others may be more variable.

5. **Cantonment boundaries:** which Secunderabad Cantonment boundaries are
   still contested (there have been proposals to merge parts into GHMC)?

6. **Litigation database access:** is there a consolidated searchable
   database of Telangana court cases against property, or does this require
   per-court manual search? Affects `LITIGATION_ACTIVE` feasibility.

---

## Explicit non-goals (resist scope creep)

- **No multi-tenancy.** Single user, single machine. If this changes, most
  of the schema needs rethinking.
- **No consumer-facing UI.** Internal CLI + generated PDFs are sufficient.
- **No SaaS productisation.** We may build one later from the same core
  but the architecture choices here (SQLite, local file paths in the DB,
  manual captcha fallbacks) are explicitly non-SaaS.
- **No automated seller outreach.** That's a separate product (buyer-finder).
- **No ML before 100+ labelled verifications.** Statistical flags are
  vibes-based on small samples.

---

## Backup strategy

Local hardware means disk failure = total data loss. Before any real
verifications are recorded, set up:

1. Daily automated backup of `db/plot_verifier.db` to a second physical
   drive on the same machine.
2. Weekly encrypted backup to a personal cloud drive (Google Drive / OneDrive
   with client-side encryption — the DB has client PII, so DPDP obligations
   apply).
3. Quarterly backup to offline cold storage (external drive, kept
   off-premises).

Document the restore procedure and test it annually.
