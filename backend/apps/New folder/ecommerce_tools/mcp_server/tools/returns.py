"""Direct MCP tools for the existing Returns/Complaints DRF endpoints (apps/returns/urls.py).

This module only adds the endpoints that were NOT already covered in orders.py.
Already available there (do not duplicate): list_complaints, get_complaint_details,
admin_update_complaint_status, admin_update_return_status.

Register in server.py:
    from mcp_server.tools.returns import register_returns_tools
    register_returns_tools(mcp, client)
"""
from typing import Any


def register_returns_tools(mcp, client) -> None:
    @mcp.tool()
    def get_open_complaints_count() -> Any:
        """Count of not-yet-resolved complaints (status open or in_progress). A customer token returns only that customer's own count; an admin token returns the count across all customers. Authentication required. Response: {"open_count": <int>}."""
        return client.request("GET", "complaints/open-count/", require_auth=True)

    @mcp.tool()
    def list_complaint_messages(complaint_id: int) -> Any:
        """Get the full message thread of a complaint in chronological order (both customer and admin messages). complaint_id is the numeric complaint ID. Authentication required; a customer can only read their own complaints, an admin can read all."""
        return client.request("GET", f"complaints/{complaint_id}/messages/", require_auth=True)

    @mcp.tool()
    def post_complaint_message(complaint_id: int, message: str) -> Any:
        """Add a message to a complaint thread. Allowed for the complaint's owning customer or any admin; the other party is notified. Posting a message NEVER changes the complaint status (use admin_update_complaint_status for that). message must not be blank. Authentication required."""
        return client.request("POST", f"complaints/{complaint_id}/messages/", json={"message": message}, require_auth=True)
