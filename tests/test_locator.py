"""Locator tests: pure matching of a quote against words. Synthetic words only (P2-Q4)."""

import pytest

from pdf_evidence import locator
from pdf_evidence.locator import Word, confidence_for, locate_on_page


def w(text, x, y, width=40, height=10, conf=None):
    return Word(text, (x, y, x + width, y + height), conf=conf)


def row(texts, y, x=10, step=50, conf=None):
    return [w(t, x + i * step, y, conf=conf) for i, t in enumerate(texts)]


def highlighted(located):
    return [word.text for word in located.words]


# --- exact -----------------------------------------------------------------------


def test_exact_match_in_text_order_highlights_the_value():
    words = row(["Ferritin", "88", "ug/L"], 100)
    found = locate_on_page(words, "Ferritin 88 ug/L", "88")
    assert (found.status, found.stage) == ("found", "exact_stream")
    assert highlighted(found) == ["88"]


def test_match_ignores_case_and_edge_punctuation():
    words = row(["Ferritin:", "88,", "UG/L"], 100)
    assert locate_on_page(words, "ferritin 88 ug/l", "88").status == "found"


def test_visual_order_pairs_a_label_with_a_value_stored_far_apart():
    # The file stores the value first, then unrelated text, then the label.
    words = [w("71.0", 200, 100), w("Unrelated", 10, 400), w("Blood", 10, 100)]
    found = locate_on_page(words, "Blood 71.0", "71.0")
    assert (found.status, found.stage) == ("found", "exact_visual")
    assert highlighted(found) == ["71.0"]


def test_a_quote_that_appears_twice_is_ambiguous():
    words = row(["Total", "5"], 100) + row(["Total", "5"], 300)
    found = locate_on_page(words, "Total 5", "5")
    assert found.status == "ambiguous"
    assert found.candidates == 2
    assert "2 times" in found.flag_reason


# --- proximity -------------------------------------------------------------------


def test_the_value_nearest_the_label_is_taken_when_they_are_not_adjacent():
    # The value sits above its label (a dial); the same number is also printed far away. The
    # file stores the far one right after the label, which must not win just by text order.
    words = [w("74.0", 60, 260), w("Heart", 50, 300), w("74.0", 400, 20), w("Other", 400, 60)]
    found = locate_on_page(words, "Heart 74.0", "74.0")
    assert (found.status, found.stage) == ("found", "proximity")
    assert found.words[0].bbox[1] == 260


def test_a_label_and_value_far_apart_on_the_same_row_still_match_exactly():
    words = [w("Ferritin", 10, 100), w("88", 500, 100)]
    found = locate_on_page(words, "Ferritin 88", "88")
    assert (found.status, found.stage) == ("found", "exact_stream")


def test_a_value_at_the_far_end_of_the_same_table_row_is_found_past_a_status_badge():
    # "Basophils ... Normal ... 74.7%": the label at the left, the value at the right edge.
    words = [w("Basophils", 50, 321), w("Normal", 363, 322), w("74.7%", 757, 320), w("Other", 50, 367), w("12.0%", 757, 366)]
    found = locate_on_page(words, "Basophils 74.7", "74.7")
    assert (found.status, found.stage) == ("found", "proximity")
    assert highlighted(found) == ["74.7%"]


def test_a_value_set_lower_than_its_label_on_the_same_row_counts_as_its_row_mate():
    # A big label and a smaller value printed a little lower at the right edge, with tight boxes
    # (as pdfium gives them): middles 7 pt apart, boxes 8.4 pt tall. The same number on the next
    # row down is nearer in a straight line and must not win.
    words = [
        Word("Valine", (59, 41.6, 89.5, 50.0)),
        Word("96%", (551, 49.7, 568, 56.2)),
        Word("Leucine", (59, 70.0, 95.0, 78.4)),
        Word("96%", (300, 76.0, 317, 82.5)),
    ]
    found = locate_on_page(words, "Valine 96%", "96")
    assert (found.status, found.stage) == ("found", "proximity")
    assert found.words[0].bbox[0] == 551


def test_a_percent_sign_on_the_page_does_not_change_the_value():
    words = row(["Basophils", "74.7%"], 100)
    assert locate_on_page(words, "Basophils 74.7", "74.7").status == "found"
    assert locate_on_page(words, "Basophils 74.8", "74.8").status == "not_found"


def test_two_equally_near_values_are_ambiguous():
    # Two copies of the value, the same distance from the label, one on each side above it.
    words = [w("74.0", 100, 150), w("74.0", 300, 150), w("Heart", 200, 200)]
    found = locate_on_page(words, "Heart 74.0", "74.0")
    assert (found.status, found.stage, found.candidates) == ("ambiguous", "proximity", 2)


def test_a_value_far_from_its_label_is_not_taken():
    words = [w("Heart", 10, 10), w("Filler", 10, 40), w("74.0", 10, 900)]
    found = locate_on_page(words, "Heart 74.0", "74.0")
    assert found.status == "not_found"


# --- the value is never changed ---------------------------------------------------


def test_a_changed_digit_is_not_found_even_though_the_quote_is_almost_the_same():
    words = row(["Ferritin", "80", "ug/L"], 100)
    found = locate_on_page(words, "Ferritin 88 ug/L", "88")
    assert found.status == "not_found"


def test_fuzzy_match_tolerates_a_misread_label_but_keeps_the_value():
    words = row(["Hemoglobln", "88", "g/L"], 100)
    found = locate_on_page(words, "Hemoglobin 88 g/L", "88")
    assert (found.status, found.stage) == ("found", "fuzzy")
    assert 0.85 <= found.ratio < 1.0
    assert highlighted(found) == ["88"]


def test_a_misread_label_beside_the_exact_value_is_found_by_proximity():
    words = row(["Ferritin", "leve1", "88", "ug/L"], 100)
    found = locate_on_page(words, "Ferritin level 88 ug/L", "88")
    assert found.status == "found"
    assert found.stage in ("proximity", "fuzzy")


def test_no_text_on_the_page_is_not_found():
    found = locate_on_page([], "Ferritin 88", "88")
    assert found.status == "not_found"
    assert "no text" in found.flag_reason


# --- free text ---------------------------------------------------------------------


def test_free_text_is_matched_as_a_passage_and_highlights_all_of_it():
    passage = "Tenant reports damp walls and poor heating over the last three months"
    words = row(passage.split(), 100, step=45)
    found = locate_on_page(words, passage, passage, kind="text")
    assert found.status == "found"
    assert len(found.words) == len(passage.split())


def test_free_text_with_one_wrong_word_still_matches_fuzzily():
    passage = "Tenant reports damp walls and poor heating over the last three months"
    page = passage.replace("heating", "heatinq")
    words = row(page.split(), 100, step=45)
    found = locate_on_page(words, passage, passage, kind="text")
    assert (found.status, found.stage) == ("found", "fuzzy")


# --- ordering and confidence ---------------------------------------------------------


def test_visual_order_groups_words_into_rows():
    words = [w("b", 100, 102), w("a", 10, 100), w("d", 100, 200), w("c", 10, 198)]
    assert [word.text for word in locator.visual_order(words)] == ["a", "b", "c", "d"]


def test_confidence_follows_how_the_match_was_made():
    exact = locator.Located("found", "exact_stream", [w("1", 0, 0)])
    visual = locator.Located("found", "exact_visual", [w("1", 0, 0)])
    near = locator.Located("found", "proximity", [w("1", 0, 0)])
    fuzzy = locator.Located("found", "fuzzy", [w("1", 0, 0)], ratio=0.9)
    ambiguous = locator.Located("ambiguous", "exact_stream", [w("1", 0, 0)])
    missing = locator.Located("not_found")
    values = [confidence_for(x, "text_layer") for x in (exact, visual, near, fuzzy, ambiguous, missing)]
    assert values == [0.98, 0.95, 0.85, 0.72, 0.55, 0.0]
    assert values[:3] == sorted(values[:3], reverse=True)


def test_ocr_confidence_is_scaled_by_the_word_confidence():
    located = locator.Located("found", "exact_stream", [w("88", 0, 0, conf=0.9), w("ug/L", 50, 0, conf=0.7)])
    assert confidence_for(located, "ocr") == pytest.approx(0.98 * 0.8, abs=1e-4)


def test_found_on_another_page_costs_ten_points():
    located = locator.Located("found", "exact_stream", [w("1", 0, 0)])
    assert confidence_for(located, "text_layer", other_page=True) == pytest.approx(0.88)
