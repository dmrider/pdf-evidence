import os

from pdf_evidence import ocr

# Where Tesseract is, when it is not on PATH (the tests that need it are skipped without it).
ocr.set_tesseract_cmd(os.environ.get("TESSERACT_CMD"))
