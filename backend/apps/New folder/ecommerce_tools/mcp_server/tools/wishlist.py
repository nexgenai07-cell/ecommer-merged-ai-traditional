"""Direct MCP tools for the existing Wishlist DRF endpoints (cart/urls.py -> wishlist_urlpatterns).

Wishlist endpoints are AllowAny on the server and follow the same identity
rules as the cart:

* Authenticated (ECOMMERCE_API_TOKEN set): the user's account wishlist is used.
* Guest (no token): identified by the X-Cart-Session header (same key as the
  cart). If no key is sent, the API creates a new wishlist and returns
  `session_key`; pass it to every later call.
"""
from typing import Any


def _guest_headers(session_key: str | None) -> dict[str, str] | None:
    """Build the guest header; None when no session_key is given."""
    return {"X-Cart-Session": session_key} if session_key else None


def register_wishlist_tools(mcp, client) -> None:
    @mcp.tool()
    def get_wishlist(session_key: str | None = None) -> Any:
        """Get the current wishlist with product cards (price, stock, rating, category). Public endpoint. Guests: pass session_key (from an earlier response) to reuse their wishlist; omit it to start a new one."""
        return client.request("GET", "wishlist/", headers=_guest_headers(session_key))

    @mcp.tool()
    def add_to_wishlist(product_id: int, session_key: str | None = None) -> Any:
        """Add a product to the wishlist. Safe to repeat: an existing product is not duplicated and the message says so. Fails if the product is inactive/deleted. Guests: pass session_key."""
        return client.request("POST", "wishlist/add/", json={"product_id": product_id}, headers=_guest_headers(session_key))

    @mcp.tool()
    def remove_from_wishlist(item_id: int, session_key: str | None = None) -> Any:
        """Remove one wishlist entry. item_id is the WISHLIST ITEM id from get_wishlist (not the product id). Guests: pass session_key."""
        return client.request("DELETE", f"wishlist/remove/{item_id}/", headers=_guest_headers(session_key))

    @mcp.tool()
    def bulk_remove_from_wishlist(item_ids: list[int], session_key: str | None = None) -> Any:
        """Remove several wishlist entries in one request. item_ids are WISHLIST ITEM ids from get_wishlist (non-empty list). Unknown ids are ignored; removed_count in the response shows how many were deleted. Guests: pass session_key."""
        return client.request("POST", "wishlist/bulk-remove/", json={"item_ids": item_ids}, headers=_guest_headers(session_key))

    @mcp.tool()
    def clear_wishlist(session_key: str | None = None) -> Any:
        """Remove ALL items from the wishlist. Guests: pass session_key."""
        return client.request("DELETE", "wishlist/clear/", headers=_guest_headers(session_key))
