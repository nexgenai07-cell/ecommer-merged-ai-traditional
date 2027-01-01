"""Direct MCP tools for the existing Notifications DRF endpoints (apps/notifications/urls.py,
mounted at /api/v1/notifications/).

Every tool calls the existing API through the shared client; no business logic
lives here. All endpoints need a logged-in user, so every tool uses
require_auth=True (ECOMMERCE_API_TOKEN must be set):

* Customer token: sees own notifications + store-wide broadcasts (only those
  created after the customer registered).
* Admin token: sees only notifications addressed to the admin (new order,
  return, complaint, ...); "promotion" notifications are never shown to admins.
* send_notification is Admin-only.
"""
from typing import Any


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    """Drop None / empty-string values so only real filters reach the API."""
    return {k: v for k, v in params.items() if v is not None and v != ""}


def register_notification_tools(mcp, client) -> None:
    @mcp.tool()
    def list_notifications(
        type: str | None = None,
        is_read: bool | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """List the current user's notifications, newest first. Optional filters: type (order, promotion or system; any other value is ignored) and is_read (true = read only, false = unread only). Paginated: returns {count, next, previous, results, unread_count, unread_by_type}. unread_count and unread_by_type are always the user's TOTAL unread numbers, not affected by the filters. Each result has id, title, message, type, reference_type, reference_id, is_read, created_at (Asia/Karachi time) and customer_name (admins only). Use the id with get_notification or mark_notification_read."""
        return client.request(
            "GET", "notifications/",
            params=_clean({
                "type": type,
                "is_read": None if is_read is None else ("true" if is_read else "false"),
                "page": page, "page_size": page_size,
            }),
            require_auth=True,
        )

    @mcp.tool()
    def get_notification(notification_id: int) -> Any:
        """Get one notification by id (from list_notifications). Returns 404 if it does not exist or is not visible to the current user."""
        return client.request("GET", f"notifications/{notification_id}/", require_auth=True)

    @mcp.tool()
    def mark_notification_read(notification_id: int) -> Any:
        """Mark one notification as read (PUT). Returns the updated notification. 404 if it does not exist or is not visible to the current user. Note: a broadcast is one shared row, so reading it marks it read for every customer."""
        return client.request("PUT", f"notifications/{notification_id}/read/", require_auth=True)

    @mcp.tool()
    def mark_all_notifications_read() -> Any:
        """Mark ALL of the current user's unread notifications as read. Returns {message, updated_count}."""
        return client.request("POST", "notifications/mark-all-read/", require_auth=True)

    @mcp.tool()
    def send_notification(
        title: str,
        message: str,
        user_id: int | None = None,
        type: str = "system",
        sent_via: str = "web",
        reference_type: str | None = None,
        reference_id: str | None = None,
    ) -> Any:
        """Admin only: create and send a notification. title and message are required. user_id = one specific user; omit it for a BROADCAST to all customers. type: system (default), order or promotion. sent_via (channel): web (default), in_app, email or whatsapp. With sent_via=email a real email is also sent (to that user, or to every active customer for a broadcast) and the response includes email_recipients. reference_type (order, return, complaint or product) and reference_id must be given TOGETHER or both omitted, otherwise 400. Errors: 400 invalid type/sent_via/missing fields, 404 unknown user_id, 409 no store configured. The send is recorded in the audit log. Returns the created notification (201)."""
        body: dict[str, Any] = {"title": title, "message": message, "type": type, "sent_via": sent_via}
        if user_id is not None:
            body["user"] = user_id
        if reference_type:
            body["reference_type"] = reference_type
        if reference_id:
            body["reference_id"] = reference_id
        return client.request("POST", "notifications/send/", json=body, require_auth=True)
