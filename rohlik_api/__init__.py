"""Rohlik.cz API Python Client.

An async Python client for the Rohlik.cz API, built on aiohttp. The same API
serves the other Rohlík Group shops (Knuspr.de, Gurkerl.at, Kifli.hu,
Sezamo.ro); see :data:`SITES`.
"""

from .auth import AuthManager
from .client import RohlikAPI
from .endpoints import BASE_URL, Endpoints
from .errors import (
    APIRequestFailedError,
    InvalidCredentialsError,
    LoginBlockedError,
    RohlikAPIError,
    SessionExpiredError,
)
from .helpers import cdn_url_for, format_price, image_url, mask_data, parse_datetime
from .http_client import HttpClient
from .models import (
    AISummary,
    Allergens,
    Cart,
    CartItem,
    CourierPosition,
    DeliveryDestination,
    DeliveryEtaSource,
    DeliveryProgress,
    DeliverySlot,
    DeliveryTracking,
    DirectionSection,
    DirectionStep,
    GeoPoint,
    IngredientGroup,
    IngredientItem,
    IngredientProduct,
    IngredientProductGroup,
    IngredientProducts,
    NextDelivery,
    Notification,
    NutritionalValue,
    OrderItem,
    Product,
    ProductCard,
    ProductComposition,
    ProductPrice,
    ProductSearchResult,
    RecipeAuthor,
    RecipeDetail,
    RecipeSearchResults,
    RecipeSummary,
    ReturnablesDeclaration,
    SearchResults,
    ShoppingList,
    TrackingStatus,
    UpcomingOrder,
)
from .sites import SITES, Site

__version__ = "0.9.0"
__all__ = [
    # Main client (facade)
    "RohlikAPI",
    # Shops
    "Site",
    "SITES",
    # Errors
    "RohlikAPIError",
    "InvalidCredentialsError",
    "SessionExpiredError",
    "LoginBlockedError",
    "APIRequestFailedError",
    # Models
    "Cart",
    "CartItem",
    "DeliverySlot",
    "SearchResults",
    "ProductSearchResult",
    "AISummary",
    "ProductComposition",
    "NutritionalValue",
    "Allergens",
    "ProductPrice",
    "ProductCard",
    "Product",
    "OrderItem",
    "RecipeSearchResults",
    "RecipeSummary",
    "RecipeDetail",
    "RecipeAuthor",
    "IngredientGroup",
    "IngredientItem",
    "DirectionSection",
    "DirectionStep",
    "IngredientProducts",
    "IngredientProductGroup",
    "IngredientProduct",
    "ShoppingList",
    "UpcomingOrder",
    "DeliveryTracking",
    "DeliveryProgress",
    "CourierPosition",
    "DeliveryDestination",
    "GeoPoint",
    "NextDelivery",
    "ReturnablesDeclaration",
    "Notification",
    "TrackingStatus",
    "DeliveryEtaSource",
    # Utilities
    "mask_data",
    "format_price",
    "parse_datetime",
    "image_url",
    "cdn_url_for",
    # Advanced: low-level components
    "HttpClient",
    "AuthManager",
    "Endpoints",
    "BASE_URL",
]
