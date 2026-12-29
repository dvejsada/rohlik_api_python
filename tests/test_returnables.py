"""Tests for declaring the reusable bags to return with an upcoming order."""

from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from rohlik_api import APIRequestFailedError, HttpClient, ReturnablesDeclaration
from rohlik_api.auth import AuthManager
from rohlik_api.endpoints import Endpoints
from rohlik_api.errors import SessionExpiredError
from rohlik_api.services import OrderService
from rohlik_api.services.base import CHANGE_MAX_AGE

ORDER_ID = 1000000001
CONFIRMATION = {
    "title": "Hotovo, uvidíme se u dveří!",
    "desc": "Váš seznam tašek k vrácení je připraven.\nDoručení 29.12., 07:30–07:45",
    "totalDeclaredRefundAmount": None,
    "currency": "CZK",
}


@pytest.fixture
def auth():
    """An auth manager that is logged in."""
    manager = MagicMock(spec=AuthManager)
    manager.ensure_logged_in = AsyncMock()
    return manager


@pytest.fixture
async def shop(auth):
    """An order service talking HTTP to a fake shop with a settable answer."""
    seen = []
    answer = {"status": 200, "json": CONFIRMATION}

    async def declare(request):
        seen.append(await request.json())
        if "text" in answer:
            return web.Response(status=answer["status"], text=answer["text"])
        return web.json_response(answer["json"], status=answer["status"])

    app = web.Application()
    app.router.add_put(Endpoints.RETURNABLES_DECLARATION, declare)
    async with TestServer(app) as server, HttpClient(str(server.make_url(""))) as http:
        yield OrderService(http, auth), answer, seen


async def test_sends_the_app_request_and_returns_the_confirmation(shop, auth):
    """The body matches what the shop's own form sends."""
    service, _, seen = shop
    result = await service.declare_returnables(ORDER_ID, {85: 7})

    assert seen == [{"orderId": ORDER_ID, "items": [{"typeId": 85, "quantity": 7}]}]
    assert result == ReturnablesDeclaration(
        title=CONFIRMATION["title"],
        description=CONFIRMATION["desc"],
        total_refund=None,
        currency="CZK",
    )
    # An ended session must be noticed before the change, as for the cart.
    auth.ensure_logged_in.assert_awaited_once_with(CHANGE_MAX_AGE)


async def test_several_types_and_zero(shop):
    """Every type is sent, zero included."""
    service, _, seen = shop
    await service.declare_returnables(ORDER_ID, {85: 0, 90: 2})
    assert seen[0]["items"] == [{"typeId": 85, "quantity": 0}, {"typeId": 90, "quantity": 2}]


@pytest.mark.parametrize(
    ("refund", "expected"),
    [(20, 20.0), (12.5, 12.5), ({"amount": 30, "currency": "CZK"}, 30.0), ("x", None)],
)
def test_refund_shapes(refund, expected):
    """A plain amount and an amount object both work."""
    declaration = ReturnablesDeclaration.from_api(
        {**CONFIRMATION, "totalDeclaredRefundAmount": refund}
    )
    assert declaration.total_refund == expected


async def test_refusal_carries_the_shop_message(shop):
    """The user sees why the shop refused."""
    service, answer, _ = shop
    answer.update(
        status=400, json={"status": 400, "messages": [{"content": "Objednávku už nelze upravit."}]}
    )
    with pytest.raises(APIRequestFailedError, match="Objednávku už nelze upravit"):
        await service.declare_returnables(ORDER_ID, {85: 7})


@pytest.mark.parametrize("body", ["", "<html>maintenance</html>", "[]", '{"messages": [1, {}]}'])
async def test_error_status_without_a_message(shop, body):
    """An error without a readable explanation still names the status."""
    service, answer, _ = shop
    answer.update(status=503, text=body)
    with pytest.raises(APIRequestFailedError, match="503"):
        await service.declare_returnables(ORDER_ID, {85: 7})


@pytest.mark.parametrize("body", ["", "null", "[]", "{}", "<html></html>"])
async def test_200_without_a_confirmation_is_an_error(shop, body):
    """An ended session gets 200 with empty data: never report that as success."""
    service, answer, _ = shop
    answer.update(status=200, text=body)
    with pytest.raises(APIRequestFailedError):
        await service.declare_returnables(ORDER_ID, {85: 7})


@pytest.mark.parametrize("error", [aiohttp.ClientError("boom"), TimeoutError()])
async def test_transport_errors(auth, error):
    """Connection errors and timeouts raise the library's error, with a reason."""
    http = MagicMock(spec=HttpClient)
    http.put = AsyncMock(side_effect=error)
    with pytest.raises(APIRequestFailedError, match="boom|TimeoutError"):
        await OrderService(http, auth).declare_returnables(ORDER_ID, {85: 7})


async def test_ended_session_sends_nothing(shop, auth):
    """The sign-in error reaches the caller and no request is made."""
    service, _, seen = shop
    auth.ensure_logged_in.side_effect = SessionExpiredError("ended")
    with pytest.raises(SessionExpiredError):
        await service.declare_returnables(ORDER_ID, {85: 7})
    assert seen == []


@pytest.mark.parametrize(
    ("order_id", "quantities", "error"),
    [
        (ORDER_ID, {}, ValueError),
        (ORDER_ID, {85: -1}, ValueError),
        (-1, {85: 1}, ValueError),
        (ORDER_ID, {85: 1.5}, TypeError),
        (ORDER_ID, {85: True}, TypeError),
        (ORDER_ID, {"85": 1}, TypeError),
        ("1000000001", {85: 1}, TypeError),
    ],
)
async def test_invalid_input_sends_nothing(shop, auth, order_id, quantities, error):
    """Wrong input fails before any request."""
    service, _, seen = shop
    with pytest.raises(error):
        await service.declare_returnables(order_id, quantities)
    assert seen == []
    auth.ensure_logged_in.assert_not_awaited()
