"""Date-column check tests on made-up words."""

import pytest

from pdf_evidence.date_columns import (
    check_date_column,
    column_dates,
    find_date_headers,
    find_date_rows,
    parse_day_month,
    parse_full_date,
    table_rows,
)
from pdf_evidence.locator import Word


def w(text, x, y, height=10.0):
    return Word(text, (float(x), float(y), float(x + 6 * len(text)), float(y + height)))


def sheet(values_row=None, headers=(("26-May", "2025"), ("21-Nov", "2025"), ("22-Jun", "2026"))):
    """A small flowsheet: dates on two lines at x = 100, 160, 220 and one marker row below."""
    words = [w("Collected", 10, 32)]
    for i, (day_month, year) in enumerate(headers):
        x = 100 + 60 * i
        if day_month:
            words.append(w(day_month, x, 20))
        if year:
            words.append(w(year, x + 4, 32))
    row = values_row if values_row is not None else ["138", "140", "139"]
    words.append(w("Sodium", 10, 60))
    values = []
    for i, value in enumerate(row):
        word = w(value, 105 + 60 * i, 60)
        words.append(word)
        values.append(word)
    words.append(w("135-145", 120 + 60 * max(len(row), len(headers)), 60))
    return words, values


# --- reading dates -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2025-05-26", {"2025-05-26"}),
        ("26-May-2025", {"2025-05-26"}),
        ("May 26, 2025", {"2025-05-26"}),
        ("26 May 25", {"2025-05-26"}),
        ("05/06/2025", {"2025-06-05", "2025-05-06"}),  # day and month read both ways
        ("26/05/2025", {"2025-05-26"}),  # 26 cannot be a month
        ("7.6", set()),
        ("135-145", set()),
        ("31-Feb-2025", set()),
    ],
)
def test_full_dates_are_read_in_the_usual_printed_forms(text, expected):
    assert parse_full_date(text) == expected


def test_a_day_and_month_name_is_read_but_a_bare_number_is_not():
    assert parse_day_month("26-May") == (5, 26)
    assert parse_day_month("Jun 22") == (6, 22)
    assert parse_day_month("8.5") is None
    assert parse_day_month("months") is None


def test_a_day_and_month_take_the_year_printed_below_them_even_with_an_ocr_mark():
    words, _ = sheet(headers=(("26-May", "#2025"), ("21-Nov", "2025")))
    assert [sorted(h.dates) for h in find_date_headers(words)] == [["2025-05-26"], ["2025-11-21"]]


def test_a_day_and_month_with_no_year_is_not_a_header():
    words, _ = sheet(headers=(("26-May", None), ("21-Nov", "2025"), ("22-Jun", "2026")))
    assert [sorted(h.dates) for h in find_date_headers(words)] == [["2025-11-21"], ["2026-06-22"]]


def test_the_column_dates_leave_out_a_header_that_reads_two_ways():
    words = [w("05/06/2025", 100, 20), w("2025-05-26", 180, 20), w("2025-06-22", 260, 20)]
    assert column_dates(words) == ["2025-05-26", "2025-06-22"]


def test_a_two_line_header_stays_in_the_row_of_one_line_headers_with_tight_boxes():
    # Tight word boxes, no line spacing (as pdfium gives them): the two-line header's box
    # reaches a whole line lower than its neighbours, but its first line is level with them.
    words = [
        w("2025-01-15", 100, 20, height=8.0),
        w("2025-06-20", 180, 20, height=8.0),
        w("26-May", 260, 20, height=8.0),
        w("2025", 260, 30, height=8.0),
    ]
    assert column_dates(words) == ["2025-01-15", "2025-05-26", "2025-06-20"]


def test_dates_in_a_line_of_text_are_not_date_columns():
    words = [w("Collected", 10, 20), w("2025-05-26", 70, 20), w("Reported", 140, 20), w("2025-05-28", 200, 20)]
    assert len(find_date_headers(words)) == 2
    assert find_date_rows(words) == []


# --- checking a value ----------------------------------------------------------------


def test_a_value_under_the_stated_date_passes():
    words, values = sheet()
    checked = check_date_column(words, [values[1]], "140", "2025-11-21")
    assert checked is not None and checked.flag_reason is None
    assert checked.words == [values[1]]


def test_a_value_under_another_date_is_flagged_with_both_dates():
    words, values = sheet()
    checked = check_date_column(words, [values[0]], "138", "2026-06-22")
    assert checked.flag_reason == "the value is printed under 2025-05-26, not 2026-06-22"


def test_the_same_value_also_printed_under_the_stated_date_moves_the_region_there():
    words, values = sheet(values_row=["140", "-", "140"])
    checked = check_date_column(words, [values[0]], "140", "2026-06-22")
    assert checked.flag_reason is None
    assert checked.words == [values[2]]


def test_two_columns_with_the_same_date_both_count():
    words, values = sheet(headers=(("21-Nov", "2025"), ("22-Jun", "2026"), ("22-Jun", "2026")))
    for value in values[1:]:
        assert check_date_column(words, [value], value.text, "2026-06-22").flag_reason is None
    assert check_date_column(words, [values[0]], "138", "2026-06-22").flag_reason


def test_a_date_no_column_carries_is_flagged():
    words, values = sheet()
    checked = check_date_column(words, [values[2]], "139", "2026-05-04")
    assert checked.flag_reason == "no date column on the page is headed 2026-05-04"


def test_a_column_whose_header_was_not_read_does_not_widen_its_neighbours():
    words, values = sheet(
        values_row=["138", "140", "139", "141"],
        headers=(("26-May", "2025"), ("21-Nov", "2025"), (None, None), ("22-Jun", "2026")),
    )
    checked = check_date_column(words, [values[2]], "139", "2025-11-21")
    assert checked.flag_reason == "the value is not under a readable date column; the reading states 2025-11-21"


def test_nothing_is_checked_outside_the_table_or_without_date_columns():
    words, _ = sheet()
    reference = next(word for word in words if word.text == "135-145")
    assert check_date_column(words, [reference], "135-145", "2026-06-22") is None
    label = next(word for word in words if word.text == "Sodium")
    assert check_date_column(words, [label], "Sodium", "2026-06-22") is None
    plain = [w("Ferritin", 10, 60), w("88", 80, 60)]
    assert check_date_column(plain, [plain[1]], "88", "2026-06-22") is None


def test_a_value_above_the_date_row_is_not_checked_against_it():
    words, _ = sheet()
    above = w("140", 165, 2)
    assert check_date_column([*words, above], [above], "140", "2026-06-22") is None


# --- the table as labelled rows -----------------------------------------------------


def test_each_value_is_labelled_with_the_date_of_its_column():
    words, _ = sheet(values_row=["", "", "139"])
    words = [x for x in words if x.text]
    assert table_rows(words) == ["Sodium | 2026-06-22: 139 | 135-145"]


def test_a_row_with_values_in_several_columns_keeps_them_in_order():
    words, _ = sheet()
    assert table_rows(words) == ["Sodium | 2025-05-26: 138 | 2025-11-21: 140 | 2026-06-22: 139 | 135-145"]


def test_a_value_between_two_columns_is_labelled_unknown():
    # Columns at 100, 160 and 340: each reaches half the narrowest gap, so 208 to 328 is no
    # column's.
    words = [w("26-May", 100, 20), w("2025", 104, 32), w("21-Nov", 160, 20), w("2025", 164, 32)]
    words += [w("22-Jun", 340, 20), w("2026", 344, 32), w("Sodium", 10, 60), w("7", 260, 60), w("139", 345, 60)]
    assert table_rows(words) == ["Sodium | ?: 7 | 2026-06-22: 139"]


def test_no_table_without_date_columns():
    assert table_rows([w("Sodium", 10, 60), w("139", 100, 60)]) == []
