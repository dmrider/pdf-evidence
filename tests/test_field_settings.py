"""Field-list settings. Made-up field lists and answer keys only."""

import json

from pdf_evidence import scoring
from pdf_evidence.field_settings import apply_settings, resolve, row_name, settings_problems

ROWS = ["out_of_range", "in_range", "all"]


def _field(key, repeats="once", **extra):
    return {"field_key": key, "group": "9.1", "label": key, "kind": "number", "required": False, "repeats": repeats, **extra}


def _list(settings, fields=(), patterns=()):
    return {"settings": settings, "fields": list(fields), "patterns": list(patterns)}


def _entry(key, value="1", date=None):
    return {"field_key": key, "kind": "number", "value": value, "unit": None, "collected_date": date, "page": 0}


def _key(entries, absent=()):
    return {"type_number": 9, "type_slug": "synthetic", "status": "draft", "fields": entries, "expected_absent": list(absent)}


def _kept(answer_key, field_list):
    return [(e["field_key"], e.get("collected_date")) for e in apply_settings(answer_key, field_list)["fields"]]


def _dates(value):
    return {"result_dates": {"kind": "dates", "value": value, "choices": ["collected", "all"], "description": "d"}}


def _rows(name, value):
    return {name: {"kind": "rows", "value": value, "choices": ROWS, "description": "r"}}


METER = {
    "prefix": "meter",
    "attrs": [{"suffix": "percentile"}, {"suffix": "direction"}],
    "rows": {"setting": "meter_rows", "status_key": "meter__{row}__direction", "out_of_range": ["High", "Low"]},
}
METER_KEY = _key(
    [
        _entry("meter__alpha__percentile", "91"),
        _entry("meter__alpha__direction", "High"),
        _entry("meter__beta__percentile", "50"),  # in range: no direction is printed
    ]
)


# --- result_dates ----------------------------------------------------------------


def test_collected_keeps_only_the_newest_collection_date():
    fl = _list(_dates("collected"), [_field("pressure", "per_date"), _field("building_age")], [{"key_suffix": "__flag"}])
    key = _key(
        [
            _entry("pressure", date="2023-01-05"),
            _entry("pressure", date="2025-02-10"),
            _entry("pressure__flag", "*", date="2023-01-05"),
            _entry("pressure__flag", "*", date="2025-02-10"),
            _entry("building_age"),
        ]
    )
    assert _kept(key, fl) == [
        ("pressure", "2025-02-10"),
        ("pressure__flag", "2025-02-10"),
        ("building_age", None),
    ]


def test_collected_drops_a_value_measured_only_on_an_older_date():
    fl = _list(_dates("collected"), [_field("pressure", "per_date"), _field("flow", "per_date")])
    key = _key([_entry("pressure", date="2025-02-10"), _entry("flow", date="2024-06-01")])
    assert _kept(key, fl) == [("pressure", "2025-02-10")]


def test_all_dates_keeps_every_column():
    fl = _list(_dates("all"), [_field("pressure", "per_date")])
    key = _key([_entry("pressure", date="2023-01-05"), _entry("pressure", date="2025-02-10")])
    assert len(_kept(key, fl)) == 2


def test_when_switches_a_table_off_and_out_of_expected_absent():
    fl = _list(
        _dates("collected"),
        [_field("result_date", "per_date", when={"result_dates": ["all"]})],
        [{"prefix": "past", "attrs": [{"suffix": "age"}], "when": {"result_dates": ["all"]}}],
    )
    key = _key([_entry("past__lung__2024_01_01__age")], absent=["result_date"])
    narrowed = apply_settings(key, fl)
    assert narrowed["fields"] == [] and narrowed["expected_absent"] == []
    assert narrowed["settings"] == {"result_dates": "collected"}


# --- rows ------------------------------------------------------------------------


def test_row_name_strips_prefix_and_attribute():
    assert row_name("meter__north_wing__percentile", METER) == "north_wing"
    assert row_name("meter__north_wing", METER) == "north_wing"
    assert row_name("plain_field", _field("plain_field")) == "plain_field"


def test_out_of_range_keeps_tagged_rows_only():
    fl = _list(_rows("meter_rows", "out_of_range"), patterns=[METER])
    assert [k for k, _ in _kept(METER_KEY, fl)] == ["meter__alpha__percentile", "meter__alpha__direction"]


def test_in_range_keeps_untagged_rows_only():
    fl = _list(_rows("meter_rows", "in_range"), patterns=[METER])
    assert [k for k, _ in _kept(METER_KEY, fl)] == ["meter__beta__percentile"]


def test_all_rows_keeps_everything():
    fl = _list(_rows("meter_rows", "all"), patterns=[METER])
    assert len(_kept(METER_KEY, fl)) == 3


def test_rows_on_plain_fields_use_the_status_field():
    rows = {"setting": "cell_rows", "status_key": "cell_a_status", "out_of_range": ["Low", "High"]}
    fields = [_field("cell_a_percentile", rows=rows), _field("cell_a_status", kind="choice", rows=rows)]
    fl = _list(_rows("cell_rows", "out_of_range"), fields)
    assert _kept(_key([_entry("cell_a_percentile", "40"), _entry("cell_a_status", "Normal")]), fl) == []
    assert len(_kept(_key([_entry("cell_a_percentile", "4"), _entry("cell_a_status", "low")]), fl)) == 2


# --- choice and when -------------------------------------------------------------


def test_choice_setting_picks_the_matching_fields():
    split = {"note_split": {"kind": "choice", "value": "bullet", "choices": ["bullet", "block"], "description": "s"}}
    fl = _list(
        split,
        [_field("plan_text", when={"note_split": ["block"]})],
        [{"prefix": "plan_item", "attrs": [], "when": {"note_split": ["bullet"]}}],
    )
    key = _key([_entry("plan_item__01"), _entry("plan_item__02"), _entry("plan_text")])
    assert [k for k, _ in _kept(key, fl)] == ["plan_item__01", "plan_item__02"]
    fl["settings"]["note_split"]["value"] = "block"
    assert [k for k, _ in _kept(key, fl)] == ["plan_text"]


def test_resolve_follows_a_key_suffix_to_its_base():
    fl = _list({}, [_field("pressure", "per_date")], [{"key_suffix": "__flag"}])
    assert [i.get("field_key") or i.get("key_suffix") for i in resolve("pressure__flag", fl)] == ["__flag", "pressure"]
    assert resolve("unknown__flag", fl) == []


# --- checks on a field list --------------------------------------------------------


def test_settings_problems_catches_mistakes():
    fl = _list(
        {
            "split": {"kind": "choice", "value": "page", "choices": ["bullet", "block"], "description": "s"},
            "unused": {"kind": "choice", "value": "a", "choices": ["a"], "description": "u"},
        },
        [
            _field("x", when={"split": ["paragraph"]}),
            _field("y", required=True, rows={"setting": "split", "status_key": "nowhere", "out_of_range": []}),
            _field("z", "per_date"),
        ],
    )
    problems = "\n".join(settings_problems(fl))
    for expected in (
        "value 'page' is not one of its choices",
        "when lists a choice that split does not have",
        "is not a rows setting",
        "needs the out_of_range status values",
        "status_key 'nowhere' is not in the field list",
        "cannot be required",
        "setting unused: no field or pattern uses it",
        "must declare the result_dates setting",
    ):
        assert expected in problems


def test_settings_problems_refuses_a_choice_that_switches_nothing_on():
    split = {"split": {"kind": "choice", "value": "bullet", "choices": ["bullet", "block"], "description": "s"}}
    half = _list(split, [_field("item", when={"split": ["bullet"]}), _field("whole")])
    assert "setting split: choice 'block' switches nothing on" in settings_problems(half)
    both = _list(split, [_field("item", when={"split": ["bullet"]}), _field("whole", when={"split": ["block"]})])
    assert not [p for p in settings_problems(both) if "switches nothing on" in p]


# --- scorer uses the settings ----------------------------------------------------


def test_score_folders_narrows_the_key_with_its_field_list(tmp_path):
    for name in ("keys", "results", "lists"):
        (tmp_path / name).mkdir()
    fl = _list(_dates("collected"), [_field("pressure", "per_date")])
    key = _key([_entry("pressure", "10", date="2023-01-05"), _entry("pressure", "20", date="2025-02-10")])
    result = {
        "match": "key",
        "readings": [{"field_key": "pressure", "kind": "number", "value": "20", "collected_date": "2025-02-10", "status": "found"}],
    }
    (tmp_path / "keys/9-synthetic.json").write_text(json.dumps(key), encoding="utf-8")
    (tmp_path / "results/9-synthetic.json").write_text(json.dumps(result), encoding="utf-8")
    (tmp_path / "lists/9-synthetic.json").write_text(json.dumps(fl), encoding="utf-8")

    narrowed = scoring.score_folders(tmp_path / "keys", tmp_path / "results", field_lists_dir=tmp_path / "lists")[0]
    assert (narrowed["expected"], narrowed["correct"], narrowed["missing"]) == (1, 1, 0)
    assert narrowed["settings"] == {"result_dates": "collected"}

    whole = scoring.score_folders(tmp_path / "keys", tmp_path / "results", field_lists_dir=None)[0]
    assert (whole["expected"], whole["missing"]) == (2, 1)
