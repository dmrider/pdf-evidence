"""Score extraction runs against answer keys.

Compares the readings a run produced (see `pdf_evidence.readings`) with an answer key and
reports, per document type: values correct, values wrong and flagged, values wrong and NOT
flagged (the one that matters), values missing, values invented, units and pages right,
regions located, and wall-clock time. An accuracy bar in a policy says whether a run is
good enough.

Two ways to match a reading to an answer-key entry:

* ``key``   the reading carries the entry's `field_key`.
* ``value`` the reading is anywhere in the result with an equal value (for a run that
            names its fields freely). This is an upper bound: a value can match by
            accident, and "wrong" cannot be judged, so the wrong-value counts are None.

With ``auto``, a result picks its own with `"match": "key" | "value"` (default ``key``), or
the caller passes `mode_of`.

An answer key holds every value printed on its document. With a field list, its settings
(`pdf_evidence.field_settings`: which dates, which table rows, how finely text is split)
first remove the entries the run was not asked to read, so changing a setting never needs
a new answer key.

Answer key (one JSON file per document)::

    {"type_number": 3, "type_slug": "meter_sheet", "status": "draft",
     "fields": [{"field_key": "pressure", "kind": "number", "value": "4.2", "unit": "bar",
                 "page": 0, "collected_date": "2026-01-05"}],
     "expected_absent": ["overall_grade"]}

Result (same file name)::

    {"match": "key", "run_status": "completed", "wall_clock_s": 41.0, "flagged_keys": [],
     "readings": [{"field_key": "pressure", "value": "4.2", "unit": "bar", "page": 0,
                   "status": "found", "confidence": 0.93, "region": {...}}]}

Policy (optional)::

    {"review_confidence_threshold": 0.7,
     "accuracy_bar": {"default": {"max_wrong_unflagged": 0, "min_correct_pct": 90,
                                  "min_regions_pct": 90},
                      "by_document_type": {"invoice": {"wrong_unflagged_kinds": ["number"]}}},
     "validated": {"invoice": {}}}

CLI:  python -m pdf_evidence.scoring --keys DIR --results DIR [--field-lists DIR] [--policy FILE] [--mode auto|key|value] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pdf_evidence.field_settings import apply_settings, resolve
from pdf_evidence.readings import DEFAULT_REVIEW_CONFIDENCE_THRESHOLD

# Free text counts as correct when this share of tokens agree (token F1).
TEXT_MATCH_F1 = 0.8

MODES: tuple[str, ...] = ("auto", "key", "value")

_NOT_FLAGGED_STATUSES = {"found"}
_DATE_FORMATS = ("%Y-%m-%d", "%m.%d.%Y", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%Y/%m/%d")
_THOUSANDS = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")


# --- Value comparison ----------------------------------------------------------


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip()).casefold()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def _parse_number(text: str) -> tuple[str, float] | None:
    """Split a printed number into (prefix, value): '<0.5' -> ('<', 0.5)."""
    cleaned = text.strip().replace("−", "-").replace(" ", "")
    prefix = ""
    while cleaned and cleaned[0] in "<>=≤≥~":
        prefix += cleaned[0]
        cleaned = cleaned[1:]
    cleaned = cleaned.rstrip("%")
    if _THOUSANDS.match(cleaned):
        cleaned = cleaned.replace(",", "")
    try:
        return prefix, float(cleaned)
    except ValueError:
        return None


def _parse_date(text: str) -> str | None:
    value = text.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _yes_no(text: str) -> str:
    return "yes" if _squash(text) in {"yes", "y", "true", "1", "checked", "x"} else _squash(text)


def _token_f1(a: str, b: str) -> float:
    left, right = _tokens(a), _tokens(b)
    if not left or not right:
        return 1.0 if not left and not right else 0.0
    common = 0
    pool = list(right)
    for token in left:
        if token in pool:
            pool.remove(token)
            common += 1
    if common == 0:
        return 0.0
    precision, recall = common / len(left), common / len(right)
    return 2 * precision * recall / (precision + recall)


def to_choice(text: str, choices: list[str]) -> str | None:
    """The choice a printed answer names, or None when it names none or several.

    A choice field's value is its answer part, but an answer key can hold the whole printed
    sentence ("Your pace is slow.") or the page's short form ("S"). So the answer is the choice itself, the one choice whose words the text
    contains, or the one choice a single letter abbreviates."""
    squashed = _squash(text)
    for choice in choices:
        if _squash(choice) == squashed:
            return choice
    words = " " + " ".join(_tokens(text)) + " "
    named = [c for c in choices if _tokens(c) and f" {' '.join(_tokens(c))} " in words]
    if len(named) == 1:
        return named[0]
    if len(squashed) == 1 and squashed.isalpha():
        initial = [c for c in choices if _squash(c).startswith(squashed)]
        if len(initial) == 1:
            return initial[0]
    return None


def values_match(kind: str, expected: str, actual: str, choices: list[str] | None = None) -> bool:
    """True when `actual` is the value `expected`, tolerant of formatting only. For a choice
    with the list's `choices`, both sides are compared as the choice they name."""
    if expected is None or actual is None:
        return False
    if kind == "choice" and choices:
        left_choice, right_choice = to_choice(str(expected), choices), to_choice(str(actual), choices)
        if left_choice is not None and right_choice is not None:
            return left_choice == right_choice
    if kind == "number":
        left, right = _parse_number(str(expected)), _parse_number(str(actual))
        if left is not None and right is not None:
            return left[0] == right[0] and abs(left[1] - right[1]) < 1e-9
        return _squash(str(expected)) == _squash(str(actual))
    if kind == "date":
        left_date, right_date = _parse_date(str(expected)), _parse_date(str(actual))
        if left_date and right_date:
            return left_date == right_date
        return _squash(str(expected)) == _squash(str(actual))
    if kind == "flag":
        return _yes_no(str(expected)) == _yes_no(str(actual))
    if kind == "text":
        return _token_f1(str(expected), str(actual)) >= TEXT_MATCH_F1
    if kind == "choice" and not _tokens(str(expected)):
        # A mark such as "§ *": the spacing between symbols is not part of it.
        return re.sub(r"\s+", "", str(expected)) == re.sub(r"\s+", "", str(actual))
    return _squash(str(expected)) == _squash(str(actual))  # choice and anything else


def units_match(expected: str | None, actual: str | None) -> bool:
    def norm(unit: str | None) -> str:
        if not unit:
            return ""
        return _squash(unit).replace("µ", "u").replace("μ", "u").replace(" ", "")

    return norm(expected) == norm(actual)


def choices_for(field_key: str, field_list: dict[str, Any]) -> list[str] | None:
    """The `choices` the field list gives a key: its field's, or its pattern attribute's."""
    items = resolve(field_key, field_list)
    if not items:
        return None
    item = items[0]
    if "field_key" in item:
        return item.get("choices")
    attrs = item.get("attrs") or []
    for attr in attrs:
        suffix = attr.get("suffix")
        if (suffix and field_key.endswith(f"__{suffix}")) or (not suffix and len(attrs) == 1):
            return attr.get("choices")
    return None


def with_choices(answer_key: dict[str, Any], field_list: dict[str, Any]) -> dict[str, Any]:
    """The answer key with each choice entry carrying its list's `choices`, for values_match."""
    fields = []
    for entry in answer_key.get("fields") or []:
        choices = choices_for(entry["field_key"], field_list) if entry.get("kind") == "choice" else None
        fields.append({**entry, "choices": choices} if choices else entry)
    return {**answer_key, "fields": fields}


# --- Matching and scoring ------------------------------------------------------


def is_flagged(
    reading: dict[str, Any], flagged_keys: set[str], review_threshold: float = DEFAULT_REVIEW_CONFIDENCE_THRESHOLD
) -> bool:
    """A reading the reviewer would be told to look at."""
    status = reading.get("status")
    if status is not None and status not in _NOT_FLAGGED_STATUSES:
        return True
    confidence = reading.get("confidence")
    if confidence is not None and confidence < review_threshold:
        return True
    return reading.get("field_key") in flagged_keys


def _pick_reading(
    entry: dict[str, Any], by_key: dict[str, list[dict[str, Any]]], used: set[int]
) -> dict[str, Any] | None:
    candidates = [r for r in by_key.get(entry["field_key"], []) if id(r) not in used]
    if not candidates:
        return None
    wanted = entry.get("collected_date")
    if wanted:
        for reading in candidates:
            if reading.get("collected_date") == wanted:
                return reading
    undated = [r for r in candidates if not r.get("collected_date")]
    return (undated or candidates)[0]


def score_document(
    answer_key: dict[str, Any],
    result: dict[str, Any],
    mode: str = "auto",
    review_threshold: float = DEFAULT_REVIEW_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Score one run against one answer key. `mode` is auto, key or value; auto takes the
    result's `match` (default key)."""
    readings: list[dict[str, Any]] = list(result.get("readings") or [])
    entries: list[dict[str, Any]] = list(answer_key.get("fields") or [])
    absent = set(answer_key.get("expected_absent") or [])
    flagged_keys = set(result.get("flagged_keys") or [])

    if mode == "auto":
        mode = result.get("match") or "key"
    if mode not in ("key", "value"):
        raise ValueError(f"unknown match mode {mode!r}")

    counts = {"correct": 0, "wrong_flagged": 0, "wrong_unflagged": 0, "missing": 0}
    unflagged_by_kind: dict[str, int] = {}
    unit_correct = page_correct = located = matched = 0
    details: list[dict[str, Any]] = []

    if mode == "key":
        by_key: dict[str, list[dict[str, Any]]] = {}
        for reading in readings:
            by_key.setdefault(reading.get("field_key", ""), []).append(reading)
        used: set[int] = set()
        for entry in entries:
            reading = _pick_reading(entry, by_key, used)
            if reading is None:
                counts["missing"] += 1
                details.append({"field_key": entry["field_key"], "outcome": "missing"})
                continue
            used.add(id(reading))
            matched += 1
            ok = values_match(entry.get("kind", "choice"), entry.get("value"), reading.get("value"), entry.get("choices"))
            if ok:
                counts["correct"] += 1
                outcome = "correct"
            elif is_flagged(reading, flagged_keys, review_threshold):
                counts["wrong_flagged"] += 1
                outcome = "wrong_flagged"
            else:
                counts["wrong_unflagged"] += 1
                kind = entry.get("kind", "choice")
                unflagged_by_kind[kind] = unflagged_by_kind.get(kind, 0) + 1
                outcome = "wrong_unflagged"
            if units_match(entry.get("unit"), reading.get("unit")):
                unit_correct += 1
            if reading.get("page") == entry.get("page"):
                page_correct += 1
            if reading.get("status") == "found" and reading.get("region"):
                located += 1
            details.append({"field_key": entry["field_key"], "outcome": outcome})
        invented = sum(1 for r in readings if r.get("field_key") in absent)
        extra = sum(1 for r in readings if id(r) not in used and r.get("field_key") not in absent)
        wrong_known = True
    else:
        pool = list(readings)
        for entry in entries:
            kind = entry.get("kind", "choice")
            hit = next((r for r in pool if values_match(kind, entry.get("value"), r.get("value"))), None)
            if hit is None:
                counts["missing"] += 1
                details.append({"field_key": entry["field_key"], "outcome": "missing"})
            else:
                pool.remove(hit)
                counts["correct"] += 1
                matched += 1
                details.append({"field_key": entry["field_key"], "outcome": "found_by_value"})
        invented = None  # the free key names cannot be compared with expected_absent
        extra = len(pool)
        wrong_known = False

    total = len(entries)
    return {
        "type_number": answer_key.get("type_number"),
        "type_slug": answer_key.get("type_slug"),
        "mode": mode,
        "key_status": answer_key.get("status"),
        "expected": total,
        "correct": counts["correct"],
        "wrong_flagged": counts["wrong_flagged"] if wrong_known else None,
        "wrong_unflagged": counts["wrong_unflagged"] if wrong_known else None,
        "wrong_unflagged_by_kind": unflagged_by_kind if wrong_known else None,
        "missing": counts["missing"],
        "invented": invented,
        "extra": extra,
        "unit_correct": unit_correct if wrong_known else None,
        "page_correct": page_correct if wrong_known else None,
        "regions_located": located if wrong_known else None,
        "matched": matched,
        "settings": answer_key.get("settings"),
        "run_status": result.get("run_status"),
        "wall_clock_s": result.get("wall_clock_s"),
        "details": details,
    }


# --- The accuracy bar --------------------------------------------------------


def load_policy(path: Path | None) -> dict[str, Any] | None:
    """A policy file, or None when there is none at `path`."""
    if not path or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def bar_for(policy: dict[str, Any], document_type: str | None) -> dict[str, Any]:
    """The accuracy bar for a document type: its override on top of the default."""
    bar = policy.get("accuracy_bar") or {}
    return {**(bar.get("default") or {}), **((bar.get("by_document_type") or {}).get(document_type or "", {}))}


def check_bar(score: dict[str, Any], bar: dict[str, Any]) -> tuple[bool | None, list[str]]:
    """Whether a scored run meets the bar, and what it missed. None when it cannot be told
    (a run matched by value has no wrong or located counts)."""
    if score["mode"] != "key":
        return None, ["matched by value: the bar needs field keys"]
    if score["run_status"] != "completed":
        return False, [f"the run did not complete ({score['run_status']})"]
    expected = score["expected"] or 0
    allowed = bar.get("max_wrong_unflagged", 0)
    # The bar can count silent errors on some value kinds only (say, numbers).
    kinds = bar.get("wrong_unflagged_kinds")
    by_kind = score.get("wrong_unflagged_by_kind") or {}
    silent = sum(by_kind.get(kind, 0) for kind in kinds) if kinds else score["wrong_unflagged"]
    misses = []
    if silent > allowed:
        among = f" among {', '.join(kinds)} values" if kinds else ""
        misses.append(f"{silent} wrong with no flag{among} (at most {allowed})")
    correct_pct = 100.0 * score["correct"] / expected if expected else 0.0
    if correct_pct < bar.get("min_correct_pct", 0):
        misses.append(f"{correct_pct:.0f}% correct (at least {bar['min_correct_pct']}%)")
    regions_pct = 100.0 * score["regions_located"] / expected if expected else 0.0
    if regions_pct < bar.get("min_regions_pct", 0):
        misses.append(f"{regions_pct:.0f}% with a region (at least {bar['min_regions_pct']}%)")
    return not misses, misses


# --- Reporting -----------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.0f}"
    return str(value)


def format_report(scores: list[dict[str, Any]]) -> str:
    header = ["type", "mode", "expected", "correct", "wrong+flag", "WRONG unflagged", "missing", "invented", "regions", "run", "seconds", "bar"]
    rows = [header]
    for s in sorted(scores, key=lambda item: item.get("type_number") or 0):
        rows.append(
            [
                f"{s['type_number']} {s['type_slug']}",
                s["mode"],
                _cell(s["expected"]),
                _cell(s["correct"]),
                _cell(s["wrong_flagged"]),
                _cell(s["wrong_unflagged"]),
                _cell(s["missing"]),
                _cell(s["invented"]),
                _cell(s["regions_located"]),
                _cell(s["run_status"]),
                _cell(s["wall_clock_s"]),
                {True: "meets", False: "MISSES", None: "n/a"}[s.get("meets_bar")],
            ]
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    missed = [s for s in sorted(scores, key=lambda item: item.get("type_number") or 0) if s.get("bar_misses")]
    if missed:
        lines.append("")
        lines.append("Accuracy bar:")
        for s in missed:
            lines.append(f"  {s['type_number']} {s['type_slug']}: {'; '.join(s['bar_misses'])}")
    return "\n".join(lines)


def default_document_type(field_list: dict[str, Any] | None) -> str | None:
    """The document type a field list names (`document_type`), for the policy's bar."""
    return (field_list or {}).get("document_type")


def score_folders(
    keys_dir: Path,
    results_dir: Path,
    mode: str = "auto",
    field_lists_dir: Path | None = None,
    policy: dict[str, Any] | None = None,
    *,
    review_threshold: float | None = None,
    document_type_of: Callable[[dict[str, Any] | None], str | None] = default_document_type,
    mode_of: Callable[[dict[str, Any]], str] | None = None,
) -> list[dict[str, Any]]:
    """Score every result that has an answer key (same file name).

    With `field_lists_dir`, each key is first narrowed to what its field list's settings ask
    to read (a missing list leaves it whole). With `policy`, readings are flagged at its
    review threshold and each run is checked against its document type's accuracy bar.
    `review_threshold` is used when the policy has none. `document_type_of` reads the type
    from a field list; `mode_of` picks a result's match mode when `mode` is auto."""
    fallback = DEFAULT_REVIEW_CONFIDENCE_THRESHOLD if review_threshold is None else review_threshold
    threshold = float((policy or {}).get("review_confidence_threshold", fallback))
    scores: list[dict[str, Any]] = []
    for key_path in sorted(keys_dir.glob("*.json")):
        result_path = results_dir / key_path.name
        if not result_path.is_file():
            continue
        answer_key = json.loads(key_path.read_text(encoding="utf-8"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        list_path = field_lists_dir / key_path.name if field_lists_dir else None
        field_list = json.loads(list_path.read_text(encoding="utf-8")) if list_path and list_path.is_file() else None
        if field_list:
            answer_key = apply_settings(answer_key, field_list)
            answer_key = with_choices(answer_key, field_list)
        run_mode = mode_of(result) if mode == "auto" and mode_of else mode
        score = score_document(answer_key, result, run_mode, threshold)
        document_type = document_type_of(field_list)
        score["document_type"] = document_type
        if policy:
            score["bar"] = bar_for(policy, document_type)
            score["meets_bar"], score["bar_misses"] = check_bar(score, score["bar"])
            score["validated"] = document_type in (policy.get("validated") or {})
        scores.append(score)
    return scores


def main(
    argv: list[str] | None = None,
    *,
    field_lists: Path | None = None,
    policy: Path | None = None,
    read_policy: Callable[[Path | None], dict[str, Any] | None] = load_policy,
    scorer: Callable[..., list[dict[str, Any]]] | None = None,
    prog: str | None = None,
    **score_options: Any,
) -> int:
    """The command line. An application can wrap it with its own defaults: `field_lists`
    and `policy` are the default folder and file, `read_policy` loads (and may convert) the
    policy, `scorer` replaces `score_folders` (same arguments), and `score_options` go to
    the scorer."""
    parser = argparse.ArgumentParser(prog=prog, description="Score extraction runs against answer keys.")
    parser.add_argument("--keys", required=True, type=Path, help="folder of answer-key JSON files")
    parser.add_argument("--results", required=True, type=Path, help="folder of result JSON files, same file names")
    parser.add_argument(
        "--field-lists",
        type=Path,
        default=field_lists,
        help="folder of field-list JSON files whose settings narrow each answer key, same file names",
    )
    parser.add_argument("--policy", type=Path, default=policy, help="policy JSON: review threshold and accuracy bar")
    parser.add_argument("--mode", choices=list(MODES), default="auto")
    parser.add_argument("--json", type=Path, help="also write the scores here")
    args = parser.parse_args(argv)

    scores = (scorer or score_folders)(
        args.keys, args.results, args.mode, args.field_lists, read_policy(args.policy), **score_options
    )
    if not scores:
        print("No result file matched an answer key.")
        return 1
    print(format_report(scores))
    if args.json:
        args.json.write_text(json.dumps(scores, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
