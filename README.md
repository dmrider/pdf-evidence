# pdf-evidence

Read PDFs as evidence. When a language model (or a person) says "this value is on page 2 of
this report", `pdf-evidence` checks that it is printed there, finds where, and says how sure it
is, without calling any model.

- **Page text and word boxes** through PDFium (pypdfium2), in points from the top-left of the
  page as shown, with rotation and the crop box applied.
- **OCR for scanned pages** with Tesseract, and a word index cache so each page is read once.
- **Verifying readings**: a reported value and a short verbatim quote are matched against the
  page (exactly, in visual order, by nearness to its label, or with a few wrong characters,
  but the value itself never fuzzily), giving an evidence region and a confidence.
- **Date-column tables**: on a sheet with one column per date, a value must sit under the date
  it is reported for.
- **A small rules engine** for checks on extracted values (required, range, dates, patterns).

Status: `0.x`. The API may change between minor versions until 1.0.

## Install

Releases are wheels attached to the GitHub Releases of this repo (not on PyPI):

```sh
pip install https://github.com/dmrider/pdf-evidence/releases/download/v0.0.1/pdf_evidence-0.0.1-py3-none-any.whl
```

For an offline machine, download the wheel and its dependencies into a folder and install with
`pip install --no-index --find-links <folder> --require-hashes -r requirements.txt`.

OCR needs the Tesseract program (Windows: the UB Mannheim build; macOS: `brew install
tesseract`). If it is not on `PATH`, call `pdf_evidence.ocr.set_tesseract_cmd(path)`.

Python 3.11 or later, on Windows, macOS and Linux.

## Example

```python
from pdf_evidence import open_pdf
from pdf_evidence.ocr import OcrIndexCache, OcrOptions
from pdf_evidence.verify import verify_readings

with open_pdf("report.pdf") as doc:
    print(doc.page_count, doc.text(0))

result = verify_readings(
    "report.pdf",
    [{
        "field_key": "glucose", "kind": "number", "value": "5.4", "unit": "mmol/L",
        "collected_date": "2025-06-20", "reference": None,
        "page": 0, "quote": "Glucose 5.4",
    }],
    ocr_options=OcrOptions(cache=OcrIndexCache("ocr-cache")),
)
print(result["results"][0]["status"], result["results"][0]["region"])
```

The caller decides which files may be opened: these functions read any path they are given.

## PDF engines

`pdfium` is built in. Another engine can be registered under its own name:

```python
from pdf_evidence import register_engine

register_engine("myengine", lambda: my_engine_module)
```

The engine object provides `version()`, `render_id()` and `open_document(path)`; see
`pdf_evidence/document.py`.

**Stored identifiers.** Engine names (`pdfium`), render ids (`pdfium-r2`) and the OCR cache's
file names are stored by applications with their results. They are public interface: they
change only in a major version. A render id changes whenever a page renders differently, which
makes old OCR cache entries miss instead of being reused; `tests/test_golden.py` fails when the
render changes without a new render id. Word boxes are the same on every platform; rendered
pixels of text are not (on macOS, PDFium draws the standard PDF fonts with the system's fonts), so
the golden pixels are recorded per platform and an OCR cache belongs to the machine that made it.

**Threads.** PDFium is not thread-safe. Every call into it takes one process-wide lock and
releases it before returning, so threads take turns call by call. To read many documents at
once, use processes.

## Development

```sh
pip install -e ".[dev]"
pytest
python -I scripts/license_check.py   # in an environment with only the default install
```

The test PDFs are made up and built by `tests/pdf_fixtures.py`.

## Licence

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party licences are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Copyright 2026 Diego Tovar.
