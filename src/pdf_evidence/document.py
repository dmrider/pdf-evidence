"""The one way this library reads a PDF, whichever engine does the reading.

An engine is registered under a name with `register_engine(name, factory)`. The factory takes no
arguments and returns the engine: any object (a module is fine) with

* `version() -> str`: the engine and library versions, as stored with results;
* `render_id() -> str`: the engine and how it renders pages (`pdfium-r2`). It keys the OCR word
  cache, so it must change whenever a page renders differently (see `tests/test_golden.py`);
* `open_document(path) -> backend`: an open document with the methods `PdfDocument` calls,
  raising `PdfEvidenceError("UNSUPPORTED_PDF", ...)` for a file it cannot open. The backend may
  also have `paths`, `text_runs` and `raw_text` (`vectors.py`); without them those calls raise
  DEPENDENCY_UNAVAILABLE.

The factory runs on first use, so an engine whose library is not installed fails only when it is
chosen, with `DEPENDENCY_UNAVAILABLE`, never by falling back to another engine. `pdfium`
(pypdfium2) is registered by default. Engine names and render ids are stored by applications:
they are public interface and change only in a major version.

Coordinates: every box is in PDF points with the origin at the top-left of the page as it is
shown, so rotation and the crop box are already applied. At 72 dpi one point is one pixel of the
rendered image.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from pdf_evidence.errors import PdfEvidenceError
from pdf_evidence.locator import Word
from pdf_evidence.vectors import PathObject, TextRun

DEFAULT_ENGINE = "pdfium"

_FACTORIES: dict[str, Callable[[], Any]] = {}
_LOADED: dict[str, Any] = {}


def register_engine(name: str, factory: Callable[[], Any]) -> None:
    """Make an engine available under `name`. Registering a name again replaces it."""
    key = name.strip().lower()
    if not key:
        raise ValueError("an engine needs a name")
    _FACTORIES[key] = factory
    _LOADED.pop(key, None)


def engines() -> tuple[str, ...]:
    """The registered engine names."""
    return tuple(_FACTORIES)


def _pdfium() -> Any:
    from pdf_evidence import pdfium

    return pdfium


register_engine(DEFAULT_ENGINE, _pdfium)


def _backend(name: str) -> Any:
    key = (name or DEFAULT_ENGINE).strip().lower()
    if key in _LOADED:
        return _LOADED[key]
    factory = _FACTORIES.get(key)
    if factory is None:
        raise PdfEvidenceError(
            "DEPENDENCY_UNAVAILABLE",
            f"{name!r} is not a PDF engine; use one of {', '.join(_FACTORIES)}",
            retryable=False,
        )
    try:
        backend = factory()
    except ImportError as exc:
        raise PdfEvidenceError(
            "DEPENDENCY_UNAVAILABLE",
            f"PDF engine {key!r} is not installed: {exc}",
            retryable=False,
        ) from exc
    _LOADED[key] = backend
    return backend


def engine_info(name: str = DEFAULT_ENGINE) -> dict[str, str]:
    """The engine's name and version."""
    key = (name or DEFAULT_ENGINE).strip().lower()
    return {"name": key, "version": _backend(key).version()}


def render_id(name: str = DEFAULT_ENGINE) -> str:
    """The engine and how it renders pages (`pdfium-r2`), which keys the OCR word cache: a
    page rendered differently is read differently by Tesseract."""
    return _backend(name).render_id()


def open_pdf(path: Path | str, engine: str = DEFAULT_ENGINE) -> "PdfDocument":
    """Open a PDF. Raises UNSUPPORTED_PDF for a file that is not a PDF, is damaged, or needs a
    password. The caller decides which paths may be opened."""
    key = (engine or DEFAULT_ENGINE).strip().lower()
    return PdfDocument(_backend(key).open_document(Path(path)), key)


class PdfDocument:
    """A thin wrapper so callers (and tests) see one type whichever engine reads the file."""

    def __init__(self, backend: Any, engine_name: str) -> None:
        self._doc = backend
        self.engine = engine_name
        self.render_id = render_id(engine_name)

    def __enter__(self) -> "PdfDocument":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._doc.close()

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def metadata(self) -> dict[str, str | None]:
        """title, author, created, modified (the raw PDF date strings)."""
        return self._doc.metadata()

    def page_size(self, number: int) -> tuple[float, float]:
        """Width and height in points of the page as shown (crop box, rotation applied)."""
        return self._doc.page_size(number)

    def rotation(self, number: int) -> int:
        return self._doc.rotation(number)

    def text(self, number: int) -> str:
        """The text layer as plain text, one printed line per line; empty for a scan."""
        return self._doc.text(number)

    def words(self, number: int) -> list[Word]:
        """The text layer's words (split on whitespace), boxes as the module docstring says."""
        return self._doc.words(number)

    def render_image(self, number: int, dpi: int):
        """The page as shown, as an RGB `PIL.Image` at `dpi`."""
        return self._doc.render_image(number, dpi)

    def render_png(self, number: int, dpi: int, target: Path | str) -> None:
        """Render the page as shown to an RGB PNG at `dpi`."""
        self.render_image(number, dpi).save(Path(target), "PNG")

    def images(self, number: int) -> list[dict[str, Any]]:
        """Embedded raster images on the page: width, height (pixels), size_bytes, format,
        bbox_on_page ([x0, y0, x1, y1] in points from the top-left of the unrotated crop box)."""
        return self._doc.images(number)

    # The page as a drawing (`pdf_evidence.vectors`). Optional for an engine: `pdfium` has them.

    def _drawing(self, method: str) -> Any:
        read = getattr(self._doc, method, None)
        if read is None:
            raise PdfEvidenceError(
                "DEPENDENCY_UNAVAILABLE",
                f"PDF engine {self.engine!r} does not read {method}; use {DEFAULT_ENGINE!r}",
                retryable=False,
            )
        return read

    def paths(self, number: int) -> list[PathObject]:
        """Every path object on the page (lines, rectangles, shapes), past the page edge included."""
        return self._drawing("paths")(number)

    def text_runs(self, number: int) -> list[TextRun]:
        """Every text object on the page with its font size, past the page edge included."""
        return self._drawing("text_runs")(number)

    def raw_text(self, number: int) -> str:
        """The engine's own text of the whole page, in its order, text past the page edge included.
        `text` is the text as shown, laid out for reading; this is for parsers written against
        PDFium's text."""
        return self._drawing("raw_text")(number)
