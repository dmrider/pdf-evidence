"""Scorer tests. Made-up answer keys and results only."""

import json

import pytest

from pdf_evidence import scoring


def _entry(key, value, kind="number", unit=None, page=0, date=None):
    return {"field_key": key, "kind": kind, "value": value, "unit": unit, "collected_date": date, "page": page}


def _reading(key, value, kind="number", unit=None, page=0, date=None, **extra):
    base = {"field_key": key, "kind": kind, "value": value, "unit": unit, "collected_date": date, "page": page}
    base.update(extra)
    return base


def _key(entries, absent=()):
    return {"type_number": 9, "type_slug": "synthetic", "status": "draft", "fields": entries, "expected_absent": list(absent)}


def _result(rs, **extra):
    return {"match": "key", "run_status": "completed", "wall_clock_s": 12.0, "readings": rs, **extra}


# --- value comparison ----------------------------------------------------------


@pytest.mark.parametrize(
    "kind,expected,actual,ok",
    [
        ("number", "71.0", "71", True),
        ("number", "1,234", "1234", True),
        ("number", "71.0", "7.10", False),
        ("number", "<0.5", "0.5", False),
        ("number", "<0.5", "< 0.5", True),
        ("number", "45%", "45", True),
        ("date", "2025-10-14", "10.14.2025", True),
        ("date", "2025-10-14", "2025-10-15", False),
        ("choice", "Needs Repair", "needs  repair", True),
        ("choice", "Needs Repair", "Needs Cleaning", False),
        ("choice", "§ *", "§*", True),  # marks: spacing ignored
        ("choice", "§ *", "*", False),
        ("flag", "yes", "True", True),
        ("flag", "yes", "no", False),
        ("text", "one two three four five", "one two three four five", True),
        ("text", "one two three four five", "one two three", False),
    ],
)
def test_values_match(kind, expected, actual, ok):
    assert scoring.values_match(kind, expected, actual) is ok


@pytest.mark.parametrize(
    "expected,actual,choices,ok",
    [
        ("Your pace is slow.", "slow", ["slow", "fast"], True),  # the key holds the sentence, the reading the answer
        ("slow", "Your pace is slow.", ["slow", "fast"], True),
        ("Your pace is slow.", "fast", ["slow", "fast"], False),
        ("slow or fast", "slow", ["slow", "fast"], False),  # names two choices: compared as printed
        ("B", "Bravo", ["Alpha", "Bravo"], True),  # a single letter abbreviates one choice
        ("B", "Alpha", ["Alpha", "Bravo"], False),
        ("Your pace is slow.", "slow", None, False),  # no choices in the list: compared as printed
    ],
)
def test_choice_values_compare_as_the_choice_they_name(expected, actual, choices, ok):
    assert scoring.values_match("choice", expected, actual, choices) is ok


def test_choices_come_from_the_field_or_the_pattern_attribute():
    field_list = {
        "fields": [{"field_key": "pace", "kind": "choice", "choices": ["slow", "fast"]}, {"field_key": "note", "kind": "text"}],
        "patterns": [{"prefix": "row", "attrs": [{"suffix": "status", "kind": "choice", "choices": ["Low", "High"]}, {"suffix": "pct", "kind": "number"}]}],
    }
    assert scoring.choices_for("pace", field_list) == ["slow", "fast"]
    assert scoring.choices_for("row__a__status", field_list) == ["Low", "High"]
    assert scoring.choices_for("row__a__pct", field_list) is None
    assert scoring.choices_for("note", field_list) is None
    key = _key([_entry("pace", "Your pace is slow.", kind="choice"), _entry("row__a__status", "High", kind="choice")])
    score = scoring.score_document(scoring.with_choices(key, field_list), _result([_reading("pace", "slow"), _reading("row__a__status", "high")]))
    assert score["correct"] == 2


def test_units_match_ignores_spacing_and_micro_sign():
    assert scoring.units_match("µS/cm", "uS/cm")
    assert scoring.units_match("m3 / h", "m3/h")
    assert not scoring.units_match("m3/h", "L/min")
    assert scoring.units_match(None, None)


# --- key mode ------------------------------------------------------------------


def test_correct_wrong_flagged_wrong_unflagged_and_missing():
    key = _key([_entry("a", "1"), _entry("b", "2"), _entry("c", "3"), _entry("d", "4")])
    result = _result(
        [
            _reading("a", "1", status="found", confidence=0.95),
            _reading("b", "9", status="found", confidence=0.4),  # wrong, low confidence: flagged
            _reading("c", "8", status="found", confidence=0.95),  # wrong, confident: the bad case
        ]
    )
    score = scoring.score_document(key, result)
    assert score["mode"] == "key"
    assert (score["correct"], score["wrong_flagged"], score["wrong_unflagged"], score["missing"]) == (1, 1, 1, 1)


def test_a_wrong_value_with_not_found_status_counts_as_flagged():
    key = _key([_entry("a", "1")])
    result = _result([_reading("a", "5", status="not_found", confidence=0.1)])
    assert scoring.score_document(key, result)["wrong_flagged"] == 1


def test_flagged_keys_from_the_rules_flag_a_wrong_value():
    key = _key([_entry("a", "1")])
    result = _result([_reading("a", "5")], flagged_keys=["a"])
    assert scoring.score_document(key, result)["wrong_flagged"] == 1


def test_invented_values_are_counted_for_expected_absent_keys():
    key = _key([_entry("a", "1")], absent=["overall"])
    result = _result([_reading("a", "1"), _reading("overall", "70")])
    score = scoring.score_document(key, result)
    assert score["invented"] == 1
    assert score["extra"] == 0


def test_dated_entries_match_their_own_date():
    key = _key([_entry("k", "1", date="2025-01-01"), _entry("k", "2", date="2025-06-01")])
    result = _result(
        [_reading("k", "2", date="2025-06-01"), _reading("k", "1", date="2025-01-01")]
    )
    assert scoring.score_document(key, result)["correct"] == 2


def test_page_unit_and_region_metrics():
    key = _key([_entry("a", "1", unit="kPa", page=2)])
    located = _result(
        [_reading("a", "1", unit="kPa", page=2, status="found", confidence=0.9, region={"page": 2, "bbox": [0, 0, 1, 1]})]
    )
    score = scoring.score_document(key, located)
    assert (score["unit_correct"], score["page_correct"], score["regions_located"]) == (1, 1, 1)

    elsewhere = _result([_reading("a", "1", unit="bar", page=1, status="found", confidence=0.9)])
    score = scoring.score_document(key, elsewhere)
    assert (score["unit_correct"], score["page_correct"], score["regions_located"]) == (0, 0, 0)


# --- value mode (a run that names its fields freely) ---------------------------


def test_value_mode_finds_values_under_free_key_names():
    key = _key([_entry("voltage", "140"), _entry("current", "88"), _entry("flow", "5.1")])
    result = {
        "match": "value",
        "run_status": "completed",
        "readings": [{"field_key": "volts", "value": "140"}, {"field_key": "amps", "value": "88.0"}],
    }
    score = scoring.score_document(key, result)
    assert score["mode"] == "value"
    assert (score["correct"], score["missing"], score["extra"]) == (2, 1, 0)
    assert score["wrong_unflagged"] is None and score["invented"] is None


def test_value_mode_uses_each_value_once():
    key = _key([_entry("a", "5"), _entry("b", "5")])
    result = {"match": "value", "readings": [{"field_key": "x", "value": "5"}]}
    score = scoring.score_document(key, result)
    assert (score["correct"], score["missing"]) == (1, 1)


# --- folders, report -----------------------------------------------------------


def test_score_folders_and_report(tmp_path):
    keys, results = tmp_path / "keys", tmp_path / "results"
    keys.mkdir()
    results.mkdir()
    (keys / "9-synthetic.json").write_text(json.dumps(_key([_entry("a", "1")])), encoding="utf-8")
    (results / "9-synthetic.json").write_text(json.dumps(_result([_reading("a", "1")])), encoding="utf-8")
    (keys / "8-other.json").write_text(json.dumps(_key([_entry("a", "1")])), encoding="utf-8")  # no result: skipped

    scores = scoring.score_folders(keys, results)
    assert [s["type_slug"] for s in scores] == ["synthetic"]
    report = scoring.format_report(scores)
    assert "WRONG unflagged" in report and "9 synthetic" in report
    assert scoring.main(["--keys", str(keys), "--results", str(results)]) == 0


# --- the policy: review threshold and accuracy bar ------------------------------


def _policy(**bar):
    return {
        "review_confidence_threshold": 0.7,
        "accuracy_bar": {
            "default": {"max_wrong_unflagged": 0, "min_correct_pct": 90, "min_regions_pct": 90},
            "by_document_type": {"synthetic_type": bar} if bar else {},
        },
        "validated": {},
    }


def _scored(rs, expected=10):
    key = _key([_entry(f"k{i}", str(i)) for i in range(expected)])
    return scoring.score_document(key, _result(rs))


def _located(i, value=None, **extra):
    return _reading(f"k{i}", value or str(i), status="found", confidence=0.95, region={"page": 0}, **extra)


def test_a_run_meets_the_bar_or_says_what_it_missed():
    bar = scoring.bar_for(_policy(), None)
    assert scoring.check_bar(_scored([_located(i) for i in range(10)]), bar) == (True, [])

    meets, misses = scoring.check_bar(_scored([_located(i) for i in range(8)] + [_located(8, "99")]), bar)
    assert meets is False
    assert misses == ["1 wrong with no flag (at most 0)", "80% correct (at least 90%)"]

    no_regions = _scored([_reading(f"k{i}", str(i), status="found", confidence=0.95) for i in range(10)])
    assert scoring.check_bar(no_regions, bar) == (False, ["0% with a region (at least 90%)"])


def test_the_bar_can_count_silent_errors_on_some_value_kinds_only():
    key = _key([_entry("n", "1"), _entry("t", "one two three four", kind="text")])
    score = scoring.score_document(
        key, _result([_reading("n", "1", status="found", confidence=0.95), _reading("t", "other words", kind="text", status="found", confidence=0.95)])
    )
    assert score["wrong_unflagged_by_kind"] == {"text": 1}
    bar = {"max_wrong_unflagged": 0, "min_correct_pct": 50, "min_regions_pct": 0}
    assert scoring.check_bar(score, {**bar, "wrong_unflagged_kinds": ["number"]}) == (True, [])
    assert scoring.check_bar(score, bar) == (False, ["1 wrong with no flag (at most 0)"])


def test_the_bar_is_overridden_per_document_type_and_needs_a_completed_key_run():
    assert scoring.bar_for(_policy(min_correct_pct=80), "synthetic_type")["min_correct_pct"] == 80
    assert scoring.bar_for(_policy(min_correct_pct=80), "other")["min_correct_pct"] == 90
    failed = _scored([])
    failed["run_status"] = "failed"
    assert scoring.check_bar(failed, scoring.bar_for(_policy(), None)) == (False, ["the run did not complete (failed)"])
    by_value = scoring.score_document(_key([_entry("a", "1")]), {"match": "value", "readings": []})
    assert scoring.check_bar(by_value, scoring.bar_for(_policy(), None))[0] is None


def test_the_policy_threshold_decides_what_counts_as_flagged(tmp_path):
    keys, results, lists = tmp_path / "keys", tmp_path / "results", tmp_path / "lists"
    for folder in (keys, results, lists):
        folder.mkdir()
    (keys / "9-synthetic.json").write_text(json.dumps(_key([_entry("a", "1")])), encoding="utf-8")
    wrong = _result([_reading("a", "5", status="found", confidence=0.75, region={"page": 0})])
    (results / "9-synthetic.json").write_text(json.dumps(wrong), encoding="utf-8")
    (lists / "9-synthetic.json").write_text(json.dumps({"document_type": "synthetic_type", "fields": []}), encoding="utf-8")

    at_07 = scoring.score_folders(keys, results, field_lists_dir=lists, policy=_policy())[0]
    assert (at_07["wrong_unflagged"], at_07["meets_bar"], at_07["document_type"]) == (1, False, "synthetic_type")
    stricter = {**_policy(), "review_confidence_threshold": 0.8}
    at_08 = scoring.score_folders(keys, results, field_lists_dir=lists, policy=stricter)[0]
    assert (at_08["wrong_flagged"], at_08["wrong_unflagged"]) == (1, 0)
    report = scoring.format_report([at_07])
    assert "MISSES" in report and "1 wrong with no flag (at most 0)" in report


def test_auto_mode_follows_the_result_or_the_callers_rule(tmp_path):
    key = _key([_entry("a", "1")])
    assert scoring.score_document(key, {"readings": [_reading("a", "1")]})["mode"] == "key"
    with pytest.raises(ValueError):
        scoring.score_document(key, {"match": "fuzzy", "readings": []})
    keys, results = tmp_path / "keys", tmp_path / "results"
    keys.mkdir()
    results.mkdir()
    (keys / "9-synthetic.json").write_text(json.dumps(key), encoding="utf-8")
    (results / "9-synthetic.json").write_text(json.dumps({"engine": "old", "readings": [{"field_key": "x", "value": "1"}]}), encoding="utf-8")
    by_rule = scoring.score_folders(keys, results, mode_of=lambda r: "value" if r.get("engine") == "old" else "key")[0]
    assert (by_rule["mode"], by_rule["correct"]) == ("value", 1)
    assert scoring.score_folders(keys, results)[0]["mode"] == "key"


def test_main_takes_an_applications_defaults(tmp_path, capsys):
    keys, results, lists = tmp_path / "keys", tmp_path / "results", tmp_path / "lists"
    for folder in (keys, results, lists):
        folder.mkdir()
    (keys / "9-synthetic.json").write_text(json.dumps(_key([_entry("a", "1")])), encoding="utf-8")
    (results / "9-synthetic.json").write_text(json.dumps(_result([_reading("a", "1")])), encoding="utf-8")
    (lists / "9-synthetic.json").write_text(json.dumps({"kind_of_sheet": "synthetic_type", "fields": []}), encoding="utf-8")
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps(_policy(min_correct_pct=100)), encoding="utf-8")
    out = tmp_path / "scores.json"
    code = scoring.main(
        ["--keys", str(keys), "--results", str(results), "--json", str(out)],
        field_lists=lists,
        policy=policy_file,
        document_type_of=lambda fl: (fl or {}).get("kind_of_sheet"),
    )
    assert code == 0
    written = json.loads(out.read_text(encoding="utf-8"))[0]
    assert (written["document_type"], written["bar"]["min_correct_pct"]) == ("synthetic_type", 100)
    assert "WRONG unflagged" in capsys.readouterr().out


def test_main_can_use_an_applications_scorer(tmp_path):
    keys, results = tmp_path / "keys", tmp_path / "results"
    keys.mkdir()
    results.mkdir()
    (keys / "9-synthetic.json").write_text(json.dumps(_key([_entry("a", "1")])), encoding="utf-8")
    (results / "9-synthetic.json").write_text(json.dumps(_result([_reading("a", "1")])), encoding="utf-8")
    calls = []

    def scorer(*args, **kwargs):
        calls.append(args[:3])
        return [{**s, "app_field": 1} for s in scoring.score_folders(*args, **kwargs)]

    out = tmp_path / "scores.json"
    assert scoring.main(["--keys", str(keys), "--results", str(results), "--json", str(out)], scorer=scorer) == 0
    assert calls == [(keys, results, "auto")]
    assert json.loads(out.read_text(encoding="utf-8"))[0]["app_field"] == 1
