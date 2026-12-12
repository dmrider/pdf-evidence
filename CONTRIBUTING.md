# Contributing

Issues and pull requests are welcome; there is no promise of a reply time.

By submitting a contribution, you agree that it is licensed under the Apache License 2.0, the
same licence as this project (section 5 of the licence).

Never add real documents or personal data: tests build made-up PDFs in `tests/pdf_fixtures.py`.
A change to how pages render must also bump `RENDER_VERSION` in `pdf_evidence/pdfium.py` and
record new golden values (`tests/test_golden.py`).
