"""Additional MCP tools for existing Product app APIs.

These tools call the existing DRF API directly through common.api_client.client.
No separate Simple Python tools/business-logic layer is introduced.
"""
from typing import Any


def register_product_extra_tools(mcp, client) -> None:
    """Register Discount and Review MCP tools on the existing FastMCP instance.

    The API client's base URL should already include the API prefix, e.g. /api/v1/.
    Endpoint paths below follow products(1).zip URL/view docstrings.
    """

    # ------------------------------- DISCOUNTS -------------------------------
    @mcp.tool()
    def list_discounts(
        search: str | None = None,
        discount_type: str | None = None,
        status: str | None = None,
        ordering: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """List admin discounts. Optional filters: search, discount_type (percent/fixed), status (active/inactive/expired), ordering, page, page_size. Admin authentication required."""
        params: dict[str, Any] = {}
        for key, value in {
            "search": search,
            "type": discount_type,
            "status": status,
            "ordering": ordering,
            "page": page,
            "page_size": page_size,
        }.items():
            if value is not None:
                params[key] = value
        return client.request("GET", "discounts/", params=params, require_auth=True)

    @mcp.tool()
    def create_discount(data: dict[str, Any]) -> Any:
        """Create a discount coupon. Expected fields include code, type (percent/fixed), value, min_order_amount, start_date, end_date, and optional is_active. Admin authentication required."""
        return client.request("POST", "discounts/", json=data, require_auth=True)

    @mcp.tool()
    def get_discount(discount_id: int) -> Any:
        """Get one discount by ID. Admin authentication required."""
        return client.request("GET", f"discounts/{discount_id}/", require_auth=True)

    @mcp.tool()
    def update_discount(discount_id: int, data: dict[str, Any], partial: bool = True) -> Any:
        """Update a discount by ID. PATCH is used by default; set partial=false to use PUT. Admin authentication required. Send is_active=true to restore a soft-deleted discount if allowed by the API."""
        method = "PATCH" if partial else "PUT"
        return client.request(method, f"discounts/{discount_id}/", json=data, require_auth=True)

    @mcp.tool()
    def delete_discount(discount_id: int) -> Any:
        """Soft-delete a discount by ID (the API marks it deleted/inactive). Admin authentication required."""
        return client.request("DELETE", f"discounts/{discount_id}/", require_auth=True)

    @mcp.tool()
    def bulk_delete_discounts(ids: list[int]) -> Any:
        """Soft-delete multiple discounts by their integer IDs. Admin authentication required."""
        return client.request("POST", "discounts/bulk-delete/", json={"ids": ids}, require_auth=True)

    @mcp.tool()
    def validate_discount(code: str, order_amount: float) -> Any:
        """Validate a discount code for a checkout order amount and return discount_amount/final_amount. Authenticated user required; this does not create an order or redeem the coupon."""
        return client.request(
            "POST", "discounts/validate/",
            json={"code": code, "order_amount": order_amount},
            require_auth=True,
        )

    @mcp.tool()
    def check_discount_code(code: str, exclude_id: int | None = None) -> Any:
        """Check whether a discount code already exists. Optional exclude_id is useful while editing a discount. Admin authentication required."""
        params: dict[str, Any] = {"code": code}
        if exclude_id is not None:
            params["exclude_id"] = exclude_id
        return client.request("GET", "discounts/check-code/", params=params, require_auth=True)

    # -------------------------------- REVIEWS --------------------------------
    @mcp.tool()
    def list_product_reviews(
        product_id: int,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """List approved public reviews for a product, including rating summary and can_review. Public endpoint; authentication may personalize can_review."""
        params: dict[str, Any] = {}
        if page is not None:
            params["page"] = page
        if page_size is not None:
            params["page_size"] = page_size
        return client.request("GET", f"products/{product_id}/reviews/", params=params)

    @mcp.tool()
    def create_product_review(product_id: int, rating: int, comment: str = "") -> Any:
        """Submit a review for a product (rating 1-5, optional comment). Requires authentication and API purchase-eligibility checks; regular customer reviews may be pending admin approval."""
        return client.request(
            "POST", f"products/{product_id}/reviews/",
            json={"rating": rating, "comment": comment},
            require_auth=True,
        )

    @mcp.tool()
    def update_product_review(review_id: int, data: dict[str, Any]) -> Any:
        """Edit the authenticated user's own review. Allowed JSON fields are rating and comment. Editing can send a review back to pending moderation."""
        return client.request("PATCH", f"reviews/{review_id}/", json=data, require_auth=True)

    @mcp.tool()
    def delete_product_review(review_id: int) -> Any:
        """Soft-delete the authenticated user's own review. Requires authentication and review ownership."""
        return client.request("DELETE", f"reviews/{review_id}/", require_auth=True)

    @mcp.tool()
    def list_admin_product_reviews(
        status: str = "pending",
        product_id: int | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """List reviews in the admin moderation queue. status can be pending, approved, rejected, or all. Admin authentication required."""
        params: dict[str, Any] = {"status": status}
        if product_id is not None:
            params["product_id"] = product_id
        if page is not None:
            params["page"] = page
        if page_size is not None:
            params["page_size"] = page_size
        return client.request("GET", "admin/reviews/", params=params, require_auth=True)

    @mcp.tool()
    def moderate_product_review(review_id: int, action: str) -> Any:
        """Approve or reject a review in the admin moderation queue. action must be approve or reject. Admin authentication required."""
        if action not in {"approve", "reject"}:
            return {"error": "action must be either 'approve' or 'reject'"}
        return client.request(
            "PATCH", f"admin/reviews/{review_id}/moderate/",
            json={"action": action},
            require_auth=True,
        )
