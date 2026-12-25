"""Authentication with a session cookie taken from a browser login."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from http.cookies import Morsel, SimpleCookie
from typing import Any

from yarl import URL

from .auth import AuthManager
from .endpoints import Endpoints
from .errors import APIRequestFailedError, SessionExpiredError
from .http_client import HTTP_ERRORS, HttpClient
from .sites import DEFAULT_SESSION_COOKIE, SITES

#: How long a verified session is trusted before it is checked again, in seconds.
VERIFY_INTERVAL = 300.0

# Request failures plus an unparseable body.
_CHECK_ERRORS: tuple[type[Exception], ...] = (*HTTP_ERRORS, ValueError)

# Characters a cookie value may contain (RFC 6265 cookie-octet).
_COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]+")


def parse_session_cookie(cookie: str, default_name: str = DEFAULT_SESSION_COOKIE) -> Morsel[str]:
    """Extract the shop's session cookie from what a user copied from a browser.

    Args:
        cookie: The bare cookie value, a ``name=value`` pair or a whole
            ``Cookie`` request header.
        default_name: Cookie name used when only the bare value is given.

    Raises:
        ValueError: If there is no usable session cookie in ``cookie``. The
            message never contains the value.
    """
    text = re.sub(r"^cookie:\s*", "", cookie.strip(), flags=re.IGNORECASE)
    pairs = [part.strip().partition("=") for part in text.split(";") if part.strip()]
    found = [(name, value) for name, _, value in pairs if name.startswith(DEFAULT_SESSION_COOKIE)]
    if found:
        # Prefer this shop's own cookie name if several are present.
        name, value = next((pair for pair in found if pair[0] == default_name), found[0])
    elif len(pairs) == 1 and not pairs[0][2]:
        name, value = default_name, text.rstrip(";").strip()
    else:
        raise ValueError(f"No {default_name} cookie found")

    value = value.strip()
    if not _COOKIE_VALUE.fullmatch(value):
        raise ValueError("The session cookie is empty or contains invalid characters")

    morsel: Morsel[str] = Morsel()
    morsel.set(name, value, value)
    return morsel


class SessionAuthManager(AuthManager):
    """Uses an existing browser session instead of logging in.

    The shop never answers 401 for an expired session: it serves the same
    endpoints with empty, anonymous data. So the session is verified by asking
    which account it belongs to, on first use and again whenever the last check
    is older than ``VERIFY_INTERVAL``.

    Args:
        http_client: The HTTP client instance to use for requests.
        cookie: The session cookie, see :func:`parse_session_cookie`.
        clock: Monotonic clock, replaceable in tests.
    """

    def __init__(
        self,
        http_client: HttpClient,
        cookie: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        url = URL(http_client.base_url)
        name = next(
            (s.session_cookie for s in SITES.values() if s.base_url == http_client.base_url),
            DEFAULT_SESSION_COOKIE,
        )
        morsel = parse_session_cookie(cookie, name)
        # The same attributes the shop uses, so that a cookie it sets later
        # replaces this one in the jar instead of being sent next to it.
        morsel["domain"] = (url.host or "").removeprefix("www.")
        morsel["path"] = "/"
        morsel["secure"] = url.scheme == "https"

        self._http = http_client
        self._url = url
        self._cookie = morsel
        self._clock = clock
        self._verified_at: float | None = None
        self._verify_lock = asyncio.Lock()
        self._reset_session()

    async def login(self) -> dict[str, Any]:
        """Verify the session. No login request is ever sent.

        Returns:
            dict: The account behind the session, in the shape of the login
            response (``data.user``, ``data.address``).

        Raises:
            SessionExpiredError: If the session is not (or no longer) logged in.
            APIRequestFailedError: If the session could not be checked.
        """
        started = self._clock()
        async with self._verify_lock:
            # Another task finished a check while this one waited for the lock.
            if (
                self._is_logged_in
                and self._verified_at is not None
                and self._verified_at >= started
            ):
                return self._login_response

            if not self._is_logged_in:
                self._install_cookie()

            reply = await self._fetch_account()
            data = reply["data"]
            user_id = (data.get("user") or {}).get("id")
            if user_id is None:
                self._reset_session()
                raise SessionExpiredError(
                    "The session is not logged in. Log in to the shop in a browser "
                    "and provide the new session cookie."
                )

            self._user_id = user_id
            # Keep an address resolved from the address list if there is none here.
            self._address_id = (data.get("address") or {}).get("id") or self._address_id
            self._is_logged_in = True
            self._verified_at = self._clock()
            self._login_response = reply
            return reply

    async def ensure_logged_in(self, max_age: float | None = None) -> None:
        """Verify the session unless that was done in the last ``max_age`` seconds.

        The default is ``VERIFY_INTERVAL``.
        """
        if max_age is None:
            max_age = VERIFY_INTERVAL
        if (
            not self._is_logged_in
            or self._verified_at is None
            or self._clock() - self._verified_at >= max_age
        ):
            await self.login()

    async def relogin(self) -> dict[str, Any]:
        """Check the session after a request was answered with HTTP 401.

        One endpoint may refuse a request while the session is fine, so only the
        account check decides whether it has ended.

        Raises:
            SessionExpiredError: If the session is no longer logged in.
            APIRequestFailedError: If the session could not be checked.
        """
        self._verified_at = None
        return await self.login()

    async def logout(self) -> None:
        """Forget the session locally, leaving it logged in at the shop.

        Logging out would end the session for good, and only the user can
        create a new one.
        """
        self._reset_session()
        name, domain = self._cookie.key, self._cookie["domain"]
        if not self._http.is_closed:
            self._http.session.cookie_jar.clear(
                lambda morsel: morsel.key == name and morsel["domain"].lstrip(".") == domain
            )

    def _reset_session(self) -> None:
        super()._reset_session()
        self._verified_at = None

    def _install_cookie(self) -> None:
        """Put the cookie in the jar, which limits it to the shop's own domain."""
        cookies: SimpleCookie = SimpleCookie()
        cookies[self._cookie.key] = self._cookie
        self._http.session.cookie_jar.update_cookies(cookies, self._url)

    async def _fetch_account(self) -> dict[str, Any]:
        """Fetch the account; a failure must never look like an expired session."""
        try:
            response = await self._http.get(Endpoints.USER)
            if response.status == 401:
                self._reset_session()
                raise SessionExpiredError("The shop rejected the session (HTTP 401).")
            response.raise_for_status()
            reply = response.json()
        except _CHECK_ERRORS as err:
            raise APIRequestFailedError(f"Could not check the session: {err}") from err
        if not isinstance(reply, dict) or not isinstance(reply.get("data"), dict):
            raise APIRequestFailedError("Could not check the session: unexpected reply")
        return reply
