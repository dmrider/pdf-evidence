"""`verify_readings`: checks the values a model reports against the PDF.

Each reading comes with a verbatim quote and a page (`readings.py`). For each one this tool looks
for the quote in the page's text layer, or, for a scanned page, in the OCR word index, and
returns where it matched (an EvidenceRegion), how it matched, and a confidence computed from
that, never from the model. A quote that matches nothing comes back `not_found`. On a sheet
with one column per date, a value must also sit under the date its reading states
(`date_columns.py`); one printed under another date is flagged.

The check is deterministic and calls no language model. It never fails the whole call because
one page is bad: that page's readings come back `not_found` with a warning, and the other pages
are checked as usual.

Pages are zero-based.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


from pdf_evidence import date_columns, locator, ocr
from pdf_evidence.document import DEFAULT_ENGINE, PdfDocument, open_pdf
from pdf_evidence.errors import PdfEvidenceError
from pdf_evidence.locator import Located, Word
from pdf_evidence.readings import (
    DEFAULT_REVIEW_CONFIDENCE_THRESHOLD,
    SCHEMA_VERSION,
    ReadingError,
    validate_reading_input,
)
from pdf_evidence.regions import evidence_region

# A page with fewer characters than this in its text layer is treated as a scan when the quote
# is not found in it: the stray text of a scanned page (a stamp, a header) does not make it a
# text page.
MIN_TEXT_PAGE_CHARS = 100

_WARNING_TEXT_LIMIT = 300


class _Page:
    """The words of one page, from the text layer and (for scans) the OCR index."""

    def __init__(self, number: int, ocr_dpi: int) -> None:
        self.number = number
        self.text_words: list[Word] = []
        self.text_chars = 0
        self.ocr_words: list[Word] | None = None  # None until OCR was looked up
        self.ocr_dpi: int = ocr_dpi  # the dpi the OCR boxes were measured at
        self.error: str | None = None


class _Verifier:
    def __init__(
        self, candidate: Path, doc: PdfDocument, language: str, ocr_options: ocr.OcrOptions, review_threshold: float
    ) -> None:
        self.candidate = candidate
        self.doc = doc
        self.language = language
        self.ocr_options = ocr_options
        self.review_threshold = review_threshold
        self._pages: dict[int, _Page] = {}
        self._doc_sha: str | None = None
        self.warnings: dict[int, str] = {}

    # --- pages -----------------------------------------------------------------

    def _sha(self) -> str:
        if self._doc_sha is None:
            self._doc_sha = ocr.document_sha256(self.candidate)
        return self._doc_sha

    def page(self, number: int) -> _Page:
        page = self._pages.get(number)
        if page is not None:
            return page
        page = _Page(number, self.ocr_options.dpi)
        self._pages[number] = page
        try:
            # The same words get_pages reads, placed where the page is drawn (rotation applied).
            page.text_words = self.doc.words(number)
            page.text_chars = sum(len(w.text) for w in page.text_words)
        except Exception as exc:  # a damaged page must not stop the others
            page.error = _short(exc)
            self.warnings[number] = page.error
        return page

    def ocr_words(self, page: _Page, allow_ocr: bool) -> list[Word] | None:
        """OCR words for a page: from the cache, or by running OCR when `allow_ocr`."""
        if page.ocr_words is not None:
            return page.ocr_words
        try:
            index = None
            if self.ocr_options.cache is not None:
                index = ocr.load_ocr_index(
                    self._sha(), page.number, self.language, self.doc.render_id, self.ocr_options
                )
            if index is None and allow_ocr:
                index, _ = ocr.ensure_ocr_index(
                    self.candidate,
                    self.doc,
                    page.number,
                    self.language,
                    doc_sha256=self._sha() if self.ocr_options.cache is not None else None,
                    options=self.ocr_options,
                )
        except PdfEvidenceError as exc:
            self.warnings[page.number] = _short(exc.message)
            return None
        except Exception as exc:
            self.warnings[page.number] = _short(exc)
            return None
        if index is None:
            return None
        # The locator measures distances in PDF points. OCR boxes are in pixels at the index's
        # dpi, so scale them down to points here and back up when the region is built.
        page.ocr_dpi = int(index.get("render_dpi") or self.ocr_options.dpi)
        to_points = 72.0 / page.ocr_dpi
        page.ocr_words = [
            Word(
                w["text"],
                tuple(float(v) * to_points for v in w["bbox"]),
                conf=float(w.get("confidence", 0.0)),
            )
            for w in index["words"]
        ]
        return page.ocr_words

    def date_columns(self) -> list[dict[str, Any]]:
        """`{page, dates}` for every page read that prints a row of date columns."""
        found = []
        for number, page in sorted(self._pages.items()):
            dates = date_columns.column_dates(page.ocr_words or page.text_words)
            if dates:
                found.append({"page": number, "dates": dates})
        return found

    # --- one reading -----------------------------------------------------------

    def _search_page(self, number: int, reading: dict[str, Any], stated: bool) -> tuple[Located, str] | None:
        """Look for a reading on one page. Returns (located, source), or None when nothing could be searched."""
        page = self.page(number)
        if page.error:
            return None
        kind, quote, value = reading["kind"], reading["quote"], reading["value"]

        if page.text_words:
            located = locator.locate_on_page(page.text_words, quote, value, kind)
            if located.status != "not_found":
                return located, "text_layer"
            if page.text_chars >= MIN_TEXT_PAGE_CHARS:
                return located, "text_layer"

        # No text layer, or too little to be a text page: use the OCR index. Only the page the
        # model named may trigger OCR; other pages are searched from the cache only.
        words = self.ocr_words(page, allow_ocr=stated)
        if words:
            located = locator.locate_on_page(words, quote, value, kind)
            if located.status == "not_found":
                located.flag_reason = "the page has no text layer, and OCR did not find the quote"
            return located, "ocr"
        if page.text_words:
            return locator.locate_on_page(page.text_words, quote, value, kind), "text_layer"
        return None

    def verify(self, index: int, reading: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {"index": index, "field_key": reading.get("field_key") if isinstance(reading, dict) else None}

        try:
            validate_reading_input(reading)
        except ReadingError as exc:
            return _failed(result, f"invalid reading: {exc}")

        if reading.get("seen_in_image"):
            return {
                **result,
                "status": "vision_only",
                "source": "vision",
                "region": None,
                "confidence": locator.CONF_VISION_ONLY,
                "flag_reason": "read from an image, with no printed text to check it against",
            }

        stated = reading["page"]
        if stated >= self.doc.page_count:
            return _failed(result, f"page {stated} does not exist; the document has {self.doc.page_count} pages")

        best: tuple[Located, str, int] | None = None
        stated_miss: Located | None = None
        unreadable_stated = False
        for number in _pages_nearest_first(stated, self.doc.page_count):
            searched = self._search_page(number, reading, stated=(number == stated))
            if searched is None:
                unreadable_stated = unreadable_stated or number == stated
                continue
            located, source = searched
            if located.status in ("found", "ambiguous"):
                best = (located, source, number)
                break
            if number == stated:
                stated_miss = located

        if best is None:
            reason = (stated_miss.flag_reason if stated_miss else None) or "the quote was not found"
            if unreadable_stated:
                reason = f"page {stated} could not be read: {self.warnings.get(stated, 'unknown error')}"
            return _failed(result, reason)

        located, source, number = best
        column = None
        if reading["collected_date"] and reading["kind"] != "text":
            # On a sheet with one column per date, the value must sit under the date stated.
            page = self.page(number)
            page_words = page.ocr_words if source == "ocr" else page.text_words
            column = date_columns.check_date_column(
                page_words or [], located.words, reading["value"], reading["collected_date"]
            )
            if column is not None:
                located.words = column.words

        confidence = locator.confidence_for(located, source, other_page=(number != stated))
        flag_reason = located.flag_reason
        if column is not None and column.flag_reason:
            confidence = min(confidence, locator.CONF_WRONG_DATE_COLUMN)
            flag_reason = column.flag_reason
        if flag_reason is None and confidence < self.review_threshold:
            flag_reason = _low_confidence_reason(located, source, number != stated)

        words = located.words
        x0, y0, x1, y1 = locator.union_bbox(words)
        if source == "ocr":
            dpi = self.page(number).ocr_dpi
            to_pixels = dpi / 72.0
            box = [round(v * to_pixels, 1) for v in (x0, y0, x1, y1)]
            region = evidence_region(number, box, "rendered_image_px", render_dpi=dpi)
        else:
            region = evidence_region(number, [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)], "pdf_points")
        return {
            **result,
            "status": located.status,
            "source": source,
            "region": region,
            "confidence": confidence,
            "flag_reason": flag_reason,
        }


def _pages_nearest_first(stated: int, count: int) -> list[int]:
    order = [stated]
    for distance in range(1, count):
        for page in (stated - distance, stated + distance):
            if 0 <= page < count:
                order.append(page)
    return order


def _failed(result: dict[str, Any], reason: str) -> dict[str, Any]:
    return {**result, "status": "not_found", "source": None, "region": None, "confidence": 0.0, "flag_reason": reason}


def _low_confidence_reason(located: Located, source: str, other_page: bool) -> str:
    if source == "ocr":
        return "matched through OCR with low word confidence"
    if located.stage == "fuzzy":
        return "the quote matched only approximately"
    if other_page:
        return "found on a different page than the one named"
    return "low confidence match"


def _short(error: Any) -> str:
    text = str(error)
    return text if len(text) <= _WARNING_TEXT_LIMIT else text[: _WARNING_TEXT_LIMIT - 1] + "…"


def verify_readings(
    path: Path | str,
    readings: list[dict[str, Any]],
    language: str = "en",
    *,
    engine: str = DEFAULT_ENGINE,
    ocr_options: ocr.OcrOptions | None = None,
    review_threshold: float = DEFAULT_REVIEW_CONFIDENCE_THRESHOLD,
    max_readings: int | None = None,
) -> dict[str, Any]:
    """Check each reading against the PDF at `path`. The caller decides which paths may be read.

    `ocr_options` gives the OCR word cache and dpi (default: no cache, 300 dpi). A reading whose
    confidence is below `review_threshold` gets a `flag_reason`. `max_readings` limits one call."""
    if not isinstance(readings, list):
        raise PdfEvidenceError("INVALID_RULE", "readings must be a list of reading objects", retryable=False)
    if max_readings is not None and len(readings) > max_readings:
        raise PdfEvidenceError(
            "PROCESSING_LIMIT",
            f"{len(readings)} readings exceeds the configured limit of {max_readings} per call; "
            f"send them in batches",
            retryable=False,
            details={"requested": len(readings), "limit": max_readings},
        )

    candidate = Path(path)
    doc = open_pdf(candidate, engine)
    try:
        verifier = _Verifier(candidate, doc, language, ocr_options or ocr.OcrOptions(), review_threshold)
        results = [verifier.verify(i, reading) for i, reading in enumerate(readings)]
        columns = verifier.date_columns()
    finally:
        doc.close()

    counts: dict[str, int] = {}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    warnings = [{"page": page, "error": error} for page, error in sorted(verifier.warnings.items())]
    return {
        "path": str(candidate),
        "schema_version": SCHEMA_VERSION,
        "results": results,
        "summary": {
            "count": len(results),
            "by_status": counts,
            "flagged": sum(
                1 for item in results if item["status"] != "found" or item["confidence"] < review_threshold
            ),
        },
        # The dates printed as column headers on the pages read. The caller knows which dates
        # it wants; this check does not.
        "date_columns": columns,
        "warnings": warnings,
        "complete": not warnings,
    }
