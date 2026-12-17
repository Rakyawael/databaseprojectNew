"""
errors.py - our own error types.

The services raise these when a business rule fails. main.py turns each
one into an HTTP response with the right status code, so the route
functions do not need try/except blocks.
"""


class AppError(Exception):
    """Base class for all expected (business) errors."""

    status_code = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class BadRequestError(AppError):
    """The request breaks a business rule (e.g. warehouse is closed)."""

    status_code = 400


class NotFoundError(AppError):
    """A customer / product / warehouse / order does not exist."""

    status_code = 404


class ConflictError(AppError):
    """The request conflicts with the current data (409)."""

    status_code = 409


class OutOfStockError(ConflictError):
    """Not enough units in the warehouse for this order / transfer."""


class IdempotencyKeyReusedError(AppError):
    """The same idempotency key was sent with a DIFFERENT request body."""

    status_code = 422
