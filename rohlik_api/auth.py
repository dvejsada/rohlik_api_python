"""Authentication manager for Rohlik.cz API."""

from __future__ import annotations

import logging
from typing import Any

from .endpoints import Endpoints
from .errors import (
    APIRequestFailedError,
    InvalidCredentialsError,
    LoginBlockedError,
    RohlikAPIError,
)
from .helpers import mask_data
from .http_client import HTTP_ERRORS, HttpClient

_LOGGER = logging.getLogger(__name__)


class AuthManager:
    """Manages authentication state for Rohlik.cz API.

    This class handles login, logout, and session management.

    Args:
        http_client: The HTTP client instance to use for requests
        username: Email address used for Rohlik.cz login
        password: Password for Rohlik.cz account
    """

    def __init__(
        self,
        http_client: HttpClient,
        username: str,
        password: str,
    ):
        if not username or not password:
            raise ValueError("Username and password are required")

        self._http = http_client
        self._username = username
        self._password = password

        self._is_logged_in: bool = False
        self._user_id: int | None = None
        self._address_id: int | None = None
        self._login_response: dict[str, Any] = {}

    @property
    def is_logged_in(self) -> bool:
        """Check if currently logged in."""
        return self._is_logged_in

    @property
    def user_id(self) -> int | None:
        """Get the current user ID."""
        return self._user_id

    @property
    def address_id(self) -> int | None:
        """Get the current address ID."""
        return self._address_id

    @address_id.setter
    def address_id(self, value: int | None) -> None:
        """Set the address ID.

        Used to cache an address resolved from the delivery-address list when
        the login response did not include one (the API does not always
        provide an address on login).
        """
        self._address_id = value

    async def login(self) -> dict[str, Any]:
        """Authenticate with the Rohlik.cz service.

        If already logged in, returns the cached login response from the most
        recent successful login without making a new request.

        Returns:
            dict: The JSON response containing authentication data

        Raises:
            InvalidCredentialsError: If credentials are invalid
            LoginBlockedError: If the shop refuses the login (HTTP 403)
            APIRequestFailedError: If the login request fails
        """
        if self._is_logged_in:
            _LOGGER.debug("Already logged in, skipping login request")
            return self._login_response

        login_data = {"email": self._username, "password": self._password, "name": ""}

        try:
            response = await self._http.post(Endpoints.LOGIN, json=login_data)
            try:
                login_response: dict[str, Any] = response.json()
            except ValueError as err:
                # Not the API's own answer, e.g. an HTML page of the bot protection.
                # That may be temporary, so it is not a LoginBlockedError.
                raise RohlikAPIError(
                    f"Unexpected reply to the login (HTTP {response.status})"
                ) from err

            if login_response.get("status") != 200:
                messages = login_response.get("messages", [])
                if login_response.get("status") == 401:
                    error_msg = (
                        messages[0].get("content", "Invalid credentials")
                        if messages
                        else "Invalid credentials"
                    )
                    raise InvalidCredentialsError(error_msg)
                error_msg = (
                    messages[0].get("content", "Unknown error") if messages else "Unknown error"
                )
                if login_response.get("status") == 403:
                    raise LoginBlockedError(f"The shop refused the login: {error_msg}")
                raise RohlikAPIError(f"Unknown error occurred during login: {error_msg}")

            self._is_logged_in = True
            self._login_response = login_response

            # Extract user and address IDs. ``address`` may be explicitly null
            # in the response, so guard with ``or {}``.
            data = login_response.get("data", {})
            self._user_id = data.get("user", {}).get("id")
            self._address_id = (data.get("address") or {}).get("id")
            if self._address_id is None:
                _LOGGER.debug(
                    "No address ID in login data. Login response: %s",
                    mask_data(login_response),
                )

            return login_response

        except HTTP_ERRORS as err:
            raise APIRequestFailedError(
                f"Cannot connect to website! Check your internet connection "
                f"and try again: {err}"
            ) from err

    async def logout(self) -> None:
        """Log out from the Rohlik.cz service.

        Raises:
            RohlikAPIError: If logout fails
            APIRequestFailedError: If the request fails
        """
        if not self._is_logged_in:
            _LOGGER.debug("Not logged in, skipping logout request")
            return

        try:
            response = await self._http.post(Endpoints.LOGOUT)
            logout_response = response.json()

            if logout_response.get("status") != 200:
                raise RohlikAPIError(f"Unknown error occurred during logout: {logout_response}")

            self._reset_session()

        except HTTP_ERRORS as err:
            self._reset_session()  # Reset state even on error
            raise APIRequestFailedError(
                f"Cannot connect to website! Check your internet connection "
                f"and try again: {err}"
            ) from err

    async def ensure_logged_in(self, max_age: float | None = None) -> None:
        """Ensure the client is logged in, login if not.

        Args:
            max_age: How old the last check of a browser session may be, in
                seconds. Has no effect on a password login.
        """
        if not self._is_logged_in:
            await self.login()

    async def relogin(self) -> dict[str, Any]:
        """Force a fresh login after a session expiry (HTTP 401).

        Clears the cached session state so :meth:`login` performs a new request
        instead of returning the stale cached response, then logs in again.

        Returns:
            dict: The JSON response from the new login.
        """
        self._reset_session()
        return await self.login()

    def _reset_session(self) -> None:
        """Clear all session state so the next login re-fetches it.

        User and address IDs are cleared too, so that reusing the same instance
        across logins picks up a changed delivery address instead of keeping a
        stale value.
        """
        self._is_logged_in = False
        self._user_id = None
        self._address_id = None
        self._login_response = {}
