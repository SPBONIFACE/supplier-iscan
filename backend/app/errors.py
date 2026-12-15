"""Shared error answers (openapi.yaml components/responses): 422 ValidationFailed, 503
ServiceUnavailable. 401 Unauthorized is an HTTPException with a generic `detail`.

No answer ever contains a stack trace, a connection string or a submitted value.
"""

import logging
import uuid
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError

from app.db import DatabaseUnavailable

logger = logging.getLogger(__name__)

INVALID_REQUEST = "The request is not valid."
NOT_FOUND = "Not found."
SERVICE_UNAVAILABLE = "The service is temporarily unavailable. Please try again in a few minutes."

_MAX_FIELD_NAME_LENGTH = 64


def _field(location: Sequence[Any]) -> str:
    # ("body", "email") -> "email"; ("body",) -> "body"
    parts = [str(part) for part in location if part != "body"]
    return (parts[-1] if parts else "body")[:_MAX_FIELD_NAME_LENGTH]


def _message(field: str, error_type: str) -> str:
    if field == "body":
        return "The request body must be a JSON object."
    label = field.replace("_", " ").capitalize()
    if error_type in {"missing", "string_too_short"}:
        return f"{label} is required."
    if error_type == "string_too_long":
        return f"{label} is too long."
    if error_type == "extra_forbidden":
        return f"{label} is not an accepted field."
    return f"{label} is not valid."


def validation_errors(errors: Sequence[Any]) -> list[dict[str, str]]:
    """Field and message only: pydantic's `input` (the submitted value) is dropped."""
    result: list[dict[str, str]] = []
    for error in errors:
        error_type = str(error.get("type", ""))
        # Malformed JSON: the location is a character position, not a field.
        field = "body" if error_type == "json_invalid" else _field(error.get("loc", ()))
        item = {"field": field, "message": _message(field, error_type)}
        if item not in result:
            result.append(item)
    return result or [{"field": "body", "message": "The request body must be a JSON object."}]


def not_found() -> HTTPException:
    """The one 404 (components/responses/NotFound): the same for "absent" and "not yours"."""
    return HTTPException(status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def parse_resource_id(raw: str) -> uuid.UUID:
    """A path id; anything that is not a UUID answers 404, exactly as an unknown id."""
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise not_found() from None


class InvalidField(Exception):
    """A check made in the endpoint (not by pydantic) failed: answered with 422 ValidationFailed.

    The message must never contain the submitted value.
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(field)
        self.field = field
        self.message = message


async def _on_invalid_field(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, InvalidField)  # noqa: S101 - registered for this type
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "detail": INVALID_REQUEST,
            "errors": [{"field": error.field, "message": error.message}],
        },
    )


class RunRefusedError(Exception):
    """New work is refused by a limit (#29): answered with 403 RunRefused {detail, reason}."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


async def _on_run_refused(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RunRefusedError)  # noqa: S101 - registered for this type
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": error.detail, "reason": error.reason},
    )


DELETION_PENDING_REASON = "deletion_pending"
DELETION_PENDING = (
    "A deletion of your organisation's data is in progress. Try again once it has finished."
)


class DeletionPendingError(Exception):
    """A deletion of the organisation's data is pending (#43): answered with 409 DeletionPending
    {detail, reason, request_id}."""

    def __init__(self, request_id: uuid.UUID) -> None:
        super().__init__(DELETION_PENDING_REASON)
        self.request_id = request_id


async def _on_deletion_pending(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, DeletionPendingError)  # noqa: S101 - registered for this type
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "detail": DELETION_PENDING,
            "reason": DELETION_PENDING_REASON,
            "request_id": str(error.request_id),
        },
    )


async def _on_validation_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101 - registered for this type
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": INVALID_REQUEST, "errors": validation_errors(error.errors())},
    )


async def _on_database_unavailable(request: Request, error: Exception) -> JSONResponse:
    # The error type only: the message can contain the connection string.
    logger.warning("Database unavailable: %s", type(error).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"detail": SERVICE_UNAVAILABLE}
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _on_validation_error)
    app.add_exception_handler(InvalidField, _on_invalid_field)
    app.add_exception_handler(RunRefusedError, _on_run_refused)
    app.add_exception_handler(DeletionPendingError, _on_deletion_pending)
    for error_type in (DatabaseUnavailable, OperationalError, InterfaceError):
        app.add_exception_handler(error_type, _on_database_unavailable)
