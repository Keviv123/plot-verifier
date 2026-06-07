"""
HMDA Lakes Portal detail scraper — downloads per-lake PDFs.

Discovery: the portal exposes PDFs at predictable static URLs of the form:
    https://lakes.hmda.gov.in/hmdalake/<lake_id>_<lake_name>_<doc_type>.pdf

No Playwright needed. Just plain HTTP GETs against the static file server.

However, the filename convention varies across lakes due to inconsistent
uploads over the years. Observed variants:
    "1008_Budda Kunta_SyNo.pdf"               -- underscore, then space in name
    "2800-EN-04_Pellavani_Kunta_SyNo.pdf"     -- underscores throughout
    "2822Komati_Kunta_SyNo.pdf"               -- no underscore after lake id
    "1000/N/005_Foo Bar_SyNo.pdf"             -- lake_id slashes → hyphens

The scraper tries multiple filename variants for each lake and uses the
first one that returns a valid PDF.

Usage on your Bazzite machine:
    # Download all Tier 1 (default)
    python3 scrapers/hmda_lakes_detail.py --tier 1

    # Just one mandal for testing
    python3 scrapers/hmda_lakes_detail.py --mandal Medchal

    # Specific lake IDs (useful for re-testing a failed lake)
    python3 scrapers/hmda_lakes_detail.py --lake-ids 2800-EN-04 2822

    # Full scrape of all PENDING lakes
    python3 scrapers/hmda_lakes_detail.py --all-pending

    # Dry run: report what would be downloaded without downloading
    python3 scrapers/hmda_lakes_detail.py --tier 1 --dry-run

    # Adjust rate limit (default: 2s between lakes)
    python3 scrapers/hmda_lakes_detail.py --tier 1 --delay 3.0

The scraper is resumable. If you kill it and restart, it skips lakes whose
PDFs are already on disk. Safe to run in loops or restart on failure.
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------
SCRAPER_NAME = "hmda_lakes_detail"
SCRAPER_VERSION = "1.0.0"
BASE_URL = "https://lakes.hmda.gov.in/hmdalake/"
DB_PATH = Path(__file__).resolve().parent.parent / "db" / "plot_verifier.db"
PDF_STORE = Path(__file__).resolve().parent.parent / "reference_data" / "hmda_lakes_pdfs"
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# The three document types per lake, in (url_suffix, local_filename) form.
DOC_TYPES = [
    ("SyNo",      "SyNo.pdf"),       # THE ONE THAT MATTERS — survey numbers
    ("FTL",       "FTL.pdf"),        # FTL boundary map with GPS coords
    ("CADASTRAL", "CADASTRAL.pdf"),  # cadastral map (survey numbers overlaid visually)
]

# Respect the server. 2s between lakes = 3 PDFs in ~3-6 seconds per lake.
DEFAULT_DELAY_SECONDS = 2.0
# Max retries per PDF before giving up on that one
MAX_RETRIES = 2
# HTTP request timeout
REQUEST_TIMEOUT = 30

USER_AGENT = (
    "PlotVerifier/1.0 (personal research tool; respectful crawler; "
    "contact: configured locally)"
)

# Tier 1 mandals (core catchment — highest-priority scrape)
TIER_1_MANDALS = [
    "Medchal", "Shamirpet", "Kandukur", "Ibrahimpatnam", "Keesara",
    "Abdullapurmet", "Maheswaram", "Serilingampally", "Shamshabad",
    "Ghatkesar",
]

# Tier 2 mandals (scrape next)
TIER_2_MANDALS = [
    "Jinnaram", "Patancheruvu", "Shabad", "Gummadidala", "Kothur",
    "Nandigama", "Shaikpet", "Choutuppal",
]


# -----------------------------------------------------------------------------
# Filename variant generation
# -----------------------------------------------------------------------------
def candidate_filenames(lake_id: str, lake_name: str, doc_type: str) -> list[str]:
    """
    Generate candidate filenames to try, in order of likelihood.

    Lake IDs can contain slashes which aren't valid in URLs — HMDA seems to
    convert them to hyphens. We generate both forms just in case.

    Lake names may contain spaces which in URLs appear as %20 or _.
    """
    # Lake ID: both slash and hyphen variants
    id_variants = [lake_id]
    if "/" in lake_id:
        id_variants.append(lake_id.replace("/", "-"))

    # Lake name: space and underscore variants, plus a "no separator after id" variant
    name_variants = [
        lake_name,                           # as-is (may have spaces)
        lake_name.replace(" ", "_"),         # spaces → underscores
    ]

    candidates = []
    seen = set()
    for lid in id_variants:
        for lname in name_variants:
            # Standard: ID_NAME_TYPE
            fname = f"{lid}_{lname}_{doc_type}.pdf"
            if fname not in seen:
                seen.add(fname)
                candidates.append(fname)
            # No-underscore variant: IDNAME_TYPE (e.g. "2822Komati_Kunta")
            fname2 = f"{lid}{lname}_{doc_type}.pdf"
            if fname2 not in seen:
                seen.add(fname2)
                candidates.append(fname2)
    return candidates


def filename_to_url(filename: str) -> str:
    """Construct the full URL, properly encoding spaces and special characters."""
    return BASE_URL + urllib.parse.quote(filename)


# -----------------------------------------------------------------------------
# Download logic
# -----------------------------------------------------------------------------
@dataclass
class DownloadResult:
    success: bool
    url_used: Optional[str] = None
    local_path: Optional[Path] = None
    http_status: Optional[int] = None
    error: Optional[str] = None
    bytes_downloaded: int = 0


def try_download_pdf(
    session: requests.Session,
    candidates: list[str],
    target_path: Path,
    dry_run: bool = False,
) -> DownloadResult:
    """
    Try each candidate URL until one returns a valid PDF.

    Uses HEAD first to check existence without downloading. Only performs
    full GET on the first candidate that passes HEAD.
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)

    last_status = None
    for filename in candidates:
        url = filename_to_url(filename)

        try:
            # HEAD to check existence
            head = session.head(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            last_status = head.status_code

            if head.status_code != 200:
                continue

            content_type = head.headers.get("Content-Type", "").lower()
            if "pdf" not in content_type:
                # Some servers return 200 with an HTML error page
                logging.debug("Non-PDF content-type at %s: %s", url, content_type)
                continue

            if dry_run:
                return DownloadResult(success=True, url_used=url,
                                      local_path=target_path, http_status=200)

            # Full download
            resp = session.get(url, timeout=REQUEST_TIMEOUT, stream=True)
            resp.raise_for_status()

            bytes_written = 0
            with open(target_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        bytes_written += len(chunk)

            # Sanity check: PDFs start with "%PDF-"
            with open(target_path, "rb") as f:
                magic = f.read(5)
            if magic != b"%PDF-":
                target_path.unlink(missing_ok=True)
                return DownloadResult(
                    success=False,
                    url_used=url,
                    http_status=200,
                    error=f"Downloaded file isn't a PDF (magic bytes: {magic!r})",
                )

            return DownloadResult(success=True, url_used=url,
                                  local_path=target_path,
                                  http_status=200,
                                  bytes_downloaded=bytes_written)

        except requests.RequestException as e:
            last_status = None
            logging.debug("Request error at %s: %s", url, e)
            continue

    return DownloadResult(
        success=False,
        http_status=last_status,
        error=f"None of {len(candidates)} URL variants returned a PDF",
    )


def download_lake_pdfs(
    session: requests.Session,
    lake_id: str,
    lake_name: str,
    dry_run: bool = False,
) -> dict[str, DownloadResult]:
    """Download all 3 document types for one lake. Returns results keyed by doc type."""
    lake_dir = PDF_STORE / sanitize_dirname(lake_id)
    results = {}

    for doc_type, local_filename in DOC_TYPES:
        target = lake_dir / local_filename

        # Idempotent: skip if already on disk
        if target.exists() and target.stat().st_size > 0:
            results[doc_type] = DownloadResult(
                success=True,
                local_path=target,
                error="already on disk, skipped",
            )
            continue

        candidates = candidate_filenames(lake_id, lake_name, doc_type)
        result = try_download_pdf(session, candidates, target, dry_run=dry_run)
        results[doc_type] = result

        # Small pause between the 3 PDFs for a given lake too (gentler)
        time.sleep(0.5)

    return results


def sanitize_dirname(lake_id: str) -> str:
    """Convert a lake ID like '2800/EN/04' into a safe directory name."""
    return lake_id.replace("/", "-").replace(" ", "_")


# -----------------------------------------------------------------------------
# DB integration
# -----------------------------------------------------------------------------
def select_target_lakes(
    conn: sqlite3.Connection,
    tier: Optional[int] = None,
    mandals: Optional[list[str]] = None,
    lake_ids: Optional[list[str]] = None,
    all_pending: bool = False,
    limit: Optional[int] = None,
) -> list[tuple[str, str, str, str]]:
    """
    Return list of (hmda_lake_id, lake_name, mandal, district) to process.

    Only lakes with detail_scrape_status = 'PENDING' (i.e. have a final
    notification and docs haven't been fetched yet).
    """
    cur = conn.cursor()

    if lake_ids:
        placeholders = ",".join("?" * len(lake_ids))
        cur.execute(
            f"""
            SELECT hmda_lake_id, lake_name, mandal, district
            FROM lakes
            WHERE hmda_lake_id IN ({placeholders})
            ORDER BY mandal, hmda_lake_id
            """,
            lake_ids,
        )
    elif tier == 1:
        placeholders = ",".join("?" * len(TIER_1_MANDALS))
        cur.execute(
            f"""
            SELECT hmda_lake_id, lake_name, mandal, district
            FROM lakes
            WHERE detail_scrape_status = 'PENDING'
              AND mandal IN ({placeholders})
            ORDER BY mandal, hmda_lake_id
            """,
            TIER_1_MANDALS,
        )
    elif tier == 2:
        placeholders = ",".join("?" * len(TIER_2_MANDALS))
        cur.execute(
            f"""
            SELECT hmda_lake_id, lake_name, mandal, district
            FROM lakes
            WHERE detail_scrape_status = 'PENDING'
              AND mandal IN ({placeholders})
            ORDER BY mandal, hmda_lake_id
            """,
            TIER_2_MANDALS,
        )
    elif mandals:
        placeholders = ",".join("?" * len(mandals))
        cur.execute(
            f"""
            SELECT hmda_lake_id, lake_name, mandal, district
            FROM lakes
            WHERE detail_scrape_status = 'PENDING'
              AND mandal IN ({placeholders})
            ORDER BY mandal, hmda_lake_id
            """,
            mandals,
        )
    elif all_pending:
        cur.execute(
            """
            SELECT hmda_lake_id, lake_name, mandal, district
            FROM lakes
            WHERE detail_scrape_status = 'PENDING'
            ORDER BY mandal, hmda_lake_id
            """
        )
    else:
        return []

    rows = cur.fetchall()
    if limit:
        rows = rows[:limit]
    return rows


def update_lake_scrape_result(
    conn: sqlite3.Connection,
    hmda_lake_id: str,
    results: dict[str, DownloadResult],
) -> None:
    """Update the lake row after downloads. Sets paths for successful downloads
    and adjusts detail_scrape_status based on whether SyNo was obtained."""
    ftl = results.get("FTL")
    cad = results.get("CADASTRAL")
    syno = results.get("SyNo")

    # Only advance status to DOCS_DOWNLOADED if the SyNo PDF is on disk
    # (without it, we can't extract survey numbers — the lake is useless for
    # our purposes).
    now = datetime.utcnow().isoformat(timespec="seconds")
    if syno and syno.success and syno.local_path and syno.local_path.exists():
        new_status = "DOCS_DOWNLOADED"
    else:
        # Keep it as PENDING so future runs retry. But leave a note.
        new_status = "PENDING"

    notes_parts = []
    for doc_type, result in results.items():
        if result.success:
            notes_parts.append(f"{doc_type}:OK")
        else:
            notes_parts.append(f"{doc_type}:FAIL({result.error or '?'})")
    notes = "; ".join(notes_parts)

    def path_or_none(r):
        return str(r.local_path) if (r and r.success and r.local_path) else None

    conn.execute(
        """
        UPDATE lakes
        SET detail_scrape_status = ?,
            ftl_document_path = COALESCE(?, ftl_document_path),
            cadastral_document_path = COALESCE(?, cadastral_document_path),
            buffer_zone_document_path = COALESCE(?, buffer_zone_document_path),
            ftl_document_url = COALESCE(?, ftl_document_url),
            cadastral_document_url = COALESCE(?, cadastral_document_url),
            buffer_zone_document_url = COALESCE(?, buffer_zone_document_url),
            last_scraped_at = ?,
            scrape_notes = ?
        WHERE hmda_lake_id = ?
        """,
        (
            new_status,
            path_or_none(ftl),
            path_or_none(cad),
            path_or_none(syno),
            ftl.url_used if ftl and ftl.success else None,
            cad.url_used if cad and cad.success else None,
            syno.url_used if syno and syno.success else None,
            now,
            notes,
            hmda_lake_id,
        ),
    )


# -----------------------------------------------------------------------------
# Main run
# -----------------------------------------------------------------------------
def run(
    tier: Optional[int] = None,
    mandals: Optional[list[str]] = None,
    lake_ids: Optional[list[str]] = None,
    all_pending: bool = False,
    limit: Optional[int] = None,
    delay_seconds: float = DEFAULT_DELAY_SECONDS,
    dry_run: bool = False,
) -> dict:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PDF_STORE.mkdir(parents=True, exist_ok=True)

    log_file = LOG_DIR / f"hmda_lakes_detail_{int(time.time())}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_file), logging.StreamHandler()],
    )

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")

    # Record the scrape run
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO scraper_runs (scraper_name, scraper_version, status,
                                  run_parameters, run_log_path)
        VALUES (?, ?, 'RUNNING', ?, ?)
        """,
        (SCRAPER_NAME, SCRAPER_VERSION,
         json.dumps({
             "tier": tier, "mandals": mandals, "lake_ids": lake_ids,
             "all_pending": all_pending, "limit": limit,
             "delay_seconds": delay_seconds, "dry_run": dry_run,
         }),
         str(log_file)),
    )
    run_id = cur.lastrowid
    conn.commit()

    targets = select_target_lakes(conn, tier=tier, mandals=mandals,
                                  lake_ids=lake_ids, all_pending=all_pending,
                                  limit=limit)
    logging.info("Selected %d lakes to process", len(targets))
    if not targets:
        logging.warning("No lakes matched selection criteria. Exiting.")
        return {"processed": 0, "success": 0, "fail": 0}

    counts = {"processed": 0, "success": 0, "partial": 0, "fail": 0,
              "syno_obtained": 0}

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    start_time = time.time()
    try:
        for i, (lake_id, lake_name, mandal, district) in enumerate(targets, 1):
            elapsed = time.time() - start_time
            eta_sec = (elapsed / i) * (len(targets) - i) if i > 0 else 0
            logging.info(
                "[%d/%d] %s / %s / %s — %s (ETA %.0fs)",
                i, len(targets), district, mandal, lake_id, lake_name, eta_sec,
            )

            results = download_lake_pdfs(session, lake_id, lake_name, dry_run=dry_run)

            for doc_type, r in results.items():
                if r.success:
                    note = "already on disk" if r.error == "already on disk, skipped" else f"{r.bytes_downloaded or 0}B"
                    logging.info("    %s: OK (%s)", doc_type, note)
                else:
                    logging.warning("    %s: FAIL (%s)", doc_type, r.error)

            if not dry_run:
                update_lake_scrape_result(conn, lake_id, results)
                conn.commit()

            syno_ok = results.get("SyNo") and results["SyNo"].success
            n_success = sum(1 for r in results.values() if r.success)

            counts["processed"] += 1
            if syno_ok:
                counts["syno_obtained"] += 1
            if n_success == 3:
                counts["success"] += 1
            elif n_success > 0:
                counts["partial"] += 1
            else:
                counts["fail"] += 1

            # Rate limit between lakes
            if i < len(targets):
                time.sleep(delay_seconds)

        final_status = "SUCCESS"
        error_message = None
    except KeyboardInterrupt:
        logging.warning("Interrupted by user. Progress saved.")
        final_status = "ABORTED"
        error_message = "KeyboardInterrupt"
    except Exception as e:
        logging.exception("Scraper failed")
        final_status = "FAILED"
        error_message = str(e)

    cur.execute(
        """
        UPDATE scraper_runs
        SET status = ?, completed_at = ?, records_processed = ?,
            records_added = ?, records_updated = ?, records_skipped = ?,
            error_message = ?
        WHERE run_id = ?
        """,
        (final_status, datetime.utcnow().isoformat(timespec="seconds"),
         counts["processed"], counts["syno_obtained"],
         counts["success"] + counts["partial"], counts["fail"],
         error_message, run_id),
    )
    conn.commit()
    conn.close()

    logging.info("=== Scrape complete ===")
    logging.info("Processed:       %d", counts["processed"])
    logging.info("All 3 PDFs OK:   %d", counts["success"])
    logging.info("Partial (1-2):   %d", counts["partial"])
    logging.info("All failed:      %d", counts["fail"])
    logging.info("SyNo obtained:   %d  (this is the one that matters)",
                 counts["syno_obtained"])
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Download HMDA lake PDFs")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tier", type=int, choices=[1, 2],
                       help="Scrape lakes in a specific priority tier")
    group.add_argument("--mandal", action="append",
                       help="Specific mandal(s); repeat flag for multiple")
    group.add_argument("--lake-ids", nargs="+",
                       help="Specific lake IDs")
    group.add_argument("--all-pending", action="store_true",
                       help="Scrape all PENDING lakes (everything)")
    parser.add_argument("--limit", type=int,
                        help="Stop after N lakes (for testing)")
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY_SECONDS,
                        help=f"Seconds between lakes (default {DEFAULT_DELAY_SECONDS})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be downloaded; don't save")
    args = parser.parse_args()

    counts = run(
        tier=args.tier,
        mandals=args.mandal,
        lake_ids=args.lake_ids,
        all_pending=args.all_pending,
        limit=args.limit,
        delay_seconds=args.delay,
        dry_run=args.dry_run,
    )
    return 0 if counts["processed"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
