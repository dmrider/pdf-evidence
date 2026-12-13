"""OCR for scanned pages, with a word index cache.

Tesseract reads a rendered page; the words, their boxes (pixels at the render dpi) and their
confidence form the page's *word index*. `OcrIndexCache` keeps one JSON file per document hash,
page, language, dpi and render id, so a page is read once. Indexes saved under another render id
are not read again; they are rebuilt on demand. The cache holds the documents' text: keep it
where the documents are kept, and delete it whenever you like.

Tesseract is a separate program (Apache-2.0); `set_tesseract_cmd` points at it when it is not on
PATH.
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytesseract
from PIL import Image

from pdf_evidence.document import PdfDocument
from pdf_evidence.errors import PdfEvidenceError

# 300 reads a dense scanned table clearly better than 150 (63% against 81% of its numeric values
# present in Tesseract's words, measured on one scanned report) for about 2 seconds more per
# three pages. The cache is keyed by the dpi.
DEFAULT_OCR_DPI = 300

# Tesseract's traineddata files are named with ISO 639-2 codes ('eng', 'spa', 'fra', 'deu'); a
# default install ships only eng.traineddata. Callers may give ISO 639-1 ('en', 'es', 'fr',
# 'de'); an unrecognized code is passed through as-is (an ISO 639-2 code, or an extra pack).
_ISO_639_1_TO_TESSERACT = {
    "en": "eng",
    "es": "spa",
    "fr": "fra",
    "de": "deu",
}


def tesseract_language(language: str) -> str:
    return _ISO_639_1_TO_TESSERACT.get(language, language)


def set_tesseract_cmd(path: str | os.PathLike[str] | None) -> None:
    """Use the Tesseract program at `path` (None or empty: leave pytesseract's default)."""
    if path:
        pytesseract.pytesseract.tesseract_cmd = str(path)


def run_tesseract(image: Image.Image, language: str) -> tuple[str, float, list[dict[str, Any]]]:
    try:
        data = pytesseract.image_to_data(
            image, lang=tesseract_language(language), output_type=pytesseract.Output.DICT
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise PdfEvidenceError(
            "DEPENDENCY_UNAVAILABLE",
            "Tesseract binary not found. Install it (e.g. the UB Mannheim "
            "Windows build, or Homebrew on macOS) and call "
            "ocr.set_tesseract_cmd() if it is not on PATH.",
            retryable=False,
        ) from exc
    except pytesseract.TesseractError as exc:
        raise PdfEvidenceError(
            "DEPENDENCY_UNAVAILABLE",
            f"Tesseract failed for language {language!r}: {exc}. Confirm the "
            f"matching .traineddata file is installed in Tesseract's tessdata "
            f"directory.",
            retryable=False,
        ) from exc

    words: list[dict[str, Any]] = []
    confidences: list[float] = []
    n = len(data.get("text", []))
    # Tesseract numbers lines per block and paragraph. The fake used in tests may leave these out.
    blocks = data.get("block_num") or [0] * n
    pars = data.get("par_num") or [0] * n
    lines = data.get("line_num") or [0] * n
    line_ids: dict[tuple[int, int, int], int] = {}
    for i in range(n):
        word = data["text"][i].strip()
        conf_raw = data["conf"][i]
        try:
            conf = float(conf_raw)
        except (TypeError, ValueError):
            conf = -1.0
        if not word or conf < 0:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        line_key = (blocks[i], pars[i], lines[i])
        line_id = line_ids.setdefault(line_key, len(line_ids))
        words.append(
            {
                "text": word,
                "bbox": [x, y, x + w, y + h],
                "confidence": round(conf / 100.0, 4),
                "line": line_id,
            }
        )
        confidences.append(conf / 100.0)

    overall_confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
    return layout_text(words), overall_confidence, words


def layout_text(words: list[dict[str, Any]]) -> str:
    """OCR text laid out like the page: one printed row per line, each word at the character
    column that matches its position across the page (as `pdftotext -layout` does).

    Tesseract's own reading order goes column by column on a table: every marker name first,
    then each date column's values, then the reference ranges, so nothing tells which value
    belongs to which marker. Grouping words by their vertical centre puts a row back on one
    line, and the column position keeps an empty cell empty, so a value stays under its date.
    This is a general text layout, not a parser for one report's table.
    """
    if not words:
        return ""
    height = statistics.median(w["bbox"][3] - w["bbox"][1] for w in words)
    char_width = statistics.median((w["bbox"][2] - w["bbox"][0]) / max(1, len(w["text"])) for w in words)
    if height <= 0 or char_width <= 0:
        return " ".join(w["text"] for w in words)
    left = min(w["bbox"][0] for w in words)

    rows: list[dict[str, Any]] = []
    for word in sorted(words, key=lambda w: (w["bbox"][1] + w["bbox"][3]) / 2):
        centre = (word["bbox"][1] + word["bbox"][3]) / 2
        if rows and abs(centre - rows[-1]["centre"]) <= 0.5 * height:
            row = rows[-1]
            row["words"].append(word)
            row["centre"] += (centre - row["centre"]) / len(row["words"])
        else:
            rows.append({"centre": centre, "words": [word]})

    lines = []
    for row in rows:
        line = ""
        for word in sorted(row["words"], key=lambda w: w["bbox"][0]):
            column = int(round((word["bbox"][0] - left) / char_width))
            line += " " * (column - len(line)) if len(line) < column else (" " if line else "")
            line += word["text"]
        lines.append(line.rstrip())
    return "\n".join(lines)


def words_as_regions(words: list[dict[str, Any]], render_dpi: int) -> list[dict[str, Any]]:
    """The per-word boxes as evidence regions in rendered-image pixels, with their confidence."""
    return [
        {
            "text": word["text"],
            "bbox": word["bbox"],
            "coordinate_space": "rendered_image_px",
            "render_dpi": render_dpi,
            "confidence": word["confidence"],
        }
        for word in words
    ]


def document_sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class OcrIndexCache:
    """Word indexes on disk under `root`: `<sha[:2]>/<sha>/page<n>-<lang>-<dpi>dpi-<render>.json`.

    The file names are stored data: they change only in a major version."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def path(self, doc_sha256: str, page: int, language: str, dpi: int, render: str) -> Path:
        # Keyed by the PDF engine and its render version too (`PdfDocument.render_id`): each
        # renders the page OCR reads slightly differently, so they never share an index.
        folder = self.root / doc_sha256[:2] / doc_sha256
        return folder / f"page{page}-{tesseract_language(language)}-{dpi}dpi-{render}.json"

    def load(self, doc_sha256: str, page: int, language: str, dpi: int, render: str) -> dict[str, Any] | None:
        """The cached word index for a page, or None when there is none (or it is unreadable)."""
        try:
            with open(self.path(doc_sha256, page, language, dpi, render), encoding="utf-8") as f:
                index = json.load(f)
        except (OSError, ValueError):
            return None
        return index if isinstance(index, dict) and isinstance(index.get("words"), list) else None

    def save(self, doc_sha256: str, index: dict[str, Any], page: int, language: str, dpi: int, render: str) -> None:
        path = self.path(doc_sha256, page, language, dpi, render)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temporary file and swap it in, so a reader never sees half a file and two
        # processes cannot corrupt each other.
        temporary = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(index, f)
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)  # a cache that cannot be written is only a cache miss


@dataclass(frozen=True)
class OcrOptions:
    """How OCR runs: the cache to use (None: no cache) and the render dpi."""

    cache: OcrIndexCache | None = None
    dpi: int = DEFAULT_OCR_DPI


def load_ocr_index(
    doc_sha256: str, page: int, language: str, render: str, options: OcrOptions
) -> dict[str, Any] | None:
    """The cached word index for a page, or None (also when there is no cache)."""
    if options.cache is None:
        return None
    return options.cache.load(doc_sha256, page, language, options.dpi, render)


def ensure_ocr_index(
    path: Path | str,
    doc: PdfDocument,
    page: int,
    language: str = "en",
    doc_sha256: str | None = None,
    options: OcrOptions | None = None,
) -> tuple[dict[str, Any], bool]:
    """The OCR word index for a page, from the cache or by running OCR. Returns (index, from_cache)."""
    options = options or OcrOptions()
    if options.cache is not None:
        doc_sha256 = doc_sha256 or document_sha256(path)
        cached = options.cache.load(doc_sha256, page, language, options.dpi, doc.render_id)
        if cached is not None:
            # The text is rebuilt from the cached words, so an index saved with an older text
            # layout gives the same text as a new one.
            return {**cached, "text": layout_text(cached["words"])}, True

    image = doc.render_image(page, options.dpi)
    text, confidence, words = run_tesseract(image, language)
    index = {
        "schema": 1,
        "page": page,
        "engine": "tesseract",
        "language": tesseract_language(language),
        "render_dpi": options.dpi,
        "pdf_engine": doc.engine,
        "render": doc.render_id,
        "text": text,
        "confidence": confidence,
        "words": words,
    }
    if options.cache is not None and doc_sha256:
        options.cache.save(doc_sha256, index, page, language, options.dpi, doc.render_id)
    return index, False
