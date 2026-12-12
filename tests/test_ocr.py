"""OCR word indexes and their cache, with Tesseract replaced by a fake (see test_ocr_tesseract.py
for the real program)."""

import json

import pytesseract
import pytest

import pdf_evidence.ocr as ocr
from pdf_evidence import PdfEvidenceError, open_pdf
from tests.pdf_fixtures import write_pages_text


@pytest.fixture()
def doc_root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    return root


@pytest.fixture()
def cached(tmp_path):
    return ocr.OcrOptions(cache=ocr.OcrIndexCache(tmp_path / "ocr-cache"))


def _make_pdf(path, pages_text):
    write_pages_text(path, pages_text)


def _ocr(path, page=0, options=None):
    with open_pdf(path) as doc:
        return ocr.ensure_ocr_index(path, doc, page, "en", options=options)


def _fake_image_to_data(image, lang=None, output_type=None):
    # Mimic pytesseract's Output.DICT shape for a single recognized word,
    # plus one non-text line (conf == -1) that must be filtered out.
    return {
        "text": ["Invoice", ""],
        "conf": [92.5, -1],
        "left": [10, 0],
        "top": [20, 0],
        "width": [80, 0],
        "height": [15, 0],
    }


def test_ocr_reads_a_page_with_no_text_layer(doc_root, monkeypatch):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])  # no text layer -> a real scan would need OCR
    monkeypatch.setattr(pytesseract, "image_to_data", _fake_image_to_data)

    index, from_cache = _ocr(pdf_path)
    assert from_cache is False
    assert index["engine"] == "tesseract" and index["language"] == "eng"
    assert index["text"] == "Invoice"
    assert index["confidence"] == pytest.approx(0.925)
    assert len(index["words"]) == 1
    assert (index["pdf_engine"], index["render"], index["render_dpi"]) == ("pdfium", "pdfium-r2", 300)


def test_words_as_regions_returns_the_word_boxes(doc_root, monkeypatch):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])
    monkeypatch.setattr(pytesseract, "image_to_data", _fake_image_to_data)

    index, _ = _ocr(pdf_path)
    regions = ocr.words_as_regions(index["words"], index["render_dpi"])
    assert len(regions) == 1
    region = regions[0]
    assert region["text"] == "Invoice"
    assert region["bbox"] == [10, 20, 90, 35]
    assert region["coordinate_space"] == "rendered_image_px"
    assert region["render_dpi"] == ocr.DEFAULT_OCR_DPI


def test_the_word_index_is_cached(doc_root, monkeypatch, cached):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])
    calls = []

    def counting(image, lang=None, output_type=None):
        calls.append(1)
        return _fake_image_to_data(image, lang, output_type)

    monkeypatch.setattr(pytesseract, "image_to_data", counting)
    first, first_cached = _ocr(pdf_path, options=cached)
    second, second_cached = _ocr(pdf_path, options=cached)
    assert (first_cached, second_cached) == (False, True)
    assert calls == [1]
    assert second["text"] == first["text"]


def test_without_a_cache_ocr_runs_every_time(doc_root, monkeypatch):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])
    calls = []

    def counting(image, lang=None, output_type=None):
        calls.append(1)
        return _fake_image_to_data(image, lang, output_type)

    monkeypatch.setattr(pytesseract, "image_to_data", counting)
    assert [_ocr(pdf_path)[1], _ocr(pdf_path)[1]] == [False, False]
    assert calls == [1, 1]


def test_the_cache_is_keyed_by_dpi(doc_root, monkeypatch, tmp_path):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])
    monkeypatch.setattr(pytesseract, "image_to_data", _fake_image_to_data)
    cache = ocr.OcrIndexCache(tmp_path / "ocr-cache")
    _ocr(pdf_path, options=ocr.OcrOptions(cache=cache, dpi=300))
    assert _ocr(pdf_path, options=ocr.OcrOptions(cache=cache, dpi=150))[1] is False
    assert _ocr(pdf_path, options=ocr.OcrOptions(cache=cache, dpi=300))[1] is True


def test_ocr_text_keeps_one_printed_line_per_line(doc_root, monkeypatch):
    pdf_path = doc_root / "table.pdf"
    _make_pdf(pdf_path, [""])

    def table(image, lang=None, output_type=None):
        return {
            "text": ["Ferritin", "88", "Glucose", "5.1"],
            "conf": [90, 90, 90, 90],
            "left": [10, 100, 10, 100],
            "top": [20, 20, 60, 60],
            "width": [60, 20, 60, 20],
            "height": [15, 15, 15, 15],
            "block_num": [1, 1, 1, 1],
            "par_num": [1, 1, 1, 1],
            "line_num": [1, 1, 2, 2],
        }

    monkeypatch.setattr(pytesseract, "image_to_data", table)
    lines = _ocr(pdf_path)[0]["text"].split(chr(10))
    assert [line.split() for line in lines] == [["Ferritin", "88"], ["Glucose", "5.1"]]
    # The two values start in the same character column, as they do on the page.
    assert lines[0].index("88") == lines[1].index("5.1")


def _word(text, left, top, width=20, height=15):
    return {"text": text, "bbox": [left, top, left + width, top + height], "confidence": 0.9}


def test_layout_text_rebuilds_rows_from_column_order():
    # Tesseract on a table reads column by column: names first, then each date's values.
    words = [
        _word("Creatinine", 10, 100, width=80), _word("Ferritin", 10, 140, width=64),
        _word("116", 200, 101), _word("8", 200, 141, width=8),
        _word("128", 400, 99),
    ]
    lines = ocr.layout_text(words).split(chr(10))
    assert [line.split() for line in lines] == [["Creatinine", "116", "128"], ["Ferritin", "8"]]
    # Ferritin has no value in the last column: its row stops under the first column,
    # so a value is never shifted into the wrong date's column.
    assert lines[0].index("116") == lines[1].index("8")
    assert len(lines[1]) < lines[0].index("128")


def test_layout_text_handles_no_words():
    assert ocr.layout_text([]) == ""


def test_cached_index_gets_the_layout_text(doc_root, monkeypatch, cached):
    # An index cached with an older text layout still answers with the current one: the text is
    # rebuilt from the cached words.
    pdf_path = doc_root / "table.pdf"
    _make_pdf(pdf_path, [""])
    monkeypatch.setattr(pytesseract, "image_to_data", _fake_image_to_data)
    _ocr(pdf_path, options=cached)
    sha = ocr.document_sha256(pdf_path)
    path = cached.cache.path(sha, 0, "en", cached.dpi, "pdfium-r2")
    index = json.loads(path.read_text(encoding="utf-8"))
    index["text"] = "old text"
    path.write_text(json.dumps(index), encoding="utf-8")
    assert _ocr(pdf_path, options=cached)[0]["text"] == "Invoice"


def test_an_unreadable_cache_file_is_a_miss(doc_root, monkeypatch, cached):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, [""])
    monkeypatch.setattr(pytesseract, "image_to_data", _fake_image_to_data)
    _ocr(pdf_path, options=cached)
    sha = ocr.document_sha256(pdf_path)
    cached.cache.path(sha, 0, "en", cached.dpi, "pdfium-r2").write_text("{not json", encoding="utf-8")
    assert _ocr(pdf_path, options=cached)[1] is False


def test_tesseract_not_found_raises_dependency_unavailable(doc_root, monkeypatch):
    pdf_path = doc_root / "scan.pdf"
    _make_pdf(pdf_path, ["one page"])

    def _raise(*args, **kwargs):
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "image_to_data", _raise)

    with pytest.raises(PdfEvidenceError) as exc_info:
        _ocr(pdf_path)
    assert exc_info.value.code == "DEPENDENCY_UNAVAILABLE"
