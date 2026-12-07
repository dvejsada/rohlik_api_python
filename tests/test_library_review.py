"""Order item pictures, typed products, slot datetimes and recipe images (invented data)."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from rohlik_api import SITES, Product, __version__
from rohlik_api.auth import AuthManager
from rohlik_api.http_client import HttpClient
from rohlik_api.models import (
    DeliverySlot,
    IngredientItem,
    IngredientProducts,
    RecipeDetail,
    RecipeSearchResults,
)
from rohlik_api.services import OrderService, ProductService

CDN = "https://cdn.gurkerl.at"


@pytest.fixture
def mock_auth():
    auth = MagicMock(spec=AuthManager)
    auth.ensure_logged_in = AsyncMock()
    return auth


def _resp(payload, status=200):
    response = MagicMock()
    response.status = status
    response.json.return_value = payload
    response.raise_for_status = MagicMock()
    return response


def _http(*responses):
    http = MagicMock(spec=HttpClient)
    http.base_url = SITES["at"].base_url
    http.get = AsyncMock(side_effect=list(responses))
    return http


def _card(pid, path=None):
    return {
        "productId": pid,
        "name": f"Testprodukt {pid}",
        "image": {"path": path} if path else None,
        "prices": {"originalPrice": 1.5, "currency": "EUR"},
        "stock": {"availabilityStatus": "AVAILABLE"},
    }


def test_version():
    assert __version__ == "0.6.0"


# --- order items -----------------------------------------------------------


async def test_get_items_fills_missing_pictures_with_one_request(mock_auth):
    items = [{"id": 1, "name": "a", "imgPath": "/a.jpg"}, {"id": 2, "name": "b"}]
    items += [{"id": 3, "name": "c"}, {"id": 2, "name": "b again"}]
    http = _http(_resp({"items": items}), _resp([_card(2, "/b.jpg"), _card(3)]))
    result = await OrderService(http, mock_auth).get_items(42)
    assert [i.image for i in result] == [f"{CDN}/a.jpg", f"{CDN}/b.jpg", None, f"{CDN}/b.jpg"]
    assert http.get.call_count == 2
    assert "products=2&products=3&" in http.get.call_args.args[0]


async def test_get_items_with_all_pictures_needs_one_request(mock_auth):
    http = _http(_resp({"items": [{"id": 1, "imgPath": "/a.jpg"}]}))
    await OrderService(http, mock_auth).get_items(42)
    assert http.get.call_count == 1


@pytest.mark.parametrize("error", [aiohttp.ClientError("down"), ValueError("no json")])
async def test_get_items_survives_failing_card_request(mock_auth, error):
    http = _http(_resp({"items": [{"id": 1, "name": "a"}]}), error)
    result = await OrderService(http, mock_auth).get_items(42)
    assert [(i.name, i.image) for i in result] == [("a", None)]


# --- typed product ---------------------------------------------------------


async def test_get_product_from_card_only(mock_auth):
    http = _http(_resp([_card(7, "/c.jpg")]))
    product = await ProductService(http, mock_auth).get_product(7)
    assert product == Product(7, "Testprodukt 7", 1.5, "EUR", True, f"{CDN}/c.jpg")
    assert http.get.call_count == 1


@pytest.mark.parametrize(
    "detail", [{"images": [None, "/d.jpg"]}, {"images": [], "imgPath": "/d.jpg"}]
)
async def test_get_product_takes_missing_picture_from_detail(mock_auth, detail):
    http = _http(_resp([_card(7)]), _resp(detail))
    product = await ProductService(http, mock_auth).get_product(7)
    assert product.image == f"{CDN}/d.jpg"


async def test_get_product_without_card_uses_detail(mock_auth):
    http = _http(_resp([]), _resp({"name": "Nur Detail", "images": ["/e.jpg"]}))
    product = await ProductService(http, mock_auth).get_product(7)
    assert product == Product(7, "Nur Detail", None, None, None, f"{CDN}/e.jpg")


async def test_get_product_unknown(mock_auth):
    http = _http(_resp([]), _resp({}, status=404))
    assert await ProductService(http, mock_auth).get_product(7) is None


# --- delivery slots --------------------------------------------------------


def _slots(*intervals):
    entries = [{"slotId": i, "interval": iv} for i, iv in enumerate(intervals)]
    return {"availabilityDays": [{"date": "2030-03-31", "slots": {"x": entries}}]}


def test_slot_times_are_aware_datetimes_sorted_by_instant():
    slots = DeliverySlot.list_from_api(
        _slots(
            {"since": "2030-03-31T09:00:00+01:00", "till": "2030-03-31T10:00:00+01:00"},
            {"since": "2030-03-31T09:30:00+02:00", "till": "2030-03-31T10:30:00+02:00"},
            {"since": "nonsense"},
        )
    )
    assert [s.id for s in slots] == [1, 0, 2]
    assert slots[0].since == datetime.fromisoformat("2030-03-31T09:30:00+02:00")
    assert slots[0].till.utcoffset() is not None
    assert slots[2].since is None and slots[2].till is None


# --- recipe images ---------------------------------------------------------


def test_recipe_models_complete_image_paths():
    search = RecipeSearchResults.from_api({"data": {"meals": [{"image": "/m.jpg"}]}}, CDN)
    assert search.recipes[0].image == f"{CDN}/m.jpg"
    detail = RecipeDetail.from_api(
        {
            "data": {
                "image": {"path": "/l.jpg"},
                "ingredients": [{"items": [{"imgPath": "/i.jpg"}]}],
            }
        },
        CDN,
    )
    assert detail.image == f"{CDN}/l.jpg"
    assert detail.ingredients[0].items[0].image == f"{CDN}/i.jpg"
    products = IngredientProducts.from_api(
        {"data": {"ingredients": [{"products": [{"imgPath": "/p.jpg"}]}]}}, CDN
    )
    assert products.ingredients[0].products[0].image == f"{CDN}/p.jpg"
    assert IngredientItem.from_api({}).image is None
