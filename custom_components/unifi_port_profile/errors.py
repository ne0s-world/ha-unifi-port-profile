"""Errors raised by the UniFi API adapter.

The messages never contain hosts, credentials or controller payloads, so they
are safe to show and log. The original error is kept as the cause.
"""


class UnifiApiError(Exception):
    """Base class for all errors of the adapter."""


class CannotConnectError(UnifiApiError):
    """The controller is unreachable, starting, or did not answer in time."""


class CertificateError(CannotConnectError):
    """The controller's TLS certificate was not accepted."""


class AuthenticationError(UnifiApiError):
    """The controller rejected the credentials."""


class MfaRequiredError(AuthenticationError):
    """The account needs a second factor, which is not supported."""


class SessionExpiredError(UnifiApiError):
    """The session ended and aiounifi may not log in again yet."""


class RateLimitedError(UnifiApiError):
    """The controller refuses logins for a while. Retrying extends the lock."""

    retry_after: float = 0
    """Seconds until the adapter sends requests again."""


class PermissionDeniedError(UnifiApiError):
    """The account may not perform the request."""


class InvalidResponseError(UnifiApiError):
    """The controller answered with an error or with unexpected data."""


class WriteError(UnifiApiError):
    """A changing request failed. The original error is the cause."""

    def __init__(self, *, sent: bool, answered: bool) -> None:
        """Initialize with what is known about the request."""
        super().__init__("The controller did not confirm the change")
        self.sent = sent
        """False if the request never left, so nothing can have changed."""
        self.answered = answered
        """Whether the controller refused it, instead of not answering."""
