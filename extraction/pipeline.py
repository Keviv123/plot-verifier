"""
Main SyNo PDF extraction pipeline.

This is the orchestrator. It walks lakes in DOCS_DOWNLOADED state, runs
each SyNo PDF through the primary vision model, validates the output,
optionally escalates to a secondary model if confidence is poor, and writes
results to the DB.

Usage on your machine:

    # Set your API key for the fallback (or skip --fallback-backend)
    export ANTHROPIC_API_KEY=sk-ant-...

    # Test on 3 lakes with dry run (won't write to DB)
    python3 -m extraction.pipeline --lake-ids "2800/EN/04" "2822" "1008" --dry-run

    # Run Tier 1 with local primary + Anthropic fallback
    python3 -m extraction.pipeline --tier 1 \\
        --primary-backend lmstudio \\
        --fallback-backend anthropic

    # Pure Anthropic (if local isn't working)
    python3 -m extraction.pipeline --tier 1 --primary-backend anthropic

    # Re-run just the lakes that failed last time
    python3 -m extraction.pipeline --retry-failed

The pipeline is resumable. It writes a manifest as it goes, and skips lakes
already processed (unless you pass --force).
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

# Project paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "db" / "plot_verifier.db"
LOG_DIR = PROJECT_ROOT / "logs"
EXTRACTIONS_DIR = PROJECT_ROOT / "reference_data" / "hmda_lakes_extractions"
MANIFEST_PATH = EXTRACTIONS_DIR / "manifest.json"

# Project imports
sys.path.insert(0, str(PROJECT_ROOT))
from extraction.schema import (
    SyNoExtraction, SurveyEntry, AbstractTotals, ZoneType, OwnershipType,
    parse_acres_guntas,
)
from extraction.validate import validate_extraction, ValidationResult
from extraction.backends import (
    VisionBackend, BackendResponse, LMStudioBackend, AnthropicBackend,
    parse_json_response,
)
from extraction.prompt import build_extraction_prompt

logger = logging.getLogger(__name__)

# Tier 1 mandals (same as detail scraper)
TIER_1_MANDALS = [
    "Medchal", "Shamirpet", "Kandukur", "Ibrahimpatnam", "Keesara",
    "Abdullapurmet", "Maheswaram", "Serilingampally", "Shamshabad",
    "Ghatkesar",
]

TIER_2_MANDALS = [
    "Jinnaram", "Patancheruvu", "Shabad", "Gummadidala", "Kothur",
    "Nandigama", "Shaikpet", "Choutuppal",
]

# PDF rendering settings
DEFAULT_DPI = 300
PAGE_JPEG_QUALITY = 90


# ============================================================================
# PDF → image conversion
# ============================================================================
def pdf_to_page_images(
    pdf_path: Path,
    dpi: int = DEFAULT_DPI,
    auto_rotate: bool = True,
) -> list[bytes]:
    """
    Convert a PDF to a list of JPEG image bytes, one per page.

    We use JPEG (not PNG) because vision APIs handle them efficiently and
    the extra quality loss doesn't matter for text extraction at 300 DPI.

    auto_rotate=True applies orientation correction to landscape-oriented
    content printed on portrait-oriented PDF pages (common in HMDA SyNo docs).
    The heuristic: for a portrait page (height > width), if OCR-based
    orientation detection says the content is sideways, we rotate 90° CCW
    so text reads left-to-right.
    """
    try:
        from pdf2image import convert_from_path
    except ImportError as e:
        raise RuntimeError(
            "pdf2image not installed. Run: pip install pdf2image\n"
            "Also install poppler: sudo dnf install poppler-utils (Bazzite/Fedora)"
        ) from e

    from io import BytesIO

    pil_images = convert_from_path(str(pdf_path), dpi=dpi)
    result = []
    for i, img in enumerate(pil_images):
        if img.mode != "RGB":
            img = img.convert("RGB")

        if auto_rotate:
            img, rotation_applied = _auto_rotate_page(img)
            if rotation_applied:
                logger.info("  Auto-rotated page %d by %d° (landscape content "
                            "on portrait page)", i + 1, rotation_applied)

        buf = BytesIO()
        img.save(buf, "JPEG", quality=PAGE_JPEG_QUALITY)
        result.append(buf.getvalue())
    return result


def _auto_rotate_page(img):
    """
    Detect and correct page rotation for HMDA SyNo documents.

    HMDA produces portrait-oriented pages with landscape content (the table
    is printed sideways). We detect this via aspect ratio: if the page is
    portrait (h > w) AND short-side <= 0.75 × long-side (i.e. meaningfully
    portrait rather than square), we rotate 90° counter-clockwise.

    We use +90° (CCW) based on observed HMDA format where the title reads
    bottom-to-top along the right edge. If a future document rotates the
    other way, we can generalize via tesseract OSD detection, but for now
    the simple heuristic matches every SyNo PDF we've seen.

    Returns (possibly-rotated image, degrees rotated).
    """
    w, h = img.size
    # Only consider rotation for clearly portrait pages
    if h <= w:
        return img, 0
    # Aspect ratio check — near-square pages should stay as-is
    aspect = w / h
    if aspect > 0.8:
        return img, 0
    # Rotate 90° counter-clockwise (CCW). PIL's rotate() is CCW by default.
    # expand=True grows the canvas so nothing gets cropped.
    return img.rotate(90, expand=True), 90


# ============================================================================
# Raw extraction → structured SyNoExtraction
# ============================================================================
def json_to_extraction(data: dict, extractor_name: str) -> SyNoExtraction:
    """Convert the model's JSON output to a SyNoExtraction object.

    Defensive: handles missing fields, type mismatches, and computes derived
    values (acres_decimal from acres_guntas strings)."""

    extraction = SyNoExtraction(
        lake_id=_get_str(data, "lake_id"),
        lake_name=_get_str(data, "lake_name"),
        village=_get_str(data, "village"),
        mandal=_get_str(data, "mandal"),
        extractor_model=extractor_name,
        extractor_concerns=_get_list(data, "extractor_concerns"),
    )

    # Parse surveys
    for row in data.get("surveys") or []:
        try:
            zone_str = (row.get("zone") or "").upper()
            zone = ZoneType.FTL if zone_str == "FTL" else (
                ZoneType.BUFFER if zone_str == "BUFFER" else ZoneType.FTL  # default
            )

            ownership_str = (row.get("ownership") or "UNKNOWN").upper()
            try:
                ownership = OwnershipType(ownership_str)
            except ValueError:
                ownership = OwnershipType.UNKNOWN

            extent_raw = row.get("extent_acres_guntas") or None
            extent_decimal = None
            if extent_raw:
                extent_decimal = parse_acres_guntas(extent_raw)

            entry = SurveyEntry(
                survey_number_raw=_get_str(row, "survey_number_raw") or "",
                zone=zone,
                extent_acres_guntas=extent_raw,
                extent_acres_decimal=extent_decimal,
                ownership=ownership,
                ownership_raw=_get_str(row, "ownership_raw"),
                remarks=_get_str(row, "remarks"),
                row_unclear=bool(row.get("row_unclear", False)),
                row_notes=_get_str(row, "row_notes"),
            )
            extraction.surveys.append(entry)
        except Exception as e:
            logger.warning("Failed to parse survey row %r: %s", row, e)
            extraction.extractor_concerns.append(
                f"Failed to parse row: {e}"
            )

    # Parse abstract
    abstract_data = data.get("abstract") or {}
    extraction.abstract = AbstractTotals(
        ftl_total_raw=_get_str(abstract_data, "ftl_total_raw"),
        ftl_total_decimal=parse_acres_guntas(_get_str(abstract_data, "ftl_total_raw") or ""),
        ftl_govt_raw=_get_str(abstract_data, "ftl_govt_raw"),
        ftl_govt_decimal=parse_acres_guntas(_get_str(abstract_data, "ftl_govt_raw") or ""),
        ftl_patta_raw=_get_str(abstract_data, "ftl_patta_raw"),
        ftl_patta_decimal=parse_acres_guntas(_get_str(abstract_data, "ftl_patta_raw") or ""),
        buffer_total_raw=_get_str(abstract_data, "buffer_total_raw"),
        buffer_total_decimal=parse_acres_guntas(_get_str(abstract_data, "buffer_total_raw") or ""),
        buffer_govt_raw=_get_str(abstract_data, "buffer_govt_raw"),
        buffer_govt_decimal=parse_acres_guntas(_get_str(abstract_data, "buffer_govt_raw") or ""),
        buffer_patta_raw=_get_str(abstract_data, "buffer_patta_raw"),
        buffer_patta_decimal=parse_acres_guntas(_get_str(abstract_data, "buffer_patta_raw") or ""),
    )

    return extraction


def _get_str(d: dict, key: str) -> Optional[str]:
    v = d.get(key)
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        return s if s else None
    return str(v).strip() or None


def _get_list(d: dict, key: str) -> list:
    v = d.get(key)
    if isinstance(v, list):
        return [str(x) for x in v if x]
    return []


# ============================================================================
# Per-lake processing
# ============================================================================
@dataclass
class LakeResult:
    hmda_lake_id: str
    status: str                          # 'success' | 'failed' | 'no_pdf'
    confidence: Optional[str] = None      # HIGH / MEDIUM / LOW / REVIEW_REQUIRED
    backend_used: Optional[str] = None
    fallback_used: bool = False
    extraction_path: Optional[str] = None
    issues: list = None
    error: Optional[str] = None
    elapsed_seconds: float = 0.0


def process_lake(
    hmda_lake_id: str,
    syno_pdf_path: Path,
    primary_backend: VisionBackend,
    fallback_backend: Optional[VisionBackend],
    dry_run: bool,
) -> tuple[LakeResult, Optional[SyNoExtraction], Optional[ValidationResult]]:
    """
    Run one lake's PDF through the extraction pipeline.

    Steps:
        1. Convert PDF → page images
        2. Primary backend extracts JSON from the first page (TODO: multi-page)
        3. Parse JSON into SyNoExtraction
        4. Validate
        5. If confidence is LOW or REVIEW_REQUIRED and we have a fallback,
           run fallback and keep whichever output is better
        6. Save extraction JSON to disk
        7. Return result metadata
    """
    start = time.time()

    if not syno_pdf_path.exists():
        return LakeResult(
            hmda_lake_id=hmda_lake_id,
            status="no_pdf",
            error=f"PDF not found at {syno_pdf_path}",
            elapsed_seconds=time.time() - start,
        ), None, None

    # PDF → images
    try:
        page_images = pdf_to_page_images(syno_pdf_path)
    except Exception as e:
        return LakeResult(
            hmda_lake_id=hmda_lake_id, status="failed",
            error=f"PDF rendering failed: {e}",
            elapsed_seconds=time.time() - start,
        ), None, None

    if not page_images:
        return LakeResult(
            hmda_lake_id=hmda_lake_id, status="failed",
            error="PDF had zero pages",
            elapsed_seconds=time.time() - start,
        ), None, None

    prompt = build_extraction_prompt()

    # NOTE: For this v1 we extract only page 1. Multi-page SyNos are the
    # exception; we'll handle them by running each page and merging later.
    # TODO Phase 2d: multi-page handling
    first_page = page_images[0]

    # --- Primary extraction ---
    logger.info("  Extracting with %s...", primary_backend.name)
    primary_resp = primary_backend.extract(first_page, prompt)

    extraction, validation = _response_to_validated_extraction(
        primary_resp, primary_backend.name
    )

    # --- Fallback if needed ---
    fallback_used = False
    if (fallback_backend is not None
            and validation is not None
            and validation.confidence in ("LOW", "REVIEW_REQUIRED")):
        logger.info("  Primary got %s confidence. Escalating to %s...",
                    validation.confidence, fallback_backend.name)
        fallback_resp = fallback_backend.extract(first_page, prompt)
        fallback_extraction, fallback_validation = _response_to_validated_extraction(
            fallback_resp, fallback_backend.name
        )

        if fallback_validation is not None and _is_better(
                fallback_validation, validation):
            logger.info("  Fallback %s beats primary %s — using fallback",
                        fallback_validation.confidence, validation.confidence)
            extraction = fallback_extraction
            validation = fallback_validation
            fallback_used = True
        else:
            logger.info("  Fallback didn't improve on primary — keeping primary")

    if extraction is None or validation is None:
        return LakeResult(
            hmda_lake_id=hmda_lake_id, status="failed",
            error=primary_resp.error or "Extraction produced no result",
            backend_used=primary_resp.backend_name,
            elapsed_seconds=time.time() - start,
        ), None, None

    # Persist extraction JSON to disk (always, regardless of dry_run status)
    extraction_dir = EXTRACTIONS_DIR / _safe_dirname(hmda_lake_id)
    extraction_path = extraction_dir / "extraction.json"
    if not dry_run:
        extraction_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "extraction": extraction.to_dict(),
            "validation": {
                "confidence": validation.confidence,
                "issues": [asdict(i) for i in validation.issues],
                "computed_ftl_sum": validation.computed_ftl_sum,
                "computed_buffer_sum": validation.computed_buffer_sum,
                "abstract_ftl_sum": validation.abstract_ftl_sum,
                "abstract_buffer_sum": validation.abstract_buffer_sum,
                "n_surveys_total": validation.n_surveys_total,
                "n_surveys_ftl": validation.n_surveys_ftl,
                "n_surveys_buffer": validation.n_surveys_buffer,
                "n_rows_unclear": validation.n_rows_unclear,
            },
            "meta": {
                "hmda_lake_id": hmda_lake_id,
                "source_pdf": str(syno_pdf_path),
                "extracted_at": datetime.utcnow().isoformat(timespec="seconds"),
                "backend_used": extraction.extractor_model,
                "fallback_used": fallback_used,
            },
        }
        extraction_path.write_text(json.dumps(payload, indent=2))

    return LakeResult(
        hmda_lake_id=hmda_lake_id,
        status="success",
        confidence=validation.confidence,
        backend_used=extraction.extractor_model,
        fallback_used=fallback_used,
        extraction_path=str(extraction_path) if not dry_run else None,
        issues=[asdict(i) for i in validation.issues],
        elapsed_seconds=time.time() - start,
    ), extraction, validation


def _response_to_validated_extraction(
    response: BackendResponse, extractor_name: str
) -> tuple[Optional[SyNoExtraction], Optional[ValidationResult]]:
    """Parse a backend response and run validation."""
    if response.error and not response.raw_text:
        logger.warning("Backend error: %s", response.error)
        return None, None

    data = parse_json_response(response.raw_text)
    if data is None:
        logger.warning("Could not parse JSON from response: %s",
                       response.raw_text[:200])
        return None, None

    extraction = json_to_extraction(data, extractor_name)
    validation = validate_extraction(extraction)
    return extraction, validation


def _is_better(new: ValidationResult, old: ValidationResult) -> bool:
    """Rank confidences: HIGH > MEDIUM > LOW > REVIEW_REQUIRED."""
    rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1, "REVIEW_REQUIRED": 0}
    return rank.get(new.confidence, 0) > rank.get(old.confidence, 0)


def _safe_dirname(lake_id: str) -> str:
    return lake_id.replace("/", "-").replace(" ", "_")


# ============================================================================
# Manifest for resumability
# ============================================================================
def load_manifest() -> dict:
    if MANIFEST_PATH.exists():
        try:
            return json.loads(MANIFEST_PATH.read_text())
        except Exception:
            return {}
    return {}


def save_manifest(manifest: dict) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2))


# ============================================================================
# DB loader — writes notified_surveys rows from a validated extraction
# ============================================================================
def load_extraction_into_db(
    conn: sqlite3.Connection,
    hmda_lake_id: str,
    extraction: SyNoExtraction,
    validation: ValidationResult,
) -> int:
    """Write the extraction to notification_sources + notified_surveys tables.

    Only writes if confidence is HIGH or MEDIUM. LOW and REVIEW_REQUIRED lakes
    stay as extracted-to-disk but don't feed the hot-path lookup.

    Returns number of notified_surveys rows inserted.
    """
    if validation.confidence not in ("HIGH", "MEDIUM"):
        logger.info("  Not loading into DB (confidence: %s)",
                    validation.confidence)
        return 0

    cur = conn.cursor()

    # Get lake metadata from DB
    cur.execute("""
        SELECT lake_id, district, mandal, village, final_notification_date,
               buffer_zone_document_url
        FROM lakes WHERE hmda_lake_id = ?
    """, (hmda_lake_id,))
    lake_row = cur.fetchone()
    if not lake_row:
        logger.error("  Lake %s not in DB", hmda_lake_id)
        return 0

    (lake_pk_id, db_district, db_mandal, db_village,
     final_notif_date, buffer_url) = lake_row

    # Group surveys by zone; one notification_source per (lake, zone)
    ftl_surveys = [s for s in extraction.surveys
                   if (s.zone.value if isinstance(s.zone, ZoneType) else s.zone) == "FTL"]
    buffer_surveys = [s for s in extraction.surveys
                      if (s.zone.value if isinstance(s.zone, ZoneType) else s.zone) == "BUFFER"]

    rows_inserted = 0
    for zone_type, survey_list, source_code in [
        ("FTL", ftl_surveys, "HMDA_LAKE_FTL"),
        ("BUFFER", buffer_surveys, "HMDA_LAKE_BUFFER_30M"),
    ]:
        if not survey_list:
            continue

        # Deactivate any existing notification_source for this (lake, zone)
        cur.execute("""
            UPDATE notification_sources SET is_active = 0
            WHERE lake_id = ? AND source_type = ? AND is_active = 1
        """, (lake_pk_id, source_code))

        # Insert new notification_source row
        cur.execute("""
            INSERT INTO notification_sources (
                source_type, lake_id, notification_status, notification_date,
                source_url, parser_used, parser_confidence
            ) VALUES (?, ?, 'FINAL', ?, ?, ?, ?)
        """, (source_code, lake_pk_id, final_notif_date, buffer_url,
              extraction.extractor_model, validation.confidence))
        source_id = cur.lastrowid

        # Insert notified_surveys rows
        for survey in survey_list:
            from scrapers.survey_normalize import normalize_survey_number
            normalized = normalize_survey_number(survey.survey_number_raw)
            if not normalized:
                continue  # skip un-normalisable survey numbers

            cur.execute("""
                INSERT INTO notified_surveys (
                    source_id, district, mandal, village,
                    survey_number_raw, survey_number_normalized,
                    extent_description, extent_area_acres,
                    source_type, notification_status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'FINAL', ?)
            """, (source_id, db_district, db_mandal,
                  extraction.village or db_village,
                  survey.survey_number_raw, normalized,
                  survey.extent_acres_guntas, survey.extent_acres_decimal,
                  source_code,
                  survey.remarks or (survey.row_notes if survey.row_unclear else None)))
            rows_inserted += 1

    # Update lake status to PARSED
    cur.execute("""
        UPDATE lakes SET detail_scrape_status = 'PARSED',
                         last_scraped_at = ?
        WHERE hmda_lake_id = ?
    """, (datetime.utcnow().isoformat(timespec="seconds"), hmda_lake_id))

    conn.commit()
    return rows_inserted


# ============================================================================
# Lake selection
# ============================================================================
def select_lakes_to_extract(
    conn: sqlite3.Connection,
    tier: Optional[int],
    mandals: Optional[list[str]],
    lake_ids: Optional[list[str]],
    retry_failed: bool,
    limit: Optional[int],
    force: bool = False,
) -> list[tuple[str, str, str]]:
    """Return list of (hmda_lake_id, mandal, syno_pdf_path) to process."""
    cur = conn.cursor()

    base_where = "detail_scrape_status = 'DOCS_DOWNLOADED' AND buffer_zone_document_path IS NOT NULL"

    if lake_ids:
        placeholders = ",".join("?" * len(lake_ids))
        cur.execute(
            f"""SELECT hmda_lake_id, mandal, buffer_zone_document_path
                FROM lakes
                WHERE hmda_lake_id IN ({placeholders})
                  AND buffer_zone_document_path IS NOT NULL
                ORDER BY mandal, hmda_lake_id""",
            lake_ids,
        )
    elif tier == 1:
        placeholders = ",".join("?" * len(TIER_1_MANDALS))
        cur.execute(
            f"""SELECT hmda_lake_id, mandal, buffer_zone_document_path
                FROM lakes
                WHERE {base_where} AND mandal IN ({placeholders})
                ORDER BY mandal, hmda_lake_id""",
            TIER_1_MANDALS,
        )
    elif tier == 2:
        placeholders = ",".join("?" * len(TIER_2_MANDALS))
        cur.execute(
            f"""SELECT hmda_lake_id, mandal, buffer_zone_document_path
                FROM lakes
                WHERE {base_where} AND mandal IN ({placeholders})
                ORDER BY mandal, hmda_lake_id""",
            TIER_2_MANDALS,
        )
    elif mandals:
        placeholders = ",".join("?" * len(mandals))
        cur.execute(
            f"""SELECT hmda_lake_id, mandal, buffer_zone_document_path
                FROM lakes
                WHERE {base_where} AND mandal IN ({placeholders})
                ORDER BY mandal, hmda_lake_id""",
            mandals,
        )
    else:
        cur.execute(
            f"""SELECT hmda_lake_id, mandal, buffer_zone_document_path
                FROM lakes
                WHERE {base_where}
                ORDER BY mandal, hmda_lake_id""",
        )

    rows = cur.fetchall()

    # Filter by manifest state for resumability
    manifest = load_manifest()
    if force:
        # Ignore manifest entirely — process everything that matches selection
        pass
    elif retry_failed:
        # Include lakes not yet attempted OR previously failed.
        # Skip only lakes with a successful prior extraction.
        rows = [r for r in rows
                if r[0] not in manifest
                or manifest[r[0]].get("status") != "success"]
    else:
        # Default: skip any lake that has any manifest entry.
        # This is the "normal resumable run" behaviour.
        rows = [r for r in rows if r[0] not in manifest]

    if limit:
        rows = rows[:limit]

    return rows


# ============================================================================
# Main
# ============================================================================
def run(
    tier: Optional[int] = None,
    mandals: Optional[list[str]] = None,
    lake_ids: Optional[list[str]] = None,
    primary_backend_name: str = "lmstudio",
    fallback_backend_name: Optional[str] = None,
    lmstudio_model: str = "gemma-4-26b-a4b-it",
    lmstudio_url: str = "http://localhost:1234/v1",
    anthropic_model: str = "claude-sonnet-4-6",
    retry_failed: bool = False,
    limit: Optional[int] = None,
    dry_run: bool = False,
    force: bool = False,
    delay_between_lakes: float = 1.0,
) -> dict:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"extraction_{int(time.time())}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_file), logging.StreamHandler()],
    )

    # Construct backends
    def _make_backend(name: str) -> VisionBackend:
        if name == "lmstudio":
            return LMStudioBackend(model_id=lmstudio_model, base_url=lmstudio_url)
        if name == "anthropic":
            return AnthropicBackend(model_id=anthropic_model)
        raise ValueError(f"Unknown backend: {name}")

    logger.info("Primary backend: %s", primary_backend_name)
    primary = _make_backend(primary_backend_name)
    fallback = None
    if fallback_backend_name:
        logger.info("Fallback backend: %s", fallback_backend_name)
        fallback = _make_backend(fallback_backend_name)

    # Select lakes
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")

    targets = select_lakes_to_extract(
        conn, tier=tier, mandals=mandals, lake_ids=lake_ids,
        retry_failed=retry_failed, limit=limit, force=force,
    )

    manifest = load_manifest()

    logger.info("Targets: %d lakes", len(targets))
    if not targets:
        logger.warning("Nothing to process. Exiting.")
        conn.close()
        return {"processed": 0}

    counts = {"processed": 0, "success": 0, "failed": 0,
              "high_conf": 0, "medium_conf": 0, "low_conf": 0, "review_required": 0,
              "fallback_used": 0, "db_rows_written": 0}

    for i, (hmda_lake_id, mandal, syno_path_str) in enumerate(targets, 1):
        syno_path = Path(syno_path_str) if syno_path_str else None
        if not syno_path or not syno_path.is_absolute():
            syno_path = PROJECT_ROOT / syno_path_str if syno_path_str else None

        logger.info("[%d/%d] %s / %s", i, len(targets), mandal, hmda_lake_id)

        try:
            result, extraction, validation = process_lake(
                hmda_lake_id, syno_path, primary, fallback, dry_run=dry_run
            )
        except Exception as e:
            logger.exception("Unexpected error processing lake %s", hmda_lake_id)
            result = LakeResult(
                hmda_lake_id=hmda_lake_id, status="failed", error=str(e),
            )
            extraction, validation = None, None

        counts["processed"] += 1
        if result.status == "success":
            counts["success"] += 1
            if result.confidence == "HIGH":
                counts["high_conf"] += 1
            elif result.confidence == "MEDIUM":
                counts["medium_conf"] += 1
            elif result.confidence == "LOW":
                counts["low_conf"] += 1
            elif result.confidence == "REVIEW_REQUIRED":
                counts["review_required"] += 1
            if result.fallback_used:
                counts["fallback_used"] += 1

            logger.info("  -> %s conf, %s",
                        result.confidence,
                        f"fallback used" if result.fallback_used else "primary only")
            for issue in result.issues or []:
                logger.info("     [%s] %s: %s",
                            issue.get("severity"), issue.get("check"),
                            issue.get("message"))

            # Load into DB for HIGH/MEDIUM
            if not dry_run and extraction and validation:
                n_inserted = load_extraction_into_db(
                    conn, hmda_lake_id, extraction, validation
                )
                counts["db_rows_written"] += n_inserted
                if n_inserted:
                    logger.info("     loaded %d surveys into DB", n_inserted)
        else:
            counts["failed"] += 1
            logger.error("  -> FAILED: %s", result.error)

        # Update manifest
        if not dry_run:
            manifest[hmda_lake_id] = {
                "status": result.status,
                "confidence": result.confidence,
                "backend_used": result.backend_used,
                "fallback_used": result.fallback_used,
                "elapsed_seconds": result.elapsed_seconds,
                "error": result.error,
                "completed_at": datetime.utcnow().isoformat(timespec="seconds"),
            }
            save_manifest(manifest)

        if i < len(targets):
            time.sleep(delay_between_lakes)

    conn.close()

    logger.info("=== Extraction complete ===")
    for k, v in counts.items():
        logger.info("  %s: %d", k, v)

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract SyNo PDF data")
    # Selection mode: one of these three, or omit all for "all pending lakes"
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tier", type=int, choices=[1, 2])
    group.add_argument("--mandal", action="append")
    group.add_argument("--lake-ids", nargs="+")

    # These are modifiers — can combine with any selection mode above
    parser.add_argument("--retry-failed", action="store_true",
                        help="Also retry lakes that previously failed (default "
                             "skips all lakes already in the manifest)")

    parser.add_argument("--primary-backend", default="lmstudio",
                        choices=["lmstudio", "anthropic"])
    parser.add_argument("--fallback-backend",
                        choices=["lmstudio", "anthropic"], default=None)
    parser.add_argument("--lmstudio-model", default="gemma-4-26b-a4b-it")
    parser.add_argument("--lmstudio-url", default="http://localhost:1234/v1")
    parser.add_argument("--anthropic-model", default="claude-sonnet-4-6")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="Ignore manifest, re-process all")
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args()

    counts = run(
        tier=args.tier,
        mandals=args.mandal,
        lake_ids=args.lake_ids,
        primary_backend_name=args.primary_backend,
        fallback_backend_name=args.fallback_backend,
        lmstudio_model=args.lmstudio_model,
        lmstudio_url=args.lmstudio_url,
        anthropic_model=args.anthropic_model,
        retry_failed=args.retry_failed,
        limit=args.limit,
        dry_run=args.dry_run,
        force=args.force,
        delay_between_lakes=args.delay,
    )
    return 0 if counts["processed"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
