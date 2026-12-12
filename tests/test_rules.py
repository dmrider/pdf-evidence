import pytest

from pathlib import Path

from pdf_evidence.errors import PdfEvidenceError
from pdf_evidence.rules import evaluate_rules


def test_required_pass_and_fail():
    rules = [{"id": "r1", "type": "required", "field": "invoice_number"}]
    ok = evaluate_rules({"invoice_number": "INV-1"}, rules=rules)
    assert ok["rules_passed"] == 1
    assert ok["results"][0]["status"] == "pass"

    bad = evaluate_rules({"invoice_number": ""}, rules=rules)
    assert bad["rules_failed"] == 1
    assert bad["results"][0]["status"] == "fail"


def test_range_rule():
    rules = [{"id": "r1", "type": "range", "field": "total", "min": 0, "max": 100}]
    assert evaluate_rules({"total": 50}, rules=rules)["results"][0]["status"] == "pass"
    assert evaluate_rules({"total": 500}, rules=rules)["results"][0]["status"] == "fail"
    assert evaluate_rules({"total": "not-a-number"}, rules=rules)["results"][0]["status"] == "fail"


def test_optional_range_rule_skips_a_missing_value():
    rules = [{"id": "r1", "type": "range", "field": "total", "min": 0, "max": 100, "optional": True}]
    missing = evaluate_rules({}, rules=rules)
    assert missing["results"][0]["status"] == "skip"
    assert (missing["rules_passed"], missing["rules_skipped"], missing["rules_failed"]) == (0, 1, 0)
    assert evaluate_rules({"total": 500}, rules=rules)["results"][0]["status"] == "fail"
    assert evaluate_rules({}, rules=[{**rules[0], "optional": False}])["results"][0]["status"] == "fail"


def test_date_before_and_after():
    before_rule = [{"id": "r1", "type": "date_before", "field_a": "issue_date", "field_b": "expiry_date"}]
    data = {"issue_date": "2025-01-01", "expiry_date": "2025-06-01"}
    assert evaluate_rules(data, rules=before_rule)["results"][0]["status"] == "pass"

    swapped = {"issue_date": "2025-06-01", "expiry_date": "2025-01-01"}
    assert evaluate_rules(swapped, rules=before_rule)["results"][0]["status"] == "fail"

    after_rule = [{"id": "r2", "type": "date_after", "field_a": "expiry_date", "field_b": "issue_date"}]
    assert evaluate_rules(data, rules=after_rule)["results"][0]["status"] == "pass"


def test_exact_match_rule():
    rules = [{"id": "r1", "type": "exact_match", "field_a": "a", "field_b": "b"}]
    assert evaluate_rules({"a": "x", "b": "x"}, rules=rules)["results"][0]["status"] == "pass"
    assert evaluate_rules({"a": "x", "b": "y"}, rules=rules)["results"][0]["status"] == "fail"


def test_regex_match_rule():
    rules = [{"id": "r1", "type": "regex_match", "field": "code", "pattern": r"^[A-Z]\d{2}$"}]
    assert evaluate_rules({"code": "E11"}, rules=rules)["results"][0]["status"] == "pass"
    assert evaluate_rules({"code": "nope"}, rules=rules)["results"][0]["status"] == "fail"


def test_non_empty_string_rule():
    rules = [{"id": "r1", "type": "non_empty_string", "field": "name"}]
    assert evaluate_rules({"name": "Jane"}, rules=rules)["results"][0]["status"] == "pass"
    assert evaluate_rules({"name": "  "}, rules=rules)["results"][0]["status"] == "fail"


def test_rule_ids_filter():
    rules = [
        {"id": "r1", "type": "required", "field": "a"},
        {"id": "r2", "type": "required", "field": "b"},
    ]
    result = evaluate_rules({"a": "x", "b": "y"}, rules=rules, rule_ids=["r2"])
    assert result["rules_evaluated"] == 1
    assert result["results"][0]["rule_id"] == "r2"


def test_unknown_rule_type_raises():
    rules = [{"id": "r1", "type": "not_a_real_type", "field": "a"}]
    with pytest.raises(PdfEvidenceError) as exc_info:
        evaluate_rules({"a": "x"}, rules=rules)
    assert exc_info.value.code == "INVALID_RULE"


EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "rules"


def test_no_rules_given_raises():
    with pytest.raises(PdfEvidenceError) as exc_info:
        evaluate_rules({"a": "x"})
    assert exc_info.value.code == "INVALID_RULE"


def test_missing_rules_file_raises():
    with pytest.raises(PdfEvidenceError) as exc_info:
        evaluate_rules({}, rules_file=str(EXAMPLES / "does-not-exist.yaml"))
    assert exc_info.value.code == "INVALID_PATH"


def test_example_invoice_rules():
    data = {
        "invoice_number": "INV-20417",
        "supplier_name": "Example Supplies Ltd",
        "total_amount": 1250.5,
        "total_on_summary": 1250.5,
        "issue_date": "2025-03-01",
        "due_date": "2025-03-31",
    }
    result = evaluate_rules(data, rules_file=str(EXAMPLES / "invoice.yaml"))
    assert (result["rules_evaluated"], result["rules_failed"]) == (6, 0)
    late = evaluate_rules({**data, "due_date": "2025-02-01"}, rules_file=str(EXAMPLES / "invoice.yaml"))
    assert [r["rule_id"] for r in late["results"] if r["status"] == "fail"] == ["dates.issued_before_due"]


def test_example_lab_rules_skip_values_not_printed():
    data = {"collected_date": "2025-06-20", "reported_date": "2025-06-22", "glucose": "5.4"}
    result = evaluate_rules(data, rules_file=str(EXAMPLES / "lab-results.yaml"))
    assert (result["rules_passed"], result["rules_skipped"], result["rules_failed"]) == (3, 1, 0)
