"""
HMDA Lakes Portal scraper — master list.

This scrapes the master list from https://lakes.hmda.gov.in/ which shows every
notified water body in HMDA jurisdiction with metadata: district, mandal,
village, lake ID, lake name, preliminary notification date, and final
notification date.

This is the SHALLOW scrape. It populates the `lakes` table with metadata for
every lake but does NOT fetch the FTL/cadastral/buffer zone documents.
Those come later in the detail-scrape phase, and only for lakes in villages
you're actively verifying plots in.

Design:
    - Playwright with headless Chromium (the portal uses ASP.NET __doPostBack)
    - Pagination is handled by clicking through all pages
    - Every page's HTML is cached to disk before parsing, so we can re-parse
      without re-scraping
    - Upsert: if a lake_id already exists, update only changed fields
    - Scrape run logged to scraper_runs table with full audit trail

Usage:
    # First run — populates from scratch
    python3 scrapers/hmda_lakes_master.py

    # Re-run — only updates lakes whose metadata has changed (e.g. new final
    # notification dates) and adds newly notified lakes
    python3 scrapers/hmda_lakes_master.py

    # Dry run — scrape but don't write to DB (useful for testing)
    python3 scrapers/hmda_lakes_master.py --dry-run

    # Parse from cached HTML only — skip the scrape entirely
    python3 scrapers/hmda_lakes_master.py --from-cache

Prerequisites on your machine:
    pip install playwright beautifulsoup4 lxml
    playwright install chromium

The scraper runs headful by default on first use (so you can watch it and
intervene if a captcha appears). Set HEADLESS=1 env var to run headless
once you're confident it's reliable.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, Optional

# Lazy imports for Playwright and BS4 so module can be imported for tests
# without the scraping deps being installed.


# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------
SCRAPER_NAME = "hmda_lakes_master"
SCRAPER_VERSION = "1.0.0"
PORTAL_URL = "https://lakes.hmda.gov.in/"
DB_PATH = Path(__file__).resolve().parent.parent / "db" / "plot_verifier.db"
CACHE_DIR = Path(__file__).resolve().parent.parent / "reference_data" / "hmda_lakes_cache"
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Respect the server. 2s between pagination clicks.
PAGE_DELAY_SECONDS = 2.0
# Maximum pages to scrape per run (safety limit; portal has maybe 20-30 pages)
MAX_PAGES = 100
# User agent identifies us honestly
USER_AGENT = (
    "PlotVerifier/1.0 (personal research tool; respectful crawler; "
    "contact: configured locally)"
)


# -----------------------------------------------------------------------------
# Data model
# -----------------------------------------------------------------------------
@dataclass
class LakeRow:
    """One row as parsed from the HMDA lakes list."""
    hmda_lake_id: str
    lake_name: str
    village: str
    mandal: str
    district: str
    preliminary_notification_date: Optional[date]
    final_notification_date: Optional[date]
    has_buffer_document: bool  # whether the 'Synos' button exists
    source_page_number: int    # which pagination page this came from

    def to_dict(self) -> dict:
        d = asdict(self)
        # date objects don't JSON serialise by default
        d["preliminary_notification_date"] = (
            self.preliminary_notification_date.isoformat()
            if self.preliminary_notification_date else None
        )
        d["final_notification_date"] = (
            self.final_notification_date.isoformat()
            if self.final_notification_date else None
        )
        return d


# -----------------------------------------------------------------------------
# Date parsing: HMDA uses "DD-MM-YYYY" format
# -----------------------------------------------------------------------------
def parse_hmda_date(raw: str) -> Optional[date]:
    """Parse HMDA's 'DD-MM-YYYY' date format. Returns None on empty/invalid."""
    if not raw:
        return None
    s = raw.strip()
    if not s:
        return None
    # HMDA format: DD-MM-YYYY
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$", s)
    if not m:
        return None
    try:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return date(year, month, day)
    except ValueError:
        return None


# -----------------------------------------------------------------------------
# HTML parsing: works on any HTML matching the HMDA lakes table structure
# -----------------------------------------------------------------------------
def parse_lakes_table(html: str, page_number: int) -> list[LakeRow]:
    """
    Parse the HMDA lakes list HTML and return one LakeRow per lake.

    Table columns (in order):
        Sno | District | Mandal | Village | Name of the lake | LakeID |
        Date of Preliminary Notification | Date of Final Notification |
        FTL (button) | CADASTRAL (button) | Synos & Area (button, conditional)

    Pure function, testable without a live browser.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    # The main data table has id 'gv_showlakes' (ASP.NET GridView pattern)
    table = soup.find("table", id=re.compile(r"gv_showlakes", re.IGNORECASE))
    if not table:
        # Fallback: any table with a recognisable header
        for t in soup.find_all("table"):
            headers = [th.get_text(strip=True) for th in t.find_all("th")]
            if "LakeID" in headers or "Name of the lake" in headers:
                table = t
                break

    if not table:
        raise RuntimeError(
            "Could not find lakes table in HTML. Portal structure may have "
            "changed — inspect cached HTML at cache dir."
        )

    rows = []
    for tr in table.find_all("tr"):
        cells = tr.find_all("td")
        if len(cells) < 10:
            continue  # header or malformed row

        def cell_text(idx: int) -> str:
            return cells[idx].get_text(strip=True) if idx < len(cells) else ""

        sno = cell_text(0)
        if not sno.isdigit():
            continue  # skip non-data rows

        district = cell_text(1)
        mandal = cell_text(2)
        village = cell_text(3)
        lake_name = cell_text(4)
        lake_id = cell_text(5)
        prelim_raw = cell_text(6)
        final_raw = cell_text(7)
        # cells[8], [9], [10] are the FTL / Cadastral / Synos buttons
        # Synos button only exists when final notification has been issued
        synos_cell = cells[10] if len(cells) > 10 else None
        has_buffer = bool(
            synos_cell
            and synos_cell.find("a")  # has a link, not empty
        )

        if not lake_id or not lake_name:
            continue

        rows.append(LakeRow(
            hmda_lake_id=lake_id,
            lake_name=lake_name,
            village=village,
            mandal=mandal,
            district=district,
            preliminary_notification_date=parse_hmda_date(prelim_raw),
            final_notification_date=parse_hmda_date(final_raw),
            has_buffer_document=has_buffer,
            source_page_number=page_number,
        ))

    return rows


# -----------------------------------------------------------------------------
# Database upsert
# -----------------------------------------------------------------------------
def upsert_lake(conn: sqlite3.Connection, lake: LakeRow) -> str:
    """
    Insert or update a lake row. Returns 'added', 'updated', or 'unchanged'.
    """
    cur = conn.cursor()
    cur.execute(
        "SELECT lake_id, lake_name, village, mandal, district, "
        "preliminary_notification_date, final_notification_date "
        "FROM lakes WHERE hmda_lake_id = ?",
        (lake.hmda_lake_id,),
    )
    existing = cur.fetchone()

    now = datetime.utcnow().isoformat(timespec="seconds")

    if existing is None:
        cur.execute(
            """
            INSERT INTO lakes (
                hmda_lake_id, lake_name, village, mandal, district,
                preliminary_notification_date, final_notification_date,
                first_scraped_at, last_scraped_at, detail_scrape_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lake.hmda_lake_id, lake.lake_name, lake.village, lake.mandal,
                lake.district,
                lake.preliminary_notification_date.isoformat()
                    if lake.preliminary_notification_date else None,
                lake.final_notification_date.isoformat()
                    if lake.final_notification_date else None,
                now, now,
                "PENDING" if lake.final_notification_date else "NO_FINAL_NOTIF",
            ),
        )
        return "added"

    # Check what's changed
    (_, existing_name, existing_village, existing_mandal, existing_district,
     existing_prelim, existing_final) = existing

    new_prelim = (lake.preliminary_notification_date.isoformat()
                  if lake.preliminary_notification_date else None)
    new_final = (lake.final_notification_date.isoformat()
                 if lake.final_notification_date else None)

    changed = (
        lake.lake_name != existing_name
        or lake.village != existing_village
        or lake.mandal != existing_mandal
        or lake.district != existing_district
        or new_prelim != existing_prelim
        or new_final != existing_final
    )

    if not changed:
        cur.execute(
            "UPDATE lakes SET last_scraped_at = ? WHERE hmda_lake_id = ?",
            (now, lake.hmda_lake_id),
        )
        return "unchanged"

    # Update with new data. Flip detail_scrape_status to PENDING if final
    # notification date just got set (means we now need to fetch the buffer
    # zone document).
    new_status_clause = ""
    new_status_params: tuple = ()
    if existing_final is None and new_final is not None:
        new_status_clause = ", detail_scrape_status = ?"
        new_status_params = ("PENDING",)

    cur.execute(
        f"""
        UPDATE lakes
        SET lake_name = ?, village = ?, mandal = ?, district = ?,
            preliminary_notification_date = ?, final_notification_date = ?,
            last_scraped_at = ?{new_status_clause}
        WHERE hmda_lake_id = ?
        """,
        (
            lake.lake_name, lake.village, lake.mandal, lake.district,
            new_prelim, new_final, now, *new_status_params,
            lake.hmda_lake_id,
        ),
    )
    return "updated"


# -----------------------------------------------------------------------------
# Scrape logic
# -----------------------------------------------------------------------------
def scrape_all_pages(
    cache_dir: Path,
    headless: bool = False,
    max_pages: int = MAX_PAGES,
) -> Iterator[tuple[int, str]]:
    """
    Navigate through all pagination pages of the HMDA lakes portal.

    Yields (page_number, html_content) tuples. Caches each page's HTML to disk
    so re-parsing doesn't require re-scraping.
    """
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError

    cache_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        try:
            context = browser.new_context(user_agent=USER_AGENT)
            page = context.new_page()
            page.set_default_timeout(30000)

            logging.info("Navigating to %s", PORTAL_URL)
            page.goto(PORTAL_URL, wait_until="networkidle")

            page_number = 1
            while page_number <= max_pages:
                # Wait for the grid to be visible
                try:
                    page.wait_for_selector("table[id*='gv_showlakes']",
                                           state="attached", timeout=20000)
                except PWTimeoutError:
                    logging.warning("Grid selector not found on page %d — "
                                    "stopping", page_number)
                    break

                html = page.content()

                # Cache this page
                cache_file = cache_dir / f"page_{page_number:03d}.html"
                cache_file.write_text(html, encoding="utf-8")
                logging.info("Cached page %d to %s", page_number, cache_file)

                yield page_number, html

                # Try to click the "next page" link. HMDA uses standard ASP.NET
                # pagination with page number links at the bottom.
                next_link = page.query_selector(
                    f"a[href*='Page${page_number + 1}']"
                )
                if not next_link:
                    logging.info("No next-page link found after page %d — "
                                 "assuming end of results", page_number)
                    break

                logging.info("Advancing to page %d...", page_number + 1)
                next_link.click()
                time.sleep(PAGE_DELAY_SECONDS)
                page.wait_for_load_state("networkidle")

                page_number += 1
        finally:
            browser.close()


def read_from_cache(cache_dir: Path) -> Iterator[tuple[int, str]]:
    """Re-parse previously cached pages without scraping."""
    if not cache_dir.exists():
        raise RuntimeError(f"Cache directory {cache_dir} does not exist. "
                           "Run a live scrape first.")
    files = sorted(cache_dir.glob("page_*.html"))
    if not files:
        raise RuntimeError(f"No cached pages in {cache_dir}.")
    for f in files:
        m = re.match(r"page_(\d+)\.html", f.name)
        if not m:
            continue
        page_num = int(m.group(1))
        yield page_num, f.read_text(encoding="utf-8")


# -----------------------------------------------------------------------------
# Main orchestration
# -----------------------------------------------------------------------------
def run(
    db_path: Path = DB_PATH,
    cache_dir: Path = CACHE_DIR,
    log_dir: Path = LOG_DIR,
    from_cache: bool = False,
    dry_run: bool = False,
    headless: bool = False,
    max_pages: int = MAX_PAGES,
) -> dict:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"hmda_lakes_master_{int(time.time())}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_file), logging.StreamHandler()],
    )
    logging.info("Starting %s v%s", SCRAPER_NAME, SCRAPER_VERSION)
    logging.info("DB: %s  cache: %s  dry_run: %s  from_cache: %s",
                 db_path, cache_dir, dry_run, from_cache)

    # Start scraper run record
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO scraper_runs (scraper_name, scraper_version, status,
                                  run_parameters, run_log_path)
        VALUES (?, ?, 'RUNNING', ?, ?)
        """,
        (SCRAPER_NAME, SCRAPER_VERSION,
         json.dumps({"from_cache": from_cache, "dry_run": dry_run,
                     "headless": headless, "max_pages": max_pages}),
         str(log_file)),
    )
    run_id = cur.lastrowid
    conn.commit()

    counts = {"added": 0, "updated": 0, "unchanged": 0,
              "processed": 0, "pages": 0}

    try:
        pages_iter = (read_from_cache(cache_dir) if from_cache
                      else scrape_all_pages(cache_dir, headless=headless,
                                            max_pages=max_pages))

        for page_num, html in pages_iter:
            counts["pages"] += 1
            rows = parse_lakes_table(html, page_num)
            logging.info("Page %d: %d lakes parsed", page_num, len(rows))
            counts["processed"] += len(rows)

            if dry_run:
                continue

            for lake in rows:
                try:
                    result = upsert_lake(conn, lake)
                    counts[result] = counts.get(result, 0) + 1
                except Exception as e:
                    logging.error("Failed to upsert lake %s: %s",
                                  lake.hmda_lake_id, e)
            conn.commit()

        final_status = "SUCCESS"
        error_message = None

    except Exception as e:
        logging.exception("Scraper failed")
        final_status = "FAILED"
        error_message = str(e)

    # Close out the scraper run record
    cur.execute(
        """
        UPDATE scraper_runs
        SET status = ?, completed_at = ?, records_processed = ?,
            records_added = ?, records_updated = ?, records_skipped = ?,
            error_message = ?
        WHERE run_id = ?
        """,
        (final_status, datetime.utcnow().isoformat(timespec="seconds"),
         counts["processed"], counts["added"], counts["updated"],
         counts["unchanged"], error_message, run_id),
    )
    conn.commit()
    conn.close()

    logging.info("Done. %s", counts)
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape HMDA lakes master list")
    parser.add_argument("--dry-run", action="store_true",
                        help="Parse but don't write to DB")
    parser.add_argument("--from-cache", action="store_true",
                        help="Re-parse cached HTML, skip live scrape")
    parser.add_argument("--headless", action="store_true",
                        help="Run browser headless (default: headful)")
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES,
                        help="Safety limit on pages to scrape")
    args = parser.parse_args()

    counts = run(
        from_cache=args.from_cache,
        dry_run=args.dry_run,
        headless=args.headless,
        max_pages=args.max_pages,
    )
    return 0 if counts["processed"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
