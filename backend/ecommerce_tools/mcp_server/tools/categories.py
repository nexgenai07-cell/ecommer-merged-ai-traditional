"""Direct MCP tools for existing Categories DRF endpoints."""
from typing import Any

def register_category_tools(mcp, client) -> None:
    @mcp.tool()
    def list_categories(search: str | None = None, start_date: str | None = None, end_date: str | None = None, ordering: str | None = None, page: int | None = None, page_size: int | None = None) -> Any:
        """List public categories with optional search, date filters, ordering and pagination."""
        params = {k:v for k,v in {"search":search,"start_date":start_date,"end_date":end_date,"ordering":ordering,"page":page,"page_size":page_size}.items() if v is not None}
        return client.request("GET", "categories/", params=params)
    @mcp.tool()
    def get_category(category_id: int) -> Any:
        """Get public category details by ID."""
        return client.request("GET", f"categories/{category_id}/")
    @mcp.tool()
    def create_category(data: dict[str, Any], image_path: str | None = None) -> Any:
        """Create a category; admin JWT required. Optional image_path uploads an image."""
        if image_path: return client.upload_file("POST", "categories/", image_path, data=data)
        return client.request("POST", "categories/", json=data, require_auth=True)
    @mcp.tool()
    def update_category(category_id: int, data: dict[str, Any], image_path: str | None = None) -> Any:
        """Fully update a category; admin JWT required."""
        path=f"categories/{category_id}/"
        if image_path: return client.upload_file("PUT", path, image_path, data=data)
        return client.request("PUT", path, json=data, require_auth=True)
    @mcp.tool()
    def partial_update_category(category_id: int, data: dict[str, Any], image_path: str | None = None) -> Any:
        """Partially update a category; admin JWT required."""
        path=f"categories/{category_id}/"
        if image_path: return client.upload_file("PATCH", path, image_path, data=data)
        return client.request("PATCH", path, json=data, require_auth=True)
    @mcp.tool()
    def delete_category(category_id: int) -> Any:
        """Soft-delete a category; admin JWT required."""
        return client.request("DELETE", f"categories/{category_id}/", require_auth=True)
    @mcp.tool()
    def check_category_name(name: str, exclude_id: int | None = None) -> Any:
        """Check category-name availability; admin JWT required."""
        params={"name":name}
        if exclude_id is not None: params["exclude_id"]=exclude_id
        return client.request("GET", "categories/check-name/", params=params, require_auth=True)
    @mcp.tool()
    def bulk_delete_categories(ids: list[int]) -> Any:
        """Soft-delete multiple categories; admin JWT required."""
        return client.request("POST", "categories/bulk-delete/", json={"ids":ids}, require_auth=True)
