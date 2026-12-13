"""The page as a drawing: paths, text runs and raw text, on a made-up floor plan."""

import types

import pytest

from pdf_evidence import PathObject, PdfEvidenceError, TextRun, open_pdf, register_engine
from pdf_evidence.document import _FACTORIES, _LOADED
from tests import pdf_fixtures


@pytest.fixture()
def drawing(tmp_path):
    path = tmp_path / "drawing.pdf"
    path.write_bytes(pdf_fixtures.drawing_bytes())
    return path


def _run(runs: list[TextRun], text: str) -> TextRun:
    return next(r for r in runs if r.text == text)


def _box(path: PathObject) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in path.points], [p[1] for p in path.points]
    return min(xs), min(ys), max(xs), max(ys)


def test_paths_keep_their_colours_fill_and_segments(drawing):
    with open_pdf(drawing) as doc:
        paths = doc.paths(0)
    outline = next(p for p in paths if p.stroke == (255, 0, 0))
    # The rectangle 100-300 x 500-600 in PDF space, shown from the top-left of a 792 pt page.
    assert _box(outline) == pytest.approx((100, 192, 300, 292))
    assert len(outline.segments) == 4 and not outline.filled and outline.on_page
    square = next(p for p in paths if p.fill == (0, 0, 255))
    assert square.filled and _box(square) == pytest.approx((400, 642, 450, 692))


def test_a_line_running_past_the_page_edge_is_kept_whole(drawing):
    with open_pdf(drawing) as doc:
        wall = next(p for p in doc.paths(0) if p.stroke == (0, 0, 0) and len(p.segments) == 1)
    assert wall.segments[0] == pytest.approx((-50, 492, 200, 492))
    assert wall.on_page


def test_text_runs_have_their_font_size_and_direction(drawing):
    with open_pdf(drawing) as doc:
        runs = doc.text_runs(0)
    assert _run(runs, "Kitchen 1").size == pytest.approx(10)
    assert _run(runs, "Synthetic Plan").size == pytest.approx(24)
    assert not _run(runs, "Kitchen 1").vertical
    assert _run(runs, "Hallway 2").vertical
    x0, y0, x1, y1 = _run(runs, "Kitchen 1").box
    assert x0 == pytest.approx(120, abs=1) and y0 < 792 - 550 < y1


def test_text_past_the_page_edge_is_returned_and_marked(drawing):
    with open_pdf(drawing) as doc:
        runs = doc.text_runs(0)
        raw, shown = doc.raw_text(0), doc.text(0)
    off = _run(runs, "Storage 3")
    assert not off.on_page and off.box[2] < 0
    assert all(r.on_page for r in runs if r.text != "Storage 3")
    assert "Storage 3" in raw and "Storage" not in shown  # text() is the page as shown


def test_rotation_turns_paths_and_runs_like_the_words(tmp_path):
    path = tmp_path / "turned.pdf"
    path.write_bytes(pdf_fixtures.drawing_bytes(rotate=90))
    with open_pdf(path) as doc:
        assert doc.page_size(0) == pytest.approx((792, 612))
        outline = next(p for p in doc.paths(0) if p.stroke == (255, 0, 0))
        kitchen = _run(doc.text_runs(0), "Kitchen 1")
        word = next(w for w in doc.words(0) if w.text == "Kitchen")
    # Turned clockwise: PDF (x, y) is shown at (y, x).
    assert _box(outline) == pytest.approx((500, 100, 600, 300))
    assert kitchen.vertical
    # Drawn from x=120 in PDF space, so the run starts 120 pt down the turned page (within the
    # font's side bearing, as in the upright test). A text object's box is the font's ascent and
    # descent and a word's is its glyphs, so across the line the two only overlap.
    assert kitchen.box[1] == pytest.approx(120, abs=1)
    assert kitchen.box[0] < word.bbox[2] and word.bbox[0] < kitchen.box[2]


def test_an_engine_without_drawings_says_so(drawing):
    fake_doc = types.SimpleNamespace(close=lambda: None)
    fake = types.SimpleNamespace(version=lambda: "1", render_id=lambda: "flat-r1", open_document=lambda path: fake_doc)
    register_engine("flat", lambda: fake)
    try:
        with open_pdf(drawing, "flat") as doc:
            with pytest.raises(PdfEvidenceError) as exc:
                doc.paths(0)
        assert exc.value.code == "DEPENDENCY_UNAVAILABLE" and "paths" in exc.value.message
    finally:
        _FACTORIES.pop("flat", None)
        _LOADED.pop("flat", None)
