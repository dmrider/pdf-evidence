"""Read PDFs as evidence: page text and word boxes, OCR with a word cache, and checking that a
reported value is printed where it is said to be."""

from pdf_evidence.document import (
    DEFAULT_ENGINE,
    PdfDocument,
    engine_info,
    engines,
    open_pdf,
    register_engine,
    render_id,
)
from pdf_evidence.errors import PdfEvidenceError
from pdf_evidence.vectors import PathObject, TextRun

__version__ = "0.0.2"

__all__ = [
    "DEFAULT_ENGINE",
    "PathObject",
    "PdfDocument",
    "PdfEvidenceError",
    "TextRun",
    "engine_info",
    "engines",
    "open_pdf",
    "register_engine",
    "render_id",
]
