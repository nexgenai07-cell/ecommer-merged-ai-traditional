"""Direct MCP tools for the existing Stores DRF endpoint (apps/stores/urls.py).

Single-store setup: the API always works on the one store that exists, at
/stores/me/ (GET any authenticated user, PUT/PATCH admin only). There is no
create or delete endpoint for stores.

Register in server.py:
    from mcp_server.tools.stores import register_stores_tools
    register_stores_tools(mcp, client)
"""
from typing import Any


def register_stores_tools(mcp, client) -> None:
    @mcp.tool()
    def get_my_store() -> Any:
        """Get the current store's details: id, name, logo, subdomain, phone, address, plan, is_active, created_at, updated_at. Single-store setup, so this always returns the one store. Authentication required (any logged-in user)."""
        return client.request("GET", "stores/me/", require_auth=True)

    @mcp.tool()
    def update_my_store(data: dict[str, Any], logo_path: str | None = None) -> Any:
        """Fully update the store (PUT); admin JWT required. Editable fields: name (required for PUT), phone, address, is_active. id, subdomain, plan, created_at and updated_at are read-only and ignored. Optional logo_path uploads a new logo image from a path accessible to the MCP server."""
        if logo_path:
            return client.upload_file("PUT", "stores/me/", logo_path, field_name="logo", data=data)
        return client.request("PUT", "stores/me/", json=data, require_auth=True)

    @mcp.tool()
    def partial_update_my_store(data: dict[str, Any], logo_path: str | None = None) -> Any:
        """Partially update the store (PATCH); admin JWT required. Send only the fields to change: name, phone, address, is_active. id, subdomain, plan, created_at and updated_at are read-only and ignored. Optional logo_path uploads a new logo image from a path accessible to the MCP server."""
        if logo_path:
            return client.upload_file("PATCH", "stores/me/", logo_path, field_name="logo", data=data)
        return client.request("PATCH", "stores/me/", json=data, require_auth=True)
