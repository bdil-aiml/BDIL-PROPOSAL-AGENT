"""Application-layer exception carrying a normalized ApplicationError DTO."""

from __future__ import annotations

from typing import Any, Mapping

from ..contracts import ApplicationError
from .error_mapper import map_error


class ApplicationException(Exception):
    def __init__(self, error: ApplicationError) -> None:
        self.error = error
        super().__init__(error.code + ": " + error.message)


def raise_app_error(
    code: str,
    *,
    message: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    raise ApplicationException(map_error(code, message=message, details=details))
