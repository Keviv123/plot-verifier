"""
Ground truth comparison utility.

Workflow:
    1. You hand-transcribe a SyNo PDF into a simple text format (see sample below)
    2. This tool loads your ground truth, loads the extraction output,
       and compares them field by field
    3. You see exactly where the extractor got things right or wrong

Ground truth file format (one file per lake, stored in
reference_data/hmda_lakes_ground_truth/<lake_id>.txt):

    lake_id: 2800/EN/04
    lake_name: Pellavani Kunta
    village: Dundigal
    mandal: Gandimaisamma Dundigal

    [FTL]
    331 | 0-10 | Patta land
    332 | 0-27 | Patta land
    333 | 0-10 | Patta land
    ...

    [BUFFER]
    324 | 0-09 | Patta land
    325 | 0-17 | Govt Land (Ceiling)
    ...

    [ABSTRACT]
    ftl_total: 18-25
    ftl_govt: 15-26
    ftl_patta: 2-39
    buffer_total: 2-01
    buffer_govt: 1-25
    buffer_patta: 0-16

Fields you can't read cleanly in the PDF: write [UNCLEAR] instead of guessing.

Usage:
    python3 -m extraction.ground_truth --lake-id "2800/EN/04"

    # Compare multiple at once, summarise accuracy
    python3 -m extraction.ground_truth --all
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GROUND_TRUTH_DIR = PROJECT_ROOT / "reference_data" / "hmda_lakes_ground_truth"
EXTRACTIONS_DIR = PROJECT_ROOT / "reference_data" / "hmda_lakes_extractions"


@dataclass
class GroundTruthRow:
    survey_number: str
    extent: Optional[str] = None       # e.g. "0-10" or None if unclear
    ownership_raw: Optional[str] = None
    unclear: bool = False


@dataclass
class GroundTruth:
    lake_id: str
    lake_name: Optional[str] = None
    village: Optional[str] = None
    mandal: Optional[str] = None
    ftl_rows: list[GroundTruthRow] = field(default_factory=list)
    buffer_rows: list[GroundTruthRow] = field(default_factory=list)
    abstract: dict = field(default_factory=dict)


def parse_ground_truth(path: Path) -> GroundTruth:
    """Parse the hand-written ground truth format."""
    gt = GroundTruth(lake_id="")
    current_section = None  # None | "FTL" | "BUFFER" | "ABSTRACT"

    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()

        if not line or line.startswith("#"):
            continue

        # Section headers: [FTL], [BUFFER], [ABSTRACT]
        m = re.match(r"^\[(\w+)\]$", line)
        if m:
            current_section = m.group(1).upper()
            continue

        # Key: value lines at top of file
        if current_section is None:
            m = re.match(r"^(\w+)\s*:\s*(.+)$", line)
            if m:
                key, value = m.group(1).lower(), m.group(2).strip()
                if key == "lake_id":
                    gt.lake_id = value
                elif key == "lake_name":
                    gt.lake_name = value
                elif key == "village":
                    gt.village = value
                elif key == "mandal":
                    gt.mandal = value
            continue

        # Abstract section: key: value
        if current_section == "ABSTRACT":
            m = re.match(r"^(\w+)\s*:\s*(.+)$", line)
            if m:
                gt.abstract[m.group(1).lower()] = m.group(2).strip()
            continue

        # FTL or BUFFER section: "survey | extent | ownership"
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 1 or not parts[0]:
            continue

        row = GroundTruthRow(survey_number=parts[0])
        if len(parts) > 1:
            extent = parts[1]
            if extent.upper() == "[UNCLEAR]" or not extent:
                row.unclear = True
            else:
                row.extent = extent
        if len(parts) > 2:
            row.ownership_raw = parts[2]

        if current_section == "FTL":
            gt.ftl_rows.append(row)
        elif current_section == "BUFFER":
            gt.buffer_rows.append(row)

    return gt


# ============================================================================
# Comparison
# ============================================================================
@dataclass
class ComparisonResult:
    lake_id: str
    gt_ftl_count: int
    gt_buffer_count: int
    ex_ftl_count: int
    ex_buffer_count: int
    survey_matches: int = 0                # survey number present in both
    survey_missed: list[str] = field(default_factory=list)  # in GT, not in extraction
    survey_extra: list[str] = field(default_factory=list)   # in extraction, not in GT
    extent_matches: int = 0
    extent_mismatches: list[tuple] = field(default_factory=list)
    ownership_matches: int = 0
    ownership_mismatches: list[tuple] = field(default_factory=list)
    abstract_matches: dict = field(default_factory=dict)
    identifying_matches: dict = field(default_factory=dict)

    @property
    def row_recall(self) -> float:
        total_gt = self.gt_ftl_count + self.gt_buffer_count
        if total_gt == 0:
            return 0.0
        return self.survey_matches / total_gt

    @property
    def row_precision(self) -> float:
        total_ex = self.ex_ftl_count + self.ex_buffer_count
        if total_ex == 0:
            return 0.0
        return self.survey_matches / total_ex


def _load_extraction(lake_id: str) -> Optional[dict]:
    """Load the extraction JSON produced by the pipeline."""
    safe_id = lake_id.replace("/", "-").replace(" ", "_")
    path = EXTRACTIONS_DIR / safe_id / "extraction.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def compare(lake_id: str) -> Optional[ComparisonResult]:
    """Compare ground truth vs extraction for one lake."""
    gt_path = GROUND_TRUTH_DIR / f"{lake_id.replace('/', '-')}.txt"
    if not gt_path.exists():
        print(f"No ground truth file for {lake_id} at {gt_path}")
        return None

    gt = parse_ground_truth(gt_path)
    ex_data = _load_extraction(lake_id)
    if ex_data is None:
        print(f"No extraction output for {lake_id}")
        return None

    ex = ex_data["extraction"]

    result = ComparisonResult(
        lake_id=lake_id,
        gt_ftl_count=len(gt.ftl_rows),
        gt_buffer_count=len(gt.buffer_rows),
        ex_ftl_count=sum(1 for s in ex.get("surveys", []) if s.get("zone") == "FTL"),
        ex_buffer_count=sum(1 for s in ex.get("surveys", []) if s.get("zone") == "BUFFER"),
    )

    # Identifying fields
    result.identifying_matches = {
        "lake_name": _match_str(gt.lake_name, ex.get("lake_name")),
        "village": _match_str(gt.village, ex.get("village")),
        "mandal": _match_str(gt.mandal, ex.get("mandal")),
    }

    # Build lookup of extracted rows by (zone, normalized survey number)
    from scrapers.survey_normalize import normalize_survey_number

    ex_rows = {}
    for s in ex.get("surveys", []):
        key = (s.get("zone"), normalize_survey_number(s.get("survey_number_raw", "") or ""))
        if key[1]:
            ex_rows[key] = s

    # Check GT rows
    for zone_label, gt_rows in [("FTL", gt.ftl_rows), ("BUFFER", gt.buffer_rows)]:
        for gt_row in gt_rows:
            norm = normalize_survey_number(gt_row.survey_number)
            if not norm:
                continue
            key = (zone_label, norm)
            ex_row = ex_rows.get(key)
            if ex_row is None:
                result.survey_missed.append(f"{zone_label} {gt_row.survey_number}")
                continue

            result.survey_matches += 1

            # Extent comparison
            if gt_row.extent and ex_row.get("extent_acres_guntas"):
                if _extent_match(gt_row.extent, ex_row["extent_acres_guntas"]):
                    result.extent_matches += 1
                else:
                    result.extent_mismatches.append(
                        (gt_row.survey_number, gt_row.extent,
                         ex_row["extent_acres_guntas"])
                    )

            # Ownership comparison
            if gt_row.ownership_raw and ex_row.get("ownership_raw"):
                if _ownership_match(gt_row.ownership_raw, ex_row["ownership_raw"]):
                    result.ownership_matches += 1
                else:
                    result.ownership_mismatches.append(
                        (gt_row.survey_number, gt_row.ownership_raw,
                         ex_row["ownership_raw"])
                    )

    # Find extra rows in extraction that aren't in GT
    gt_keys = set()
    for zone_label, rows in [("FTL", gt.ftl_rows), ("BUFFER", gt.buffer_rows)]:
        for r in rows:
            norm = normalize_survey_number(r.survey_number)
            if norm:
                gt_keys.add((zone_label, norm))
    for key, s in ex_rows.items():
        if key not in gt_keys:
            result.survey_extra.append(f"{key[0]} {s.get('survey_number_raw')}")

    # Abstract matches
    for key in ["ftl_total", "buffer_total", "ftl_govt", "ftl_patta",
                "buffer_govt", "buffer_patta"]:
        gt_val = gt.abstract.get(key)
        ex_val = ex.get("abstract", {}).get(f"{key}_raw")
        if gt_val:
            result.abstract_matches[key] = _extent_match(gt_val, ex_val or "")

    return result


def _match_str(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return a == b
    return a.strip().lower() == b.strip().lower()


def _extent_match(a: str, b: str) -> bool:
    """Compare two acres-guntas strings (tolerance: exact)."""
    from extraction.schema import parse_acres_guntas
    fa, fb = parse_acres_guntas(a), parse_acres_guntas(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) < 0.001  # within 1/1000 acre


def _ownership_match(a: str, b: str) -> bool:
    """Loose match: strip whitespace, lowercase, check equality."""
    if not a or not b:
        return False
    norm_a = re.sub(r"\s+", " ", a.strip().lower())
    norm_b = re.sub(r"\s+", " ", b.strip().lower())
    return norm_a == norm_b


# ============================================================================
# Display
# ============================================================================
def print_report(r: ComparisonResult) -> None:
    print(f"\n{'='*70}")
    print(f"  {r.lake_id}")
    print('='*70)

    print("\n  Identifying fields:")
    for k, matched in r.identifying_matches.items():
        print(f"    {k:15s} {'✓' if matched else '✗'}")

    print(f"\n  Row counts:")
    print(f"    FTL    — ground truth: {r.gt_ftl_count:3d}  extracted: {r.ex_ftl_count:3d}")
    print(f"    Buffer — ground truth: {r.gt_buffer_count:3d}  extracted: {r.ex_buffer_count:3d}")

    print(f"\n  Accuracy on matched rows:")
    print(f"    Recall:    {r.row_recall:.1%}  ({r.survey_matches}/"
          f"{r.gt_ftl_count + r.gt_buffer_count} GT rows found)")
    print(f"    Precision: {r.row_precision:.1%}  ({r.survey_matches}/"
          f"{r.ex_ftl_count + r.ex_buffer_count} extracted rows are correct)")
    print(f"    Extent match:    {r.extent_matches}/{r.survey_matches}")
    print(f"    Ownership match: {r.ownership_matches}/{r.survey_matches}")

    if r.survey_missed:
        print(f"\n  Rows in ground truth but missed by extractor ({len(r.survey_missed)}):")
        for s in r.survey_missed[:10]:
            print(f"    - {s}")
        if len(r.survey_missed) > 10:
            print(f"    ... +{len(r.survey_missed)-10} more")

    if r.survey_extra:
        print(f"\n  Rows in extraction but not in ground truth ({len(r.survey_extra)}):")
        for s in r.survey_extra[:10]:
            print(f"    + {s}")
        if len(r.survey_extra) > 10:
            print(f"    ... +{len(r.survey_extra)-10} more")

    if r.extent_mismatches:
        print(f"\n  Extent mismatches ({len(r.extent_mismatches)}):")
        for survey, gt, ex in r.extent_mismatches[:10]:
            print(f"    {survey}: GT={gt}, extracted={ex}")

    if r.ownership_mismatches:
        print(f"\n  Ownership mismatches ({len(r.ownership_mismatches)}):")
        for survey, gt, ex in r.ownership_mismatches[:10]:
            print(f"    {survey}: GT='{gt}', extracted='{ex}'")

    if r.abstract_matches:
        print(f"\n  Abstract:")
        for k, matched in r.abstract_matches.items():
            print(f"    {k:15s} {'✓' if matched else '✗'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare extraction vs ground truth")
    parser.add_argument("--lake-id", help="Specific lake ID to compare")
    parser.add_argument("--all", action="store_true",
                        help="Compare all lakes that have ground truth files")
    args = parser.parse_args()

    if not args.lake_id and not args.all:
        parser.error("Pass --lake-id or --all")

    GROUND_TRUTH_DIR.mkdir(parents=True, exist_ok=True)

    if args.lake_id:
        result = compare(args.lake_id)
        if result:
            print_report(result)
        return 0

    # --all: compare every lake with a ground truth file
    gt_files = list(GROUND_TRUTH_DIR.glob("*.txt"))
    if not gt_files:
        print(f"No ground truth files in {GROUND_TRUTH_DIR}")
        return 1

    overall_matched = 0
    overall_gt = 0
    overall_ex = 0
    n_compared = 0
    for f in sorted(gt_files):
        # Filename like 2800-EN-04.txt → lake_id "2800/EN/04"
        # But we can't always reverse the transformation, so we check the
        # lake_id line inside the file
        lake_id_candidate = parse_ground_truth(f).lake_id
        if not lake_id_candidate:
            print(f"Skipping {f.name} — no lake_id found inside")
            continue

        r = compare(lake_id_candidate)
        if r is None:
            continue
        print_report(r)
        overall_matched += r.survey_matches
        overall_gt += r.gt_ftl_count + r.gt_buffer_count
        overall_ex += r.ex_ftl_count + r.ex_buffer_count
        n_compared += 1

    if n_compared > 0:
        print(f"\n{'='*70}")
        print(f"  OVERALL across {n_compared} lakes:")
        print('='*70)
        if overall_gt:
            print(f"  Recall:    {overall_matched/overall_gt:.1%}")
        if overall_ex:
            print(f"  Precision: {overall_matched/overall_ex:.1%}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
