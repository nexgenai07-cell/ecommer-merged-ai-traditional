"""Direct MCP tools for the existing E-commerce Orders APIs.

Register with the existing FastMCP instance using register_orders_tools(mcp).
Uses the project's shared `common.api_client.client`; all business logic and
permission checks remain in the existing DRF API.
"""
from typing import Any

try:
    from common.api_client import client
except ImportError as exc:  # provide a useful integration error
    client = None
    _CLIENT_IMPORT_ERROR = exc
else:
    _CLIENT_IMPORT_ERROR = None


def _request(method: str, path: str, *, params=None, data=None):
    if client is None:
        raise RuntimeError(
            "Could not import common.api_client.client. Update the import in "
            "mcp_server/tools/orders.py to match your existing shared API client. "
            f"Original error: {_CLIENT_IMPORT_ERROR}"
        )
    kwargs = {"require_auth": True}
    if params is not None:
        kwargs["params"] = params
    if data is not None:
        kwargs["json"] = data
    return client.request(method, path, **kwargs)


def register_orders_tools(mcp):
    """Register all Orders, Returns, Complaints, and Admin Customer tools."""

    @mcp.tool()
    def checkout_order(data: dict[str, Any]) -> Any:
        """Create an order from the authenticated user's existing cart. Required checkout fields are validated by DRF."""
        return _request("POST", "orders/checkout/", data=data)

    @mcp.tool()
    def get_checkout_prefill() -> Any:
        """Get the authenticated customer's saved address and phone for checkout."""
        return _request("GET", "orders/checkout/prefill/")

    @mcp.tool()
    def save_customer_address(data: dict[str, Any]) -> Any:
        """Save the authenticated customer's shipping address. data uses shipping_address, city, and optional postal_code/phone."""
        return _request("PUT", "orders/save-address/", data=data)

    @mcp.tool()
    def list_my_orders(params: dict[str, Any] | None = None) -> Any:
        """List the authenticated customer's orders. Optional params include page, start_date, and end_date."""
        return _request("GET", "orders/", params=params or {})

    @mcp.tool()
    def get_my_order(order_number: str) -> Any:
        """Get details for an order belonging to the authenticated customer."""
        return _request("GET", f"orders/{order_number}/")

    @mcp.tool()
    def cancel_my_order(order_number: str, data: dict[str, Any] | None = None) -> Any:
        """Request cancellation of the authenticated customer's order; API rules determine eligibility."""
        return _request("PUT", f"orders/{order_number}/cancel/", data=data or {})

    @mcp.tool()
    def track_my_order(order_number: str) -> Any:
        """Get tracking/status information for the authenticated customer's order."""
        return _request("GET", f"orders/{order_number}/track/")

    @mcp.tool()
    def create_order_return(order_number: str, reason: str) -> Any:
        """Create a return request for an eligible delivered order. The API validates eligibility and duplicate requests."""
        return _request("POST", f"orders/{order_number}/return/", data={"reason": reason})

    @mcp.tool()
    def list_returns(params: dict[str, Any] | None = None) -> Any:
        """List return requests visible to the authenticated user; admins may see all according to DRF permissions."""
        return _request("GET", "returns/", params=params or {})

    @mcp.tool()
    def get_return_details(return_id: int) -> Any:
        """Get one return request by its numeric ID, subject to API ownership permissions."""
        return _request("GET", f"returns/{return_id}/")

    @mcp.tool()
    def admin_update_return_status(return_id: int, status: str) -> Any:
        """Admin-only: update a return status. Use only a status accepted by the existing API serializer."""
        return _request("PUT", f"admin/returns/{return_id}/status/", data={"status": status})

    @mcp.tool()
    def list_admin_orders(params: dict[str, Any] | None = None) -> Any:
        """Admin-only: list orders. Optional params are passed through to the existing API."""
        return _request("GET", "admin/orders/", params=params or {})

    @mcp.tool()
    def filter_admin_orders(params: dict[str, Any] | None = None) -> Any:
        """Admin-only: filter orders using supported query params such as status, start_date, end_date, search, customer_id, and page."""
        return _request("GET", "admin/orders/filter/", params=params or {})

    @mcp.tool()
    def get_admin_order_details(order_number: str) -> Any:
        """Admin-only: retrieve full order details by order number."""
        return _request("GET", f"admin/orders/{order_number}/")

    @mcp.tool()
    def admin_update_order_status(order_number: str, data: dict[str, Any]) -> Any:
        """Admin-only: update order status. data may contain status, tracking_number, and cancellation_reason; DRF enforces business rules."""
        return _request("PUT", f"admin/orders/{order_number}/status/", data=data)

    @mcp.tool()
    def admin_reinstate_order(order_number: str) -> Any:
        """Admin-only: reinstate a cancelled order so the customer can attempt payment again."""
        return _request("PUT", f"admin/orders/{order_number}/reinstate/", data={})

    @mcp.tool()
    def list_complaints(params: dict[str, Any] | None = None) -> Any:
        """List complaints visible to the authenticated user; admin/customer visibility is enforced by DRF."""
        return _request("GET", "complaints/", params=params or {})

    @mcp.tool()
    def create_complaint(data: dict[str, Any]) -> Any:
        """Create a complaint using JSON. Supply fields accepted by the existing CreateComplaintSerializer; DRF validates order ownership."""
        return _request("POST", "complaints/", data=data)

    @mcp.tool()
    def create_complaint_with_attachment(data: dict[str, Any], file_path: str) -> Any:
        """Create a complaint with one uploaded file using the existing shared API client's upload_file method. Confirm the backend serializer's actual file field name before using; this tool passes data unchanged and uses the client's default file field behavior."""
        if client is None:
            raise RuntimeError(
                "Could not import common.api_client.client. Update the import in "
                "mcp_server/tools/orders.py to match your existing shared API client. "
                f"Original error: {_CLIENT_IMPORT_ERROR}"
            )
        upload = getattr(client, "upload_file", None)
        if not callable(upload):
            raise RuntimeError("The shared API client has no upload_file(method, path, file_path, data=...) method.")
        return upload("POST", "complaints/", file_path, data=data)

    @mcp.tool()
    def get_complaint_details(complaint_id: int) -> Any:
        """Get complaint details by ID, subject to API ownership permissions."""
        return _request("GET", f"complaints/{complaint_id}/")

    @mcp.tool()
    def admin_update_complaint_status(complaint_id: int, status: str) -> Any:
        """Admin-only: update complaint status using a status accepted by the existing API serializer."""
        return _request("PUT", f"admin/complaints/{complaint_id}/status/", data={"status": status})

    @mcp.tool()
    def admin_respond_to_complaint(complaint_id: int, response: str) -> Any:
        """Admin-only: send a response to a complaint; the API marks it resolved."""
        return _request("PUT", f"admin/complaints/{complaint_id}/respond/", data={"response": response})

    @mcp.tool()
    def list_admin_customers(search: str | None = None) -> Any:
        """Admin-only: list customers; optional search matches name, phone, or email."""
        params = {"search": search} if search else {}
        return _request("GET", "admin/customers/", params=params)

    @mcp.tool()
    def get_admin_customer_details(customer_id: int) -> Any:
        """Admin-only: retrieve customer details, including order count and total spent."""
        return _request("GET", f"admin/customers/{customer_id}/")

    return {
        "checkout_order", "get_checkout_prefill", "save_customer_address",
        "list_my_orders", "get_my_order", "cancel_my_order", "track_my_order",
        "create_order_return", "list_returns", "get_return_details",
        "admin_update_return_status", "list_admin_orders", "filter_admin_orders",
        "get_admin_order_details", "admin_update_order_status", "admin_reinstate_order",
        "list_complaints", "create_complaint", "create_complaint_with_attachment", "get_complaint_details",
        "admin_update_complaint_status", "admin_respond_to_complaint",
        "list_admin_customers", "get_admin_customer_details",
    }
