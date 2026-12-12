"""Reading schema, version 1.

A *reading* is one value a model (or a person) reports from a document. The
reporter supplies the fields in `READING_INPUT_FIELDS`; `verify.verify_readings`
adds the fields in `READING_RESULT_FIELDS` by checking the quote against the
PDF text layer or the OCR word index. The reporter's own coordinates and
confidence are never trusted.

This module is only the contract: names, allowed values and shape checks. It
does no matching and calls no model. Applications store this shape, so it is
frozen at `SCHEMA_VERSION` 1 and changes only with a version bump.

Page indexes are zero-based.
"""

from __future__ import annotations

from typing import Any, Literal

SCHEMA_VERSION = 1

# How the value is shaped. `text` is for free text (history, assessment,
# findings): the value is the passage and the quote is the same passage or its
# opening words. `choice` is one label out of a short list (for example
# "Aging Faster"). `flag` is a yes/no read from a checklist or sentence.
ValueKind = Literal["number", "text", "date", "choice", "flag"]
VALUE_KINDS: tuple[str, ...] = ("number", "text", "date", "choice", "flag")

# Where the verifying tool found the quote.
Source = Literal["text_layer", "ocr", "vision"]
SOURCES: tuple[str, ...] = ("text_layer", "ocr", "vision")

# What happened when the quote was checked.
#   found        the quote matched on the stated page (or a neighbour page)
#   not_found    the quote matched nothing: always flagged for the reviewer
#   vision_only  the value exists only in an image (gauge, figure): no trusted
#                region, always flagged
#   ambiguous    the quote matched more than once and the label did not decide
Status = Literal["found", "not_found", "vision_only", "ambiguous"]
STATUSES: tuple[str, ...] = ("found", "not_found", "vision_only", "ambiguous")

# Fields the model supplies for each reading.
READING_INPUT_FIELDS: tuple[str, ...] = (
    "field_key",  # the caller's key for the value (for example from its list of fields)
    "kind",  # one of VALUE_KINDS
    "value",  # as printed, always a string; numbers keep their printed form
    "unit",  # as printed, or null
    "collected_date",  # ISO date YYYY-MM-DD, or null
    "reference",  # {"low": number|null, "high": number|null, "text": str|null}, or null
    "page",  # zero-based page the value is on
    "quote",  # short verbatim text from that page containing the label and the value
)

# Optional input fields. A reading may leave them out.
READING_OPTIONAL_FIELDS: tuple[str, ...] = (
    # true when the value is read from a picture, chart or gauge with no printed text.
    # The verifying tool then does not look for the quote: the result is `vision_only`, with
    # no region, and the reviewer is always asked to check it.
    "seen_in_image",
)

# Fields `verify_readings` adds.
READING_RESULT_FIELDS: tuple[str, ...] = (
    "status",  # one of STATUSES
    "source",  # one of SOURCES, or null when status is not_found
    "region",  # an evidence region (regions.evidence_region), or null
    "confidence",  # 0.0 to 1.0, computed from `source` and the match quality
    "flag_reason",  # short reason when the reading must be reviewed, else null
)

# Below this, a reading is flagged for review unless the caller passes its own
# threshold to `verify_readings`.
DEFAULT_REVIEW_CONFIDENCE_THRESHOLD = 0.7


class ReadingError(ValueError):
    """A reading does not match the schema."""


def validate_reading_input(reading: dict[str, Any]) -> None:
    """Check the model-supplied part of a reading. Raises ReadingError."""
    if not isinstance(reading, dict):
        raise ReadingError("a reading must be an object")

    missing = [name for name in READING_INPUT_FIELDS if name not in reading]
    if missing:
        raise ReadingError(f"missing fields: {', '.join(missing)}")

    unknown = [name for name in reading if name not in READING_INPUT_FIELDS and name not in READING_OPTIONAL_FIELDS]
    if unknown:
        raise ReadingError(f"unknown fields: {', '.join(unknown)}")

    if not isinstance(reading["field_key"], str) or not reading["field_key"].strip():
        raise ReadingError("field_key must be a non-empty string")
    if reading["kind"] not in VALUE_KINDS:
        raise ReadingError(f"kind must be one of {', '.join(VALUE_KINDS)}")
    if not isinstance(reading["value"], str):
        raise ReadingError("value must be a string, as printed")
    if reading["unit"] is not None and not isinstance(reading["unit"], str):
        raise ReadingError("unit must be a string or null")

    collected = reading["collected_date"]
    if collected is not None and not _is_iso_date(collected):
        raise ReadingError("collected_date must be YYYY-MM-DD or null")

    reference = reading["reference"]
    if reference is not None:
        if not isinstance(reference, dict) or set(reference) - {"low", "high", "text"}:
            raise ReadingError("reference must be {low, high, text} or null")
        for bound in ("low", "high"):
            if reference.get(bound) is not None and not isinstance(reference[bound], (int, float)):
                raise ReadingError(f"reference.{bound} must be a number or null")
        if reference.get("text") is not None and not isinstance(reference["text"], str):
            raise ReadingError("reference.text must be a string or null")

    page = reading["page"]
    if isinstance(page, bool) or not isinstance(page, int) or page < 0:
        raise ReadingError("page must be a zero-based integer")

    if not isinstance(reading["quote"], str) or not reading["quote"].strip():
        raise ReadingError("quote must be a non-empty string")

    if "seen_in_image" in reading and not isinstance(reading["seen_in_image"], bool):
        raise ReadingError("seen_in_image must be true or false")


def _is_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    year, dash1, month, dash2, day = value[:4], value[4], value[5:7], value[7], value[8:]
    if dash1 != "-" or dash2 != "-" or not (year + month + day).isdigit():
        return False
    return 1 <= int(month) <= 12 and 1 <= int(day) <= 31
