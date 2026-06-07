"""
Survey number normalization for Telangana land records.

Telangana survey numbers are published in many formats across different
government portals. For plot verification to work reliably, we need a
normalized form that matches equivalent numbers regardless of source format.

Observed formats (from HMDA lakes portal and other sources):
    "123"               - simple
    "123/4"             - subdivision
    "123/4/A"           - sub-subdivision
    "1000/53"           - large base number with subdivision
    "1000/N/005"        - N-prefix (nal / new)
    "2700/E/19"         - E-prefix (extension)
    "2500/EN/01"        - EN-prefix
    "100/N/00/2"        - multi-level
    "200/N/0013"        - padded zeros
    "123-P"             - partial
    "123, 124, 125"     - comma-separated (needs splitting)
    "123 to 128"        - range (needs expansion)
    "123 & 124"         - ampersand (needs splitting)
    "S.No.123"          - with prefix
    "Sy.No 123/4"       - with prefix variant

Normalization strategy:
    1. Strip prefixes ("S.No.", "Sy.No.", "Survey No.")
    2. Strip whitespace, normalize separators
    3. Upper-case any letter components
    4. Remove leading zeros from numeric segments (005 -> 5)
    5. Return a canonical "123/4/A" style string

For lookups, we store both the raw and normalized form. Queries use
normalized for matching but reports show raw for audit clarity.

Range expansion and multi-number parsing is a SEPARATE function (expand_range)
because we want the normalizer to be a pure one-to-one mapping.
"""

import re
from typing import List, Optional


# Prefixes commonly found in published documents
_PREFIX_PATTERNS = [
    r"^S\.?\s*No\.?\s*",
    r"^Sy\.?\s*No\.?\s*",
    r"^Survey\s*No\.?\s*",
    r"^Survey\s*Number\s*",
    r"^Sno\.?\s*",
]


def normalize_survey_number(raw: str) -> Optional[str]:
    """
    Convert a raw survey number string to canonical form.

    Returns None if the input cannot be interpreted as a single survey number.
    Multi-number strings (ranges, comma-separated) should be split first
    using split_survey_list().

    Examples:
        "123"           -> "123"
        "123/4"         -> "123/4"
        " 123 / 4 "     -> "123/4"
        "1000/N/005"    -> "1000/N/5"
        "S.No.123/4/A"  -> "123/4/A"
        "2700/E/19"     -> "2700/E/19"
        "200/N/0013"    -> "200/N/13"
        ""              -> None
        "N/A"           -> None
    """
    if not raw or not isinstance(raw, str):
        return None

    s = raw.strip()
    if not s:
        return None

    # Strip known prefixes (case-insensitive)
    for pattern in _PREFIX_PATTERNS:
        s = re.sub(pattern, "", s, flags=re.IGNORECASE)

    s = s.strip()
    if not s:
        return None

    # Replace common separator variations with '/'
    # Hyphens in survey numbers sometimes mean subdivision (123-4) but sometimes
    # mean "partial" (123-P). We only convert if what follows is numeric.
    s = re.sub(r"-(\d)", r"/\1", s)

    # Normalize whitespace around separators
    s = re.sub(r"\s*/\s*", "/", s)
    s = re.sub(r"\s+", " ", s)

    # Reject obvious non-survey tokens
    if s.upper() in {"N/A", "NA", "NIL", "-", "NONE", "UNKNOWN"}:
        return None

    # Split into components and normalize each
    parts = s.split("/")
    normalized_parts = []
    for part in parts:
        part = part.strip()
        if not part:
            # Empty segments (double slashes) are treated as data errors — skip
            continue
        normalized_parts.append(_normalize_part(part))

    if not normalized_parts:
        return None

    # Must have at least one numeric component to be a valid survey number
    if not any(_is_numeric_part(p) for p in normalized_parts):
        return None

    return "/".join(normalized_parts)


def _normalize_part(part: str) -> str:
    """Normalize a single component of a survey number."""
    # If purely numeric, strip leading zeros (but preserve "0" itself)
    if part.isdigit():
        return str(int(part))

    # If purely alpha, upper-case
    if part.isalpha():
        return part.upper()

    # Mixed: could be "123A", "00/N", or with trailing letters like "123-P"
    # Handle "NNN<letter>" as a single unit
    m = re.match(r"^(\d+)([A-Za-z]+)$", part)
    if m:
        return f"{int(m.group(1))}{m.group(2).upper()}"

    # Handle "<letter>NNN"
    m = re.match(r"^([A-Za-z]+)(\d+)$", part)
    if m:
        return f"{m.group(1).upper()}{int(m.group(2))}"

    # Give up and uppercase — preserves as-is for weird formats rather than dropping data
    return part.upper()


def _is_numeric_part(part: str) -> bool:
    """Check if a part contains any digits (to validate it's a survey number)."""
    return any(c.isdigit() for c in part)


def split_survey_list(raw: str) -> List[str]:
    """
    Split a string that contains multiple survey numbers into individual ones.

    Handles:
        - Comma-separated: "123, 124, 125"
        - Ampersand: "123 & 124"
        - Semicolon: "123; 124"
        - "and": "123 and 124"
        - Line breaks and tabs
    Does NOT handle:
        - Range expressions ("123 to 128") — those go through expand_range()
          separately. We keep these as a distinct concept because range
          expansion can produce many values and may be an error to silently
          do automatically.

    Returns a list of raw strings (not normalized) preserving order.
    """
    if not raw or not isinstance(raw, str):
        return []

    # Normalize separators to commas
    s = raw
    s = re.sub(r"\s+and\s+", ",", s, flags=re.IGNORECASE)
    s = s.replace("&", ",").replace(";", ",")
    s = re.sub(r"[\n\r\t]+", ",", s)

    parts = [p.strip() for p in s.split(",")]
    return [p for p in parts if p]


def expand_range(raw: str) -> Optional[List[str]]:
    """
    Expand range expressions like "123 to 128" into individual survey numbers.

    Returns None if the input doesn't look like a range.
    Returns the expanded list of normalized survey numbers otherwise.

    Only handles simple numeric ranges. Does not expand things like
    "123/4 to 123/8" — if you see a subdivision range, it needs human review.

    Examples:
        "123 to 128"     -> ["123", "124", "125", "126", "127", "128"]
        "123 - 128"      -> ["123", "124", "125", "126", "127", "128"]
        "123/4 to 123/8" -> None  (subdivision range, needs manual review)
        "123, 124"       -> None  (comma list, not a range — use split_survey_list)
    """
    if not raw or not isinstance(raw, str):
        return None

    s = raw.strip()
    # Match "NNN to NNN" or "NNN - NNN"
    m = re.match(r"^(\d+)\s*(?:to|-)\s*(\d+)$", s, re.IGNORECASE)
    if not m:
        return None

    start, end = int(m.group(1)), int(m.group(2))
    if end < start:
        return None  # probably a data error
    if end - start > 500:
        # Sanity cap: ranges larger than 500 are suspicious. Let a human decide.
        return None

    return [str(n) for n in range(start, end + 1)]


# -----------------------------------------------------------------------------
# Self-test when run directly
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    # Normalization tests: (input, expected_output)
    normalize_tests = [
        ("123", "123"),
        ("123/4", "123/4"),
        (" 123 / 4 ", "123/4"),
        ("123/4/A", "123/4/A"),
        ("1000/53", "1000/53"),
        ("1000/N/005", "1000/N/5"),
        ("2700/E/19", "2700/E/19"),
        ("2500/EN/01", "2500/EN/1"),
        ("100/N/00/2", "100/N/0/2"),
        ("200/N/0013", "200/N/13"),
        ("S.No.123/4", "123/4"),
        ("Sy.No 123/4", "123/4"),
        ("Survey No. 123", "123"),
        ("sno. 123/4", "123/4"),
        ("123-4", "123/4"),           # hyphen to slash
        ("123a", "123A"),             # lowercase letter
        ("123/n/5", "123/N/5"),       # lowercase segment
        ("", None),
        ("   ", None),
        ("N/A", None),
        ("-", None),
        ("NIL", None),
        ("abc", None),                # no numeric part
    ]

    split_tests = [
        ("123, 124, 125", ["123", "124", "125"]),
        ("123 & 124", ["123", "124"]),
        ("123; 124", ["123", "124"]),
        ("123 and 124", ["123", "124"]),
        ("123", ["123"]),
        ("", []),
    ]

    range_tests = [
        ("123 to 128", ["123", "124", "125", "126", "127", "128"]),
        ("123-128", ["123", "124", "125", "126", "127", "128"]),
        ("123/4 to 123/8", None),
        ("123, 124", None),
    ]

    passed = failed = 0

    print("Normalization tests:")
    for raw, expected in normalize_tests:
        actual = normalize_survey_number(raw)
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL: normalize({raw!r}) -> {actual!r}, expected {expected!r}")

    print(f"  {passed - failed}/{len(normalize_tests)} passed")

    p2 = f2 = 0
    print("\nSplit tests:")
    for raw, expected in split_tests:
        actual = split_survey_list(raw)
        if actual == expected:
            p2 += 1
        else:
            f2 += 1
            print(f"  FAIL: split({raw!r}) -> {actual!r}, expected {expected!r}")
    print(f"  {p2}/{len(split_tests)} passed")

    p3 = f3 = 0
    print("\nRange expansion tests:")
    for raw, expected in range_tests:
        actual = expand_range(raw)
        if actual == expected:
            p3 += 1
        else:
            f3 += 1
            print(f"  FAIL: expand({raw!r}) -> {actual!r}, expected {expected!r}")
    print(f"  {p3}/{len(range_tests)} passed")

    total_failed = failed + f2 + f3
    if total_failed == 0:
        print("\nAll normalization tests passed.")
        sys.exit(0)
    else:
        print(f"\n{total_failed} tests failed.")
        sys.exit(1)
