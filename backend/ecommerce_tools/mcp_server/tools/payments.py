"""Direct MCP tools for the existing Payments DRF endpoints (apps/payments/urls.py).

Two url lists are covered:
* `urlpatterns`               -> /api/v1/payments/        (customer side)
* `admin_payment_urlpatterns` -> /api/v1/admin/payments/  (Admin only)

Every tool calls the existing API through the shared client; no business logic
lives here. All of these endpoints need a logged-in user, so every tool uses
require_auth=True (ECOMMERCE_API_TOKEN must be set):

* Customer token: create_payment_intent, upload_qr_payment_proof,
  extend_qr_upload_time, get_payment_qr_image (own orders only).
* Admin token: everything named admin_* / *_qr_payment(s) below.

NOT exposed: POST payments/stripe/webhook/. It is called by Stripe's servers
with a signed payload (Stripe-Signature header) and is not meant to be
triggered by an LLM/tool.

QR payment lifecycle (for the docstrings below):
  proof uploaded -> payment under_review -> admin approves (paid, order
  confirmed) or rejects (rejected, customer may re-upload). The 3rd rejection
  cancels the order permanently and releases stock.
"""
from typing import Any


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    """Drop None / empty-string values so only real filters reach the API."""
    return {k: v for k, v in params.items() if v is not None and v != ""}


def register_payment_tools(mcp, client) -> None:
    # ------------------------------------------------------------------
    # Customer side  (/api/v1/payments/)
    # ------------------------------------------------------------------
    @mcp.tool()
    def create_payment_intent(order_number: str) -> Any:
        """Customer: create a Stripe payment intent for one of the logged-in customer's own orders. Returns client_secret for the Stripe frontend. Errors: 400 if the order has no payment record, is already paid, or uses QR payment (QR orders must use upload_qr_payment_proof instead); 404 if the order is not found or not the caller's. If the order total is Rs. 0 after discount, a message says no payment is needed."""
        return client.request("POST", "payments/create-intent/", json={"order_number": order_number}, require_auth=True)

    @mcp.tool()
    def upload_qr_payment_proof(order_number: str, screenshot_path: str, transaction_id: str | None = None) -> Any:
        """Customer: upload a payment screenshot as proof for a QR-payment order (multipart upload). screenshot_path is a local IMAGE file path on the machine running this MCP server. transaction_id is optional. Effect: payment becomes under_review, order stays pending_payment, stock stays reserved, and a fresh upload is accepted again after the 1st or 2nd rejection. Refused for cancelled orders (including after the 3rd rejection). Scan the QR first (get_payment_qr_image)."""
        data: dict[str, Any] = {"order_number": order_number}
        if transaction_id:
            data["transaction_id"] = transaction_id
        return client.upload_file("POST", "payments/qr/proof/", screenshot_path, field_name="screenshot", data=data)

    @mcp.tool()
    def extend_qr_upload_time(order_number: str) -> Any:
        """Customer: "Need more time?" for a QR order. Extends the proof-upload deadline to 5 minutes from NOW. Usable only ONCE per order and only while no proof has been uploaded yet (order still order_placed). Otherwise the API returns an error."""
        return client.request("POST", "payments/qr/extend-time/", json={"order_number": order_number}, require_auth=True)

    @mcp.tool()
    def get_payment_qr_image() -> Any:
        """Logged-in user: get the store's payment QR code the customer should scan. Returns {store_id, qr_image_url, is_default, updated_at}; is_default=true means the admin has not uploaded a QR yet and a placeholder is shown."""
        return client.request("GET", "payments/qr/image/", require_auth=True)

    # ------------------------------------------------------------------
    # Admin: QR payment review  (/api/v1/admin/payments/)
    # ------------------------------------------------------------------
    @mcp.tool()
    def admin_list_pending_qr_payments(page: int | None = None, page_size: int | None = None) -> Any:
        """Admin only: the review queue, i.e. QR payments with status under_review, oldest submission first. Paginated {count, next, previous, results}; each result has order_number, customer, amount, screenshot_url, transaction_id, submitted_at, duplicate_warning. Use admin_list_qr_payments for other statuses/filters."""
        return client.request(
            "GET", "admin/payments/qr/pending/",
            params=_clean({"page": page, "page_size": page_size}),
            require_auth=True,
        )

    @mcp.tool()
    def admin_list_qr_payments(
        status: str | None = None,
        search: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        min_amount: float | None = None,
        max_amount: float | None = None,
        duplicate: bool | None = None,
        ordering: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> Any:
        """Admin only: the QR Payments page list. Every QR payment that has a submitted proof, in ANY status, filtered server-side. Paginated {count, next, previous, results}. status: under_review (aliases pending, pending_review), paid (alias approved), rejected, refunded, or all (default). search matches order number, customer name/phone/email and transaction id. start_date/end_date (YYYY-MM-DD) filter by the day the proof was submitted. min_amount/max_amount filter order totals (non-negative, min <= max, else 400). duplicate=true shows only proofs flagged as possible duplicates. ordering: submitted_at, amount or customer_name (prefix - for descending; default -submitted_at)."""
        return client.request(
            "GET", "admin/payments/qr/",
            params=_clean({
                "status": status, "search": search,
                "start_date": start_date, "end_date": end_date,
                "min_amount": min_amount, "max_amount": max_amount,
                "duplicate": None if duplicate is None else ("true" if duplicate else "false"),
                "ordering": ordering, "page": page, "page_size": page_size,
            }),
            require_auth=True,
        )

    @mcp.tool()
    def admin_get_qr_payment_stats(start_date: str | None = None, end_date: str | None = None) -> Any:
        """Admin only: numbers for the QR Payments stat cards: total, pending_review, approved, rejected, refunded, duplicate_warnings, submitted_today, awaiting_proof, approved_amount, pending_amount. Optional start_date/end_date (YYYY-MM-DD) narrow it to proofs submitted in that period."""
        return client.request(
            "GET", "admin/payments/qr/stats/",
            params=_clean({"start_date": start_date, "end_date": end_date}),
            require_auth=True,
        )

    @mcp.tool()
    def admin_approve_qr_payment(order_number: str) -> Any:
        """Admin only: approve ONE QR payment (PUT, no body). Effect: payment -> paid, order -> confirmed, stock is confirmed (total and reserved stock reduced), customer is notified. Works on a first review or a re-review after an earlier rejection. 404 if the order is not found; error if the payment is not under_review. Use admin_bulk_approve_qr_payments for many."""
        return client.request("PUT", f"admin/payments/qr/{order_number}/approve/", require_auth=True)

    @mcp.tool()
    def admin_reject_qr_payment(order_number: str, reason: str) -> Any:
        """Admin only: reject ONE QR payment. reason is MANDATORY (shown to the customer). Rejections 1 and 2: payment -> rejected, order stays pending_payment, stock stays reserved, customer must re-upload proof. 3rd rejection: the order is permanently cancelled and stock is released (the response shows rejection_count and permanently_cancelled). Only payments that are under_review can be rejected."""
        return client.request("PUT", f"admin/payments/qr/{order_number}/reject/", json={"reason": reason}, require_auth=True)

    @mcp.tool()
    def admin_bulk_approve_qr_payments(order_numbers: list[str]) -> Any:
        """Admin only: approve MANY QR payments in one request. order_numbers is a non-empty list such as ["ORD-2026-00001", "ORD-2026-00002"]. Each order runs through the same rules as admin_approve_qr_payment. Always 200 with {approved_ids, missing_ids, failed:[{id, error}], message, results}, so check `failed` and `missing_ids` for orders that were not approved."""
        return client.request("POST", "admin/payments/qr/bulk-approve/", json={"order_numbers": order_numbers}, require_auth=True)

    @mcp.tool()
    def admin_bulk_reject_qr_payments(order_numbers: list[str], reason: str) -> Any:
        """Admin only: reject MANY QR payments in one request. order_numbers is a non-empty list; reason is MANDATORY and the same reason is applied and shown to every customer. Each order follows the 3-strike rule of admin_reject_qr_payment (the 3rd rejection cancels that order permanently). Always 200 with {rejected_ids, missing_ids, failed:[{id, error}], message, results}; results include rejection_count and permanently_cancelled."""
        return client.request("POST", "admin/payments/qr/bulk-reject/", json={"order_numbers": order_numbers, "reason": reason}, require_auth=True)

    # ------------------------------------------------------------------
    # Admin: store payment QR image
    # ------------------------------------------------------------------
    @mcp.tool()
    def admin_get_payment_qr_image() -> Any:
        """Admin only: get the store's current payment QR image: {store_id, qr_image_url, is_default, updated_at}. is_default=true means no custom QR has been uploaded and a placeholder is in use."""
        return client.request("GET", "admin/payments/qr/image/", require_auth=True)

    @mcp.tool()
    def admin_upload_payment_qr_image(image_path: str) -> Any:
        """Admin only: upload or REPLACE the store's payment QR image (multipart, field `image`). image_path is a local image file path on the machine running this MCP server; it must be a real image under 5MB. The previous QR file is deleted. Returns the new QR payload."""
        return client.upload_file("POST", "admin/payments/qr/image/", image_path, field_name="image")

    @mcp.tool()
    def admin_delete_payment_qr_image() -> Any:
        """Admin only: remove the custom payment QR image; customers will see the placeholder QR again. Destructive: only call when the admin clearly asked for it."""
        return client.request("DELETE", "admin/payments/qr/image/", require_auth=True)
