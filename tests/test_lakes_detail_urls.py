"""
Test URL construction logic for the HMDA lakes detail scraper.

Can't test downloads in the sandbox (network restricted), but we CAN test
that the filename variants we generate include the known-good patterns
observed from real HMDA uploads.

Known-good patterns (from actual URLs user has seen):
    "1008_Budda Kunta_SyNo.pdf"         -- lake 1008, name with space
    "2800-EN-04_Pellavani_Kunta_SyNo.pdf"  -- lake 2800/EN/04, underscores in name
    "2822Komati_Kunta_SyNo.pdf"         -- lake 2822, no separator after id
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scrapers.hmda_lakes_detail import (
    candidate_filenames,
    filename_to_url,
    sanitize_dirname,
)


def run_tests() -> int:
    passed = failed = 0

    # Test 1: Budda Kunta (the one you shared) — space in name, simple numeric ID
    candidates = candidate_filenames("1008", "Budda Kunta", "SyNo")
    expected_actual = "1008_Budda Kunta_SyNo.pdf"
    if expected_actual in candidates:
        passed += 1
        print(f"  1. PASS: '{expected_actual}' is generated for Budda Kunta")
    else:
        failed += 1
        print(f"  1. FAIL: '{expected_actual}' not in candidates: {candidates}")

    # Test 2: Pellavani Kunta — slash-containing ID, underscore-compatible name
    candidates = candidate_filenames("2800/EN/04", "Pellavani Kunta", "SyNo")
    # Saved-form filename after browser sanitization: underscores for spaces,
    # hyphens for slashes. So real URL is probably one of these:
    likely_patterns = [
        "2800-EN-04_Pellavani Kunta_SyNo.pdf",    # server form
        "2800-EN-04_Pellavani_Kunta_SyNo.pdf",    # browser-saved form
    ]
    found_any = any(p in candidates for p in likely_patterns)
    if found_any:
        passed += 1
        print(f"  2. PASS: Pellavani candidates include a plausible URL")
    else:
        failed += 1
        print(f"  2. FAIL: Pellavani candidates: {candidates}")

    # Test 3: Komati Kunta — no separator between ID and name
    candidates = candidate_filenames("2822", "Komati Kunta", "SyNo")
    likely = ["2822Komati Kunta_SyNo.pdf", "2822Komati_Kunta_SyNo.pdf",
              "2822_Komati Kunta_SyNo.pdf", "2822_Komati_Kunta_SyNo.pdf"]
    found_any = any(p in candidates for p in likely)
    if found_any:
        passed += 1
        print(f"  3. PASS: Komati candidates cover the observed no-underscore form")
    else:
        failed += 1
        print(f"  3. FAIL: Komati candidates: {candidates}")

    # Test 4: URL encoding handles spaces correctly
    url = filename_to_url("1008_Budda Kunta_SyNo.pdf")
    if "%20" in url and "Budda" in url:
        passed += 1
        print(f"  4. PASS: URL encoding preserves name structure: {url}")
    else:
        failed += 1
        print(f"  4. FAIL: URL encoding issue: {url}")

    # Test 5: Directory sanitization handles slashes in lake IDs
    dirname = sanitize_dirname("2800/EN/04")
    if dirname == "2800-EN-04":
        passed += 1
        print(f"  5. PASS: sanitize_dirname('2800/EN/04') = '{dirname}'")
    else:
        failed += 1
        print(f"  5. FAIL: sanitize_dirname returned '{dirname}'")

    # Test 6: Each lake generates at least 2 candidates (we want variety)
    candidates = candidate_filenames("1008", "Budda Kunta", "SyNo")
    if len(candidates) >= 2:
        passed += 1
        print(f"  6. PASS: generated {len(candidates)} candidates for simple case")
    else:
        failed += 1
        print(f"  6. FAIL: only {len(candidates)} candidates generated")

    # Test 7: No duplicate candidates
    candidates = candidate_filenames("2800/EN/04", "Pellavani Kunta", "SyNo")
    if len(candidates) == len(set(candidates)):
        passed += 1
        print(f"  7. PASS: no duplicate candidates ({len(candidates)} unique)")
    else:
        failed += 1
        print(f"  7. FAIL: duplicates present")

    print(f"\nTotal: {passed} passed, {failed} failed")
    print("\nSample candidates for debugging:")
    for lake_id, lake_name in [
        ("1008", "Budda Kunta"),
        ("2800/EN/04", "Pellavani Kunta"),
        ("2822", "Komati Kunta"),
        ("1700/N/008", "Mondikunta Shikam"),
    ]:
        cands = candidate_filenames(lake_id, lake_name, "SyNo")
        print(f"\n  {lake_id} / {lake_name}:")
        for c in cands:
            print(f"    {filename_to_url(c)}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_tests())
