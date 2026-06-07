"""
Extraction schema for HMDA SyNo PDFs.

This is the structured form we extract from each SyNo document. One SyNoExtraction
per lake. It mirrors what the actual PDFs contain:

    STATEMENT SHOWING THE DETAILS OF REVENUE SURVEY NUMBERS FALLING IN THE
    FTL AREA AND BUFFER ZONE OF <LAKE_NAME> OF <VILLAGE> <MANDAL>

    Columns: FTL/Buffer Zone | Sy.No | Extent in Acres | Ownership | Remarks

    Abstract at bottom:
        Total FTL area: Ac X-Y gts
        Govt land: Ac A-B gts   |   Patta Land: Ac C-D gts
        Total Buffer Zone: Ac X-Y gts
        Govt land: Ac A-B gts   |   Patta Land: Ac C-D gts

The dataclasses here define the JSON shape we want the vision model to produce,
and they're also what we convert to DB rows downstream.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional


class ZoneType(str, Enum):
    FTL = "FTL"
    BUFFER = "BUFFER"


class OwnershipType(str, Enum):
    """Observed ownership classifications in SyNo documents."""
    PATTA = "PATTA"                        # Patta land (private)
    GOVT_CEILING = "GOVT_CEILING"           # Govt Land (Ceiling) — surplus land
    GOVT_FREE = "GOVT_FREE"                 # Govt Land — unrestricted
    GOVT_OTHER = "GOVT_OTHER"               # Other govt categories
    UNKNOWN = "UNKNOWN"                     # Parser couldn't determine


@dataclass
class SurveyEntry:
    """One row in the SyNo table — one affected survey number."""
    survey_number_raw: str         # As printed ("327/1", "346")
    zone: ZoneType                 # FTL or BUFFER
    extent_acres_guntas: Optional[str] = None   # As printed ("7-29" = 7ac 29gts)
    extent_acres_decimal: Optional[float] = None # Computed: 7 + 29/40 = 7.725
    ownership: OwnershipType = OwnershipType.UNKNOWN
    ownership_raw: Optional[str] = None  # Original ownership text as printed
    remarks: Optional[str] = None
    row_unclear: bool = False      # Extractor explicitly flagged this row as ambiguous
    row_notes: Optional[str] = None  # What was ambiguous


@dataclass
class AbstractTotals:
    """The abstract/summary at the bottom of the SyNo document."""
    ftl_total_raw: Optional[str] = None        # "18-25" means 18ac 25gts
    ftl_total_decimal: Optional[float] = None
    ftl_govt_raw: Optional[str] = None
    ftl_govt_decimal: Optional[float] = None
    ftl_patta_raw: Optional[str] = None
    ftl_patta_decimal: Optional[float] = None

    buffer_total_raw: Optional[str] = None
    buffer_total_decimal: Optional[float] = None
    buffer_govt_raw: Optional[str] = None
    buffer_govt_decimal: Optional[float] = None
    buffer_patta_raw: Optional[str] = None
    buffer_patta_decimal: Optional[float] = None


@dataclass
class SyNoExtraction:
    """Complete extraction result for one SyNo PDF."""
    # Identifying information (cross-check against DB)
    lake_id: Optional[str] = None           # as read from the document
    lake_name: Optional[str] = None
    village: Optional[str] = None
    mandal: Optional[str] = None

    # The data
    surveys: list[SurveyEntry] = field(default_factory=list)
    abstract: AbstractTotals = field(default_factory=AbstractTotals)

    # Extraction metadata (filled by the extraction layer)
    extractor_model: Optional[str] = None      # e.g. "gemma-4-26b-a4b-q4_k_m"
    extractor_concerns: list[str] = field(default_factory=list)
    # Page-level: some PDFs are multi-page
    n_pages: int = 1
    page_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # Flatten enum values to plain strings
        for s in d.get("surveys", []):
            if isinstance(s.get("zone"), ZoneType):
                s["zone"] = s["zone"].value
            if isinstance(s.get("ownership"), OwnershipType):
                s["ownership"] = s["ownership"].value
        return d


# -----------------------------------------------------------------------------
# Helpers for acres-guntas arithmetic
# -----------------------------------------------------------------------------
# Telangana land records use "acres-guntas" notation. 1 acre = 40 guntas.
# Written as "A-B" meaning A acres B guntas.
#     0-10  = 10 guntas = 0.25 acres
#     7-29  = 7 acres 29 guntas = 7.725 acres
#    18-25  = 18 acres 25 guntas = 18.625 acres
# -----------------------------------------------------------------------------

GUNTAS_PER_ACRE = 40


def parse_acres_guntas(raw: str) -> Optional[float]:
    """
    Parse 'A-B' format into decimal acres.

    Examples:
        "0-10"  -> 0.25
        "7-29"  -> 7.725
        "18-25" -> 18.625
        ""      -> None
        None    -> None
        "0-10 " -> 0.25 (whitespace tolerant)
        "0 - 10"-> 0.25

    Returns None if the input isn't parseable.
    """
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().replace(" ", "")
    if not s:
        return None

    # Sometimes written as 'Ac 0-10' or 'Acres 0-10' etc. Strip prefix.
    import re
    s = re.sub(r"^(ac|acs|acres?)\.?\s*", "", s, flags=re.IGNORECASE)

    if "-" not in s:
        # Maybe just a pure acres number like "7.5" or "7"
        try:
            return float(s)
        except ValueError:
            return None

    parts = s.split("-")
    if len(parts) != 2:
        return None

    try:
        acres = int(parts[0]) if parts[0] else 0
        guntas = int(parts[1]) if parts[1] else 0
    except ValueError:
        return None

    if guntas >= GUNTAS_PER_ACRE:
        # Malformed — guntas can't be >= 40
        return None

    return acres + guntas / GUNTAS_PER_ACRE


def format_acres_guntas(decimal: float) -> str:
    """Convert decimal acres back to 'A-B' format for display."""
    if decimal is None:
        return ""
    acres = int(decimal)
    guntas = round((decimal - acres) * GUNTAS_PER_ACRE)
    if guntas == GUNTAS_PER_ACRE:  # rounding edge case
        acres += 1
        guntas = 0
    return f"{acres}-{guntas:02d}"


# -----------------------------------------------------------------------------
# Self-test
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    tests = [
        ("0-10", 0.25),
        ("7-29", 7.725),
        ("18-25", 18.625),
        ("0-00", 0.0),
        ("", None),
        (None, None),
        ("0 - 10", 0.25),
        ("Ac 7-29", 7.725),
        ("ac 0-17", 0.425),
        ("bad", None),
        ("0-45", None),  # invalid guntas
        ("7.5", 7.5),
    ]
    passed = failed = 0
    for raw, expected in tests:
        actual = parse_acres_guntas(raw)
        if actual == expected or (actual is not None and expected is not None
                                    and abs(actual - expected) < 1e-9):
            passed += 1
        else:
            failed += 1
            print(f"  FAIL: parse({raw!r}) = {actual!r}, expected {expected!r}")

    print(f"acres-guntas parser: {passed}/{len(tests)} passed")

    # Round-trip test
    for decimal, expected_format in [
        (0.25, "0-10"),
        (7.725, "7-29"),
        (18.625, "18-25"),
    ]:
        formatted = format_acres_guntas(decimal)
        if formatted == expected_format:
            passed += 1
        else:
            print(f"  FAIL: format({decimal}) = {formatted!r}, expected {expected_format!r}")
            failed += 1

    import sys
    sys.exit(0 if failed == 0 else 1)
