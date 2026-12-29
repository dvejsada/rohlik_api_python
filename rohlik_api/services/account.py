"""Account service for Rohlik.cz API."""

from __future__ import annotations

import logging
from typing import Any

from ..endpoints import Endpoints
from ..errors import APIRequestFailedError
from ..http_client import HTTP_ERRORS
from ..models import Notification, ShoppingList
from .base import BaseService

_LOGGER = logging.getLogger(__name__)


class AccountService(BaseService):
    """Service for account-related operations."""

    async def get_premium_profile(self) -> dict[str, Any] | None:
        """Get premium profile information.

        Returns:
            dict: Premium profile information or None if request fails
        """
        return await self._fetch_endpoint(Endpoints.PREMIUM_PROFILE, "premium profile")

    async def get_bags_info(self) -> dict[str, Any] | None:
        """Get reusable bags user information.

        Returns:
            dict: Bags information or None if request fails
        """
        return await self._fetch_endpoint(Endpoints.BAGS, "bags info")

    async def get_announcements(self) -> dict[str, Any] | None:
        """Get top announcements.

        Returns:
            dict: Announcements or None if request fails
        """
        return await self._fetch_endpoint(Endpoints.ANNOUNCEMENTS, "announcements")

    async def get_notifications(self, size: int = 5) -> list[Notification] | None:
        """Get the shop's latest messages to the user (the app's bell icon).

        These are credits for returned packaging as well as advertising; the
        shop does not label them. Reading them does not mark them as clicked.

        Args:
            size: Maximum number of messages. The shop's own site asks for 5;
                other sizes have not been tried.

        Returns:
            The messages in the shop's order (newest first), an empty list if
            there are none, or None if the request fails or the response is not
            a list.

        Raises:
            ValueError: If size is not positive.
        """
        if size < 1:
            raise ValueError("size must be positive")
        await self._ensure_logged_in()

        try:
            response = await self._http.get(Endpoints.notifications(size))
            response.raise_for_status()
            payload = response.json()
        except HTTP_ERRORS as err:
            _LOGGER.warning("Error fetching notifications: %s", err)
            return None
        except ValueError:
            payload = None  # Not JSON, e.g. an HTML error page.
        if not isinstance(payload, list):
            _LOGGER.warning("Error fetching notifications: unexpected response")
            return None
        notifications = (Notification.from_api(item, self._http.base_url) for item in payload)
        return [notification for notification in notifications if notification is not None]

    async def get_shopping_list(self, shopping_list_id: str) -> ShoppingList:
        """Retrieve a shopping list by its ID.

        Args:
            shopping_list_id: The ID of the shopping list to retrieve.

        Returns:
            A ShoppingList with its name and products.

        Raises:
            ValueError: If shopping_list_id is not provided.
            APIRequestFailedError: If the request fails.
        """
        if not shopping_list_id:
            raise ValueError("Missing argument - shopping list id")

        await self._ensure_logged_in()

        url = Endpoints.shopping_list(shopping_list_id)

        try:
            response = await self._http.get(url)
            response.raise_for_status()
            return ShoppingList.from_api(response.json())
        except HTTP_ERRORS as err:
            _LOGGER.error("Request failed: %s", err)
            raise APIRequestFailedError(f"Request failed: {err}") from err
