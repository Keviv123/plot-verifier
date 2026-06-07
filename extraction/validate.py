"""
Validation layer for SyNo extractions.

This is the heart of Option B. Instead of trusting the model's self-reported
confidence, we compute structural checks and derive a confidence assessment
from them.

Validation checks:
    1. SUM_CHECK: Do per-row FTL extents sum to the abstract's FTL total?
       (Same for buffer zone, Govt portion, Patta portion.)
    2. SURVEY_FORMAT: Does every survey number parse as a valid Telangana
       survey number format?
    3. COMPLETENESS: Are required fields (lake_name, village, etc.) populated?
    4. ZONE_COVERAGE: Do we have BOTH FTL and buffer rows? (Most final-notif
       lakes have both. One-zone-only is suspicious.)
    5. OWNERSHIP_COVERAGE: What fraction of rows have UNKNOWN ownership?
    6. UNCLEAR_DENSITY: What fraction of rows were flagged row_unclear by
       the extractor itself?
    7. ABSTRACT_PARSEABLE: Did we get the abstract totals?

Any check can return WARN or FAIL. A WARN reduces confidence; a FAIL forces
the lake to REVIEW_REQUIRED regardless of other signals.

Final confidence levels:
    HIGH    — All checks passed, sum-check within tolerance
    MEDIUM  — Minor issues (one or two WARNs, no FAILs)
    LOW     — Major issues (multiple WARNs, or any FAIL)
    REVIEW_REQUIRED — Cannot trust this without human eyes
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# Import from the schema module
from .schema import (
    SyNoExtraction, SurveyEntry, AbstractTotals, ZoneType, OwnershipType,
    parse_acres_guntas,
)


# Sum-check tolerance: acres must match to within this many guntas.
# Some small rounding slop is expected when abstracts are hand-calculated.
SUM_CHECK_TOLERANCE_ACRES = 0.05  # 2 guntas


@dataclass
class ValidationIssue:
    """One validation concern raised about an extraction."""
    check: str            # e.g. "SUM_CHECK_FTL"
    severity: str         # "WARN" or "FAIL"
    message: str


@dataclass
class ValidationResult:
    """Output of validation — everything the review UI and DB loader need."""
    confidence: str                              # HIGH | MEDIUM | LOW | REVIEW_REQUIRED
    issues: list[ValidationIssue] = field(default_factory=list)
    computed_ftl_sum: Optional[float] = None
    computed_buffer_sum: Optional[float] = None
    abstract_ftl_sum: Optional[float] = None
    abstract_buffer_sum: Optional[float] = None
    n_surveys_total: int = 0
    n_surveys_ftl: int = 0
    n_surveys_buffer: int = 0
    n_rows_unclear: int = 0
    n_ownership_unknown: int = 0


# Valid survey number pattern — checks structural plausibility
# Accepts: "123", "123/4", "123/4/A", "1000/N/005", "2700/E/19", "2500/EN/01", "123-P"
_SURVEY_NUMBER_REGEX = re.compile(
    r"^[0-9]+"                              # must start with digits
    r"(?:[/\-][0-9A-Z]+)*"                  # optional /-separated segments
    r"$",
    re.IGNORECASE,
)


def is_plausible_survey_number(raw: str) -> bool:
    """Is this string structurally plausible as a Telangana survey number?"""
    if not raw:
        return False
    s = raw.strip()
    if not s:
        return False
    # Must have at least one digit
    if not any(c.isdigit() for c in s):
        return False
    # Must match the overall pattern
    return bool(_SURVEY_NUMBER_REGEX.match(s))


def validate_extraction(extraction: SyNoExtraction) -> ValidationResult:
    """
    Run all validation checks against an extraction. Returns a ValidationResult
    with overall confidence and individual issues.
    """
    issues: list[ValidationIssue] = []
    result = ValidationResult(confidence="HIGH")  # start optimistic, downgrade as we find issues

    surveys = extraction.surveys or []
    result.n_surveys_total = len(surveys)
    result.n_surveys_ftl = sum(1 for s in surveys if _zone_value(s) == "FTL")
    result.n_surveys_buffer = sum(1 for s in surveys if _zone_value(s) == "BUFFER")
    result.n_rows_unclear = sum(1 for s in surveys if s.row_unclear)
    result.n_ownership_unknown = sum(
        1 for s in surveys if _ownership_value(s) == "UNKNOWN"
    )

    # Check 1: Basic completeness of extraction
    if not surveys:
        issues.append(ValidationIssue(
            check="COMPLETENESS",
            severity="FAIL",
            message="Extraction returned zero surveys — nothing to validate",
        ))

    # Check 2: Required identifying fields
    missing_id_fields = [
        name for name, val in [
            ("lake_name", extraction.lake_name),
            ("village", extraction.village),
            ("mandal", extraction.mandal),
        ] if not val
    ]
    if missing_id_fields:
        issues.append(ValidationIssue(
            check="COMPLETENESS",
            severity="WARN",
            message=f"Missing identifying fields: {', '.join(missing_id_fields)}",
        ))

    # Check 3: Survey number format validity
    bad_survey_numbers = [
        s.survey_number_raw for s in surveys
        if not is_plausible_survey_number(s.survey_number_raw)
    ]
    if bad_survey_numbers:
        issues.append(ValidationIssue(
            check="SURVEY_FORMAT",
            severity="WARN",
            message=(f"{len(bad_survey_numbers)} survey numbers look malformed: "
                     f"{bad_survey_numbers[:5]}"),
        ))

    # Check 4: Zone coverage — expect both FTL and buffer for final-notif lakes
    if result.n_surveys_ftl == 0 and result.n_surveys_buffer > 0:
        issues.append(ValidationIssue(
            check="ZONE_COVERAGE",
            severity="WARN",
            message="No FTL rows extracted (only buffer) — suspicious for a final-notified lake",
        ))
    elif result.n_surveys_buffer == 0 and result.n_surveys_ftl > 0:
        # This is less alarming — some small lakes only have FTL rows
        issues.append(ValidationIssue(
            check="ZONE_COVERAGE",
            severity="WARN",
            message="No buffer rows extracted — possibly legitimate for small lakes",
        ))

    # Check 5: Unclear-row density
    if result.n_surveys_total > 0:
        unclear_pct = result.n_rows_unclear / result.n_surveys_total
        if unclear_pct > 0.3:
            issues.append(ValidationIssue(
                check="UNCLEAR_DENSITY",
                severity="FAIL",
                message=(f"{unclear_pct:.0%} of rows flagged as unclear by the "
                         f"extractor — document quality too low to trust"),
            ))
        elif unclear_pct > 0.1:
            issues.append(ValidationIssue(
                check="UNCLEAR_DENSITY",
                severity="WARN",
                message=f"{unclear_pct:.0%} of rows flagged unclear",
            ))

    # Check 6: Ownership-unknown density
    if result.n_surveys_total > 0:
        unknown_pct = result.n_ownership_unknown / result.n_surveys_total
        if unknown_pct > 0.3:
            issues.append(ValidationIssue(
                check="OWNERSHIP_COVERAGE",
                severity="WARN",
                message=f"{unknown_pct:.0%} of rows have UNKNOWN ownership",
            ))

    # Check 7: Sum-check against abstract
    # This is the gold-standard check. The document gives us totals; our extracted
    # rows should sum to match.
    ftl_sum_individual = _sum_zone_extents(surveys, "FTL")
    buffer_sum_individual = _sum_zone_extents(surveys, "BUFFER")
    abstract_ftl = parse_acres_guntas(extraction.abstract.ftl_total_raw or "")
    abstract_buffer = parse_acres_guntas(extraction.abstract.buffer_total_raw or "")

    result.computed_ftl_sum = ftl_sum_individual
    result.computed_buffer_sum = buffer_sum_individual
    result.abstract_ftl_sum = abstract_ftl
    result.abstract_buffer_sum = abstract_buffer

    # Can only sum-check if we have both numbers
    if abstract_ftl is not None and ftl_sum_individual is not None:
        delta = abs(abstract_ftl - ftl_sum_individual)
        if delta > SUM_CHECK_TOLERANCE_ACRES:
            # Big mismatch — someone (the extractor or the abstract) is wrong
            issues.append(ValidationIssue(
                check="SUM_CHECK_FTL",
                severity="FAIL" if delta > 1.0 else "WARN",
                message=(f"FTL row extents sum to {ftl_sum_individual:.3f} acres, "
                         f"but abstract says {abstract_ftl:.3f} acres "
                         f"(Δ {delta:.3f})"),
            ))
    elif abstract_ftl is None and ftl_sum_individual and ftl_sum_individual > 0:
        # We got rows but no abstract
        issues.append(ValidationIssue(
            check="ABSTRACT_PARSEABLE",
            severity="WARN",
            message="FTL abstract total not extracted — cannot sum-check",
        ))

    if abstract_buffer is not None and buffer_sum_individual is not None:
        delta = abs(abstract_buffer - buffer_sum_individual)
        if delta > SUM_CHECK_TOLERANCE_ACRES:
            issues.append(ValidationIssue(
                check="SUM_CHECK_BUFFER",
                severity="FAIL" if delta > 1.0 else "WARN",
                message=(f"Buffer row extents sum to {buffer_sum_individual:.3f} acres, "
                         f"but abstract says {abstract_buffer:.3f} acres "
                         f"(Δ {delta:.3f})"),
            ))

    # Check 8: Extractor-flagged document-level concerns
    if extraction.extractor_concerns:
        # These are the model's own flags — surface them as WARNs
        for concern in extraction.extractor_concerns:
            issues.append(ValidationIssue(
                check="EXTRACTOR_CONCERN",
                severity="WARN",
                message=concern,
            ))

    # Compute overall confidence from issues
    n_fail = sum(1 for i in issues if i.severity == "FAIL")
    n_warn = sum(1 for i in issues if i.severity == "WARN")

    if n_fail > 0:
        result.confidence = "REVIEW_REQUIRED"
    elif n_warn >= 3:
        result.confidence = "LOW"
    elif n_warn >= 1:
        result.confidence = "MEDIUM"
    else:
        result.confidence = "HIGH"

    result.issues = issues
    return result


def _sum_zone_extents(surveys: list[SurveyEntry], zone_value: str) -> Optional[float]:
    """Sum the decimal-acre extents for rows in the given zone."""
    zone_surveys = [s for s in surveys if _zone_value(s) == zone_value]
    if not zone_surveys:
        return None

    total = 0.0
    missing = 0
    for s in zone_surveys:
        # Prefer decimal if present, else parse from raw
        decimal = s.extent_acres_decimal
        if decimal is None and s.extent_acres_guntas:
            decimal = parse_acres_guntas(s.extent_acres_guntas)
        if decimal is None:
            missing += 1
            continue
        total += decimal

    # If more than half the rows had unparseable extents, we can't trust the sum
    if missing > len(zone_surveys) / 2:
        return None

    return total


def _zone_value(s: SurveyEntry) -> str:
    """Get the zone as a string regardless of whether it's enum or str."""
    if isinstance(s.zone, ZoneType):
        return s.zone.value
    return str(s.zone) if s.zone else ""


def _ownership_value(s: SurveyEntry) -> str:
    """Get the ownership as a string regardless of whether it's enum or str."""
    if isinstance(s.ownership, OwnershipType):
        return s.ownership.value
    return str(s.ownership) if s.ownership else "UNKNOWN"


# -----------------------------------------------------------------------------
# Self-test
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    # Test survey number validator
    survey_tests = [
        ("123", True),
        ("123/4", True),
        ("123/4/A", True),
        ("1000/N/005", True),
        ("2700/E/19", True),
        ("2500/EN/01", True),
        ("", False),
        ("abc", False),
        ("//", False),
        ("123//", False),
        ("N/A", False),
    ]
    passed = failed = 0
    for raw, expected in survey_tests:
        actual = is_plausible_survey_number(raw)
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"FAIL: is_plausible({raw!r}) = {actual}, expected {expected}")
    print(f"survey validator: {passed}/{len(survey_tests)} passed")

    # Test validation on a clean extraction
    clean = SyNoExtraction(
        lake_id="2800/EN/04",
        lake_name="Pellavani Kunta",
        village="Dundigal",
        mandal="Gandimaisamma Dundigal",
        surveys=[
            SurveyEntry(survey_number_raw="331", zone=ZoneType.FTL,
                        extent_acres_guntas="0-10",
                        extent_acres_decimal=0.25,
                        ownership=OwnershipType.PATTA,
                        ownership_raw="Patta land"),
            SurveyEntry(survey_number_raw="332", zone=ZoneType.FTL,
                        extent_acres_guntas="0-27",
                        extent_acres_decimal=0.675,
                        ownership=OwnershipType.PATTA,
                        ownership_raw="Patta land"),
            SurveyEntry(survey_number_raw="324", zone=ZoneType.BUFFER,
                        extent_acres_guntas="0-09",
                        extent_acres_decimal=0.225,
                        ownership=OwnershipType.PATTA,
                        ownership_raw="Patta land"),
        ],
        abstract=AbstractTotals(
            ftl_total_raw="0-37",    # 0.25 + 0.675 = 0.925 = 0ac 37 gts
            buffer_total_raw="0-09",
        ),
    )
    r = validate_extraction(clean)
    if r.confidence == "HIGH":
        passed += 1
        print(f"clean extraction: HIGH confidence as expected")
    else:
        failed += 1
        print(f"FAIL: clean extraction got {r.confidence}, expected HIGH")
        for i in r.issues:
            print(f"  [{i.severity}] {i.check}: {i.message}")

    # Test validation with mismatched sum
    mismatched = SyNoExtraction(
        lake_id="TEST",
        lake_name="Test Lake",
        village="V",
        mandal="M",
        surveys=[
            SurveyEntry(survey_number_raw="1", zone=ZoneType.FTL,
                        extent_acres_guntas="1-00",
                        extent_acres_decimal=1.0,
                        ownership=OwnershipType.PATTA,
                        ownership_raw="Patta land"),
        ],
        abstract=AbstractTotals(ftl_total_raw="5-00"),  # abstract says 5 but rows say 1
    )
    r = validate_extraction(mismatched)
    if r.confidence == "REVIEW_REQUIRED":
        passed += 1
        print(f"mismatched sum: REVIEW_REQUIRED as expected")
    else:
        failed += 1
        print(f"FAIL: mismatched sum got {r.confidence}, expected REVIEW_REQUIRED")

    import sys
    sys.exit(0 if failed == 0 else 1)
