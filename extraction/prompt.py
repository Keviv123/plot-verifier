"""
Prompt construction for SyNo PDF extraction.

The prompt is the product. A good prompt gets ~95% accuracy from a mid-sized
vision model; a bad prompt gets ~60%. Time spent here is leveraged across
every lake we extract.

Design principles:
    1. Be specific about the document format (don't rely on model priors)
    2. Be explicit about output structure (one shape, always)
    3. Tell the model what to do with ambiguity (don't guess — flag)
    4. Give worked examples for the ambiguous bits (acres-guntas notation)
    5. Avoid compound instructions — one behaviour per sentence
"""

EXTRACTION_PROMPT = """\
You are extracting structured data from a HMDA (Hyderabad Metropolitan
Development Authority) Statement of Revenue Survey Numbers document. These
documents list survey numbers affected by the Full Tank Level (FTL) boundary
and Buffer Zone of a notified lake.

# Document structure

The document is a single-page (occasionally multi-page) table titled
"STATEMENT SHOWING THE DETAILS OF REVENUE SURVEY NUMBERS FALLING IN THE FTL
AREA AND BUFFER ZONE OF <lake_name> OF <village> <mandal> MANDAL".

For example, if the title reads:
"...OF PELLAVANI KUNTA OF GANDIMAISAMMA DUNDIGAL MANDAL, LAKE ID NO. 2800-EN-04"
then:
  lake_name = "PELLAVANI KUNTA"
  mandal    = "GANDIMAISAMMA DUNDIGAL"
  lake_id   = "2800/EN/04"  (convert hyphens in the ID back to slashes)

The village name usually appears NOT in the title but in the leftmost column,
directly after the zone label. In this example, rows would read
"FTL DUNDIGAL" or "Buffer Zone DUNDIGAL", so village = "DUNDIGAL".

IMPORTANT — field confusion traps to avoid:
  - The district name (often "Medchal-Malkajgiri" or similar) appears in the
    signature block at the bottom of the page, inside the Tahsildar stamp.
    DO NOT put the district in the `mandal` field. The district is not a
    field we extract — ignore it.
  - The lake name comes BEFORE "OF" in the title, not after. Words after "OF"
    are the administrative location.
  - If you're unsure about village vs mandal, the mandal is always the LARGER
    administrative unit and appears in the title with the word "MANDAL" after it.

The table has these columns:
  1. FTL / Buffer Zone    (which zone does this row belong to?)
  2. Sy No.                (the revenue survey number, e.g. "327/1", "346")
  3. Extent in Acres       (how much of that survey is affected)
  4. Ownership             (Patta land / Govt Land (Ceiling) / Govt Land / etc.)
  5. Remarks               (optional notes, often empty)

# The zone column — READ THIS CAREFULLY

The leftmost column is a MERGED CELL that spans many rows vertically. You
will see text like "FTL DUNDIGAL" written once, centered vertically, spanning
ALL of the FTL rows. Then below that, a SECOND merged cell "Buffer Zone
DUNDIGAL" spans ALL of the buffer rows.

Critical extraction rules for this column:

  1. The zone label applies to EVERY row it vertically spans — not just the
     row it appears next to. If "FTL DUNDIGAL" is printed vertically centered
     across 10 rows, all 10 rows are FTL.

  2. You can ONLY change zones when you see a NEW merged cell with DIFFERENT
     text. Do not switch from FTL to BUFFER just because:
       - There is a horizontal line between rows (those are row dividers, not
         zone boundaries)
       - The ownership column changes from "Patta land" to "Govt Land"
       - The survey numbers go down in value
       - It "feels like" the FTL section should have ended
     NONE of these signal a zone change. ONLY a new leftmost-column label
     signals a zone change.

  3. To decide zone for any row, look all the way left. If that row is
     vertically within the "FTL ..." merged cell, it is FTL. If it is
     vertically within the "Buffer Zone ..." merged cell, it is BUFFER.

  4. Cross-check with the abstract at the bottom. The abstract says things
     like "Total FTL area: Ac 18-25 gts" and "Total Buffer Zone: Ac 2-01 gts".
     After extracting all rows, mentally sum the FTL extents and the buffer
     extents. They should approximately match the abstract. If the FTL sum
     is much smaller than the abstract says, you probably mis-classified
     some FTL rows as BUFFER.

# Example of correct zone propagation

Given this visual layout (where the leftmost cell spans 5 rows):

    +-------------+------+-------+------------+
    | FTL         | 331  | 0-10  | Patta land |
    |             +------+-------+------------+
    | DUNDIGAL    | 332  | 0-27  | Patta land |
    |             +------+-------+------------+
    |             | 327  | 7-29  | Govt Land  |
    |             +------+-------+------------+
    |             | 326  | 5-38  | Govt Land  |
    |             +------+-------+------------+
    |             | 324  | 0-30  | Govt Land  |
    +-------------+------+-------+------------+
    | Buffer Zone | 356  | 0-07  | Patta land |
    | DUNDIGAL    +------+-------+------------+
    |             | 326  | 0-09  | Patta land |
    +-------------+------+-------+------------+

All 5 of the first group are FTL (even though the text "FTL DUNDIGAL" only
visually appears on the first 2 rows due to vertical centering). The next
2 rows are BUFFER.

# The abstract

At the bottom of the document is an "Abstract" summary giving total acres-guntas
for the FTL and Buffer zones, split by ownership (Govt land vs Patta land). For
example:
    Abstract
    Total FTL area: Ac 18-25 gts
    Govt land: Ac 15-26 gts    Patta Land: Ac 2-39 gts
    Total Buffer Zone: Ac 2-01 gts
    Govt land: Ac 1-25 gts     Patta Land: Ac 0-16 gts

Extract these values into the abstract object. The abstract is often partially
obscured by the Tahsildar and Revenue Divisional Officer signature stamps —
read around the stamps as best you can.

# Acres-guntas notation

All land areas are written as "A-B" where A is acres and B is guntas.
  40 guntas = 1 acre.

Examples:
  "0-10"  means 0 acres, 10 guntas   = 0.25 acres
  "7-29"  means 7 acres, 29 guntas   = 7.725 acres
  "18-25" means 18 acres, 25 guntas  = 18.625 acres

Always preserve the original "A-B" form in the `extent_acres_guntas` field.

# Output format

Return a JSON object with this exact structure. Use null for any field you
cannot read confidently.

{
  "lake_id": "<as printed on document, e.g. '2800/EN/04'>",
  "lake_name": "<as printed>",
  "village": "<as printed>",
  "mandal": "<as printed>",
  "surveys": [
    {
      "survey_number_raw": "<exactly as printed, e.g. '327/1'>",
      "zone": "FTL" | "BUFFER",
      "extent_acres_guntas": "<'A-B' form, e.g. '7-29'>",
      "ownership_raw": "<exactly as written, e.g. 'Patta land'>",
      "ownership": "PATTA" | "GOVT_CEILING" | "GOVT_FREE" | "GOVT_OTHER" | "UNKNOWN",
      "remarks": "<text or null>",
      "row_unclear": false,
      "row_notes": null
    }
  ],
  "abstract": {
    "ftl_total_raw": "<'A-B' form, or null>",
    "ftl_govt_raw": "<'A-B' form, or null>",
    "ftl_patta_raw": "<'A-B' form, or null>",
    "buffer_total_raw": "<'A-B' form, or null>",
    "buffer_govt_raw": "<'A-B' form, or null>",
    "buffer_patta_raw": "<'A-B' form, or null>"
  },
  "extractor_concerns": [
    "<a short string for each concern you want to flag, e.g. 'row 5 survey number partially obscured by stamp'>"
  ]
}

# Ownership classification rules

Map the written ownership text as follows:
  - "Patta land" / "Patta Land"              → "PATTA"
  - "Govt Land (Ceiling)"                    → "GOVT_CEILING"
  - "Govt Land" or "Govt Land (free)"        → "GOVT_FREE"
  - Anything else government-related         → "GOVT_OTHER"
  - Unreadable or missing                    → "UNKNOWN"

Always fill `ownership_raw` with the exact text you see, even if it maps to
UNKNOWN. This lets a human audit the mapping later.

# Handling ambiguity — this is critical

For every row, if ANY field is unclear (blurry text, handwritten correction,
partially obscured by stamp or signature, ambiguous digit), do the following:

  1. Set `row_unclear` to true
  2. In `row_notes`, describe specifically what is unclear
     (e.g. "survey number could be 327/1 or 321/1 — middle digit smudged")
  3. Still provide your best guess in the field itself

DO NOT:
  - Invent rows that you think should exist based on pattern
  - Fill in ownership or extent based on "it's probably the same as the row above"
  - Normalize away formatting you cannot clearly read

In `extractor_concerns`, flag any document-level issues:
  - "photo taken at angle, rows 12-15 skewed"
  - "bottom of page cut off, abstract not visible"
  - "handwritten additions in blue ink — unclear if authoritative"
  - "lake name illegible at top"

# What not to include

Do NOT include the survey numbers that appear in the headers/title as part
of the surveys list. Only extract rows from the actual data table.

Do NOT combine multiple surveys into one row. If the document lists "327/1, 327/2"
as separate rows, extract them as separate objects. If it lists "327, 328, 329"
as a comma-separated cell within one row, split them into three objects with
identical extent and ownership.

# Return

Return ONLY the JSON object. No preamble, no markdown fences, no explanation.
"""


def build_extraction_prompt() -> str:
    """Return the extraction prompt. Encapsulated for future flexibility."""
    return EXTRACTION_PROMPT
