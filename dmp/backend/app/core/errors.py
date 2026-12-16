"""Domain errors. Messages are user-safe: they must never contain secrets."""


class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ValidationFailed(AppError):
    status_code = 422
    code = "validation_error"


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class ConnectionFailed(AppError):
    """Could not reach / authenticate with an external system."""
    status_code = 502
    code = "connection_failed"


class AuthenticationFailed(ConnectionFailed):
    status_code = 401
    code = "authentication_failed"


class ConnectorError(AppError):
    status_code = 502
    code = "connector_error"


class ConversionError(AppError):
    """A source value could not be converted to its destination type."""
    status_code = 422
    code = "conversion_error"


class TransferCancelled(Exception):
    pass


class TransientError(Exception):
    """Marks a failure as safe to retry (network blip, warehouse starting, ...)."""
