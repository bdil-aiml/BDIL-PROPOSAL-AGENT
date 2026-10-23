# Publisher / OpenXML structural fixture

## Why it exists

`documents/PRU_T72_Module_Breakdown.docx` is confidential and unavailable in this
repository (gitignored `/documents/`). Publisher and OpenXML regression tests
must not depend on it.

This fixture exercises **generic** composition→DOCX publishing and OpenXML
editing behavior with fully synthetic content.

## Tests that use it

- `tests/test_template_publisher.py`
- `tests/test_openxml_editor.py` (structural/safety cases)
- `tests/test_openxml_xpath_safety.py` (cd52c8c parameterized XPath coverage)

## Synthetic content declaration

All visible text is synthetic. There is no BDIL customer/project programme
content, no T-72/SENTINEL/ACUS material, and no personal identifiers.

Representative tokens: `Synthetic Programme Alpha`, `Module A`, `TEST-001`,
`Synthetic Org Limited`.

## Structures intentionally included

- Cover paragraphs + metadata table
- DrawingML+VML AlternateContent textboxes (cover/banner/diagram/header)
- Heading / body paragraph prototypes
- Numbering definition `numId=1` with bullet at `ilvl=3`
- 3-column technical table and 5-column BOM table (with shading)
- Header + footer with branding and PAGE/NUMPAGES fields
- Trailing body insertion slot

## Structures intentionally excluded / not claimed

- Does **not** model PRU visual layout or pagination
- Does **not** claim Word-finalized fidelity
- Does **not** include media images, multi-section headers, or certified
  binding contracts (`templates/bdil_pru_v1`)
- Not a substitute for production template packages

## Rebuild

```text
python tests/fixtures/docx/build_publisher_structural_fixture.py
```

SHA-256 is recorded in `publisher_structural_fixture.sha256.txt`.
