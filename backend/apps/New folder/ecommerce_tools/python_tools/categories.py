"""Python tools corresponding to the existing Categories DRF endpoints."""
from typing import Any
from ecommerce_tools.common.api_client import client

BASE = "categories/"


def list_categories(search: str | None = None, start_date: str | None = None,
                    end_date: str | None = None, ordering: str | None = None,
                    page: int | None = None, page_size: int | None = None) -> Any:
    """GET /categories/; supports search/date/order and opt-in pagination."""
    params = {k: v for k, v in {"search": search, "start_date": start_date,
        "end_date": end_date, "ordering": ordering, "page": page,
        "page_size": page_size}.items() if v is not None}
    return client.request("GET", BASE, params=params)


def get_category(category_id: int) -> Any:
    """GET /categories/{id}/; public category details."""
    return client.request("GET", f"{BASE}{category_id}/")


def create_category(data: dict[str, Any], image_path: str | None = None) -> Any:
    """POST /categories/; admin-only. Optional image_path uploads the category image."""
    if image_path:
        return client.upload_file("POST", BASE, image_path, data=data)
    return client.request("POST", BASE, json=data, require_auth=True)


def update_category(category_id: int, data: dict[str, Any], image_path: str | None = None) -> Any:
    """PUT /categories/{id}/; admin-only full update; optional category image upload."""
    path = f"{BASE}{category_id}/"
    if image_path:
        return client.upload_file("PUT", path, image_path, data=data)
    return client.request("PUT", path, json=data, require_auth=True)


def partial_update_category(category_id: int, data: dict[str, Any], image_path: str | None = None) -> Any:
    """PATCH /categories/{id}/; admin-only partial update; optional category image upload."""
    path = f"{BASE}{category_id}/"
    if image_path:
        return client.upload_file("PATCH", path, image_path, data=data)
    return client.request("PATCH", path, json=data, require_auth=True)


def delete_category(category_id: int) -> Any:
    """DELETE /categories/{id}/; existing API performs a soft delete."""
    return client.request("DELETE", f"{BASE}{category_id}/", require_auth=True)


def check_category_name(name: str, exclude_id: int | None = None) -> Any:
    """GET /categories/check-name/; admin-only name availability check."""
    params = {"name": name}
    if exclude_id is not None:
        params["exclude_id"] = exclude_id
    return client.request("GET", f"{BASE}check-name/", params=params, require_auth=True)


def bulk_delete_categories(ids: list[int]) -> Any:
    """POST /categories/bulk-delete/; admin-only soft delete."""
    return client.request("POST", f"{BASE}bulk-delete/", json={"ids": ids}, require_auth=True)
