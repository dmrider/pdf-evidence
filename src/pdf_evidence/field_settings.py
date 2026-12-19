"""Settings in a field list: what to read, chosen in data rather than in code.

A *field list* names the values a document type is read for (`fields`, and `patterns` for
families of keys such as the rows of a table). It may carry a top-level `settings` object:
the answer to a "which ones do we read" question becomes the `value` of a setting, so a
later change of mind is a one-line edit to the field list, not a code change.

Each setting has a `kind`:

* ``dates``  only `result_dates`. `collected` reads the values of the document's own
  collection date (on a sheet with several date columns, the newest one); `all` reads
  every date column. Applies to every `per_date` field and pattern.
* ``rows``   which rows of a table to read: `out_of_range`, `in_range` or `all`. A field or
  pattern names the setting in its `rows`, with the key that holds the row's printed
  status and the status values that mean "out of range".
* ``choice`` any other named alternative, for example how finely a written section is
  split. A field or pattern names it in its `when`.

`when` works with every setting: ``{"<setting>": ["<choice>", ...]}`` means the field or
pattern is read only while the setting has one of those values.

Whatever asks for the values (a prompt builder, a form) applies the same settings when it
lists them. This module applies them to answer keys, so a scorer measures what was asked
for, and checks a field list's settings for mistakes.
"""

from __future__ import annotations

import re
from typing import Any

SETTING_KINDS: tuple[str, ...] = ("dates", "rows", "choice")
DATE_CHOICES: tuple[str, ...] = ("collected", "all")
ROW_CHOICES: tuple[str, ...] = ("out_of_range", "in_range", "all")
DATES_SETTING = "result_dates"
ROW_PLACEHOLDER = "{row}"


# --- Resolving a key to the field or pattern that defines it --------------------


def _pattern_matches(pattern: dict[str, Any], field_key: str) -> bool:
    prefix = pattern.get("prefix")
    return bool(prefix) and re.match(rf"{re.escape(prefix)}__?", field_key) is not None


def resolve(field_key: str, field_list: dict[str, Any]) -> list[dict[str, Any]]:
    """The items (field or pattern entries) a key belongs to, outermost first.

    Usually one item. A `key_suffix` pattern (a reading about another reading, such as
    `pressure__flag`) returns the pattern followed by the items of its base key, so the
    flag follows the settings of the value it belongs to. Empty when nothing matches.
    """
    for field in field_list.get("fields", []):
        if field["field_key"] == field_key:
            return [field]
    for pattern in field_list.get("patterns", []):
        suffix = pattern.get("key_suffix")
        if suffix:
            if field_key.endswith(suffix):
                base = resolve(field_key[: -len(suffix)], field_list)
                if base:
                    return [pattern, *base]
        elif _pattern_matches(pattern, field_key):
            return [pattern]
    return []


def row_name(field_key: str, item: dict[str, Any]) -> str:
    """The row part of a pattern key: `meter__north_wing__percentile` -> `north_wing`.

    For a plain field the row is the key itself (the field is its own row).
    """
    prefix = item.get("prefix")
    if not prefix:
        return field_key
    rest = re.sub(rf"^{re.escape(prefix)}__?", "", field_key)
    for attr in item.get("attrs", []):
        suffix = attr.get("suffix")
        if suffix and rest.endswith(f"__{suffix}"):
            return rest[: -len(suffix) - 2]
    return rest


# --- Setting values ---------------------------------------------------------------


def setting_values(field_list: dict[str, Any]) -> dict[str, str]:
    """`{setting name: value}` for every setting the field list declares."""
    return {name: spec["value"] for name, spec in (field_list.get("settings") or {}).items()}


def is_included(item: dict[str, Any], values: dict[str, str]) -> bool:
    """False when the item's `when` names a setting whose value is not in its list."""
    for name, allowed in (item.get("when") or {}).items():
        if values.get(name) not in allowed:
            return False
    return True


def reads_every_date(values: dict[str, str]) -> bool:
    return values.get(DATES_SETTING, "all") == "all"


def _is_per_date(items: list[dict[str, Any]]) -> bool:
    return any(item.get("repeats") == "per_date" for item in items)


# --- Applying the settings to an answer key -------------------------------------


def _row_status(entry_key: str, item: dict[str, Any], values_by_key: dict[str, str]) -> str:
    """`out_of_range` or `in_range` for the row an answer-key entry belongs to.

    The row is out of range when its status key holds one of the `out_of_range` values.
    A row with no status reading counts as in range: many reports print a High / Low tag
    only on out-of-range rows.
    """
    rows = item["rows"]
    status_key = rows["status_key"].replace(ROW_PLACEHOLDER, row_name(entry_key, item))
    status = values_by_key.get(status_key)
    wanted = {value.casefold() for value in rows["out_of_range"]}
    return "out_of_range" if status is not None and status.strip().casefold() in wanted else "in_range"


def apply_settings(answer_key: dict[str, Any], field_list: dict[str, Any]) -> dict[str, Any]:
    """A copy of the answer key with only the entries the field list's settings ask to read.

    Entries for a field or pattern switched off by `when`, rows outside the `rows` choice,
    and, with `result_dates: collected`, dated values older than the newest collection
    date are removed. `expected_absent` loses the keys switched off by `when`. A key that
    resolves to nothing is kept (the field-list test reports it).
    """
    values = setting_values(field_list)
    entries = list(answer_key.get("fields") or [])
    values_by_key = {entry["field_key"]: str(entry.get("value", "")) for entry in entries}

    newest: str | None = None
    if not reads_every_date(values):
        dated = [
            entry["collected_date"]
            for entry in entries
            if entry.get("collected_date") and _is_per_date(resolve(entry["field_key"], field_list))
        ]
        newest = max(dated) if dated else None

    kept: list[dict[str, Any]] = []
    for entry in entries:
        items = resolve(entry["field_key"], field_list)
        if not all(is_included(item, values) for item in items):
            continue
        if not _rows_kept(entry["field_key"], items, values, values_by_key):
            continue
        if newest and _is_per_date(items) and entry.get("collected_date") and entry["collected_date"] != newest:
            continue
        kept.append(entry)

    absent = [
        key
        for key in answer_key.get("expected_absent") or []
        if all(is_included(item, values) for item in resolve(key, field_list))
    ]
    return {**answer_key, "fields": kept, "expected_absent": absent, "settings": values}


def _rows_kept(
    entry_key: str, items: list[dict[str, Any]], values: dict[str, str], values_by_key: dict[str, str]
) -> bool:
    for item in items:
        rows = item.get("rows")
        if not rows:
            continue
        choice = values.get(rows["setting"], "all")
        if choice == "all":
            continue
        if _row_status(entry_key, item, values_by_key) != choice:
            return False
    return True


# --- Checking a field list's settings -------------------------------------------


def _idle_choices(name: str, spec: dict[str, Any], items: list[dict[str, Any]]) -> list[str]:
    """Choices of a `choice` setting that no `when` reads only under.

    Each choice must switch on something the others leave off, or picking it changes nothing
    while the items meant for it are read under every choice (a note's `*_text` fields with
    no `when` offer both splits at once).
    """
    choices = spec.get("choices") or []
    if len(choices) < 2:
        return []
    owned = {
        choice
        for item in items
        for choice in (item.get("when") or {}).get(name, [])
        if set((item.get("when") or {})[name]) != set(choices)
    }
    return [choice for choice in choices if choice not in owned]


def settings_problems(field_list: dict[str, Any]) -> list[str]:
    """Problems with the `settings`, `when` and `rows` entries of a field list. Empty when fine."""
    problems: list[str] = []
    settings = field_list.get("settings") or {}

    for name, spec in settings.items():
        kind = spec.get("kind")
        choices = spec.get("choices") or []
        if kind not in SETTING_KINDS:
            problems.append(f"setting {name}: kind must be one of {', '.join(SETTING_KINDS)}")
            continue
        if spec.get("value") not in choices:
            problems.append(f"setting {name}: value {spec.get('value')!r} is not one of its choices")
        if not isinstance(spec.get("description"), str) or not spec["description"].strip():
            problems.append(f"setting {name}: needs a description")
        if kind == "dates" and (name != DATES_SETTING or set(choices) != set(DATE_CHOICES)):
            problems.append(f"setting {name}: a dates setting is named {DATES_SETTING} with choices {DATE_CHOICES}")
        if kind == "rows" and set(choices) != set(ROW_CHOICES):
            problems.append(f"setting {name}: a rows setting has the choices {ROW_CHOICES}")

    items = [*field_list.get("fields", []), *field_list.get("patterns", [])]
    used: set[str] = set()
    for item in items:
        label = item.get("field_key") or item.get("prefix") or item.get("key_suffix")
        for name, allowed in (item.get("when") or {}).items():
            used.add(name)
            spec = settings.get(name)
            if spec is None:
                problems.append(f"{label}: when names unknown setting {name}")
            elif not allowed or set(allowed) - set(spec.get("choices") or []):
                problems.append(f"{label}: when lists a choice that {name} does not have")
        rows = item.get("rows")
        if rows:
            used.add(rows.get("setting", ""))
            spec = settings.get(rows.get("setting", ""))
            if spec is None or spec.get("kind") != "rows":
                problems.append(f"{label}: rows names {rows.get('setting')!r}, which is not a rows setting")
            if not rows.get("out_of_range"):
                problems.append(f"{label}: rows needs the out_of_range status values")
            status_key = rows.get("status_key", "")
            if not resolve(status_key.replace(ROW_PLACEHOLDER, "x"), field_list):
                problems.append(f"{label}: rows status_key {status_key!r} is not in the field list")
            if item.get("required"):
                problems.append(f"{label}: a field read only for some rows cannot be required")

    for name, spec in settings.items():
        if spec.get("kind") != "dates" and name not in used:
            problems.append(f"setting {name}: no field or pattern uses it")
        elif spec.get("kind") == "choice":
            problems.extend(f"setting {name}: choice {choice!r} switches nothing on" for choice in _idle_choices(name, spec, items))
    if _is_per_date(items) and DATES_SETTING not in settings:
        problems.append(f"the list has per_date values, so it must declare the {DATES_SETTING} setting")
    return problems
