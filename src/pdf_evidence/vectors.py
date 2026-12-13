"""A page as a drawing: its path objects and text objects, as the PDF's author drew them.

For PDFs that are drawings (floor plans, diagrams, forms with ruled lines), where the lines, their
colours and each label's font size carry the meaning, and words in reading order do not.
`PdfDocument.paths`, `text_runs` and `raw_text` return them; only the `pdfium` engine reads them.

Coordinates are display coordinates, as everywhere in this library: PDF points from the top-left
of the page as shown, crop box and rotation applied. Unlike `words`, nothing is dropped for lying
outside the page: drawings often run past the page edge, so every object is returned and
`on_page` says whether it overlaps the page as shown.
"""

from __future__ import annotations

from dataclasses import dataclass, field

Rect = tuple[float, float, float, float]  # x0, y0, x1, y1
Segment = tuple[float, float, float, float]  # x0, y0, x1, y1


@dataclass(frozen=True)
class TextRun:
    """One text object: its text with runs of whitespace made single spaces."""

    text: str
    size: float  # font size in points, the object's scale applied
    box: Rect
    vertical: bool  # taller than wide on the page as shown
    on_page: bool = True  # the box overlaps the page as shown


@dataclass(frozen=True)
class PathObject:
    """One path object: its vertices in drawing order and its straight segments (curves skipped)."""

    points: list[tuple[float, float]]
    stroke: tuple[int, int, int]  # RGB 0-255
    fill: tuple[int, int, int]
    segments: list[Segment] = field(default_factory=list)
    filled: bool = False  # painted with its fill colour, not only stroked
    on_page: bool = True  # the box around its vertices overlaps the page as shown


def overlaps(box: Rect, width: float, height: float) -> bool:
    x0, y0, x1, y1 = box
    return x1 >= 0 and y1 >= 0 and x0 <= width and y0 <= height
