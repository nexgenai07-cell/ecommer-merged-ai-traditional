"""Direct MCP tools for the existing Cart DRF endpoints (apps/cart/urls.py).

Every tool calls the existing API through the shared client; no business logic
lives here. Cart endpoints are AllowAny on the server:

* Authenticated (ECOMMERCE_API_TOKEN set): the user's account cart is used and
  `session_key` is ignored by the API.
* Guest (no token): the cart is identified by the X-Cart-Session header. When
  no key is sent the API creates a NEW cart and returns `session_key` in the
  response. Pass that same key to every later call to keep working on that cart.
"""
from typing import Any


def _guest_headers(session_key: str | None) -> dict[str, str] | None:
    """Build the guest-cart header; None when no session_key is given."""
    return {"X-Cart-Session": session_key} if session_key else None


def register_cart_tools(mcp, client) -> None:
    @mcp.tool()
    def get_cart(session_key: str | None = None) -> Any:
        """Get the current cart (items, subtotal, discount_amount, total, coupon). Public endpoint. Guests: pass session_key (from an earlier response) to reuse their cart; omit it to start a new guest cart. The API auto-removes a coupon that is no longer valid and reports it in coupon_removed_message."""
        return client.request("GET", "cart/", headers=_guest_headers(session_key))

    @mcp.tool()
    def add_to_cart(product_id: int, quantity: int = 1, variant_id: int | None = None, session_key: str | None = None) -> Any:
        """Add a product to the cart (quantity >= 1). variant_id is REQUIRED when the product has variants (color/size) and must be omitted when it has none. Quantity is validated against available stock. Adding an existing line increases its quantity (capped at stock). Guests: pass session_key to reuse their cart."""
        body: dict[str, Any] = {"product_id": product_id, "quantity": quantity}
        if variant_id is not None:
            body["variant_id"] = variant_id
        return client.request("POST", "cart/add/", json=body, headers=_guest_headers(session_key))

    @mcp.tool()
    def update_cart_item(item_id: int, quantity: int, session_key: str | None = None) -> Any:
        """Set the quantity of a cart line. item_id is the CART ITEM id from get_cart (not the product id). quantity=0 removes the line. Must not exceed available stock. Guests: pass session_key."""
        return client.request("PUT", f"cart/update/{item_id}/", json={"quantity": quantity}, headers=_guest_headers(session_key))

    @mcp.tool()
    def remove_cart_item(item_id: int, session_key: str | None = None) -> Any:
        """Remove one line from the cart. item_id is the CART ITEM id from get_cart (not the product id). Guests: pass session_key."""
        return client.request("DELETE", f"cart/remove/{item_id}/", headers=_guest_headers(session_key))

    @mcp.tool()
    def clear_cart(session_key: str | None = None) -> Any:
        """Remove ALL items from the cart and detach any applied coupon. Guests: pass session_key."""
        return client.request("DELETE", "cart/clear/", headers=_guest_headers(session_key))

    @mcp.tool()
    def apply_coupon(code: str, session_key: str | None = None) -> Any:
        """Apply a discount coupon code to the cart. Fails if the code is invalid/inactive, expired, or the cart subtotal is below the coupon's minimum order amount. Returns discount_amount and the new total. Guests: pass session_key."""
        return client.request("POST", "cart/apply-coupon/", json={"code": code}, headers=_guest_headers(session_key))

    @mcp.tool()
    def remove_coupon(session_key: str | None = None) -> Any:
        """Remove the coupon currently applied to the cart. Guests: pass session_key."""
        return client.request("DELETE", "cart/remove-coupon/", headers=_guest_headers(session_key))
