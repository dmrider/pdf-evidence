"""The pypdfium2 engine for `document` (pypdfium2 is Apache-2.0 / BSD-3-Clause; PDFium is BSD-3-Clause).

PDFium gives characters, not words, with boxes in PDF user space: origin at the bottom-left of
the media box, page rotation not applied. This module builds words the way PyMuPDF does (split
on whitespace and line breaks) and converts each box to points from the top-left of the page as
shown, crop box and rotation applied.

Lock model: PDFium is not thread-safe, so every call into it holds one process-wide lock, taken
per call and released before the call returns. Threads reading different documents, or the same
one, take turns call by call; nothing is held while a document is merely open
(`tests/test_threads.py`). A process that reads many documents at once should use processes.
"""

from __future__ import annotations

import ctypes
import hashlib
import math
import threading
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from pypdfium2.version import PDFIUM_INFO, PYPDFIUM_INFO

from pdf_evidence.errors import PdfEvidenceError
from pdf_evidence.locator import Word
from pdf_evidence.vectors import PathObject, Segment, TextRun, overlaps

_LOCK = threading.RLock()

# PDFium reports a hyphen it decided is a soft line-end hyphen with these code points.
_HYPHEN_MARKERS = {0x02, 0xFFFE}

# PDF image filters -> the format name reported for the image (as PyMuPDF's extract_image names it).
_FORMATS = {
    "DCTDecode": "JPEG",
    "JPXDecode": "JPX",
    "JBIG2Decode": "JB2",
}
# Everything else (Flate, CCITT fax, uncompressed) is reported as PNG, as PyMuPDF decodes it.

# Words on one baseline further apart than this many character heights are on separate lines
# of the page text, as PyMuPDF gives the cells of a table row.
LINE_GAP_EM = 1.1


# Bumped whenever a page renders differently, so OCR word indexes cached from an older render
# are not read again (`render_id`, `ocr.OcrIndexCache`). 2: a scanned page is its own image
# resized with Lanczos. `tests/test_golden.py` fails when the render changes and this does not.
RENDER_VERSION = 2

# A scanned page is drawn from its own image only when a thumbnail of that image and PDFium's
# render of the page differ by at most this mean grey level (0-255): a mask, a decode array or
# a colour space the raw image does not carry shows up as a larger difference.
SCAN_CHECK_WIDTH = 96
SCAN_CHECK_MAX_DIFF = 12.0
_DEVICE_COLOURSPACES = {pdfium_c.FPDF_COLORSPACE_DEVICEGRAY, pdfium_c.FPDF_COLORSPACE_DEVICERGB}


def version() -> str:
    return f"pypdfium2 {PYPDFIUM_INFO}, pdfium {str(PDFIUM_INFO).split('@')[0]}"


def render_id() -> str:
    return f"pdfium-r{RENDER_VERSION}"


def _scan_image(page: pdfium.PdfPage):
    """The page's image at its own resolution when the page is a plain scan, else None.

    A plain scan: no rotation, no annotations, one page object, an upright image covering the
    crop box, grey or RGB at 1, 8 or 24 bits. PDFium's render enlarges a 200 dpi scan to 300 dpi
    with a filter Tesseract reads worse than Lanczos (on one scanned report: 91 against 95 values
    read right at 300 dpi, mean 95.0 against 97.6 over 290 to 310 dpi). Called under _LOCK."""
    from PIL import Image, ImageChops, ImageStat

    if page.get_rotation() != 0 or pdfium_c.FPDFPage_GetAnnotCount(page.raw) != 0:
        return None
    if pdfium_c.FPDFPage_CountObjects(page.raw) != 1:
        return None
    obj = next(iter(page.get_objects(max_depth=1)), None)
    if not isinstance(obj, pdfium.PdfImage):
        return None
    a, b, c, d, _, _ = obj.get_matrix().get()
    if b != 0 or c != 0 or a <= 0 or d <= 0:
        return None
    left, bottom, right, top = obj.get_bounds()
    c_left, c_bottom, c_right, c_top = page.get_cropbox()
    if left > c_left + 1 or bottom > c_bottom + 1 or right < c_right - 1 or top < c_top - 1:
        return None
    meta = obj.get_metadata()
    if meta.colorspace not in _DEVICE_COLOURSPACES or meta.bits_per_pixel not in (1, 8, 24):
        return None
    try:
        # to_pil() can share the bitmap's memory: copy, and leave the bitmap to pypdfium2.
        image = obj.get_bitmap(render=False).to_pil().copy()
    except (pdfium.PdfiumError, ValueError, OSError):
        return None
    if image.mode not in ("L", "RGB"):
        return None
    # The image covering more than the crop box: keep the part that is shown.
    if (left, bottom, right, top) != (c_left, c_bottom, c_right, c_top):
        sx, sy = image.width / (right - left), image.height / (top - bottom)
        image = image.crop((round((c_left - left) * sx), round((top - c_top) * sy),
                            round((c_right - left) * sx), round((top - c_bottom) * sy)))
    width, height = page.get_size()
    thumb_scale = SCAN_CHECK_WIDTH / width
    bitmap = page.render(scale=thumb_scale, fill_color=(255, 255, 255, 255))
    rendered = bitmap.to_pil().convert("L")
    bitmap.close()
    raw = image.convert("L").resize(rendered.size, Image.LANCZOS)
    if ImageStat.Stat(ImageChops.difference(raw, rendered)).mean[0] > SCAN_CHECK_MAX_DIFF:
        return None
    return image


def open_document(path: Path) -> "PdfiumDocument":
    with _LOCK:
        try:
            # No password: a file with only an owner password opens, one that needs a user
            # password does not.
            doc = pdfium.PdfDocument(str(path))
        except pdfium.PdfiumError as exc:
            if "password" in str(exc).lower():
                message = "PDF is encrypted and could not be opened"
            else:
                message = f"Could not open PDF: {exc}"
            raise PdfEvidenceError("UNSUPPORTED_PDF", message, retryable=False) from exc
    return PdfiumDocument(doc)


def _shown_box(box: tuple[float, float, float, float], crop: tuple[float, float, float, float],
               rotation: int) -> tuple[float, float, float, float]:
    """A user-space box (left, bottom, right, top) as points from the top-left of the page as
    shown: relative to the crop box, y downwards, then turned clockwise by the page rotation."""
    left, bottom, right, top = box
    c_left, c_bottom, c_right, c_top = crop
    width, height = c_right - c_left, c_top - c_bottom
    x0, y0, x1, y1 = left - c_left, c_top - top, right - c_left, c_top - bottom
    if rotation == 90:
        return height - y1, x0, height - y0, x1
    if rotation == 180:
        return width - x1, height - y1, width - x0, height - y0
    if rotation == 270:
        return y0, width - x1, y1, width - x0
    return x0, y0, x1, y1


def _shown_point(x: float, y: float, crop: tuple[float, float, float, float],
                 rotation: int) -> tuple[float, float]:
    """A user-space point as points from the top-left of the page as shown (as `_shown_box`)."""
    sx, sy, _, _ = _shown_box((x, y, x, y), crop, rotation)
    return sx, sy


def _unrotated_box(box: tuple[float, float, float, float],
                   crop: tuple[float, float, float, float]) -> list[float]:
    left, bottom, right, top = box
    return [left - crop[0], crop[3] - top, right - crop[0], crop[3] - bottom]


class PdfiumDocument:
    def __init__(self, doc: pdfium.PdfDocument) -> None:
        self._doc = doc

    def close(self) -> None:
        with _LOCK:
            self._doc.close()

    @property
    def page_count(self) -> int:
        with _LOCK:
            return len(self._doc)

    def metadata(self) -> dict[str, str | None]:
        with _LOCK:
            meta = self._doc.get_metadata_dict()
        return {
            "title": meta.get("Title") or None,
            "author": meta.get("Author") or None,
            "created": meta.get("CreationDate") or None,
            "modified": meta.get("ModDate") or None,
        }

    def _page(self, number: int) -> pdfium.PdfPage:
        return self._doc[number]

    def page_size(self, number: int) -> tuple[float, float]:
        with _LOCK:
            page = self._page(number)
            try:
                return page.get_size()  # the crop box, turned by the rotation
            finally:
                page.close()

    def rotation(self, number: int) -> int:
        with _LOCK:
            page = self._page(number)
            try:
                return page.get_rotation()
            finally:
                page.close()

    def text(self, number: int) -> str:
        # Built from the words, one line of text per line of words, as PyMuPDF's text reads.
        # PDFium's own text (get_text_bounded) joins the cells of a table row and moves values
        # onto the next row's line, so a label loses its value.
        lines = self._lines(number)
        return "".join(" ".join(word.text for word in line) + "\n" for line in lines)

    def words(self, number: int) -> list[Word]:
        return [word for line in self._lines(number) for word in line]

    def _lines(self, number: int) -> list[list[Word]]:
        """The page's words, grouped in lines in reading order."""
        with _LOCK:
            page = self._page(number)
            textpage = page.get_textpage()
            try:
                crop = page.get_cropbox()
                rotation = page.get_rotation()
                lines: list[list[Word]] = []
                # Turned words (a small icon glyph set at an angle beside a label) wait here until
                # the upright text moves to its next line: PyMuPDF gives them a line of their own
                # after the line they sit on, and a quote such as "Ratio High" must read on
                # without the icon in between.
                turned: list[Word] = []
                chars: list[str] = []
                box: list[float] | None = None
                word_angle = 0.0
                starts_line = True  # the word being built starts a line of text

                def finish() -> None:
                    nonlocal chars, box
                    if chars and box is not None:
                        word = Word("".join(chars), _shown_box(tuple(box), crop, rotation))
                        if abs(word_angle) > 0.01:
                            turned.append(word)
                        elif starts_line or not lines:
                            lines.append([word])
                        else:
                            lines[-1].append(word)
                    chars, box = [], None

                def flush_turned() -> None:
                    # Each turned word on a line of its own, after the line it sits on.
                    lines.extend([word] for word in turned)
                    turned.clear()

                origin_x, origin_y = ctypes.c_double(), ctypes.c_double()
                # (baseline y, left, right, font size, angle) of the last character added
                previous: tuple[float, float, float, float, float] | None = None
                # (baseline y, left, right, em, bottom, top) of the last upright character
                upright: tuple[float, float, float, float, float, float] | None = None
                generated_break = False
                for i in range(textpage.count_chars()):
                    code = pdfium_c.FPDFText_GetUnicode(textpage.raw, i)
                    char = "-" if code in _HYPHEN_MARKERS else chr(code) if code else ""
                    if not char or char.isspace():
                        if pdfium_c.FPDFText_IsGenerated(textpage.raw, i) == 1:
                            # A space or line break PDFium inferred: it splits the word only if
                            # the next character is really apart (checked below). PDFium can
                            # put one inside a word, as in "You" + break + "'re".
                            generated_break = True
                        else:
                            finish()  # a space printed in the PDF
                        continue
                    left, bottom, right, top = textpage.get_charbox(i, loose=True)
                    centre_x, centre_y = (left + right) / 2, (bottom + top) / 2
                    if not (crop[0] <= centre_x <= crop[2] and crop[1] <= centre_y <= crop[3]):
                        finish()  # outside the crop box: not on the page as shown
                        continue
                    pdfium_c.FPDFText_GetCharOrigin(textpage.raw, i, origin_x, origin_y)
                    # The character's height on the page, as its em: the font size PDFium reports
                    # leaves out any scaling of the text, so scaled text would look bigger.
                    size = (top - bottom) or pdfium_c.FPDFText_GetFontSize(textpage.raw, i) or 1.0
                    angle = pdfium_c.FPDFText_GetCharAngle(textpage.raw, i)
                    if chars and previous is not None:
                        last_y, last_left, last_right, last_size, last_angle = previous
                        em = min(size, last_size)
                        new_line = (
                            abs(origin_y.value - last_y) > 0.3 * em  # another baseline
                            or left < last_left - 0.2 * em  # back to the left: a new line, or overlap
                            or abs(angle - last_angle) > 0.01  # turned text, as PyMuPDF splits it
                        )
                        # The glyphs of a ligature ("ffi") share one box, so a character may
                        # start where the previous one started; that is not a new line.
                        gap = left - last_right
                        # A clear gap with no space character also ends a word, as in PyMuPDF.
                        if new_line or gap > 0.25 * em or (generated_break and gap > 0.1 * em):
                            finish()
                    if abs(angle) <= 0.01:
                        line_break = True
                        if upright is not None:
                            last_y, last_left, last_right, last_em, last_bottom, last_top = upright
                            em = min(size, last_em)
                            back_left = left < last_left - 0.2 * em
                            if turned and (abs(origin_y.value - last_y) > 0.3 * em or back_left):
                                finish()
                                flush_turned()
                            elif not chars:
                                # A line of text holds the words whose boxes overlap by at least
                                # half a character height, close enough along the line. Not the
                                # baseline: an icon glyph sits on its own baseline but in the
                                # line of its label, as PyMuPDF reads it.
                                overlap = min(top, last_top) - max(bottom, last_bottom)
                                line_break = (back_left or overlap < 0.5 * em
                                              or left - last_right > LINE_GAP_EM * em)
                        if not chars:
                            starts_line = line_break
                        upright = (origin_y.value, left, right, size, bottom, top)
                    if not chars:
                        word_angle = angle
                    generated_break = False
                    previous = (origin_y.value, left, right, size, angle)
                    chars.append(char)
                    if box is None:
                        box = [left, bottom, right, top]
                    else:
                        box = [min(box[0], left), min(box[1], bottom), max(box[2], right), max(box[3], top)]
                finish()
                flush_turned()
                return lines
            finally:
                textpage.close()
                page.close()

    def render_image(self, number: int, dpi: int):
        from PIL import Image

        scale = dpi / 72.0
        with _LOCK:
            page = self._page(number)
            try:
                width, height = page.get_size()
                # The image is the page rectangle times the scale, rounded outwards with a small
                # tolerance (as PyMuPDF sizes it); PDFium can add one pixel when the product is whole.
                expected = (math.ceil(width * scale - 1e-3), math.ceil(height * scale - 1e-3))
                scan = _scan_image(page)
                if scan is not None:
                    image = scan.resize(expected, Image.LANCZOS).convert("RGB")
                else:
                    bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 255),
                                         draw_annots=True, may_draw_forms=True)
                    image = bitmap.to_pil().convert("RGB")
                    bitmap.close()
            finally:
                page.close()
        if image.size[0] > expected[0] or image.size[1] > expected[1]:
            image = image.crop((0, 0, min(image.size[0], expected[0]), min(image.size[1], expected[1])))
        return image

    def images(self, number: int) -> list[dict[str, Any]]:
        with _LOCK:
            page = self._page(number)
            try:
                crop = page.get_cropbox()
                images: list[dict[str, Any]] = []
                seen: set[tuple[Any, ...]] = set()
                for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):
                    width, height = obj.get_px_size()
                    data = obj.get_data(decode_simple=False)
                    # Each image once per page, however often it is drawn.
                    key = (width, height, len(data), hashlib.sha256(data).digest())
                    if key in seen:
                        continue
                    seen.add(key)
                    filters = obj.get_filters()
                    images.append(
                        {
                            "width": width,
                            "height": height,
                            "size_bytes": len(data),
                            "format": _FORMATS.get(filters[-1], "PNG") if filters else "PNG",
                            "bbox_on_page": _unrotated_box(obj.get_bounds(), crop),
                        }
                    )
                return images
            finally:
                page.close()

    # --- the page as a drawing (vectors.py) ------------------------------------------------

    def raw_text(self, number: int) -> str:
        """PDFium's own text of the whole page, in its order, text past the page edge included."""
        with _LOCK:
            page = self._page(number)
            textpage = page.get_textpage()
            try:
                return textpage.get_text_range()
            finally:
                textpage.close()
                page.close()

    def paths(self, number: int) -> list[PathObject]:
        with _LOCK:
            page = self._page(number)
            try:
                crop, rotation = page.get_cropbox(), page.get_rotation() % 360
                width, height = page.get_size()
                out: list[PathObject] = []
                x, y = ctypes.c_float(), ctypes.c_float()
                rgba = [ctypes.c_uint() for _ in range(4)]
                fill_mode, stroked = ctypes.c_int(), ctypes.c_int()
                for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_PATH,), max_depth=5):
                    a, b, c, d, e, f = obj.get_matrix().get()
                    points: list[tuple[float, float]] = []
                    segments: list[Segment] = []
                    start = prev = None
                    for i in range(pdfium_c.FPDFPath_CountSegments(obj.raw)):
                        seg = pdfium_c.FPDFPath_GetPathSegment(obj.raw, i)
                        pdfium_c.FPDFPathSegment_GetPoint(seg, x, y)
                        point = _shown_point(a * x.value + c * y.value + e, b * x.value + d * y.value + f,
                                             crop, rotation)
                        points.append(point)
                        kind = pdfium_c.FPDFPathSegment_GetType(seg)
                        if kind == pdfium_c.FPDF_SEGMENT_MOVETO:
                            start = prev = point
                            continue
                        if kind == pdfium_c.FPDF_SEGMENT_LINETO and prev is not None:
                            segments.append((*prev, *point))
                        prev = point
                        if pdfium_c.FPDFPathSegment_GetClose(seg) and start is not None and start != point:
                            segments.append((*point, *start))
                            prev = start
                    pdfium_c.FPDFPageObj_GetStrokeColor(obj.raw, *rgba)
                    stroke = tuple(v.value for v in rgba[:3])
                    pdfium_c.FPDFPageObj_GetFillColor(obj.raw, *rgba)
                    pdfium_c.FPDFPath_GetDrawMode(obj.raw, fill_mode, stroked)
                    xs, ys = [p[0] for p in points], [p[1] for p in points]
                    on_page = bool(points) and overlaps((min(xs), min(ys), max(xs), max(ys)), width, height)
                    out.append(PathObject(points, stroke, tuple(v.value for v in rgba[:3]), segments,
                                          filled=fill_mode.value != pdfium_c.FPDF_FILLMODE_NONE,
                                          on_page=on_page))
                return out
            finally:
                page.close()

    def text_runs(self, number: int) -> list[TextRun]:
        # Text objects, not characters in PDFium's reading order: its order can run one label
        # straight into the next ("Hallway 1Storage Area 2").
        with _LOCK:
            page = self._page(number)
            textpage = page.get_textpage()
            try:
                crop, rotation = page.get_cropbox(), page.get_rotation() % 360
                width, height = page.get_size()
                size = ctypes.c_float()
                out: list[TextRun] = []
                for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_TEXT,), max_depth=5):
                    n = pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, None, 0)
                    buf = (ctypes.c_ushort * max(n // 2, 1))()
                    pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, buf, n)
                    text = " ".join(bytes(buf).decode("utf-16-le").replace(chr(0), "").split())
                    if not text:
                        continue
                    pdfium_c.FPDFTextObj_GetFontSize(obj.raw, size)
                    a, b, *_ = obj.get_matrix().get()
                    box = _shown_box(obj.get_bounds(), crop, rotation)
                    out.append(TextRun(text, round(size.value * math.hypot(a, b), 2), box,
                                       vertical=(box[3] - box[1]) > (box[2] - box[0]),
                                       on_page=overlaps(box, width, height)))
                return out
            finally:
                textpage.close()
                page.close()
