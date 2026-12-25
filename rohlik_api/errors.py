"""Custom exceptions for the Rohlik.cz API client."""


class RohlikAPIError(Exception):
    """Base exception for all Rohlik API errors."""


class InvalidCredentialsError(RohlikAPIError):
    """Raised when login credentials are invalid."""


class SessionExpiredError(InvalidCredentialsError):
    """Raised when a session cookie is not (or no longer) logged in.

    Only the user can fix this, by logging in to the shop in a browser again and
    providing the new cookie.
    """


class LoginBlockedError(RohlikAPIError):
    """Raised when the shop's API refuses the login itself (status 403).

    Since December 2026 the shops require a browser security check at login. This
    says nothing about the credentials, and trying again does not help.
    """


class APIRequestFailedError(RohlikAPIError):
    """Raised when an API request fails (network or HTTP error)."""
