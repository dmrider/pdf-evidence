"""Which printed date a value sits under, on a sheet with one column per date.

A results flowsheet prints one column per collection, headed by its date, and the same marker
has a value in several columns. `verify_readings` checks that a value is printed on the page;
this module checks that it sits under the date the reading states. A value read from another
date's column is a real number on the page, so without this check it passes unflagged.

Pure functions over the page's `Word`s, like `locator.py`. Nothing here knows one report's layout:
a date column is found from the page itself, as a row of printed dates with nothing else
between them, and a value belongs to the column it lies under.

How a header date is recognised:

* one word or a few words on one row that read as a full date: `2025-05-26`, `26-May-2025`,
  `May 26, 2025`, `26/05/2025` (a numeric day and month is read both ways, so a header can
  mean two dates);
* a day and month name (`26-May`, `May 26`) with a year printed just below it in the same
  column, as flowsheets print it on two lines.

A row of at least `MIN_DATE_COLUMNS` such headers, with no other word between two of them, is a
row of date columns. Each column reaches half the narrowest gap between columns to either side,
so a column whose header could not be read leaves a gap rather than widening its neighbours.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Sequence

from pdf_evidence.locator import Word, tokenize, union_bbox, visual_order

MIN_DATE_COLUMNS = 2
# A year counts as printed below its day and month when its top is within this many line
# heights of their bottom.
YEAR_BELOW_LINES = 3.0
# Longest run of words on one row read together as one date (`May 26, 2025`).
MAX_DATE_WORDS = 3

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}

_SEP = r"[-/. ,]+"
_FULL_DATE = (
    (re.compile(rf"^(?P<y>\d{{4}}){_SEP}(?P<m>\d{{1,2}}){_SEP}(?P<d>\d{{1,2}})$"), "ymd"),
    (re.compile(rf"^(?P<d>\d{{1,2}}){_SEP}(?P<mon>[a-z]{{3,9}}){_SEP}(?P<y>\d{{4}}|\d{{2}})$"), "dmony"),
    (re.compile(rf"^(?P<mon>[a-z]{{3,9}}){_SEP}(?P<d>\d{{1,2}}){_SEP}(?P<y>\d{{4}}|\d{{2}})$"), "mondy"),
    (re.compile(rf"^(?P<a>\d{{1,2}})[-/.](?P<b>\d{{1,2}})[-/.](?P<y>\d{{4}}|\d{{2}})$"), "numeric"),
)
# A day and month name with no year; numbers alone (`7.6`) are values, not dates.
_DAY_MONTH = (
    re.compile(rf"^(?P<d>\d{{1,2}}){_SEP}(?P<mon>[a-z]{{3,9}})$"),
    re.compile(rf"^(?P<mon>[a-z]{{3,9}}){_SEP}(?P<d>\d{{1,2}})$"),
)
# OCR leaves stray marks on a year (`#2026`), so a year is searched for inside the word.
_YEAR_IN_WORD = re.compile(r"(?<!\d)(19\d\d|20\d\d)(?!\d)")


@dataclass(frozen=True)
class DateHeader:
    """A printed date at the head of a column."""

    dates: frozenset[str]  # ISO dates it can mean
    bbox: tuple[float, float, float, float]
    words: tuple[Word, ...]

    @property
    def center_x(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def center_y(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def first_line(self) -> tuple[float, float]:
        """Top and bottom of the header's first printed line. A day and month with its year
        below it spans two lines; its first line is level with the one-line headers beside it."""
        first = self.words[0].bbox
        line = [w.bbox for w in self.words if abs((w.bbox[1] + w.bbox[3]) / 2 - (first[1] + first[3]) / 2)
                <= 0.5 * (first[3] - first[1])]
        return min(b[1] for b in line), max(b[3] for b in line)

    @property
    def line_y(self) -> float:
        top, bottom = self.first_line
        return (top + bottom) / 2

    def label(self) -> str:
        return " or ".join(sorted(self.dates))


@dataclass
class ColumnCheck:
    """Outcome of checking a located value against the date its reading states."""

    words: list[Word]  # the value's words; moved to the stated date's column when it is printed there too
    flag_reason: str | None  # set when the value is not under the stated date


# --- Reading dates -----------------------------------------------------------------


def _iso(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _full_year(text: str) -> int:
    year = int(text)
    return year + 2000 if len(text) == 2 else year


def parse_full_date(text: str) -> frozenset[str]:
    """The ISO dates a printed full date can mean; empty when it is not one."""
    joined = " ".join(tokenize(text))
    for pattern, shape in _FULL_DATE:
        match = pattern.match(joined)
        if not match:
            continue
        year = _full_year(match["y"])
        if shape == "ymd":
            found = {_iso(year, int(match["m"]), int(match["d"]))}
        elif shape == "numeric":
            a, b = int(match["a"]), int(match["b"])
            found = {_iso(year, b, a), _iso(year, a, b)}
        else:
            month = _MONTHS.get(match["mon"])
            found = {_iso(year, month, int(match["d"]))} if month else set()
        return frozenset(d for d in found if d)
    return frozenset()


def parse_day_month(text: str) -> tuple[int, int] | None:
    """(month, day) for a printed day and month name with no year, such as `26-May`."""
    joined = " ".join(tokenize(text))
    for pattern in _DAY_MONTH:
        match = pattern.match(joined)
        if match and match["mon"] in _MONTHS:
            day = int(match["d"])
            if 1 <= day <= 31:
                return _MONTHS[match["mon"]], day
    return None


# --- Finding the header dates ------------------------------------------------------


def _rows(words: Sequence[Word]) -> list[list[Word]]:
    """Words grouped into printed rows, left to right."""
    ordered = visual_order(words)
    heights = [w.bbox[3] - w.bbox[1] for w in ordered if w.bbox[3] > w.bbox[1]]
    tolerance = 0.5 * median(heights) if heights else 1.0
    rows: list[list[Word]] = []
    row_y = None
    for word in ordered:
        y = (word.bbox[1] + word.bbox[3]) / 2
        if row_y is None or abs(y - row_y) > tolerance or (rows and word.bbox[0] < rows[-1][-1].bbox[0]):
            rows.append([word])
            row_y = y
        else:
            rows[-1].append(word)
    return rows


def _year_below(day_month: Sequence[Word], words: Sequence[Word]) -> Word | None:
    x0, y0, x1, y1 = union_bbox(day_month)
    height = max(w.bbox[3] - w.bbox[1] for w in day_month)
    best: tuple[float, Word] | None = None
    for word in words:
        if not _YEAR_IN_WORD.search(word.text):
            continue
        center = (word.bbox[0] + word.bbox[2]) / 2
        # Text-layer boxes include line spacing, so the boxes of two lines can overlap: the
        # year's middle must be a line lower, and its top within a few lines.
        below = (word.bbox[1] + word.bbox[3]) / 2 - (y0 + y1) / 2
        gap = word.bbox[1] - y1
        if x0 <= center <= x1 and below >= 0.5 * height and gap <= YEAR_BELOW_LINES * height:
            if best is None or gap < best[0]:
                best = (gap, word)
    return best[1] if best else None


def find_date_headers(words: Sequence[Word]) -> list[DateHeader]:
    """Every printed date on the page that could head a column."""
    headers: list[DateHeader] = []
    for row in _rows(words):
        i = 0
        while i < len(row):
            taken = 0
            for size in range(min(MAX_DATE_WORDS, len(row) - i), 0, -1):
                span = row[i : i + size]
                text = " ".join(w.text for w in span)
                dates = parse_full_date(text)
                if dates:
                    headers.append(DateHeader(dates, union_bbox(span), tuple(span)))
                    taken = size
                    break
                day_month = parse_day_month(text)
                if day_month:
                    year_word = _year_below(span, words)
                    if year_word is not None:
                        year = int(_YEAR_IN_WORD.search(year_word.text).group(1))
                        iso = _iso(year, *day_month)
                        if iso:
                            both = (*span, year_word)
                            headers.append(DateHeader(frozenset({iso}), union_bbox(both), both))
                            taken = size
                            break
            i += taken or 1
    return headers


def _nothing_between(a: DateHeader, b: DateHeader, words: Sequence[Word], header_words: set[Word]) -> bool:
    top = min(a.bbox[1], b.bbox[1])
    bottom = max(a.bbox[3], b.bbox[3])
    for word in words:
        if word in header_words or not word.norm:
            continue
        cx = (word.bbox[0] + word.bbox[2]) / 2
        cy = (word.bbox[1] + word.bbox[3]) / 2
        if a.bbox[2] < cx < b.bbox[0] and top <= cy <= bottom:
            return False
    return True


def find_date_rows(words: Sequence[Word]) -> list[list[DateHeader]]:
    """Rows of date columns on the page, top to bottom; each row left to right."""
    headers = find_date_headers(words)
    if len(headers) < MIN_DATE_COLUMNS:
        return []
    header_words = {w for h in headers for w in h.words}
    # Grouped by their first printed line: comparing whole boxes put a two-line header (`26-May`
    # over `2025`) half a line lower than its neighbours; only padded word boxes (PyMuPDF's)
    # would keep it in their row.
    heights = [h.first_line[1] - h.first_line[0] for h in headers]
    tolerance = 0.5 * median(heights)

    groups: list[list[DateHeader]] = []
    for header in sorted(headers, key=lambda h: h.line_y):
        if groups and abs(header.line_y - groups[-1][0].line_y) <= tolerance:
            groups[-1].append(header)
        else:
            groups.append([header])

    rows: list[list[DateHeader]] = []
    for group in groups:
        group.sort(key=lambda h: h.center_x)
        # Split where another word sits between two dates: `Collected 2025-05-26  Reported
        # 2025-05-28` is a line of text, not two columns.
        run: list[DateHeader] = [group[0]]
        for header in group[1:]:
            if _nothing_between(run[-1], header, words, header_words):
                run.append(header)
            else:
                if len(run) >= MIN_DATE_COLUMNS:
                    rows.append(run)
                run = [header]
        if len(run) >= MIN_DATE_COLUMNS:
            rows.append(run)
    return rows


def column_dates(words: Sequence[Word]) -> list[str]:
    """The dates the page's date columns are headed with, oldest first.

    A numeric header that reads two ways (`05/06/2025`) is left out: which of its dates is the
    newest is not known.
    """
    return sorted({d for row in find_date_rows(words) for h in row if len(h.dates) == 1 for d in h.dates})


# --- The table as labelled rows ------------------------------------------------------


def table_rows(words: Sequence[Word]) -> list[str]:
    """Each printed row under a row of date columns, with every value labelled by its column.

    `Potassium | 2025-11-26: 4.6 | 2026-06-22: 4.5 | 3.6-5.2 (mmol/L)`: the words left of the
    first column, then each column that holds words, as `<date>: <words>`, then the words right
    of the last column. A header that reads two ways is labelled `<date> or <date>`; words in the
    gap between two columns (or under a header that could not be read) are labelled `?`. Rows
    with nothing under a column are left out. Empty when the page has no row of date columns.

    The laid-out OCR text keeps a value at its character column, but the model reads a row's
    numbers in order and counts them off against the dates, so on a sparse row it cannot tell
    which date a value is under (without it, a model skipped the newest date's values on a real report).
    This gives the column the page itself shows, from the same bounds `check_date_column` uses.
    """
    date_rows = find_date_rows(words)
    if not date_rows:
        return []
    header_words = {w for row in date_rows for h in row for w in h.words}
    lines: list[str] = []
    for printed in _rows(words):
        printed = [w for w in printed if w not in header_words]
        if not printed:
            continue
        box = union_bbox(printed)
        header = _row_above(date_rows, box)
        if header is None:
            continue
        bounds = _bounds(header)
        # Consecutive words in the same place (left of the table, one column, a gap between
        # columns, right of the table) form one part, left to right.
        gaps = [(left[1], right[0]) for left, right in zip(bounds, bounds[1:])]
        parts: list[tuple[str, str | None, list[str]]] = []  # (place, label, words)
        for word in sorted(printed, key=lambda w: w.bbox[0]):
            center = (word.bbox[0] + word.bbox[2]) / 2
            column = _column_of(center, bounds)
            if column is not None:
                place, label = f"column {column}", header[column].label()
            elif center < bounds[0][0]:
                place, label = "left", None
            elif center >= bounds[-1][1]:
                place, label = "right", None
            else:
                place, label = f"gap {_column_of(center, gaps)}", "?"  # between two columns
            if parts and parts[-1][0] == place:
                parts[-1][2].append(word.text)
            else:
                parts.append((place, label, [word.text]))
        if not any(place.startswith("column") for place, _, _ in parts):
            continue
        lines.append(" | ".join(f"{label}: {' '.join(ws)}" if label else " ".join(ws) for _, label, ws in parts))
    return lines


# --- Checking a value ----------------------------------------------------------------


def _bounds(row: Sequence[DateHeader]) -> list[tuple[float, float]]:
    centers = [h.center_x for h in row]
    # The narrowest gap, so a missing header leaves a gap instead of a wider neighbour.
    half = min(b - a for a, b in zip(centers, centers[1:])) / 2
    bounds = []
    for i, c in enumerate(centers):
        left = max(c - half, (centers[i - 1] + c) / 2) if i else c - half
        right = min(c + half, (c + centers[i + 1]) / 2) if i + 1 < len(centers) else c + half
        bounds.append((left, right))
    return bounds


def _row_above(rows: Sequence[Sequence[DateHeader]], value_box: tuple[float, float, float, float]):
    above = [row for row in rows if max(h.bbox[3] for h in row) <= value_box[1]]
    return max(above, key=lambda row: row[0].center_y) if above else None


def _column_of(x: float, bounds: Sequence[tuple[float, float]]) -> int | None:
    for i, (left, right) in enumerate(bounds):
        if left <= x < right:
            return i
    return None


def _same_value_in_columns(
    words: Sequence[Word], value_words: Sequence[Word], value: str, wanted: Sequence[tuple[float, float]]
) -> list[Word] | None:
    """The same value printed on the same row, inside one of the `wanted` columns."""
    tokens = tokenize(value)
    if not tokens:
        return None
    _, y0, _, y1 = union_bbox(value_words)
    height = y1 - y0
    for row in _rows(words):
        for i in range(len(row) - len(tokens) + 1):
            span = row[i : i + len(tokens)]
            if [w.norm for w in span] != tokens:
                continue
            sx0, sy0, sx1, sy1 = union_bbox(span)
            if abs((sy0 + sy1) / 2 - (y0 + y1) / 2) > 0.75 * max(height, sy1 - sy0):
                continue
            center = (sx0 + sx1) / 2
            if any(left <= center < right for left, right in wanted):
                return list(span)
    return None


def check_date_column(
    words: Sequence[Word], value_words: Sequence[Word], value: str, collected_date: str
) -> ColumnCheck | None:
    """Check the located value lies under a column headed `collected_date`.

    None when there is nothing to check: no row of date columns above the value, or the value
    lies outside the table's columns (a value elsewhere on the page).
    """
    if not value_words:
        return None
    box = union_bbox(value_words)
    row = _row_above(find_date_rows(words), box)
    if row is None:
        return None
    bounds = _bounds(row)
    center = (box[0] + box[2]) / 2
    if center < bounds[0][0] or center >= bounds[-1][1]:
        return None

    stated = [i for i, header in enumerate(row) if collected_date in header.dates]
    column = _column_of(center, bounds)
    if column in stated:
        return ColumnCheck(list(value_words), None)

    moved = _same_value_in_columns(words, value_words, value, [bounds[i] for i in stated])
    if moved is not None:
        return ColumnCheck(moved, None)

    if not stated:
        reason = f"no date column on the page is headed {collected_date}"
    elif column is None:
        reason = f"the value is not under a readable date column; the reading states {collected_date}"
    else:
        reason = f"the value is printed under {row[column].label()}, not {collected_date}"
    return ColumnCheck(list(value_words), reason)
