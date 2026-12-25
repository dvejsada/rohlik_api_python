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
    endpoints with empty, anonymous data. So the session is verified by looking
    for data that only a logged-in account has, on first use and again whenever
    the last check is older than ``VERIFY_INTERVAL``.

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

    @property
    def uses_session_cookie(self) -> bool:
        """Whether this is a session taken over from a browser."""
        return True

    async def login(self) -> dict[str, Any]:
        """Verify the session. No login request is ever sent.

        Returns:
            dict: A reply shaped like the login response. ``data.user`` is
            always None, because the shop reports the user only when logging in.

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

            address_id, logged_in = await self._probe()
            if not logged_in:
                self._reset_session()
                raise SessionExpiredError(
                    "The session is not logged in. Log in to the shop in a browser "
                    "and provide the new session cookie."
                )

            if address_id is not None:
                self._address_id = address_id
            self._is_logged_in = True
            self._verified_at = self._clock()
            address = {"id": self._address_id} if self._address_id is not None else None
            self._login_response = {
                "status": 200,
                "messages": [],
                "data": {"user": None, "address": address},
            }
            return self._login_response

    async def ensure_logged_in(self) -> None:
        """Verify the session unless that was done recently."""
        if (
            not self._is_logged_in
            or self._verified_at is None
            or self._clock() - self._verified_at >= VERIFY_INTERVAL
        ):
            await self.login()

    async def relogin(self) -> dict[str, Any]:
        """A rejected session cannot be renewed without the user.

        Raises:
            SessionExpiredError: Always.
        """
        self._reset_session()
        raise SessionExpiredError("The shop rejected the session (HTTP 401).")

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

    async def _probe(self) -> tuple[int | None, bool]:
        """Look for data that only a logged-in account has.

        Nearly every account has a saved address, so this usually takes one
        request. An account with no address, no past order and no reusable-bags
        record cannot be told apart from an anonymous session.

        Returns:
            The delivery address ID, if there is one, and whether the session
            is logged in.
        """
        reply = await self._get(Endpoints.DELIVERY_ADDRESS_LIST)
        entries = reply.get("data") if isinstance(reply, dict) else None
        if isinstance(entries, list) and entries:
            addresses = [
                entry["address"]
                for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("address"), dict)
            ]
            addresses.sort(key=lambda address: not address.get("isDeliveredTo"))
            ids = [address["id"] for address in addresses if address.get("id") is not None]
            return (ids[0] if ids else None), True

        orders = await self._get(Endpoints.LAST_ORDER)
        if isinstance(orders, list) and orders:
            return None, True

        bags = await self._get(Endpoints.BAGS)
        return None, isinstance(bags, dict) and bags.get("editable") is True

    async def _get(self, endpoint: str) -> Any:
        """Fetch JSON; a failure must never look like an expired session."""
        try:
            response = await self._http.get(endpoint)
            response.raise_for_status()
            return response.json()
        except _CHECK_ERRORS as err:
            raise APIRequestFailedError(f"Could not check the session: {err}") from err
