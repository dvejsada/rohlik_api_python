"""Orders service for Rohlik.cz API."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Literal

from ..endpoints import Endpoints
from ..errors import APIRequestFailedError
from ..http_client import HTTP_ERRORS, Response
from ..models import (
    DeliveryTracking,
    NextDelivery,
    OrderItem,
    ReturnablesDeclaration,
    UpcomingOrder,
)
from .base import CHANGE_MAX_AGE, BaseService
from .products import FAVOURITES_PAGE_SIZE, ProductService

TrackingOutcome = Literal["ok", "not_found", "failed"]

# Request failures plus an unparseable body (Response.json raises ValueError,
# which is not a transport error and so not part of HTTP_ERRORS).
_READ_ERRORS: tuple[type[Exception], ...] = (*HTTP_ERRORS, ValueError)

_LOGGER = logging.getLogger(__name__)


def _shop_message(response: Response) -> str | None:
    """The shop's own explanation in an error response, or None without one."""
    try:
        data = response.json()
    except ValueError:
        return None
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return None
    texts = [m.get("content") for m in messages if isinstance(m, dict)]
    return " ".join(t for t in texts if isinstance(t, str) and t) or None


class OrderService(BaseService):
    """Service for order-related operations."""

    async def get_next(self) -> dict[str, Any] | None:
        """Get upcoming order information.

        Returns:
            dict: Next order information or None if request fails
        """
        return await self._fetch_endpoint(Endpoints.NEXT_ORDER, "next order")

    async def get_last(self) -> dict[str, Any] | None:
        """Get last delivered order information.

        Returns:
            dict: Last order information or None if request fails
        """
        return await self._fetch_endpoint(Endpoints.LAST_ORDER, "last order")

    async def get_delivered(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]] | None:
        """Get list of delivered orders.

        Args:
            limit: Maximum number of orders to return
            offset: Offset for pagination

        Returns:
            list: List of delivered orders or None if request fails
        """
        await self._ensure_logged_in()

        try:
            url = Endpoints.delivered_orders(limit=limit, offset=offset)
            response = await self._http.get(url)
            response.raise_for_status()
            orders: list[dict[str, Any]] = response.json()
            return orders
        except HTTP_ERRORS as err:
            _LOGGER.warning("Error fetching delivered orders: %s", err)
            return None

    async def get_all_delivered(self, page_size: int = 50) -> list[dict[str, Any]]:
        """Get every delivered order by paginating until the list is exhausted.

        Args:
            page_size: Number of orders fetched per request.

        Returns:
            list: All delivered orders (empty if there are none). If a request
            fails partway through pagination, the orders gathered so far are
            returned and a warning is logged, so the result may be incomplete.
        """
        await self._ensure_logged_in()

        all_orders: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = await self.get_delivered(limit=page_size, offset=offset)
            if page is None:
                # Request error (already logged by get_delivered): stop and
                # return what we have rather than silently looping forever.
                _LOGGER.warning(
                    "Stopped paginating delivered orders at offset %s; result may be incomplete",
                    offset,
                )
                break
            if not page:
                break  # Empty page: genuinely no more orders.
            all_orders.extend(page)
            if len(page) < page_size:
                break
            offset += page_size

        return all_orders

    async def get_detail(self, order_id: int) -> dict[str, Any] | None:
        """Get full detail for a single order, including its line items.

        Args:
            order_id: The ID of the order.

        Returns:
            dict: The order detail, or None if the order does not exist (404)
            or the request fails.
        """
        await self._ensure_logged_in()

        try:
            response = await self._http.get(Endpoints.order_detail(order_id))
            if response.status == 404:
                return None
            response.raise_for_status()
            detail: dict[str, Any] = response.json()
            return detail
        except HTTP_ERRORS as err:
            _LOGGER.warning("Error fetching order detail for %s: %s", order_id, err)
            return None

    async def get_upcoming(
        self, *, session_max_age: float | None = None
    ) -> list[UpcomingOrder] | None:
        """Get upcoming (not yet delivered) orders as typed models.

        Typed counterpart of :meth:`get_next`, which keeps returning the raw list.

        Args:
            session_max_age: How old the last check of a browser session may be,
                in seconds. The shop answers an ended session with empty data,
                so pass a small value when "no orders" must not be mistaken for
                an ended session. The default is the client's usual interval;
                it has no effect on a password login.

        Returns:
            list: Upcoming orders, soonest delivery slot first (empty if there
            are none), or None if the request fails or the response is not a
            list.
        """
        await self._ensure_logged_in(max_age=session_max_age)

        try:
            response = await self._http.get(Endpoints.NEXT_ORDER)
            response.raise_for_status()
            data = response.json()
        except _READ_ERRORS as err:
            _LOGGER.warning("Error fetching upcoming orders: %s", err)
            return None
        if not isinstance(data, list):
            _LOGGER.warning("Unexpected upcoming orders response: %s", type(data).__name__)
            return None
        return UpcomingOrder.list_from_api(data)

    async def _fetch_delivery_tracking(
        self, order_id: int
    ) -> tuple[TrackingOutcome, DeliveryTracking | None, Exception | None]:
        """Fetch delivery tracking, telling "no tracking" (404) from a failure.

        Returns the outcome, the parsed tracking (only for ``"ok"``) and, for
        ``"failed"``, the underlying error to chain.
        """
        # Built outside the try so an invalid order ID raises instead of looking
        # like a failed request.
        url = Endpoints.delivery_tracking(order_id)
        await self._ensure_logged_in()

        try:
            response = await self._http.get(url)
            if response.status == 404:
                return "not_found", None, None
            response.raise_for_status()
            data = response.json()
        except _READ_ERRORS as err:
            _LOGGER.warning("Error fetching delivery tracking for %s: %s", order_id, err)
            return "failed", None, err
        if not isinstance(data, dict) or not isinstance(data.get("orderId"), int):
            # A 200 without an order ID (e.g. an error envelope) is not tracking.
            error = ValueError(f"unexpected delivery tracking response: {type(data).__name__}")
            _LOGGER.warning("Error fetching delivery tracking for %s: %s", order_id, error)
            return "failed", None, error
        return "ok", DeliveryTracking.from_api(data), None

    async def get_delivery_tracking(
        self, order_id: int, *, raise_on_error: bool = False
    ) -> DeliveryTracking | None:
        """Get live delivery tracking for an order: status, ETA, stops ahead, courier.

        Uses an unofficial endpoint observed on Rohlík.cz. The shop returns
        tracking without progress until the order is queued for a courier.

        Args:
            order_id: The ID of the order.
            raise_on_error: If True, raise on a failed request instead of
                returning None, so None means only "no tracking" (404).

        Returns:
            DeliveryTracking: The tracking, or None if the shop has no tracking
            for the order (404) or, unless ``raise_on_error``, the request fails.

        Raises:
            APIRequestFailedError: With ``raise_on_error``, if the request fails.
        """
        outcome, tracking, error = await self._fetch_delivery_tracking(order_id)
        if outcome == "failed" and raise_on_error:
            raise APIRequestFailedError(
                f"Cannot fetch delivery tracking for order {order_id}: {error}"
            ) from error
        return tracking

    async def get_next_delivery(self) -> NextDelivery | None:
        """Get the soonest upcoming order with its tracking and resolved ETA.

        Makes two requests (upcoming orders, then tracking for the soonest one)
        and combines them with :meth:`NextDelivery.resolve`. Consumers that
        already hold the upcoming list and tracking can call ``resolve``
        directly.

        Unlike most read methods this raises on a failed request, so that a
        failure is never mistaken for "no upcoming order" or "no tracking".

        The shop removes an order from the upcoming list as soon as it is
        delivered, so this rarely reports ``DELIVERED``; poll
        :meth:`get_delivery_tracking` with the order ID to observe the final
        state.

        Returns:
            NextDelivery: The soonest order with its ETA, or None if there is no
            upcoming order.

        Raises:
            APIRequestFailedError: If the upcoming orders or the tracking
                request fails, or the shop returns tracking for another order.
        """
        orders = await self.get_upcoming()
        if orders is None:
            raise APIRequestFailedError("Cannot fetch upcoming orders")
        if not orders:
            return None
        order = orders[0]
        tracking = await self.get_delivery_tracking(order.id, raise_on_error=True)
        try:
            return NextDelivery.resolve(order, tracking)
        except ValueError as err:
            raise APIRequestFailedError(f"Inconsistent delivery tracking: {err}") from err

    async def declare_returnables(
        self, order_id: int, quantities: Mapping[int, int]
    ) -> ReturnablesDeclaration:
        """Tell the shop which returnables the courier will collect with an order.

        This is the app's "bags to return" form for an order that has not been
        delivered yet. It announces the items; it does not change the number of
        bags on the account (:meth:`AccountService.get_bags_info`), which the
        shop updates once the courier has taken them.

        Uses an unofficial endpoint observed on Rohlík.cz. The other shops have
        it too, but it has not been tried there.

        Args:
            order_id: The ID of the upcoming order.
            quantities: Number of pieces to return per returnable type ID.
                Rohlík.cz uses type 85 for its reusable bags. The IDs may differ
                between shops.

        Returns:
            ReturnablesDeclaration: The shop's confirmation.

        Raises:
            TypeError: If an ID or a quantity is not an int.
            ValueError: If ``quantities`` is empty, or an ID or a quantity is
                negative.
            APIRequestFailedError: If the request fails, the shop refuses the
                declaration (with the shop's message), or it does not confirm it.
        """
        if not quantities:
            raise ValueError("quantities must not be empty")
        for value in (order_id, *quantities.keys(), *quantities.values()):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"IDs and quantities must be int, not {type(value).__name__}")
            if value < 0:
                raise ValueError("IDs and quantities must not be negative")
        await self._ensure_logged_in(max_age=CHANGE_MAX_AGE)

        payload = {
            "orderId": order_id,
            "items": [
                {"typeId": type_id, "quantity": quantity}
                for type_id, quantity in quantities.items()
            ],
        }
        error = f"Failed to declare returnables for order {order_id}"
        try:
            response = await self._http.put(Endpoints.RETURNABLES_DECLARATION, json=payload)
        except HTTP_ERRORS as err:
            raise APIRequestFailedError(f"{error}: {str(err) or type(err).__name__}") from err
        try:
            response.raise_for_status()
        except HTTP_ERRORS as err:
            reason = _shop_message(response) or err
            raise APIRequestFailedError(f"{error}: {reason}") from err
        try:
            declaration = ReturnablesDeclaration.from_api(response.json())
        except ValueError as err:
            raise APIRequestFailedError(f"{error}: unreadable response") from err
        if declaration.title is None and declaration.description is None:
            # E.g. a 200 with an error envelope: not a confirmation.
            reason = _shop_message(response) or "the shop did not confirm it"
            raise APIRequestFailedError(f"{error}: {reason}")
        return declaration

    async def get_items(self, order_id: int) -> list[OrderItem] | None:
        """Get the line items of a single order.

        Works for upcoming and delivered orders alike. It is built on
        :meth:`get_detail` (``/api/v3/orders/{order_id}``). Lines without a
        picture are completed from the product cards of all of them together,
        so it costs one request, or two when pictures are missing (one more per
        further 50 missing products).

        Args:
            order_id: The ID of the order (``id`` of an entry from
                :meth:`get_next` or :meth:`get_delivered`).

        Returns:
            The order's items (empty if the order has none), or None if the
            order does not exist or the request fails.
        """
        detail = await self.get_detail(order_id)
        if detail is None:
            return None
        entries = detail.get("items") or []
        items = [OrderItem.from_api(e, self._cdn_url) for e in entries if isinstance(e, dict)]
        await self._add_missing_images(items)
        return items

    async def _add_missing_images(self, items: list[OrderItem]) -> None:
        """Fill in pictures from the product cards; a failure leaves them None."""
        missing = list(dict.fromkeys(i.id for i in items if i.image is None and i.id is not None))
        products = ProductService(self._http, self._auth)
        images: dict[int, str | None] = {}
        for start in range(0, len(missing), FAVOURITES_PAGE_SIZE):
            try:
                cards = await products.get_cards(missing[start : start + FAVOURITES_PAGE_SIZE])
            except ValueError as err:
                _LOGGER.warning("Unreadable product cards for order items: %s", err)
                return
            if cards is None:
                return
            images.update({card.id: card.image for card in cards if card.id is not None})
        for item in items:
            if item.image is None and item.id is not None:
                item.image = images.get(item.id)
