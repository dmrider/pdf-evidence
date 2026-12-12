"""Golden test: a change in how pages render must come with a new render id.

The render id (`pdfium-r2`) keys the OCR word cache. If a page renders differently while the id
stays the same, applications reuse OCR read from the old render: silently wrong. So the rendered
pixels and the word boxes of the made-up PDFs in `tests/golden/` are hashed and compared with the
values recorded in `golden.json` for the current render id. Word boxes must be the same on every
platform. Pixels are recorded per platform: on macOS, PDFium draws the standard PDF fonts with the
system's fonts, so text renders differently there than on Windows (a scanned page does not).
A platform with no recorded pixels skips the pixel check; CI runs on the recorded ones.

* Same render id, different hash: the test fails. Bump `RENDER_VERSION` in `pdfium.py`.
* New render id: record new values with `GOLDEN_UPDATE=1 pytest tests/test_golden.py` on each
  platform in CI (Windows x64, macOS arm64). Recording keeps the other platforms' values when the
  render id is unchanged.

The OCR words are compared too, but only when the installed Tesseract is the version they were
recorded with: another Tesseract version reads differently without the render changing.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
from pathlib import Path

import pytesseract
import pytest

from pdf_evidence import ocr, open_pdf, render_id

GOLDEN = Path(__file__).resolve().parent / "golden"
VALUES = GOLDEN / "golden.json"
DPIS = (72, 300)
UPDATE = os.environ.get("GOLDEN_UPDATE") == "1"
PLATFORM = f"{platform.system()}-{platform.machine()}".lower()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pixel_values(path: Path) -> dict[str, str]:
    with open_pdf(path) as doc:
        return {f"{dpi}dpi": _sha(doc.render_image(0, dpi).convert("RGB").tobytes()) for dpi in DPIS}


def _words_value(path: Path) -> str:
    with open_pdf(path) as doc:
        words = [(w.text, [round(v, 3) for v in w.bbox]) for w in doc.words(0)]
    return _sha(json.dumps(words).encode("utf-8"))


def _tesseract_version() -> str | None:
    try:
        return str(pytesseract.get_tesseract_version())
    except Exception:
        return None


def _ocr_value(path: Path) -> str:
    with open_pdf(path) as doc:
        index, _ = ocr.ensure_ocr_index(path, doc, 0)
    return _sha(json.dumps([(w["text"], w["bbox"]) for w in index["words"]]).encode("utf-8"))


def _pdfs() -> list[Path]:
    return sorted(GOLDEN.glob("*.pdf"))


def _recorded() -> dict:
    return json.loads(VALUES.read_text(encoding="utf-8")) if VALUES.exists() else {}


def test_golden_pdfs_exist():
    assert len(_pdfs()) >= 5


@pytest.mark.skipif(not UPDATE, reason="set GOLDEN_UPDATE=1 to record new golden values")
def test_record_golden_values():
    old = _recorded()
    same_id = old.get("render_id") == render_id()
    recorded = {
        "render_id": render_id(),
        "words": {path.name: _words_value(path) for path in _pdfs()},
        "renders": dict(old.get("renders", {})) if same_id else {},
    }
    recorded["renders"][PLATFORM] = {path.name: _pixel_values(path) for path in _pdfs()}
    version = _tesseract_version()
    if version:
        recorded["tesseract"] = version
        recorded["ocr"] = {path.name: _ocr_value(path) for path in _pdfs() if path.name == "scanned.pdf"}
    elif same_id and "ocr" in old:
        recorded["tesseract"], recorded["ocr"] = old["tesseract"], old["ocr"]
    VALUES.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _check_render_id(recorded: dict) -> None:
    assert recorded, "no golden values: run GOLDEN_UPDATE=1 pytest tests/test_golden.py"
    if recorded["render_id"] != render_id():
        pytest.fail(
            f"the render id is now {render_id()} but the golden values are for {recorded['render_id']}: "
            "record new ones with GOLDEN_UPDATE=1"
        )


@pytest.mark.skipif(UPDATE, reason="recording")
@pytest.mark.parametrize("path", _pdfs(), ids=lambda p: p.name)
def test_word_boxes_match_on_every_platform(path):
    recorded = _recorded()
    _check_render_id(recorded)
    expected = recorded["words"].get(path.name)
    assert expected is not None, f"{path.name} has no golden values: record them with GOLDEN_UPDATE=1"
    assert _words_value(path) == expected, (
        f"{path.name}: the word boxes changed but the render id is still {render_id()}: "
        "bump RENDER_VERSION in pdfium.py, then record new values with GOLDEN_UPDATE=1"
    )


@pytest.mark.skipif(UPDATE, reason="recording")
@pytest.mark.parametrize("path", _pdfs(), ids=lambda p: p.name)
def test_rendering_matches_the_values_recorded_for_this_render_id(path):
    recorded = _recorded()
    _check_render_id(recorded)
    platform_values = recorded["renders"].get(PLATFORM)
    if platform_values is None:
        pytest.skip(f"no golden pixels recorded for {PLATFORM} (recorded: {', '.join(recorded['renders'])})")
    expected = platform_values.get(path.name)
    assert expected is not None, f"{path.name} has no golden values: record them with GOLDEN_UPDATE=1"
    assert _pixel_values(path) == expected, (
        f"{path.name} renders differently on {PLATFORM} but the render id is still {render_id()}: "
        "bump RENDER_VERSION in pdfium.py, then record new values with GOLDEN_UPDATE=1"
    )


@pytest.mark.skipif(UPDATE, reason="recording")
def test_ocr_matches_when_the_same_tesseract_is_installed():
    recorded = _recorded()
    version = _tesseract_version()
    if not version or recorded.get("tesseract") != version:
        pytest.skip(f"OCR golden values are for Tesseract {recorded.get('tesseract')}; installed: {version}")
    for name, expected in recorded["ocr"].items():
        assert _ocr_value(GOLDEN / name) == expected, f"OCR of {name} changed with the same Tesseract"
