"""The PDF interface: which modules may import a PDF library, the engine hook, and what the
pdfium engine reads from the made-up fixtures."""

import re
import types
from pathlib import Path

import pytest

import pdf_evidence.pdfium as pdf_pdfium
from pdf_evidence import PdfEvidenceError, engine_info, engines, open_pdf, register_engine, render_id
from pdf_evidence.document import _FACTORIES, _LOADED
from tests import pdf_fixtures

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "pdf_evidence"


def _importers(pattern: str) -> set[str]:
    return {p.name for p in PACKAGE.glob("*.py") if re.search(pattern, p.read_text(encoding="utf-8"), re.MULTILINE)}


def test_only_the_pdfium_engine_imports_pypdfium2():
    assert _importers(r"^\s*(import|from)\s+pypdfium2\b") == {"pdfium.py"}


def test_nothing_imports_pymupdf():
    assert _importers(r"^\s*(import|from)\s+(pymupdf|fitz)\b") == set()


@pytest.fixture()
def registry():
    """Restore the engine registry after a test that registers engines."""
    factories, loaded = dict(_FACTORIES), dict(_LOADED)
    yield
    _FACTORIES.clear(), _FACTORIES.update(factories)
    _LOADED.clear(), _LOADED.update(loaded)


def test_pdfium_is_the_default_engine():
    assert "pdfium" in engines()
    info = engine_info()
    assert info["name"] == "pdfium" and info["version"].startswith("pypdfium2 ")
    assert render_id() == f"pdfium-r{pdf_pdfium.RENDER_VERSION}"


def test_an_unknown_engine_is_a_clear_error(tmp_path):
    with pytest.raises(PdfEvidenceError, match="not a PDF engine") as exc:
        open_pdf(pdf_fixtures.write_pages_text(tmp_path / "a.pdf", ["text"]), engine="bogus")
    assert exc.value.code == "DEPENDENCY_UNAVAILABLE"


def test_an_engine_that_is_not_installed_fails_when_chosen_and_never_falls_back(tmp_path, registry):
    def missing():
        raise ImportError("No module named 'some_pdf_library'")

    register_engine("other", missing)  # registering does not import anything
    path = pdf_fixtures.write_pages_text(tmp_path / "a.pdf", ["text"])
    with pytest.raises(PdfEvidenceError, match="not installed") as exc:
        open_pdf(path, engine="other")
    assert exc.value.code == "DEPENDENCY_UNAVAILABLE"
    with open_pdf(path) as doc:  # the default engine is unaffected
        assert doc.engine == "pdfium"


def test_a_registered_engine_reads_through_pdf_document(tmp_path, registry):
    # An application can plug in its own engine (for example, to compare two libraries).
    class Backend:
        page_count = 1

        def close(self):
            pass

        def text(self, number):
            return "from the other engine\n"

    engine = types.SimpleNamespace(
        version=lambda: "other 1.0", render_id=lambda: "other-r1", open_document=lambda path: Backend()
    )
    register_engine("Other", lambda: engine)
    with open_pdf(tmp_path / "unused.pdf", engine="other") as doc:
        assert (doc.engine, doc.render_id, doc.page_count) == ("other", "other-r1", 1)
        assert doc.text(0) == "from the other engine\n"
    assert engine_info("other") == {"name": "other", "version": "other 1.0"}


@pytest.fixture()
def doc_root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    return root


def _fixture(root: Path, name: str) -> Path:
    path = root / name
    path.write_bytes(pdf_fixtures.FIXTURES[name]())
    return path


def _word(doc, page: int, text: str):
    return next(w for w in doc.words(page) if w.text == text)


@pytest.mark.parametrize(
    "name, size, rotation",
    [
        ("flowsheet.pdf", (612, 792), 0),
        ("rotated-90.pdf", (792, 612), 90),
        ("rotated-270.pdf", (792, 612), 270),
        ("crop-offset.pdf", (540, 610), 0),
        ("crop-offset-rotated-90.pdf", (610, 540), 90),
        ("mediabox-offset.pdf", (612, 792), 0),
    ],
)
def test_page_size_and_rotation(doc_root, name, size, rotation):
    with open_pdf(_fixture(doc_root, name)) as doc:
        assert doc.page_size(0) == pytest.approx(size)
        assert doc.rotation(0) == rotation


# "Synthetic" is drawn at x=72 with its baseline at y=740 (PDF space, 16 pt) on a 612 x 792 page.
# Its left edge, from the top-left of the page as shown, per fixture. Heights depend on each
# engine's font metrics, so only the horizontal edges and the order are checked here.
@pytest.mark.parametrize(
    "name, left_edge",
    [
        ("flowsheet.pdf", ("x0", 72.0)),
        ("mediabox-offset.pdf", ("x0", 72.0)),
        ("crop-offset.pdf", ("x0", 36.0)),  # crop box starts at x=36
        ("rotated-90.pdf", ("y0", 72.0)),  # turned clockwise: the line runs down the page
        ("rotated-270.pdf", ("y1", 612 - 72.0)),  # turned anticlockwise: it runs up the page
        ("crop-offset-rotated-90.pdf", ("y0", 36.0)),
    ],
)
def test_word_boxes_follow_crop_box_and_rotation(doc_root, name, left_edge):
    with open_pdf(_fixture(doc_root, name)) as doc:
        x0, y0, x1, y1 = _word(doc, 0, "Synthetic").bbox
        width, height = doc.page_size(0)
        assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
        edge, expected = left_edge
        assert {"x0": x0, "y0": y0, "y1": y1}[edge] == pytest.approx(expected, abs=0.5)


def test_text_outside_the_crop_box_is_not_read(doc_root):
    with open_pdf(_fixture(doc_root, "crop-offset.pdf")) as doc:
        texts = {w.text for w in doc.words(0)}
        assert "Synthetic" in texts
        assert "corner-text-bottom-left" not in texts and "corner-text-top-right" not in texts
        assert "corner-text-top-right" not in doc.text(0)


def test_words_and_symbols_read_the_same(doc_root):
    with open_pdf(_fixture(doc_root, "flowsheet.pdf")) as doc:
        texts = [w.text for w in doc.words(0)]
    for token in ("±", "µmol/L", "°C.", "fifth", "affinity", "3.9-5.5", ">", "2025-01-15", "26-May"):
        assert token in texts


@pytest.mark.parametrize("name, size", [("flowsheet.pdf", (1275, 1650)), ("rotated-90.pdf", (1650, 1275)),
                                        ("crop-offset.pdf", (1125, 1271))])
def test_render_size_at_150_dpi(doc_root, name, size):
    from PIL import Image

    with open_pdf(_fixture(doc_root, name)) as doc:
        image = doc.render_image(0, 150)
        assert image.size == size and image.mode == "RGB"
        target = doc_root / "page.png"
        doc.render_png(0, 150, target)
    with Image.open(target) as png:
        assert png.size == size and png.mode == "RGB"


def test_an_owner_password_alone_opens_and_a_user_password_is_refused(doc_root):
    with open_pdf(_fixture(doc_root, "encrypted-owner-only.pdf")) as doc:
        assert doc.page_count == 1
    with pytest.raises(PdfEvidenceError) as exc:
        open_pdf(_fixture(doc_root, "encrypted-user-password.pdf"))
    assert exc.value.code == "UNSUPPORTED_PDF"


def test_embedded_images(doc_root):
    with open_pdf(_fixture(doc_root, "images.pdf")) as doc:
        images = doc.images(0)
    found = sorted((i["format"], i["width"], i["height"]) for i in images)
    assert ("JPEG", 320, 200) in found and ("PNG", 240, 240) in found
    jpeg = next(i for i in images if i["format"] == "JPEG")
    # Drawn at x=72, y=480 (bottom), 240 x 150 pt on a 792 pt high page.
    assert jpeg["bbox_on_page"] == pytest.approx([72, 792 - 630, 312, 792 - 480], abs=0.5)


def test_a_turned_icon_glyph_does_not_break_the_line_it_sits_on(doc_root):
    # A turned glyph goes on a line of its own after the line it sits on, so "CD4/CD8 Ratio High"
    # reads on as one phrase (as PyMuPDF reads it when the glyph is in its own block).
    with open_pdf(pdf_fixtures.write_turned_icon_pdf(doc_root / "icon.pdf")) as doc:
        texts = [w.text for w in doc.words(0)]
    assert texts[:4] == ["CD4/CD8", "Ratio", "High", "91%"]
    assert texts.index("m") < texts.index("Next")


def test_a_word_ending_a_line_is_not_joined_to_the_next_line(doc_root):
    path = pdf_fixtures.write_text_pdf(doc_root / "lines.pdf", [[(72, 100, "gamma-"), (72, 114, "tocopherol")]])
    with open_pdf(path) as doc:
        assert [w.text for w in doc.words(0)] == ["gamma-", "tocopherol"]


def test_page_text_puts_table_cells_on_their_own_lines_and_keeps_sentences_whole(doc_root):
    # A report row printed as cells far apart on one baseline. PDFium's own text joins the cells
    # and moves the range onto the next row's line, so a label loses its value.
    path = pdf_fixtures.write_text_pdf(doc_root / "row.pdf", [[
        (72, 100, "Reduce valine and protein intake."),
        (72, 130, "Valine"), (250, 130, "High"), (320, 130, "96%"), (400, 130, "5"), (450, 130, "80"),
        (72, 160, "Glycine"), (320, 160, "71%"),
    ]])
    with open_pdf(path) as doc:
        lines = doc.text(0).splitlines()
    assert lines == ["Reduce valine and protein intake.", "Valine", "High", "96%", "5", "80", "Glycine", "71%"]


def test_page_text_keeps_an_icon_set_off_the_baseline_in_its_labels_line(doc_root):
    # An icon font with its own baseline stays in its label's line ("pill Omega 3s").
    path = pdf_fixtures.write_text_pdf(doc_root / "icon-label.pdf", [[(72, 191.5, "pill"), (95, 190, "Omega 3s")]])
    with open_pdf(path) as doc:
        assert doc.text(0).splitlines() == ["pill Omega 3s"]


def _scan_render(path: Path, dpi: int):
    from PIL import Image

    target = path.with_suffix(f".{dpi}.png")
    with open_pdf(path) as doc:
        doc.render_png(0, dpi, target)
    with Image.open(target) as image:
        return image.convert("L").copy()


def test_a_plain_scan_renders_from_its_own_image_at_the_page_size(doc_root):
    # A page that is one scanned image is that image resized with Lanczos, the same size as any
    # render, so OCR regions at render_dpi keep their meaning.
    from PIL import Image, ImageChops, ImageStat

    path = pdf_fixtures.write_scanned_pdf(doc_root / "scan.pdf", [(40, 80, "Ferritin 88 ug/L")])
    rendered = _scan_render(path, 300)
    assert rendered.size == (1667, 834)
    with open_pdf(path) as doc:
        page = doc._doc._page(0)
        own = pdf_pdfium._scan_image(page)
        page.close()
    assert own is not None and own.size == (1111, 556)  # the 200 dpi picture
    expected = own.convert("L").resize(rendered.size, Image.LANCZOS)
    assert ImageStat.Stat(ImageChops.difference(rendered, expected)).mean[0] < 0.5


def test_a_scan_with_text_over_it_renders_as_a_page(doc_root):
    path = pdf_fixtures.write_scanned_pdf(doc_root / "stamped.pdf", [(40, 80, "Ferritin 88 ug/L")],
                                          stamp="REVIEWED")
    with open_pdf(path) as doc:
        page = doc._doc._page(0)
        assert pdf_pdfium._scan_image(page) is None
        page.close()
    flowsheet = _fixture(doc_root, "flowsheet.pdf")
    with open_pdf(flowsheet) as doc:
        page = doc._doc._page(0)
        assert pdf_pdfium._scan_image(page) is None
        page.close()


def test_the_ocr_cache_is_keyed_by_the_render_version(doc_root):
    from pdf_evidence.ocr import OcrIndexCache

    with open_pdf(_fixture(doc_root, "flowsheet.pdf")) as doc:
        assert doc.render_id == f"pdfium-r{pdf_pdfium.RENDER_VERSION}" and doc.engine == "pdfium"
        path = OcrIndexCache(doc_root / "cache").path("ab" * 32, 0, "en", 300, doc.render_id)
    # The file name is stored data (see the README): same layout as before the move.
    assert path.relative_to(doc_root / "cache").as_posix() == (
        f"ab/{'ab' * 32}/page0-eng-300dpi-pdfium-r{pdf_pdfium.RENDER_VERSION}.json"
    )
