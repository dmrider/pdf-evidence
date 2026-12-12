"""Finds a reading's quote on a page and scores the match.

Pure functions over lists of `Word`: no PDF, no OCR, no language model. `verify.py` turns a page
(text layer or cached OCR index) into words and calls `locate_on_page`.

How a quote is matched, in order. The first stage that matches decides:

1. exact_stream   the quote's words appear one after another in the page's own text order
2. exact_visual   the same, after re-ordering the words by position (row by row, left to
                  right). Catches layouts where a label and its value are separate pieces
                  of text that the file stores far apart.
3. proximity      the value's words and the label's words are both on the page but not
                  next to each other (a value above its label, a dial). The value occurrence
                  nearest the label, within MAX_LABEL_DISTANCE_PT, is taken. A value with no
                  label nearby is never taken.
4. fuzzy          the quote matches with a few wrong characters. The value's own words must
                  still match exactly, so a match can never change a number.

The value is never fuzzy-matched: if the model's value is not on the page as printed, the
reading is `not_found`, which is the point of checking it.

Confidence is a function of how the match was made, never a model's own guess. The numbers were
tuned on real reports; an application decides what confidence it reviews.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from statistics import median
from typing import Sequence

# Characters stripped from the ends of a word before comparing.
_EDGE_PUNCTUATION = ".,;:()[]{}%\"'‘’“”"
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))

# A value farther than this (PDF points, centre to centre) from its label is not "next to" it.
MAX_LABEL_DISTANCE_PT = 250.0
# The second-nearest value occurrence must be at least this many times farther than the nearest.
PROXIMITY_UNIQUE_FACTOR = 1.5
# Two spans are on the same row when their middles are within this many box heights. 0.75 holds
# only with padded word boxes (PyMuPDF's); with tight boxes a value printed a little lower than
# its label falls out of the row.
ROW_TOLERANCE = 1.0

FUZZY_MIN_RATIO = 0.85
FUZZY_MIN_RATIO_TEXT = 0.90

# Confidence by stage (see module docstring). OCR matches are multiplied by the mean OCR
# word confidence of the matched words.
CONF_EXACT_STREAM = 0.98
CONF_EXACT_VISUAL = 0.95
CONF_PROXIMITY = 0.85
CONF_AMBIGUOUS = 0.55
CONF_OTHER_PAGE_PENALTY = 0.10
FUZZY_CONF_FACTOR = 0.80
CONF_VISION_ONLY = 0.30
# Cap for a value printed under another date than the one its reading states (date_columns.py).
CONF_WRONG_DATE_COLUMN = 0.40


@dataclass(frozen=True)
class Word:
    """One word on a page, with its box in the coordinate space of its source."""

    text: str
    bbox: tuple[float, float, float, float]
    conf: float | None = None  # OCR word confidence 0..1; None for the text layer
    norm: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not self.norm:
            object.__setattr__(self, "norm", normalize(self.text))


@dataclass
class Located:
    """Outcome of looking for one reading's quote on one page."""

    status: str  # found | not_found | ambiguous
    stage: str | None = None  # exact_stream | exact_visual | proximity | fuzzy
    words: list[Word] = field(default_factory=list)  # the words to highlight (value, else the quote)
    candidates: int = 0
    ratio: float = 1.0
    flag_reason: str | None = None


def normalize(text: str) -> str:
    """Comparison form of a word: Unicode-folded, lower case, edge punctuation removed."""
    folded = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH).casefold()
    return folded.strip(_EDGE_PUNCTUATION).strip()


def tokenize(text: str) -> list[str]:
    return [token for token in (normalize(part) for part in text.split()) if token]


def _clean(words: Sequence[Word]) -> list[Word]:
    return [w for w in words if w.norm]


def visual_order(words: Sequence[Word]) -> list[Word]:
    """Words sorted into rows (top to bottom) and left to right inside a row."""
    words = _clean(words)
    if not words:
        return []
    heights = [w.bbox[3] - w.bbox[1] for w in words if w.bbox[3] > w.bbox[1]]
    tolerance = 0.5 * median(heights) if heights else 1.0
    ordered = sorted(words, key=lambda w: ((w.bbox[1] + w.bbox[3]) / 2, w.bbox[0]))
    rows: list[list[Word]] = []
    row_y = None
    for word in ordered:
        y = (word.bbox[1] + word.bbox[3]) / 2
        if row_y is None or y - row_y > tolerance:
            rows.append([word])
            row_y = y
        else:
            rows[-1].append(word)
    return [w for row in rows for w in sorted(row, key=lambda w: w.bbox[0])]


def union_bbox(words: Sequence[Word]) -> tuple[float, float, float, float]:
    return (
        min(w.bbox[0] for w in words),
        min(w.bbox[1] for w in words),
        max(w.bbox[2] for w in words),
        max(w.bbox[3] for w in words),
    )


def _find_all(sequence: Sequence[Word], tokens: Sequence[str]) -> list[int]:
    """Start indexes where `tokens` appear contiguously in `sequence`."""
    n = len(tokens)
    if n == 0 or n > len(sequence):
        return []
    first = tokens[0]
    hits = []
    for i in range(len(sequence) - n + 1):
        if sequence[i].norm == first and all(sequence[i + j].norm == tokens[j] for j in range(1, n)):
            hits.append(i)
    return hits


def _find_subsequence(tokens: Sequence[str], inner: Sequence[str]) -> int | None:
    n = len(inner)
    if n == 0:
        return None
    for i in range(len(tokens) - n + 1):
        if list(tokens[i : i + n]) == list(inner):
            return i
    return None


def _highlight(span: Sequence[Word], value_tokens: Sequence[str]) -> list[Word]:
    """The value's words inside a matched span, or the whole span when the value is not in it."""
    start = _find_subsequence([w.norm for w in span], value_tokens)
    if start is None:
        return list(span)
    return list(span[start : start + len(value_tokens)])


def _center(words: Sequence[Word]) -> tuple[float, float]:
    x0, y0, x1, y1 = union_bbox(words)
    return (x0 + x1) / 2, (y0 + y1) / 2


def _distance(a: Sequence[Word], b: Sequence[Word]) -> float:
    ax, ay = _center(a)
    bx, by = _center(b)
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _coherent(span: Sequence[Word]) -> bool:
    """True when each word of a matched span is on the same row as the one before it, or near it.

    The file's own text order can put a value right after a label that is drawn somewhere
    else on the page. Words in a table row may be far apart sideways, so the same row always
    passes; a jump to another row has to stay within MAX_LABEL_DISTANCE_PT.
    """
    for a, b in zip(span, span[1:]):
        height = max(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
        same_row = abs(_center([a])[1] - _center([b])[1]) <= 0.75 * height
        if not same_row and _distance([a], [b]) > MAX_LABEL_DISTANCE_PT:
            return False
    return True


def _row_aware_distance(a: Sequence[Word], b: Sequence[Word]) -> float:
    """Distance between two spans, counting words on the same row as much nearer.

    In a table the label is at the left and the value at the right edge of the same row, often
    with a status badge between them. Sideways distance along a row counts a quarter as much as
    distance across rows, so the row-mate beats a closer value on another row.
    """
    ax0, ay0, ax1, ay1 = union_bbox(a)
    bx0, by0, bx1, by1 = union_bbox(b)
    height = max(ay1 - ay0, by1 - by0)
    if abs((ay0 + ay1) / 2 - (by0 + by1) / 2) <= ROW_TOLERANCE * height:
        gap = max(0.0, max(ax0, bx0) - min(ax1, bx1))
        return gap * 0.25
    return _distance(a, b)


def _exact(
    sequence: Sequence[Word], quote_tokens: list[str], value_tokens: list[str], stage: str, check_layout: bool
) -> Located | None:
    hits = _find_all(sequence, quote_tokens)
    if check_layout:
        hits = [i for i in hits if _coherent(sequence[i : i + len(quote_tokens)])]
    if not hits:
        return None
    span = sequence[hits[0] : hits[0] + len(quote_tokens)]
    if len(hits) > 1:
        return Located(
            "ambiguous",
            stage,
            _highlight(span, value_tokens),
            candidates=len(hits),
            flag_reason=f"the quote appears {len(hits)} times on the page; the first was used",
        )
    return Located("found", stage, _highlight(span, value_tokens), candidates=1)


def _proximity(
    stream: Sequence[Word], visual: Sequence[Word], quote_tokens: list[str], value_tokens: list[str]
) -> Located | None:
    """Value and label are both on the page but not adjacent."""
    if not value_tokens:
        return None
    inner = _find_subsequence(quote_tokens, value_tokens)
    label_tokens = (
        quote_tokens[:inner] + quote_tokens[inner + len(value_tokens) :] if inner is not None else list(quote_tokens)
    )
    if not label_tokens:
        return None

    for sequence in (visual, stream):
        label_hits = _find_all(sequence, label_tokens)
        if not label_hits:
            # Fall back to the longest single word of the label (at least 3 letters, not a number).
            word = max((t for t in label_tokens if len(t) >= 3 and not t.replace(".", "").isdigit()), key=len, default=None)
            label_hits = _find_all(sequence, [word]) if word else []
            label_len = 1
        else:
            label_len = len(label_tokens)
        value_hits = _find_all(sequence, value_tokens)
        if not label_hits or not value_hits:
            continue

        scored = []
        for v in value_hits:
            value_words = sequence[v : v + len(value_tokens)]
            nearest = min(_row_aware_distance(value_words, sequence[l : l + label_len]) for l in label_hits)
            scored.append((nearest, v))
        scored.sort()
        best_distance, best = scored[0]
        if best_distance > MAX_LABEL_DISTANCE_PT:
            continue
        words = list(sequence[best : best + len(value_tokens)])
        if len(scored) > 1 and scored[1][0] < best_distance * PROXIMITY_UNIQUE_FACTOR:
            return Located(
                "ambiguous",
                "proximity",
                words,
                candidates=len(scored),
                flag_reason="the value appears more than once near its label; the nearest was used",
            )
        return Located("found", "proximity", words, candidates=len(scored))
    return None


def _fuzzy(
    sequences: Sequence[Sequence[Word]], quote_tokens: list[str], value_tokens: list[str], is_text: bool
) -> Located | None:
    minimum = FUZZY_MIN_RATIO_TEXT if is_text else FUZZY_MIN_RATIO
    quote_joined = " ".join(quote_tokens)
    n = len(quote_tokens)
    best: tuple[float, Sequence[Word]] | None = None

    for sequence in sequences:
        for length in {max(1, n - 1), n, n + 1}:
            for i in range(len(sequence) - length + 1):
                window = sequence[i : i + length]
                tokens = [w.norm for w in window]
                if not is_text and value_tokens and _find_subsequence(tokens, value_tokens) is None:
                    continue  # the value itself must match exactly
                joined = " ".join(tokens)
                matcher = SequenceMatcher(None, quote_joined, joined, autojunk=False)
                if matcher.real_quick_ratio() < minimum or matcher.quick_ratio() < minimum:
                    continue
                ratio = matcher.ratio()
                if ratio >= minimum and (best is None or ratio > best[0]):
                    best = (ratio, window)
    if best is None:
        return None
    ratio, window = best
    return Located("found", "fuzzy", _highlight(window, value_tokens), candidates=1, ratio=ratio)


def locate_on_page(words: Sequence[Word], quote: str, value: str, kind: str = "number") -> Located:
    """Find `quote` (which should contain `value`) among the words of one page."""
    stream = _clean(words)
    quote_tokens = tokenize(quote)
    value_tokens = tokenize(value)
    if not stream or not quote_tokens:
        return Located("not_found", flag_reason="the page has no text to match against")

    is_text = kind == "text"
    # A free-text value is the passage itself; a long one is not matched word by word as a "value".
    guard = [] if is_text else value_tokens

    visual = visual_order(stream)
    for sequence, stage in ((stream, "exact_stream"), (visual, "exact_visual")):
        located = _exact(sequence, quote_tokens, guard, stage, check_layout=not is_text)
        if located is not None:
            return located

    if not is_text:
        located = _proximity(stream, visual, quote_tokens, value_tokens)
        if located is not None:
            return located

    located = _fuzzy((stream, visual), quote_tokens, guard, is_text)
    if located is not None:
        return located

    return Located("not_found", flag_reason="the quote was not found on the page")


def confidence_for(located: Located, source: str, other_page: bool = False) -> float:
    """Confidence 0..1 for a located reading. `source` is text_layer or ocr."""
    if located.status == "not_found":
        return 0.0
    if located.status == "ambiguous":
        base = CONF_AMBIGUOUS
    elif located.stage == "exact_stream":
        base = CONF_EXACT_STREAM
    elif located.stage == "exact_visual":
        base = CONF_EXACT_VISUAL
    elif located.stage == "proximity":
        base = CONF_PROXIMITY
    else:  # fuzzy
        base = round(FUZZY_CONF_FACTOR * located.ratio, 4)

    if source == "ocr":
        confs = [w.conf for w in located.words if w.conf is not None]
        base *= sum(confs) / len(confs) if confs else 0.0
    if other_page:
        base -= CONF_OTHER_PAGE_PENALTY
    return round(max(0.0, min(1.0, base)), 4)
