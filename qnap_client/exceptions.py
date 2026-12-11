"""Exceptions for the qnap-client library."""

from __future__ import annotations


class QnapError(Exception):
    """Base exception for all qnap-client errors."""


class QnapAuthError(QnapError):
    """Authentication failed — bad credentials or session expired."""


class QnapPermissionError(QnapError):
    """The authenticated account lacks permission for the request (HTTP 403)."""


class QnapConnectionError(QnapError):
    """Could not connect to the NAS."""


class QnapTimeoutError(QnapError):
    """Request to the NAS timed out."""


class QnapAPIError(QnapError):
    """NAS returned an unexpected or malformed response.

    ``http_status`` is set when the failure came from an HTTP status code
    (as opposed to a parse failure), so callers can branch on it (e.g. a
    404 after a container is recreated) without string-matching the message.
    """

    def __init__(self, *args: object, http_status: int | None = None) -> None:
        super().__init__(*args)
        self.http_status = http_status
