"""Made-up PDFs for the tests.

reportlab (BSD) draws the pages and pypdf (BSD) sets what reportlab cannot: page rotation,
a crop box or media box away from 0,0, and encryption. Both are dev-only dependencies
and never needed at run time. The PDFs hold made-up text only.

`build_all(folder)` writes every fixture in `FIXTURES` into `folder`.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = letter  # 612 x 792 pt


def _canvas(buffer: io.BytesIO) -> canvas.Canvas:
    # invariant=1 leaves out the creation date and random ID, so the same code gives the same bytes.
    c = canvas.Canvas(buffer, pagesize=letter, invariant=1)
    c.setTitle("Synthetic fixture")
    c.setAuthor("pdf_evidence tests")
    return c


def _draw_flowsheet(c: canvas.Canvas) -> None:
    """A report page: heading, prose with ligature-prone words and symbols, a date-column table
    (a made-up water inspection sheet)."""
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 740, "Synthetic Inspection Report")
    c.setFont("Helvetica", 10)
    c.drawString(72, 718, "Site: Test Fixture    Inspected: 2025-06-20    Sample: tap water")
    c.drawString(72, 704, "Office staff confirmed the fifth draft; affinity filter ± 0.5 µm/s at 37 °C.")
    c.setFont("Helvetica", 8)
    c.drawString(72, 692, "Small print: values flagged H or L are outside the expected range.")

    # Date columns: two full dates, and a day-month with its year printed below it.
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 660, "Check")
    c.drawString(220, 660, "2025-01-15")
    c.drawString(300, 660, "2025-06-20")
    c.drawString(380, 660, "26-May")
    c.drawString(380, 648, "2025")
    c.drawString(460, 660, "Expected")
    c.setFont("Helvetica", 10)
    rows = [
        ("Water pressure", "5.4", "5.1", "4.9", "3.9-5.5 bar"),
        ("Chlorine", "0.6", "0.8 H", "0.5", "< 0.7 mg/L"),
        ("Hardness (total)", "3.20", "2.95", "", "< 3.40 mmol/L"),
        ("Iron (dissolved)", "62", "88", "91", "75-250 µg/L"),
        ("Flow rate", "> 90", "88", "86", ">= 60 L/min"),
    ]
    y = 630
    for name, *values, reference in rows:
        c.drawString(72, y, name)
        for x, value in zip((220, 300, 380), values):
            c.drawString(x, y, value)
        c.drawString(460, y, reference)
        y -= 16

    c.setFont("Helvetica-Oblique", 9)
    c.drawString(72, 120, "Footer near the edge: page content outside a crop box should not be read.")
    c.setFont("Helvetica", 9)
    c.drawString(20, 30, "corner-text-bottom-left")
    c.drawRightString(PAGE_W - 20, PAGE_H - 30, "corner-text-top-right")


def flowsheet_bytes(pages: int = 1) -> bytes:
    buffer = io.BytesIO()
    c = _canvas(buffer)
    for number in range(pages):
        _draw_flowsheet(c)
        c.setFont("Helvetica", 9)
        c.drawString(PAGE_W / 2 - 20, 50, f"Page {number + 1} of {pages}")
        c.showPage()
    c.save()
    return buffer.getvalue()


def _rewrite(pdf: bytes, edit: Callable[[PdfWriter], None]) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    edit(writer)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def rotated_bytes(degrees: int) -> bytes:
    """The flowsheet with /Rotate set: drawn upright in page space, shown turned."""

    def edit(writer: PdfWriter) -> None:
        for page in writer.pages:
            page.rotate(degrees)

    return _rewrite(flowsheet_bytes(), edit)


def crop_offset_bytes(rotate: int = 0) -> bytes:
    """A crop box that does not start at 0,0 (it cuts off the corner texts and the footer)."""

    def edit(writer: PdfWriter) -> None:
        for page in writer.pages:
            page.cropbox = RectangleObject((36, 150, 576, 760))
            if rotate:
                page.rotate(rotate)

    return _rewrite(flowsheet_bytes(), edit)


def mediabox_offset_bytes() -> bytes:
    """A media box away from the origin: the page is the region 100..712 x 100..892."""
    buffer = io.BytesIO()
    c = _canvas(buffer)
    c.translate(100, 100)
    _draw_flowsheet(c)
    c.showPage()
    c.save()

    def edit(writer: PdfWriter) -> None:
        for page in writer.pages:
            page.mediabox = RectangleObject((100, 100, 100 + PAGE_W, 100 + PAGE_H))

    return _rewrite(buffer.getvalue(), edit)


def encrypted_bytes(user_password: str, owner_password: str = "owner-secret") -> bytes:
    """Encrypted with AES-128. An empty user password opens without one; any other must not."""

    def edit(writer: PdfWriter) -> None:
        writer.encrypt(user_password=user_password, owner_password=owner_password, algorithm="AES-128")

    return _rewrite(flowsheet_bytes(), edit)


def _sample_image(mode: str, size: tuple[int, int]) -> Image.Image:
    image = Image.new(mode, size, (240, 240, 240, 255) if mode == "RGBA" else (240, 240, 240))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, size[0] - 10, size[1] - 10), outline=(30, 60, 160), width=4)
    draw.line((10, size[1] - 10, size[0] - 10, 10), fill=(200, 40, 40), width=6)
    return image


def images_bytes() -> bytes:
    """A JPEG and a PNG with transparency, drawn scaled, plus a 20 px icon below the size filter."""
    jpeg, png, icon = io.BytesIO(), io.BytesIO(), io.BytesIO()
    _sample_image("RGB", (320, 200)).save(jpeg, "JPEG", quality=85)
    _sample_image("RGBA", (240, 240)).save(png, "PNG")
    _sample_image("RGB", (20, 20)).save(icon, "PNG")

    buffer = io.BytesIO()
    c = _canvas(buffer)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "Chart page")
    c.drawImage(ImageReader(jpeg), 72, 480, width=240, height=150)
    c.drawImage(ImageReader(png), 340, 480, width=180, height=180, mask="auto")
    c.drawImage(ImageReader(icon), 72, 440, width=20, height=20)
    c.setFont("Helvetica", 10)
    c.drawString(72, 420, "Figure 1: synthetic chart (JPEG); Figure 2: badge (PNG with alpha).")
    c.showPage()
    c.save()
    return buffer.getvalue()


# --- helpers for the unit tests ---------------------------------------------------------------
# Positions are given as PyMuPDF's insert_text takes them: x from the left, y the text baseline
# from the top of the page.

A4 = (595, 842)  # PyMuPDF's default page size, which the older tests were written against


def write_text_pdf(path: Path, pages: list[list[tuple[float, float, str]]], size: tuple[float, float] = A4,
                   fontsize: float = 11, rotation: int = 0) -> Path:
    """One page per item of `pages`, each a list of (x, y, text); an empty list is a blank page."""
    width, height = size
    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=size, invariant=1)
    for items in pages:
        c.setFont("Helvetica", fontsize)
        for x, y, text in items:
            c.drawString(x, height - y, text)
        c.showPage()
    c.save()
    data = buffer.getvalue()
    if rotation:
        def edit(writer: PdfWriter) -> None:
            for page in writer.pages:
                page.rotate(rotation)

        data = _rewrite(data, edit)
    path.write_bytes(data)
    return path


def write_pages_text(path: Path, pages_text: list[str]) -> Path:
    """One A4 page per string, printed at (72, 72); an empty string is a blank page."""
    return write_text_pdf(path, [[(72, 72, text)] if text else [] for text in pages_text])


def write_encrypted_pdf(path: Path, user_password: str = "user-secret",
                        owner_password: str = "owner-secret") -> Path:
    """A one-page PDF encrypted with AES-256."""

    def edit(writer: PdfWriter) -> None:
        writer.encrypt(user_password=user_password, owner_password=owner_password, algorithm="AES-256")

    path.write_bytes(_rewrite(write_text_pdf(path, [[(72, 72, "secret")]]).read_bytes(), edit))
    return path


def write_scanned_pdf(path: Path, lines: list[tuple[float, float, str]], size: tuple[float, float] = (400, 200),
                      fontsize: float = 20, dpi: int = 200, stamp: str | None = None) -> Path:
    """One page that is only a picture of printed text, the way a scanner makes it.
    `lines` are (x, y, text) in points, y the baseline from the top. `stamp` draws that text
    over the picture as real text, the way a viewer adds a note to a scan."""
    from PIL import ImageFont

    scale = dpi / 72
    width, height = size
    image = Image.new("RGB", (round(width * scale), round(height * scale)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=fontsize * scale)
    for x, y, text in lines:
        draw.text((x * scale, y * scale), text, fill="black", font=font, anchor="ls")
    png = io.BytesIO()
    image.save(png, "PNG")

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=size, invariant=1)
    c.drawImage(ImageReader(png), 0, 0, width=width, height=height)
    if stamp:
        c.setFont("Helvetica-Bold", 14)
        c.drawString(10, 10, stamp)
    c.showPage()
    c.save()
    path.write_bytes(buffer.getvalue())
    return path


def write_turned_icon_pdf(path: Path) -> Path:
    """A results row with a small glyph set at an angle right after its label, as some reports
    print an icon: "Battery Health" + turned "m" + "Low" + "18%", then a second row below."""
    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=letter, invariant=1)
    c.setFont("Helvetica", 16)
    c.drawString(60, 500, "Battery Health")
    c.saveState()
    c.translate(60 + c.stringWidth("Battery Health", "Helvetica", 16), 498)
    c.rotate(14)
    c.setFont("Helvetica", 11)
    c.drawString(0, 0, "m")
    c.restoreState()
    c.setFont("Helvetica", 16)
    c.drawString(255, 500, "Low")
    c.setFont("Helvetica", 13)
    c.drawString(550, 500, "18%")
    c.setFont("Helvetica", 16)
    c.drawString(60, 470, "Next row")
    c.showPage()
    c.save()
    path.write_bytes(buffer.getvalue())
    return path


# name -> builder. The golden test renders every one of these.
def drawing_bytes(rotate: int = 0) -> bytes:
    """A made-up floor plan on a 612 x 792 page: a red stroked room outline, a blue filled
    square, a black wall line that runs past the left edge, a 10 pt label, a 24 pt heading, a
    label written up the page, and a label drawn wholly past the left edge."""
    buffer = io.BytesIO()
    c = _canvas(buffer)
    c.setLineWidth(2)
    c.setStrokeColorRGB(1, 0, 0)
    c.rect(100, 500, 200, 100, stroke=1, fill=0)  # x 100-300, y 500-600 in PDF space
    c.setStrokeColorRGB(0, 0, 0)
    c.setFillColorRGB(0, 0, 1)
    c.rect(400, 100, 50, 50, stroke=0, fill=1)
    c.line(-50, 300, 200, 300)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica", 10)
    c.drawString(120, 550, "Kitchen 1")
    c.setFont("Helvetica", 24)
    c.drawString(72, 720, "Synthetic Plan")
    c.saveState()
    c.translate(350, 400)
    c.rotate(90)
    c.setFont("Helvetica", 10)
    c.drawString(0, 0, "Hallway 2")
    c.restoreState()
    c.setFont("Helvetica", 10)
    c.drawString(-120, 200, "Storage 3")
    c.showPage()
    c.save()
    pdf = buffer.getvalue()
    if not rotate:
        return pdf

    def edit(writer: PdfWriter) -> None:
        for page in writer.pages:
            page.rotate(rotate)

    return _rewrite(pdf, edit)


FIXTURES: dict[str, Callable[[], bytes]] = {
    "flowsheet.pdf": flowsheet_bytes,
    "rotated-90.pdf": lambda: rotated_bytes(90),
    "rotated-270.pdf": lambda: rotated_bytes(270),
    "crop-offset.pdf": crop_offset_bytes,
    "crop-offset-rotated-90.pdf": lambda: crop_offset_bytes(rotate=90),
    "mediabox-offset.pdf": mediabox_offset_bytes,
    "encrypted-user-password.pdf": lambda: encrypted_bytes("user-secret"),
    "encrypted-owner-only.pdf": lambda: encrypted_bytes(""),
    "images.pdf": images_bytes,
    "drawing.pdf": drawing_bytes,
    "drawing-rotated-90.pdf": lambda: drawing_bytes(rotate=90),
}


def build_all(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, build in FIXTURES.items():
        path = folder / name
        path.write_bytes(build())
        paths.append(path)
    return paths
