"""The one error type this library raises on purpose.

Each error carries a short code, a message for a person, whether trying again may help, and
details. An application maps it onto its own error type: the fields are the same shape on
purpose, so the mapping is one line.
"""

from __future__ import annotations

from typing import Any, Literal

ErrorCode = Literal[
    "INVALID_PATH",
    "UNSUPPORTED_PDF",
    "PROCESSING_LIMIT",
    "DEPENDENCY_UNAVAILABLE",
    "INVALID_RULE",
]


class PdfEvidenceError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "details": self.details,
            }
        }
