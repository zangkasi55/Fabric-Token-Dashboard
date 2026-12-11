"""Exception types. Messages never carry secrets or raw API bodies."""


class TokenDashboardError(Exception):
    exit_code = 1


class ConfigError(TokenDashboardError):
    exit_code = 2


class SafetyError(TokenDashboardError):
    """A request or value was refused by a safety guard."""


class TransportError(TokenDashboardError):
    """Network-level failure (DNS, TLS, timeout, connection reset)."""


class HttpError(TokenDashboardError):
    def __init__(self, service, status, code="", message="", request_id=""):
        self.service = service
        self.status = status
        self.code = code or ""
        self.request_id = request_id or ""
        text = f"{service} request failed with HTTP {status}"
        if code:
            text += f" ({code})"
        if message:
            text += f": {message}"
        if request_id:
            text += f" [request id {request_id}]"
        super().__init__(text)


class AuthError(TokenDashboardError):
    pass


class ConflictError(TokenDashboardError):
    """An existing Fabric item cannot be safely reused."""


class SourceError(TokenDashboardError):
    """Source data was missing, partial or malformed; nothing was replaced."""


class DataValidationError(TokenDashboardError):
    pass
