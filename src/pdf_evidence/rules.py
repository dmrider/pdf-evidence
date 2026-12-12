"""Deterministic rules over extracted values. Pure Python, no language model.

Rules come from, in this order:
1. `rules`: a list of rule objects;
2. `rules_file`: a YAML file with a top-level `rules:` list (see `examples/rules/`).

Rule types: required, non_empty_string, range (min, max, optional), date_before, date_after,
exact_match, regex_match. Each result is pass, fail or skip with a reason.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from pdf_evidence.errors import PdfEvidenceError


def _load_rules_file(rules_file: Path) -> list[dict[str, Any]]:
    try:
        raw = yaml.safe_load(rules_file.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise PdfEvidenceError(
            "INVALID_PATH", f"Could not read rules file: {rules_file}", retryable=False
        ) from exc
    return raw.get("rules", [])


def _resolve_rules(
    rules: list[dict[str, Any]] | None, rules_file: str | None
) -> list[dict[str, Any]]:
    if rules is not None:
        return rules
    if rules_file is not None:
        return _load_rules_file(Path(rules_file))
    raise PdfEvidenceError("INVALID_RULE", "No rules given: pass rules or rules_file", retryable=False)


def _parse_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _check_required(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field = rule["field"]
    value = data.get(field)
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return "fail", f"Field '{field}' is missing or empty"
    return "pass", "Field present and non-empty"


def _check_non_empty_string(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field = rule["field"]
    value = data.get(field)
    if not isinstance(value, str) or value.strip() == "":
        return "fail", f"Field '{field}' is not a non-empty string"
    return "pass", f"Field '{field}' is a non-empty string"


def _check_range(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field = rule["field"]
    value = data.get(field)
    if value is None:
        # An optional field with a plausible range is often not printed; that is not a
        # failure. Whether it must be present is a `required` rule.
        if rule.get("optional"):
            return "skip", f"Field '{field}' is not present (optional)"
        return "fail", f"Field '{field}' is missing"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "fail", f"Field '{field}' value {value!r} is not numeric"
    lo, hi = rule.get("min"), rule.get("max")
    if lo is not None and numeric < lo:
        return "fail", f"Value {numeric} below minimum {lo}"
    if hi is not None and numeric > hi:
        return "fail", f"Value {numeric} above maximum {hi}"
    return "pass", f"Value {numeric} within [{lo}, {hi}]"


def _check_date_before(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field_a, field_b = rule["field_a"], rule["field_b"]
    try:
        date_a, date_b = _parse_date(data.get(field_a)), _parse_date(data.get(field_b))
    except (TypeError, ValueError) as exc:
        return "fail", f"Could not parse dates for '{field_a}'/'{field_b}': {exc}"
    if date_a < date_b:
        return "pass", f"{field_a} {date_a} is before {field_b} {date_b}"
    return "fail", f"{field_a} {date_a} is NOT before {field_b} {date_b}"


def _check_date_after(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field_a, field_b = rule["field_a"], rule["field_b"]
    try:
        date_a, date_b = _parse_date(data.get(field_a)), _parse_date(data.get(field_b))
    except (TypeError, ValueError) as exc:
        return "fail", f"Could not parse dates for '{field_a}'/'{field_b}': {exc}"
    if date_a > date_b:
        return "pass", f"{field_a} {date_a} is after {field_b} {date_b}"
    return "fail", f"{field_a} {date_a} is NOT after {field_b} {date_b}"


def _check_exact_match(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field_a, field_b = rule["field_a"], rule["field_b"]
    value_a, value_b = data.get(field_a), data.get(field_b)
    if value_a == value_b:
        return "pass", f"'{field_a}' matches '{field_b}'"
    return "fail", f"'{field_a}' ({value_a!r}) does not match '{field_b}' ({value_b!r})"


def _check_regex_match(data: dict[str, Any], rule: dict[str, Any]) -> tuple[str, str]:
    field = rule["field"]
    pattern = rule["pattern"]
    value = data.get(field)
    if not isinstance(value, str) or not re.search(pattern, value):
        return "fail", f"Field '{field}' value {value!r} does not match pattern {pattern!r}"
    return "pass", f"Field '{field}' matches pattern {pattern!r}"


_RULE_CHECKS = {
    "required": _check_required,
    "non_empty_string": _check_non_empty_string,
    "range": _check_range,
    "date_before": _check_date_before,
    "date_after": _check_date_after,
    "exact_match": _check_exact_match,
    "regex_match": _check_regex_match,
}


def _rule_field_label(rule: dict[str, Any]) -> str:
    if "field" in rule:
        return rule["field"]
    if "field_a" in rule and "field_b" in rule:
        return f"{rule['field_a']}, {rule['field_b']}"
    return ""


def evaluate_rules(
    data: dict[str, Any],
    rules: list[dict[str, Any]] | None = None,
    rules_file: str | None = None,
    rule_ids: list[str] | None = None,
) -> dict[str, Any]:
    resolved = _resolve_rules(rules, rules_file)
    if rule_ids is not None:
        wanted = set(rule_ids)
        resolved = [r for r in resolved if r.get("id") in wanted]

    results = []
    passed = 0
    skipped = 0
    for rule in resolved:
        rule_type = rule.get("type")
        check = _RULE_CHECKS.get(rule_type)
        if check is None:
            raise PdfEvidenceError(
                "INVALID_RULE",
                f"Unknown rule type '{rule_type}' for rule '{rule.get('id')}'",
                retryable=False,
            )
        status, reason = check(data, rule)
        if status == "pass":
            passed += 1
        elif status == "skip":
            skipped += 1
        results.append(
            {
                "rule_id": rule.get("id"),
                "field": _rule_field_label(rule),
                "status": status,
                "reason": reason,
            }
        )

    return {
        "rules_evaluated": len(results),
        "rules_passed": passed,
        "rules_skipped": skipped,
        "rules_failed": len(results) - passed - skipped,
        "results": results,
    }
