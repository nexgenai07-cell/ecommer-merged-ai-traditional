"""Python tools corresponding to ProductViewSet and ProductBulkDeleteView.
Discount and Review endpoints are intentionally excluded from this scope.
"""
from typing import Any
from ecommerce_tools.common.api_client import client

BASE = "products/"


def list_products(search: str | None = None, page: int | None = None,
                  page_size: int | None = None, ordering: str | None = None,
                  filters: dict[str, Any] | None = None) -> Any:
    """GET /products/; filters/search/order parameters are forwarded to DRF."""
    params: dict[str, Any] = dict(filters or {})
    for k, v in {"search": search, "page": page, "page_size": page_size,
                 "ordering": ordering}.items():
        if v is not None: params[k] = v
    return client.request("GET", BASE, params=params)


def create_product(data: dict[str, Any], image_path: str | None = None) -> Any:
    """POST /products/; admin-only. Optional image_path uses the endpoint's multipart image field."""
    if image_path:
        return client.upload_file("POST", BASE, image_path, data=data)
    return client.request("POST", BASE, json=data, require_auth=True)


def get_product(product_id: int) -> Any:
    """GET /products/{id}/; public product details (admin response may include extra fields)."""
    return client.request("GET", f"{BASE}{product_id}/")


def update_product(product_id: int, data: dict[str, Any]) -> Any:
    """PUT /products/{id}/; admin-only full update."""
    return client.request("PUT", f"{BASE}{product_id}/", json=data, require_auth=True)


def partial_update_product(product_id: int, data: dict[str, Any]) -> Any:
    """PATCH /products/{id}/; admin-only partial update."""
    return client.request("PATCH", f"{BASE}{product_id}/", json=data, require_auth=True)


def delete_product(product_id: int) -> Any:
    """DELETE /products/{id}/; existing API soft-deletes and removes cart items."""
    return client.request("DELETE", f"{BASE}{product_id}/", require_auth=True)


def search_products(query: str | None = None, filters: dict[str, Any] | None = None) -> Any:
    """GET /products/search/; public filtered product search."""
    params = dict(filters or {})
    if query is not None: params["q"] = query
    return client.request("GET", f"{BASE}search/", params=params)


def suggest_products(query: str) -> Any:
    """GET /products/suggestions/; public navbar type-ahead suggestions."""
    return client.request("GET", f"{BASE}suggestions/", params={"q": query})


def get_low_stock_products(filters: dict[str, Any] | None = None) -> Any:
    """GET /products/low-stock/; admin-only."""
    return client.request("GET", f"{BASE}low-stock/", params=filters or {}, require_auth=True)


def bulk_delete_products(ids: list[int]) -> Any:
    """POST /products/bulk-delete/; admin-only soft delete."""
    return client.request("POST", f"{BASE}bulk-delete/", json={"ids": ids}, require_auth=True)


def upload_product_image(product_id: int, image_path: str, color: str | None = None) -> Any:
    """POST /products/{id}/images/; admin-only multipart image upload."""
    data = {"color": color} if color is not None else None
    return client.upload_file("POST", f"{BASE}{product_id}/images/", image_path, data=data)


def update_product_image(product_id: int, image_id: int, data: dict[str, Any]) -> Any:
    """PATCH /products/{id}/images/{image_id}/; admin-only image/color update."""
    return client.request("PATCH", f"{BASE}{product_id}/images/{image_id}/", json=data, require_auth=True)


def delete_product_image(product_id: int, image_id: int) -> Any:
    """DELETE /products/{id}/images/{image_id}/; admin-only."""
    return client.request("DELETE", f"{BASE}{product_id}/images/{image_id}/", require_auth=True)


def set_primary_product_image(product_id: int, image_id: int) -> Any:
    """PUT /products/{id}/images/{image_id}/set-primary/; admin-only."""
    return client.request("PUT", f"{BASE}{product_id}/images/{image_id}/set-primary/", json={}, require_auth=True)


def adjust_product_stock(product_id: int, delta: int, reason: str, note: str = "") -> Any:
    """POST /products/{id}/stock/adjust/; admin-only atomic stock adjustment."""
    return client.request("POST", f"{BASE}{product_id}/stock/adjust/",
                          json={"delta": delta, "reason": reason, "note": note}, require_auth=True)


def list_product_variants(product_id: int) -> Any:
    """GET /products/{id}/variants/; admin-only, includes inactive variants."""
    return client.request("GET", f"{BASE}{product_id}/variants/", require_auth=True)


def create_product_variant(product_id: int, data: dict[str, Any]) -> Any:
    """POST /products/{id}/variants/; admin-only."""
    return client.request("POST", f"{BASE}{product_id}/variants/", json=data, require_auth=True)


def update_product_variant(product_id: int, variant_id: int, data: dict[str, Any], partial: bool = True) -> Any:
    """PATCH (default) or PUT /products/{id}/variants/{variant_id}/; admin-only."""
    method = "PATCH" if partial else "PUT"
    return client.request(method, f"{BASE}{product_id}/variants/{variant_id}/", json=data, require_auth=True)


def delete_product_variant(product_id: int, variant_id: int) -> Any:
    """DELETE /products/{id}/variants/{variant_id}/; API uses variant soft-delete behavior."""
    return client.request("DELETE", f"{BASE}{product_id}/variants/{variant_id}/", require_auth=True)


def adjust_variant_stock(product_id: int, variant_id: int, delta: int,
                         reason: str, note: str = "") -> Any:
    """POST /products/{id}/variants/{variant_id}/stock/adjust/; admin-only."""
    return client.request("POST", f"{BASE}{product_id}/variants/{variant_id}/stock/adjust/",
                          json={"delta": delta, "reason": reason, "note": note}, require_auth=True)


def check_product_name(name: str, exclude_id: int | None = None) -> Any:
    """GET /products/check-name/; admin-only, case-insensitive name check."""
    params: dict[str, Any] = {"name": name}
    if exclude_id is not None: params["exclude_id"] = exclude_id
    return client.request("GET", f"{BASE}check-name/", params=params, require_auth=True)


def check_product_sku(sku: str, exclude_id: int | None = None) -> Any:
    """GET /products/check-sku/; admin-only, exact case-sensitive SKU check."""
    params: dict[str, Any] = {"sku": sku}
    if exclude_id is not None: params["exclude_id"] = exclude_id
    return client.request("GET", f"{BASE}check-sku/", params=params, require_auth=True)
