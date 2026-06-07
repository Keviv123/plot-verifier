"""
Test the HMDA lakes parser against a realistic HTML fixture.

The fixture mirrors the actual structure of lakes.hmda.gov.in — ASP.NET
GridView with id 'gv_showlakes', DD-MM-YYYY dates, Click buttons for FTL
/ CADASTRAL / Synos.
"""

import sys
from datetime import date
from pathlib import Path

# Add parent dir to path so we can import the scraper module
sys.path.insert(0, str(Path(__file__).parent.parent))

from scrapers.hmda_lakes_master import parse_lakes_table, parse_hmda_date


FIXTURE_HTML = """
<html>
<body>
<table id="gv_showlakes">
<tr>
<th>Sno</th><th>District</th><th>Mandal</th><th>Village</th>
<th>Name of the lake</th><th>LakeID</th>
<th>Date of Preliminary Notification</th><th>Date of Final Notification</th>
<th>FTL</th><th>CADASTRAL</th><th>Synos &amp; Area Effecting in FTL &amp; BufferZone</th>
</tr>
<tr>
<td>1</td><td>Siddipet</td><td>Wargal</td><td>Gauramaram</td>
<td>Yelameru Kunta</td><td>871</td>
<td>01-02-2025</td><td></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl02$btn_pros','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl02$btn_plan','')">Click</a></td>
<td></td>
</tr>
<tr>
<td>2</td><td>Medchal-Malkajgiri</td><td>Shamirpet</td><td>Majeedpur</td>
<td>Gairan Nela Kunta</td><td>1825</td>
<td>19-08-2016</td><td></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl03$btn_pros','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl03$btn_plan','')">Click</a></td>
<td></td>
</tr>
<tr>
<td>4</td><td>Sangareddy</td><td>Gummadidala</td><td>Gummadidala</td>
<td>Erra Cheruvu</td><td>1025</td>
<td>19-08-2016</td><td>30-09-2024</td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl05$btn_pros','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl05$btn_plan','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl05$btn_bufferzone','')">Click</a></td>
</tr>
<tr>
<td>101</td><td>Medchal-Malkajgiri</td><td>Medchal</td><td>Raj Bollaram</td>
<td>Mondikunta Shikam</td><td>1700/N/008</td>
<td>06-01-2015</td><td>16-09-2019</td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl102$btn_pros','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl102$btn_plan','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl102$btn_bufferzone','')">Click</a></td>
</tr>
<tr>
<td>200</td><td>Rangareddy</td><td>Shamshabad</td><td>Sultanpalle</td>
<td>Korranimi Kunta</td><td>2300/EN/06</td>
<td>18-10-2017</td><td>20-11-2024</td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl201$btn_pros','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl201$btn_plan','')">Click</a></td>
<td><a href="javascript:__doPostBack('gv_showlakes$ctl201$btn_bufferzone','')">Click</a></td>
</tr>
</table>
</body>
</html>
"""


def run_tests() -> int:
    passed = failed = 0

    # Test date parser
    date_tests = [
        ("01-02-2025", date(2025, 2, 1)),
        ("30-09-2024", date(2024, 9, 30)),
        ("", None),
        ("   ", None),
        ("invalid", None),
        ("01/02/2025", date(2025, 2, 1)),
    ]
    print("Date parsing tests:")
    for raw, expected in date_tests:
        actual = parse_hmda_date(raw)
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL: parse({raw!r}) -> {actual}, expected {expected}")
    print(f"  {len(date_tests) - failed} passed")

    # Test table parser
    print("\nTable parsing tests:")
    rows = parse_lakes_table(FIXTURE_HTML, page_number=1)

    # Should parse 5 rows
    if len(rows) != 5:
        failed += 1
        print(f"  FAIL: expected 5 rows, got {len(rows)}")
    else:
        passed += 1

    # Check first row: preliminary only, no final, no buffer document
    r0 = rows[0]
    checks_r0 = [
        (r0.hmda_lake_id, "871"),
        (r0.lake_name, "Yelameru Kunta"),
        (r0.village, "Gauramaram"),
        (r0.mandal, "Wargal"),
        (r0.district, "Siddipet"),
        (r0.preliminary_notification_date, date(2025, 2, 1)),
        (r0.final_notification_date, None),
        (r0.has_buffer_document, False),
    ]
    for actual, expected in checks_r0:
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL r0: got {actual!r}, expected {expected!r}")

    # Check a finally-notified lake (should have buffer document)
    r3 = rows[3]  # Mondikunta Shikam in Raj Bollaram
    checks_r3 = [
        (r3.hmda_lake_id, "1700/N/008"),
        (r3.lake_name, "Mondikunta Shikam"),
        (r3.village, "Raj Bollaram"),
        (r3.mandal, "Medchal"),
        (r3.final_notification_date, date(2019, 9, 16)),
        (r3.has_buffer_document, True),
    ]
    for actual, expected in checks_r3:
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL r3: got {actual!r}, expected {expected!r}")

    # Check the Korranimi Kunta row (interesting Lake ID format: 2300/EN/06)
    r4 = rows[4]
    checks_r4 = [
        (r4.hmda_lake_id, "2300/EN/06"),
        (r4.has_buffer_document, True),
        (r4.preliminary_notification_date, date(2017, 10, 18)),
        (r4.final_notification_date, date(2024, 11, 20)),
    ]
    for actual, expected in checks_r4:
        if actual == expected:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL r4: got {actual!r}, expected {expected!r}")

    print(f"  {passed - (len(date_tests) - failed if failed < len(date_tests) else 0)} checks passed")

    print(f"\nTotal: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_tests())
