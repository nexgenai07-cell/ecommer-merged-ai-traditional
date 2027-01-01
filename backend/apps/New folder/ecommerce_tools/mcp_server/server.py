"""Direct MCP server for existing E-commerce DRF APIs. Run: python -m mcp_server.server"""
from mcp.server.fastmcp import FastMCP
from common.api_client import client
from mcp_server.tools.products import register_product_tools
from mcp_server.tools.categories import register_category_tools
from mcp_server.tools.discounts_reviews import register_product_extra_tools
from mcp_server.tools.orders import register_orders_tools
from mcp_server.tools.cart import register_cart_tools
from mcp_server.tools.wishlist import register_wishlist_tools
from mcp_server.tools.analytics import register_analytics_tools
from mcp_server.tools.notifications import register_notification_tools
from mcp_server.tools.users import register_user_tools
from mcp_server.tools.payments import register_payment_tools
from mcp_server.tools.returns import register_returns_tools
from mcp_server.tools.stores import register_stores_tools

mcp = FastMCP("ecommerce-direct-mcp-tools")
register_product_tools(mcp, client)
register_category_tools(mcp, client)
register_product_extra_tools(mcp, client)
register_orders_tools(mcp)
register_cart_tools(mcp, client)
register_wishlist_tools(mcp, client)
register_analytics_tools(mcp, client)
register_notification_tools(mcp, client)
register_user_tools(mcp, client)
register_payment_tools(mcp, client)
register_returns_tools(mcp, client)   # get_open_complaints_count + complaint thread (list/post messages)
register_stores_tools(mcp, client)    # get_my_store / update_my_store / partial_update_my_store

if __name__ == "__main__":
    mcp.run()