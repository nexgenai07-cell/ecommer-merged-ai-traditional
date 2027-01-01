"""Direct MCP tools for the existing Analytics DRF endpoints (apps/analytics/urls.py,
mounted at /api/v1/analytics/).

Every tool calls the existing API through the shared client; no business logic
lives here. Permissions stay enforced by DRF:

* track_customer_behavior is AllowAny (guests and logged-in users).
* Everything else is Admin-only, so those tools use require_auth=True and need
  ECOMMERCE_API_TOKEN to belong to an admin user.

Shared filters used by several reports:
* start_date / end_date : "YYYY-MM-DD" (inclusive, both optional).
* period                : daily | weekly | monthly | yearly (invalid -> daily).
* status (sales/revenue/profit): sold (default) | cancelled | refunded | all |
  or an exact order status (on_hold, pending_payment, confirmed, shipped,
  out_for_delivery, delivered).
"""
from typing import Any


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    """Drop None / empty-string values so only real filters reach the API."""
    return {k: v for k, v in params.items() if v is not None and v != ""}


def register_analytics_tools(mcp, client) -> None:
    # ------------------------------------------------------------------
    # Customer behavior tracking
    # ------------------------------------------------------------------
    @mcp.tool()
    def track_customer_behavior(
        action: str,
        entity_type: str,
        entity_id: int | None = None,
        session_key: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Record one customer action for analytics/recommendations. Public endpoint (guests too). action must be one of: view, search, cart_add, wishlist, purchase. entity_type is free text such as product, category or search_query. entity_id is the id of that entity (e.g. product_id; omit for searches). Guests: pass session_key to link the event to their session; logged-in users are attached automatically from the token. metadata is optional extra context, e.g. {"query": "red shoes"}."""
        body: dict[str, Any] = {"action": action, "entity_type": entity_type}
        if entity_id is not None:
            body["entity_id"] = entity_id
        if session_key:
            body["session_key"] = session_key
        if metadata is not None:
            body["metadata"] = metadata
        return client.request("POST", "analytics/track/", json=body)

    @mcp.tool()
    def list_customer_behavior(action: str | None = None, entity_type: str | None = None) -> Any:
        """Admin only: list raw customer behavior records (newest first). Optional filters: action (view, search, cart_add, wishlist, purchase) and entity_type (e.g. product, category, search_query). Useful for debugging tracking and the recommendation engine."""
        return client.request(
            "GET", "analytics/behavior/",
            params=_clean({"action": action, "entity_type": entity_type}),
            require_auth=True,
        )

    # ------------------------------------------------------------------
    # Dashboard & reports (all Admin only)
    # ------------------------------------------------------------------
    @mcp.tool()
    def get_dashboard_summary() -> Any:
        """Admin only: headline numbers for the dashboard home page: total_revenue, total_orders, total_customers, total_products, revenue_growth, orders_growth, pending_orders, low_stock_products, today_revenue, today_orders, pending_reviews, plus profit figures (total_cost, gross_profit, total_markup, markup_percent, profit_percent, profit_margin_percent). The server caches this for 5 minutes."""
        return client.request("GET", "analytics/dashboard/", require_auth=True)

    @mcp.tool()
    def get_sales_report(
        start_date: str | None = None,
        end_date: str | None = None,
        period: str = "daily",
        status: str | None = None,
    ) -> Any:
        """Admin only: sales per period (date, total_orders, total_revenue, total_units) plus cost/profit/markup metrics for each period and a summary. Revenue is product sales only (excludes shipping, before coupon discount). Dates are YYYY-MM-DD. period: daily, weekly, monthly or yearly. status: sold (default), cancelled, refunded, all, or an exact order status."""
        return client.request(
            "GET", "analytics/sales/",
            params=_clean({"start_date": start_date, "end_date": end_date, "period": period, "status": status}),
            require_auth=True,
        )

    @mcp.tool()
    def get_revenue_report(
        start_date: str | None = None,
        end_date: str | None = None,
        period: str = "daily",
        status: str | None = None,
    ) -> Any:
        """Admin only: revenue per period (period, revenue) plus total_cost, gross_profit, markup and margin percentages. Dates are YYYY-MM-DD. period: daily, weekly, monthly or yearly. status: sold (default), cancelled, refunded, all, or an exact order status."""
        return client.request(
            "GET", "analytics/revenue/",
            params=_clean({"start_date": start_date, "end_date": end_date, "period": period, "status": status}),
            require_auth=True,
        )

    @mcp.tool()
    def get_profit_report(
        start_date: str | None = None,
        end_date: str | None = None,
        period: str = "daily",
        status: str | None = None,
    ) -> Any:
        """Admin only: full profit report with a whole-range `summary` and per-period `data`. Includes units_sold, avg selling price and cost per unit, total_revenue, total_cost (COGS), total_markup, gross_profit, markup_percent, profit_percent, profit_margin_percent, items_missing_cost, and in the summary also discounts_given and shipping_collected. Cost uses each product's CURRENT purchase_price. Dates are YYYY-MM-DD. period: daily, weekly, monthly or yearly. status: sold (default), cancelled, refunded, all, or an exact order status."""
        return client.request(
            "GET", "analytics/profit/",
            params=_clean({"start_date": start_date, "end_date": end_date, "period": period, "status": status}),
            require_auth=True,
        )

    @mcp.tool()
    def get_orders_analytics(start_date: str | None = None, end_date: str | None = None) -> Any:
        """Admin only: order counts broken down by status ({total, by_status:[{status, count}]}), for status pie/bar charts. Counts ALL orders in the date range, whatever their status. Dates are YYYY-MM-DD."""
        return client.request(
            "GET", "analytics/orders/",
            params=_clean({"start_date": start_date, "end_date": end_date}),
            require_auth=True,
        )

    @mcp.tool()
    def get_best_selling_products(
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 5,
        category_id: str | None = None,
        ordering: str = "-total_sold",
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """Admin only: top products by sales. ordering: -total_sold (default), total_sold, -total_revenue or total_revenue (anything else returns 400). category_id accepts one id or comma-separated ids, e.g. "3" or "3,5". Without `page` the result is a plain list capped at `limit`; with `page` (and optional page_size) it returns {count, next, previous, results}. Dates are YYYY-MM-DD."""
        return client.request(
            "GET", "analytics/products/best-sellers/",
            params=_clean({
                "start_date": start_date, "end_date": end_date, "limit": limit,
                "category_id": category_id, "ordering": ordering,
                "page": page, "page_size": page_size,
            }),
            require_auth=True,
        )

    @mcp.tool()
    def get_low_performing_products(
        limit: int = 5,
        category_id: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """Admin only: least-sold active products. category_id accepts one id or comma-separated ids. Without `page` the result is a plain list capped at `limit`; with `page` (and optional page_size) it returns {count, next, previous, results}."""
        return client.request(
            "GET", "analytics/products/low-performing/",
            params=_clean({"limit": limit, "category_id": category_id, "page": page, "page_size": page_size}),
            require_auth=True,
        )

    @mcp.tool()
    def get_customer_growth(
        start_date: str | None = None,
        end_date: str | None = None,
        period: str = "daily",
    ) -> Any:
        """Admin only: new customer signups grouped by period. period: daily (default), weekly, monthly, quarter or year (note: quarter/year, not quarterly/yearly; an invalid value falls back to daily). Dates are YYYY-MM-DD."""
        return client.request(
            "GET", "analytics/customers/growth/",
            params=_clean({"start_date": start_date, "end_date": end_date, "period": period}),
            require_auth=True,
        )

    @mcp.tool()
    def get_inventory_alerts() -> Any:
        """Admin only: active, non-deleted products whose available stock (total_stock - reserved_stock) is at or below their low_stock_threshold. Each row has product_id, name, total_stock, reserved_stock, available_stock, low_stock_threshold. Takes no filters."""
        return client.request("GET", "analytics/inventory/alerts/", require_auth=True)

    # ------------------------------------------------------------------
    # CSV export
    # ------------------------------------------------------------------
    @mcp.tool()
    def export_analytics_csv(
        type: str,
        start_date: str | None = None,
        end_date: str | None = None,
        status: str | None = None,
        search: str | None = None,
        ordering: str | None = None,
        filters: dict[str, Any] | None = None,
    ) -> Any:
        """Admin only: export a report as CSV; the CSV text is returned in `data`. type must be one of: sales, revenue, orders, discounts, inventory, returns, complaints, social_posts, customers, products, categories, audit_logs, whatsapp_numbers, whatsapp_conversation, qr_payments (anything else returns 400 with the accepted list). Dates are YYYY-MM-DD; start_date after end_date returns 400. status/search/ordering are passed through and apply to the types that support them (sales/revenue use the same status values as the reports). Type-specific extras go in `filters`, e.g. orders: {"product": "..", "category": ".."}; discounts: {"discount_type": ".."}; inventory/products: {"category_id": "1,2"}; products: {"q": "..", "min_price": 10, "max_price": 500, "in_stock": "true"}; complaints: {"priority": ".."}; social_posts: {"platform": ".."}; audit_logs: {"entity": "..", "user": "name or id", "action": ".."}; qr_payments: {"min_amount": 1, "max_amount": 9, "duplicate": "true"}; whatsapp_conversation REQUIRES {"phone_number": ".."}. Unsupported filters for a type are simply ignored by the API."""
        params: dict[str, Any] = {
            "type": type, "start_date": start_date, "end_date": end_date,
            "status": status, "search": search, "ordering": ordering,
        }
        if filters:
            params.update(filters)
        return client.request("GET", "analytics/export/", params=_clean(params), require_auth=True)
