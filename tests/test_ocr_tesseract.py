"""End to end with the real Tesseract: a page with no text layer is OCRed and its values verified.

The other OCR tests replace Tesseract with a fake. This one runs the installed program, so it is
skipped where Tesseract is not installed (set TESSERACT_CMD when it is not on PATH). Made-up
text only.
"""

import pytesseract
import pytest

import pdf_evidence.ocr as ocr
import pdf_evidence.verify as verify
from pdf_evidence import open_pdf
from tests.pdf_fixtures import write_scanned_pdf


def _tesseract_installed() -> bool:
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _tesseract_installed(), reason="Tesseract is not installed")


def scanned_pdf(path):
    """One page that is only a picture of printed text, the way a scanner makes it."""
    write_scanned_pdf(path, [(40, 80, "Ferritin 88 ug/L"), (40, 130, "Glucose 5.1 mmol/L")])


def test_a_page_with_no_text_layer_is_ocred_and_its_values_verified(tmp_path):
    pdf = tmp_path / "scan.pdf"
    scanned_pdf(pdf)
    options = ocr.OcrOptions(cache=ocr.OcrIndexCache(tmp_path / "ocr-cache"))

    with open_pdf(pdf) as doc:
        assert doc.text(0).strip() == ""  # no text layer
        index, from_cache = ocr.ensure_ocr_index(pdf, doc, 0, options=options)
    assert from_cache is False and index["engine"] == "tesseract"
    assert "Ferritin" in index["text"] and "88" in index["text"]
    assert index["confidence"] > 0.5

    reading = {
        "field_key": "ferritin",
        "kind": "number",
        "value": "88",
        "unit": "ug/L",
        "collected_date": None,
        "reference": None,
        "page": 0,
        "quote": "Ferritin 88 ug/L",
    }
    changed = {**reading, "value": "86", "quote": "Ferritin 86 ug/L"}
    found, wrong = verify.verify_readings(str(pdf), [reading, changed], ocr_options=options)["results"]
    assert found["status"] == "found" and found["source"] == "ocr"
    assert found["region"]["coordinate_space"] == "rendered_image_px"
    assert wrong["status"] == "not_found"  # a value the page does not print is never confirmed
