"""Tests for the shop's messages to the user.

The texts are made up; the shape is that of a real response.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from rohlik_api import AuthManager, HttpClient, Notification
from rohlik_api.services.account import AccountService

REFUND = {
    "id": 102,
    "icon": None,
    "title": "Posíláme 6 kreditů",
    "text": "a děkujeme za vrácené obaly!",
    "link": "/uzivatel/profil",
    "createdAt": "27.12.",
    "clicked": False,
}
AD = {**REFUND, "id": 101, "link": "https://shop.test/tema/party", "clicked": True}


@pytest.fixture
async def shop():
    """An account service talking HTTP to a fake shop with a settable answer."""
    answer = {"status": 200, "text": None, "json": [REFUND, AD], "queries": []}

    async def notifications(request):
        answer["queries"].append(dict(request.query))
        if answer["text"] is not None:
            return web.Response(status=answer["status"], text=answer["text"])
        return web.json_response(answer["json"], status=answer["status"])

    auth = MagicMock(spec=AuthManager)
    auth.ensure_logged_in = AsyncMock()
    app = web.Application()
    app.router.add_get("/api/v1/notifications", notifications)
    async with TestServer(app) as server, HttpClient(str(server.make_url(""))) as http:
        yield AccountService(http, auth), answer


async def test_returns_the_messages_in_the_shops_order(shop):
    service, answer = shop
    refund, ad = await service.get_notifications()

    assert answer["queries"] == [{"size": "5"}]
    assert (refund.id, refund.title, refund.text) == (102, REFUND["title"], REFUND["text"])
    assert (refund.date, refund.clicked) == ("27.12.", False)
    # A relative link is completed with the shop's address.
    assert refund.link.startswith("http://") and refund.link.endswith("/uzivatel/profil")
    assert (ad.id, ad.link, ad.clicked) == (101, AD["link"], True)


async def test_no_messages(shop):
    service, answer = shop
    answer["json"] = []
    assert await service.get_notifications(size=20) == []
    assert answer["queries"] == [{"size": "20"}]


@pytest.mark.parametrize(
    "change",
    [{"status": 500}, {"status": 200, "text": "<html>"}, {"json": {"data": []}}, {"json": None}],
)
async def test_failure_is_none(shop, change):
    """A failed request must not look like an empty list."""
    service, answer = shop
    answer.update(change)
    assert await service.get_notifications() is None


@pytest.mark.parametrize("size", [0, -1])
async def test_size_must_be_positive(shop, size):
    service, answer = shop
    with pytest.raises(ValueError):
        await service.get_notifications(size)
    assert answer["queries"] == []


async def test_entries_without_an_id_are_skipped(shop):
    service, answer = shop
    answer["json"] = [{"title": "x"}, None, "x", {"id": True}, {"id": "7"}, {"id": 7}]
    assert await service.get_notifications() == [
        Notification(id=7, title=None, text=None, link=None, date=None, clicked=None)
    ]


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("/a", "https://shop.test/a"),
        ("https://other.test/b", "https://other.test/b"),
        ("javascript:alert(1)", None),
        ("http://[broken", None),
        ("", None),
        (5, None),
    ],
)
def test_links(link, expected):
    assert Notification.from_api({"id": 1, "link": link}, "https://shop.test").link == expected
