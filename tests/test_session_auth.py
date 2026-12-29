"""Tests for using a browser session cookie instead of logging in."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from rohlik_api import (
    SITES,
    APIRequestFailedError,
    Endpoints,
    InvalidCredentialsError,
    RohlikAPI,
    SessionExpiredError,
)
from rohlik_api.services.base import CHANGE_MAX_AGE
from rohlik_api.session_auth import VERIFY_INTERVAL, parse_session_cookie

COOKIE = "S3cretSessionValue"
ACCOUNT = {"user": {"id": 7, "name": "Test User"}, "address": {"id": 2}}
ANONYMOUS = {"user": None, "address": None, "isAuthenticated": False}


class Shop:
    """A fake shop: anonymous sessions get empty data, never an error."""

    def __init__(self):
        self.valid = {COOKIE}
        self.account = ACCOUNT
        self.fail_status = None
        self.refuse = set()
        self.requests = []

    async def handle(self, request):
        sent = request.cookies.get("PHPSESSION")
        self.requests.append((request.method, request.path, sent))
        if self.fail_status:
            return web.json_response({"status": self.fail_status}, status=self.fail_status)
        logged_in = sent in self.valid
        path = request.path
        if path in self.refuse:
            return web.json_response({"status": 401}, status=401)
        if path == Endpoints.USER:
            data = self.account if logged_in else ANONYMOUS
            body = {"status": 200, "messages": None, "data": data}
        elif path == Endpoints.DELIVERY_ADDRESS_LIST:
            body = {"status": 200, "data": [{"address": {"id": 3, "isDeliveredTo": True}}]}
        elif path == Endpoints.CART:
            body = {"status": 200, "data": {"totalPrice": 10, "items": {}}}
        else:
            body = {"status": 200, "messages": [], "data": {"query": dict(request.query)}}
        response = web.json_response(body)
        # Like the real shop: echo any session back with a new expiry date.
        response.set_cookie("PHPSESSION", sent or "anonymous", max_age=2592000, path="/")
        return response

    def count(self, path):
        return sum(1 for _, requested, _ in self.requests if requested == path)


@pytest.fixture
async def shop():
    fake = Shop()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        yield fake


@pytest.fixture
async def client(shop):
    # unsafe=True lets the jar keep cookies for the test server's IP address.
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as session:
        yield RohlikAPI.from_session_cookie(COOKIE, base_url=shop.url, session=session)


def advance(client, seconds):
    """Move the auth manager's clock forward."""
    before = client._auth._clock
    client._auth._clock = lambda: before() + seconds


class TestParseSessionCookie:
    """Tests for the accepted ways to paste a cookie."""

    @pytest.mark.parametrize(
        "text",
        [
            "abc123",
            "  abc123\n",
            "abc123;",
            "PHPSESSION=abc123",
            "Cookie: PHPSESSION=abc123",
            "cookie: _ga=GA1.2; PHPSESSION=abc123; other=x=y",
        ],
    )
    def test_accepted_forms(self, text):
        morsel = parse_session_cookie(text)
        assert (morsel.key, morsel.value, morsel.coded_value) == ("PHPSESSION", "abc123", "abc123")

    def test_shop_specific_name(self):
        name = SITES["de"].session_cookie
        assert parse_session_cookie("abc", name).key == "PHPSESSION_de-production"
        header = "PHPSESSION=wrong; PHPSESSION_de-production=right"
        assert parse_session_cookie(header, name).value == "right"

    @pytest.mark.parametrize(
        "text", ["", "   ", "PHPSESSION=", "_ga=GA1.2; x=y", "foo=bar", "a b", "ab\r\nX-Evil: 1"]
    )
    def test_rejected(self, text):
        with pytest.raises(ValueError):
            parse_session_cookie(text)

    def test_error_does_not_leak_the_value(self):
        with pytest.raises(ValueError) as err:
            parse_session_cookie("PHPSESSION=secret value")
        assert "secret" not in str(err.value)


class TestClient:
    """Tests for RohlikAPI.from_session_cookie."""

    def test_cookie_scope(self):
        """The cookie belongs to the shop's domain and needs HTTPS."""
        for site in SITES.values():
            client = RohlikAPI.from_session_cookie("abc", base_url=site.base_url)
            morsel = client._auth._cookie
            assert morsel.key == site.session_cookie
            assert morsel["domain"] == site.base_url.removeprefix("https://www.")
            assert morsel["secure"]

    async def test_cookie_is_not_sent_elsewhere(self):
        client = RohlikAPI.from_session_cookie("abc")
        client._auth._install_cookie()
        jar = client.session.cookie_jar
        from yarl import URL

        assert jar.filter_cookies(URL("https://www.rohlik.cz/api"))["PHPSESSION"].value == "abc"
        assert not jar.filter_cookies(URL("https://example.com/"))
        assert not jar.filter_cookies(URL("http://www.rohlik.cz/"))
        await client.close()

    async def test_uses_the_session_without_logging_in(self, shop, client):
        async with client:
            assert client.is_logged_in
            assert client.address_id == 2
            assert client.user_id == 7
            await client.cart.get_content()
        assert Endpoints.LOGIN not in [path for _, path, _ in shop.requests]
        assert {sent for _, _, sent in shop.requests} == {COOKIE}

    async def test_close_does_not_log_out(self, shop, client):
        await client.login()
        await client.close()
        assert Endpoints.LOGOUT not in [path for _, path, _ in shop.requests]
        assert not client.is_logged_in
        assert len(client.session.cookie_jar) == 0

    async def test_can_be_used_again_after_close(self, shop, client):
        await client.login()
        await client.close()
        await client.login()
        assert client.is_logged_in

    async def test_replaces_a_stale_cookie_in_the_jar(self, shop, client):
        """A cookie left by an anonymous response does not win over ours."""
        async with client.session.get(shop.url + Endpoints.CART):
            pass
        await client.login()
        assert client.is_logged_in

    async def test_get_data(self, shop, client):
        data = await client.get_data()
        assert data["login"]["data"] == ACCOUNT
        assert data["cart"].total_price == 10
        query = data["next_delivery_slot"]["data"]["query"]
        assert (query["userId"], query["addressId"]) == ("7", "2")

    async def test_cookie_is_not_logged(self, shop, client, caplog):
        caplog.set_level(logging.DEBUG)
        await client.get_data()
        shop.valid.clear()
        with pytest.raises(SessionExpiredError) as err:
            await client.get_data()
        assert COOKIE not in caplog.text + str(err.value) + repr(client) + repr(client._auth)


class TestLoggedInCheck:
    """Tests for telling a logged-in session from an anonymous one."""

    async def test_anonymous_session_is_rejected(self, shop, client):
        shop.valid.clear()
        with pytest.raises(SessionExpiredError):
            await client.login()
        assert not client.is_logged_in
        assert issubclass(SessionExpiredError, InvalidCredentialsError)

    async def test_account_without_address(self, shop, client):
        """The address then comes from the address list and is kept."""
        shop.account = {**ACCOUNT, "address": None}
        await client.login()
        assert client.is_logged_in
        assert client.address_id is None
        await client.delivery.get_next_slots()
        await client.login()
        assert client.address_id == 3

    @pytest.mark.parametrize("reply", [[], {"status": 200}, {"status": 200, "data": None}])
    async def test_unexpected_reply_is_not_an_expired_session(self, client, monkeypatch, reply):
        response = MagicMock()
        response.json.return_value = reply
        monkeypatch.setattr(client._http, "get", AsyncMock(return_value=response))
        with pytest.raises(APIRequestFailedError):
            await client.login()

    @pytest.mark.parametrize("status", [403, 429, 500])
    async def test_failed_check_is_not_an_expired_session(self, shop, client, status):
        shop.fail_status = status
        with pytest.raises(APIRequestFailedError):
            await client.login()

    async def test_failed_recheck_keeps_the_session(self, shop, client):
        await client.login()
        shop.fail_status = 500
        with pytest.raises(APIRequestFailedError):
            await client.get_data()
        shop.fail_status = None
        await client.get_data()
        assert client.is_logged_in

    async def test_http_401_means_expired(self, shop, client):
        shop.fail_status = 401
        with pytest.raises(SessionExpiredError):
            await client.login()


class TestExpiry:
    """Tests for noticing that a session ended while in use."""

    async def test_get_data_notices_at_once(self, shop, client):
        await client.get_data()
        shop.valid.clear()
        with pytest.raises(SessionExpiredError):
            await client.get_data()

    async def test_other_calls_check_again_after_the_interval(self, shop, client):
        await client.cart.get_content()
        advance(client, VERIFY_INTERVAL - 10)
        await client.cart.get_content()
        assert shop.count(Endpoints.USER) == 1

        shop.valid.clear()
        advance(client, 20)
        with pytest.raises(SessionExpiredError):
            await client.cart.get_content()

    async def test_one_refused_endpoint_does_not_end_the_session(self, shop, client):
        """A 401 on an optional endpoint costs a check, like a password login."""
        shop.refuse = {Endpoints.PREMIUM_PROFILE}
        data = await client.get_data()
        assert data["premium_profile"] is None
        assert data["cart"] is not None
        assert client.is_logged_in
        assert shop.count(Endpoints.USER) == 2

    async def test_401_on_an_ended_session(self, shop, client):
        await client.login()
        shop.valid.clear()
        shop.refuse = {Endpoints.CART}
        with pytest.raises(SessionExpiredError):
            await client.cart.get_content()
        assert not client.is_logged_in

    @pytest.mark.parametrize("change", ["add", "delete"])
    async def test_cart_change_never_uses_an_ended_session(self, shop, client, change):
        """The shop would accept it and change an anonymous cart."""
        await client.cart.get_content()
        shop.valid.clear()
        advance(client, CHANGE_MAX_AGE + 1)
        with pytest.raises(SessionExpiredError):
            if change == "add":
                await client.cart.add_items([{"product_id": 1, "quantity": 1}])
            else:
                await client.cart.delete_item("1")
        assert {method for method, _, _ in shop.requests} == {"GET"}

    async def test_ended_session_is_not_taken_for_no_orders(self, shop, client):
        """With a small session_max_age, an ended session raises instead."""
        await client.orders.get_upcoming()
        shop.valid.clear()
        advance(client, 60)
        # The default interval still trusts the last check, so the shop is asked.
        await client.orders.get_upcoming()
        assert shop.count(Endpoints.NEXT_ORDER) == 2
        with pytest.raises(SessionExpiredError):
            await client.orders.get_upcoming(session_max_age=5)
        assert shop.count(Endpoints.NEXT_ORDER) == 2

    async def test_cart_changes_in_a_row_share_one_check(self, shop, client):
        for item in ("1", "2", "3"):
            await client.cart.delete_item(item)
        assert shop.count(Endpoints.USER) == 1

    async def test_parallel_calls_share_one_check(self, shop, client):
        await asyncio.gather(*(client.cart.get_content() for _ in range(5)))
        assert shop.count(Endpoints.USER) == 1
