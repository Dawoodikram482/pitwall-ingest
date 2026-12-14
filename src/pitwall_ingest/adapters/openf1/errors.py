"""Errors raised by the OpenF1 client."""


class OpenF1Error(Exception):
    """Base class for every OpenF1 client error."""


class OpenF1RequestError(OpenF1Error):
    """OpenF1 rejected the request itself (4xx other than 404 and 429); not retried."""

    def __init__(self, endpoint: str, status: int, detail: str) -> None:
        """Record which request failed and why."""
        self.endpoint = endpoint
        self.status = status
        self.detail = detail
        super().__init__(f"OpenF1 rejected {endpoint} (HTTP {status}): {detail}")


class OpenF1UnavailableError(OpenF1Error):
    """OpenF1 kept failing (timeouts, 5xx, 429) until the retries ran out."""

    def __init__(self, endpoint: str, attempts: int, reason: str) -> None:
        """Record which request failed, how often it was tried and the last reason."""
        self.endpoint = endpoint
        self.attempts = attempts
        self.reason = reason
        super().__init__(f"OpenF1 {endpoint} failed after {attempts} attempts: {reason}")


class OpenF1ResponseError(OpenF1Error):
    """OpenF1 answered, but with data that does not match the expected shape."""

    def __init__(self, endpoint: str, detail: str) -> None:
        """Record which response could not be parsed."""
        self.endpoint = endpoint
        super().__init__(f"OpenF1 {endpoint} returned unexpected data: {detail}")
