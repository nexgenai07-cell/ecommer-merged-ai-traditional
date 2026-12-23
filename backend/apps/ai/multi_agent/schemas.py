# PATH: apps/ai/multi_agent/schemas.py
"""Model ko dikhne wale tools: catalog aur login customer ke read tools."""


def _fn(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required)},
    }}


SCHEMAS = {s["function"]["name"]: s for s in (
    _fn("search_products",
        "Search the store's products by keyword. To list ALL products pass an empty query.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_product", "Full details of ONE product by numeric id taken from an earlier tool result.",
        {"product_id": {"type": "integer"}}, ["product_id"]),
    _fn("list_categories", "List the store's product categories.",
        {"search": {"type": "string"}}),
    _fn("suggest_products", "Product name suggestions for a partial query.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_product_reviews", "Public reviews of ONE product by id taken from an earlier tool result.",
        {"product_id": {"type": "integer"}}, ["product_id"]),
    _fn("list_my_orders", "The logged-in customer's own orders, newest first, with status and totals."),
    _fn("get_my_order", "Full details of ONE of the customer's orders.",
        {"order_number": {"type": "string", "description": "like ORD-2026-00072"}}, ["order_number"]),
    _fn("track_my_order", "Tracking and status history of ONE of the customer's orders.",
        {"order_number": {"type": "string"}}, ["order_number"]),
    _fn("list_returns", "The customer's own return requests and their status."),
    _fn("list_complaints", "The customer's own complaints and their status."),
    _fn("get_cart", "What is in the customer's cart now, with totals."),
    _fn("get_wishlist", "What is in the customer's wishlist."),
    _fn("filter_admin_orders", "Admin: all customers' orders, newest first. Optional filters.",
        {"start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "status": {"type": "string"}, "search": {"type": "string"}}),
    _fn("get_admin_order_details", "Admin: full details of one order.", {"order_number": {"type": "string"}}, ["order_number"]),
    _fn("admin_list_pending_qr_payments", "Admin: QR payment proofs waiting for review."),
    _fn("get_low_stock_products", "Admin: products that are low on stock."),
    _fn("get_dashboard_summary", "Admin: headline totals, today's orders and revenue, pending orders."),
    _fn("get_sales_report", "Admin: sales over a date range.", {"start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "period": {"type": "string", "enum": ["daily", "weekly", "monthly"]}}),
    _fn("get_revenue_report", "Admin: revenue over a date range.", {"start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "period": {"type": "string", "enum": ["daily", "weekly", "monthly"]}}),
    _fn("get_profit_report", "Admin: profit over a date range.", {"start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "period": {"type": "string", "enum": ["daily", "weekly", "monthly"]}}),
    _fn("get_best_selling_products", "Admin: best selling products.",
        {"start_date": {"type": "string", "description": "YYYY-MM-DD"}, "end_date": {"type": "string", "description": "YYYY-MM-DD"}, "limit": {"type": "integer"}}),
    _fn("list_admin_customers", "Admin: customers; search matches name, phone or email.", {"search": {"type": "string"}}),
    _fn("get_open_complaints_count", "Number of unresolved complaints."),
)}
