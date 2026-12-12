"""verify_readings tests on made-up PDFs."""

import functools

import pytesseract
import pytest

import pdf_evidence.ocr as ocr
import pdf_evidence.verify as verify
from pdf_evidence import PdfEvidenceError, open_pdf
from pdf_evidence.document import PdfDocument
from tests.pdf_fixtures import write_text_pdf

OCR_DPI = ocr.DEFAULT_OCR_DPI


@pytest.fixture()
def doc_root(tmp_path, monkeypatch):
    """A folder for the test's PDFs; verify_readings in these tests uses an OCR cache under it."""
    root = tmp_path / "docs"
    root.mkdir()
    options = ocr.OcrOptions(cache=ocr.OcrIndexCache(tmp_path / "ocr-cache"))
    monkeypatch.setattr(verify, "verify_readings", functools.partial(verify.verify_readings, ocr_options=options))
    return root


def make_pdf(path, pages, rotation=0):
    """pages: a list of lists of (x, y, text) to draw. An empty list makes a blank page."""
    write_text_pdf(path, pages, size=(300, 200), fontsize=12, rotation=rotation)


def reading(**overrides):
    base = {
        "field_key": "ferritin",
        "kind": "number",
        "value": "88",
        "unit": "ug/L",
        "collected_date": None,
        "reference": None,
        "page": 0,
        "quote": "Ferritin 88 ug/L",
    }
    base.update(overrides)
    return base


def one(result):
    assert len(result["results"]) == 1
    return result["results"][0]


# --- text layer ---------------------------------------------------------------------


def test_a_quote_in_the_text_layer_is_found_with_a_region(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")]])
    result = verify.verify_readings(str(pdf), [reading()])
    item = one(result)
    assert item["status"] == "found"
    assert item["source"] == "text_layer"
    assert item["confidence"] == pytest.approx(0.98)
    assert item["flag_reason"] is None
    region = item["region"]
    assert region["page"] == 0 and region["coordinate_space"] == "pdf_points"
    x0, y0, x1, y1 = region["bbox"]
    assert x0 > 40 and x1 < 140 and y0 < 60 < y1 + 10  # the box is the value "88", not the label
    assert result["complete"] is True and result["warnings"] == []
    assert result["summary"]["by_status"] == {"found": 1}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_the_region_lies_on_the_rendered_page_even_when_the_page_is_rotated(doc_root, rotation):
    pdf = doc_root / "rot.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")]], rotation=rotation)
    item = one(verify.verify_readings(str(pdf), [reading()]))
    x0, y0, x1, y1 = item["region"]["bbox"]

    # Rendered at 72 dpi, so one pixel is one point.
    with open_pdf(pdf) as doc:
        pixels = doc.render_image(0, 72)
    dark = sum(
        1
        for x in range(int(x0), int(x1))
        for y in range(int(y0), int(y1))
        if 0 <= x < pixels.width and 0 <= y < pixels.height and sum(pixels.getpixel((x, y))) < 300
    )
    assert dark > 20, "the region should cover the printed value on the rendered page"


def test_a_value_the_model_changed_is_not_found(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 80 ug/L")]])
    item = one(verify.verify_readings(str(pdf), [reading()]))
    assert item["status"] == "not_found"
    assert item["region"] is None and item["source"] is None
    assert item["confidence"] == 0.0
    assert item["flag_reason"]


def test_the_model_naming_the_wrong_page_is_corrected_with_a_lower_confidence(doc_root):
    pdf = doc_root / "two.pdf"
    make_pdf(pdf, [[(40, 60, "Nothing here")], [(40, 60, "Ferritin 88 ug/L")]])
    item = one(verify.verify_readings(str(pdf), [reading(page=0)]))
    assert item["status"] == "found"
    assert item["region"]["page"] == 1
    assert item["confidence"] == pytest.approx(0.88)


def test_a_page_that_does_not_exist_is_not_found_without_failing_the_call(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")]])
    result = verify.verify_readings(str(pdf), [reading(page=7), reading()])
    assert result["results"][0]["status"] == "not_found"
    assert "does not exist" in result["results"][0]["flag_reason"]
    assert result["results"][1]["status"] == "found"


def test_an_invalid_reading_is_reported_per_reading(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")]])
    bad = reading()
    del bad["quote"]
    result = verify.verify_readings(str(pdf), [bad, reading(kind="integer")])
    assert [r["status"] for r in result["results"]] == ["not_found", "not_found"]
    assert all(r["flag_reason"].startswith("invalid reading") for r in result["results"])


def test_a_value_read_from_an_image_is_vision_only_and_always_flagged(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[]])
    item = one(verify.verify_readings(str(pdf), [reading(quote="gauge shows 88", seen_in_image=True)]))
    assert item["status"] == "vision_only"
    assert item["source"] == "vision" and item["region"] is None
    assert item["confidence"] < 0.7
    assert result_flagged(item)


def result_flagged(item):
    return item["status"] != "found" or item["confidence"] < 0.7


def test_the_results_keep_the_order_and_field_keys_of_the_readings(doc_root):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L"), (40, 90, "Glucose 5.1 mmol/L")]])
    result = verify.verify_readings(
        str(pdf),
        [
            reading(field_key="glucose", value="5.1", unit="mmol/L", quote="Glucose 5.1 mmol/L"),
            reading(),
        ],
    )
    assert [(r["index"], r["field_key"]) for r in result["results"]] == [(0, "glucose"), (1, "ferritin")]


def test_too_many_readings_in_one_call_is_refused(doc_root, monkeypatch):
    pdf = doc_root / "a.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")]])
    with pytest.raises(PdfEvidenceError) as exc:
        verify.verify_readings(str(pdf), [reading()] * 3, max_readings=2)
    assert exc.value.code == "PROCESSING_LIMIT"


def test_one_damaged_page_gives_a_warning_and_the_other_pages_are_still_checked(doc_root, monkeypatch):
    pdf = doc_root / "two.pdf"
    make_pdf(pdf, [[(40, 60, "Ferritin 88 ug/L")], [(40, 60, "Glucose 5.1 mmol/L")]])

    original = PdfDocument.words

    def failing_words(self, number):
        if number == 1:
            raise RuntimeError("cannot decode page contents")
        return original(self, number)

    monkeypatch.setattr(PdfDocument, "words", failing_words)
    result = verify.verify_readings(
        str(pdf),
        [reading(), reading(field_key="glucose", value="5.1", unit="mmol/L", quote="Glucose 5.1 mmol/L", page=1)],
    )
    assert result["results"][0]["status"] == "found"
    assert result["results"][1]["status"] == "not_found"
    assert "could not be read" in result["results"][1]["flag_reason"]
    assert result["complete"] is False
    assert [w["page"] for w in result["warnings"]] == [1]


# --- date columns --------------------------------------------------------------------


def flowsheet(path, extra_pages=()):
    """Three date columns, each date on two lines, and one marker row below them."""
    items = [(10, 52, "Collected")]
    for i, (day_month, year) in enumerate((("26-May", "2025"), ("21-Nov", "2025"), ("22-Jun", "2026"))):
        items += [(100 + 60 * i, 40, day_month), (104 + 60 * i, 52, year)]
    items += [(10, 90, "Sodium"), (105, 90, "138"), (165, 90, "140"), (225, 90, "139")]
    make_pdf(path, [items, *extra_pages])


def sodium(**overrides):
    return reading(field_key="sodium", value="140", unit=None, quote="Sodium 140", **overrides)


def test_a_value_under_the_date_its_reading_states_passes(doc_root):
    pdf = doc_root / "sheet.pdf"
    flowsheet(pdf)
    item = one(verify.verify_readings(str(pdf), [sodium(collected_date="2025-11-21")]))
    assert item["status"] == "found" and item["flag_reason"] is None
    assert not result_flagged(item)


def test_a_value_read_from_another_date_column_is_flagged(doc_root):
    pdf = doc_root / "sheet.pdf"
    flowsheet(pdf)
    result = verify.verify_readings(str(pdf), [sodium(collected_date="2026-06-22"), sodium()])
    wrong, undated = result["results"]
    assert wrong["status"] == "found"
    assert wrong["flag_reason"] == "the value is printed under 2025-11-21, not 2026-06-22"
    assert wrong["confidence"] <= 0.4 and result_flagged(wrong)
    assert result["summary"]["flagged"] == 1
    assert undated["flag_reason"] is None  # no date stated, nothing to check


def test_the_dates_of_the_date_columns_are_returned_per_page(doc_root):
    pdf = doc_root / "two.pdf"
    flowsheet(pdf, extra_pages=[[(40, 60, "Ferritin 88 ug/L")]])
    result = verify.verify_readings(str(pdf), [sodium(collected_date="2025-11-21"), reading(page=1)])
    assert result["date_columns"] == [{"page": 0, "dates": ["2025-05-26", "2025-11-21", "2026-06-22"]}]


# --- scanned pages -------------------------------------------------------------------


def fake_tesseract(calls):
    def image_to_data(image, lang=None, output_type=None):
        calls.append(1)
        return {
            "text": ["Ferritin", "88", "ug/L"],
            "conf": [90.0, 80.0, 70.0],
            "left": [40, 130, 180],
            "top": [100, 100, 100],
            "width": [80, 40, 50],
            "height": [20, 20, 20],
            "block_num": [1, 1, 1],
            "par_num": [1, 1, 1],
            "line_num": [1, 1, 1],
        }

    return image_to_data


def test_a_scanned_page_is_matched_through_ocr_and_scaled_by_ocr_confidence(doc_root, monkeypatch):
    pdf = doc_root / "scan.pdf"
    make_pdf(pdf, [[]])  # no text layer
    calls = []
    monkeypatch.setattr(pytesseract, "image_to_data", fake_tesseract(calls))

    item = one(verify.verify_readings(str(pdf), [reading()]))
    assert item["status"] == "found" and item["source"] == "ocr"
    assert item["confidence"] == pytest.approx(0.98 * 0.8, abs=1e-3)  # mean of the matched words' confidence
    assert item["region"]["coordinate_space"] == "rendered_image_px"
    assert item["region"]["render_dpi"] == OCR_DPI
    assert calls == [1]


def test_ocr_distances_are_measured_in_points_not_pixels(doc_root, monkeypatch):
    """A table row is wide in pixels at 300 dpi; the label and value must still count as one row."""
    pdf = doc_root / "wide.pdf"
    make_pdf(pdf, [[]])
    scale = OCR_DPI / 72.0

    def wide_row(image, lang=None, output_type=None):
        # label at the left, a status badge, then the value 450 PDF points to the right
        xs = [int(x * scale) for x in (40, 250, 490)]
        return {
            "text": ["Ferritin", "Normal", "88"],
            "conf": [90.0, 90.0, 90.0],
            "left": xs,
            "top": [int(100 * scale)] * 3,
            "width": [int(40 * scale)] * 3,
            "height": [int(12 * scale)] * 3,
        }

    monkeypatch.setattr(pytesseract, "image_to_data", wide_row)
    item = one(verify.verify_readings(str(pdf), [reading(quote="Ferritin 88")]))
    assert item["status"] == "found"
    x0, y0, x1, y1 = item["region"]["bbox"]
    assert x0 == pytest.approx(490 * scale, abs=1.5)  # the region is in pixels at the OCR dpi
    assert item["region"]["render_dpi"] == OCR_DPI


def test_ocr_runs_once_for_a_page_even_when_ocr_ran_first(doc_root, monkeypatch, tmp_path):
    pdf = doc_root / "scan.pdf"
    make_pdf(pdf, [[]])
    calls = []
    monkeypatch.setattr(pytesseract, "image_to_data", fake_tesseract(calls))

    options = ocr.OcrOptions(cache=ocr.OcrIndexCache(tmp_path / "ocr-cache"))
    with open_pdf(pdf) as doc:
        assert ocr.ensure_ocr_index(pdf, doc, 0, options=options)[1] is False
    item = one(verify.verify_readings(str(pdf), [reading()]))
    assert item["status"] == "found"
    assert calls == [1], "verify_readings must read the cached OCR index, not run OCR again"


def test_a_scanned_page_where_ocr_does_not_find_the_quote_is_not_found(doc_root, monkeypatch):
    pdf = doc_root / "scan.pdf"
    make_pdf(pdf, [[]])
    monkeypatch.setattr(pytesseract, "image_to_data", fake_tesseract([]))
    item = one(verify.verify_readings(str(pdf), [reading(value="99", quote="Ferritin 99 ug/L")]))
    assert item["status"] == "not_found"
    assert "OCR did not find" in item["flag_reason"]


def test_ocr_not_installed_is_a_warning_and_text_pages_still_work(doc_root, monkeypatch):
    pdf = doc_root / "mixed.pdf"
    make_pdf(pdf, [[(40, 60, "Glucose 5.1 mmol/L")], []])

    def missing(*args, **kwargs):
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "image_to_data", missing)
    result = verify.verify_readings(
        str(pdf),
        [reading(field_key="glucose", value="5.1", unit="mmol/L", quote="Glucose 5.1 mmol/L"), reading(page=1)],
    )
    assert result["results"][0]["status"] == "found"
    assert result["results"][1]["status"] == "not_found"
    assert result["complete"] is False and result["warnings"][0]["page"] == 1
