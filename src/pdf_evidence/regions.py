"""Evidence regions: where on a page a value was found.

A region is a page index (zero-based), a box `[x0, y0, x1, y1]` and the space the box is in:

* `pdf_points`: points from the top-left of the page as shown (crop box and rotation applied).
* `rendered_image_px`: pixels of the page rendered at `render_dpi` (OCR boxes).
"""

from __future__ import annotations

from typing import Any, Literal


def evidence_region(
    page: int,
    bbox: list[float],
    coordinate_space: Literal["rendered_image_px", "pdf_points"],
    render_dpi: int | None = None,
) -> dict[str, Any]:
    region: dict[str, Any] = {
        "page": page,
        "bbox": bbox,
        "coordinate_space": coordinate_space,
    }
    if coordinate_space == "rendered_image_px":
        if render_dpi is None:
            raise ValueError("render_dpi is required for rendered_image_px evidence")
        region["render_dpi"] = render_dpi
    return region
