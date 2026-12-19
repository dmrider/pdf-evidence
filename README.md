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
- **Pages as drawings**: path objects (vertices, segments, stroke and fill colours) and text
  objects (with font size) for PDFs whose lines carry the meaning, such as floor plans.
- **Scoring extraction runs** against answer keys: correct, wrong and flagged, wrong and not
  flagged, missing and invented values per document type, and an accuracy bar. Field-list
  settings say which values a run was asked for, so one answer key serves every setting.

Status: `0.x`. The API may change between minor versions until 1.0.

## Install

Releases are wheels attached to the GitHub Releases of this repo (not on PyPI):

```sh
pip install https://github.com/dmrider/pdf-evidence/releases/download/v0.0.3/pdf_evidence-0.0.3-py3-none-any.whl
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

with open_pdf("invoice.pdf") as doc:
    print(doc.page_count, doc.text(0))

result = verify_readings(
    "invoice.pdf",
    [{
        "field_key": "total_amount", "kind": "number", "value": "1,250.00", "unit": "EUR",
        "collected_date": None, "reference": None,
        "page": 0, "quote": "Total due 1,250.00",
    }],
    ocr_options=OcrOptions(cache=OcrIndexCache("ocr-cache")),
)
print(result["results"][0]["status"], result["results"][0]["region"])
```

The caller decides which files may be opened: these functions read any path they are given.

### Pages as drawings

```python
with open_pdf("plan.pdf") as doc:
    walls = [p for p in doc.paths(0) if p.on_page and not p.filled]
    labels = [(r.text, r.size, r.box) for r in doc.text_runs(0)]
```

`paths` and `text_runs` return every object as drawn, also those past the page edge (drawings
often run past it), with `on_page` saying whether it overlaps the page as shown. `raw_text` is
PDFium's own text of the whole page, for parsers written against it; `text` is the page as shown,
laid out for reading. Only the `pdfium` engine reads drawings; another engine raises
`DEPENDENCY_UNAVAILABLE`.

### Scoring runs

An answer key lists every value printed on a document; a result holds the readings a run
produced, in a file of the same name. `pdf_evidence.scoring` matches them by `field_key`,
compares values by kind (numbers with `<` and thousands, dates in common formats, choices,
yes/no, free text by token overlap) and counts what the reviewer would and would not have been
told to check:

```sh
python -m pdf_evidence.scoring --keys answer-keys --results results/run-1 \
    --field-lists field-lists --policy policy.json
```

```python
from pdf_evidence.scoring import score_document

score = score_document(
    {"type_number": 1, "type_slug": "invoice",
     "fields": [{"field_key": "total", "kind": "number", "value": "1,234.50", "page": 0}]},
    {"readings": [{"field_key": "total", "value": "1234.5", "page": 0, "status": "found",
                   "confidence": 0.94, "region": {"page": 0, "bbox": [400, 700, 460, 712]}}]},
)
print(score["correct"], score["wrong_unflagged"])   # 1 0
```

The formats of answer keys, results and the policy are at the top of
`pdf_evidence/scoring.py`; field-list settings (`dates`, `rows`, `choice`, `when`) are described
in `pdf_evidence/field_settings.py`, which also checks a field list for mistakes
(`settings_problems`). An application can wrap `scoring.main` with its own default folders,
policy reader and document-type field.

## PDF engines

`pdfium` is built in. Another engine can be registered under its own name:

```python
from pdf_evidence import register_engine

register_engine("myengine", lambda: my_engine_module)
```

The engine object provides `version()`, `render_id()` and `open_document(path)`; see
`pdf_evidence/document.py`. Its documents may also offer `paths`, `text_runs` and `raw_text`.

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
