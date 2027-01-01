"""Direct MCP tools for existing Products DRF endpoints."""
from typing import Any

def register_product_tools(mcp, client) -> None:
    @mcp.tool()
    def list_products(search: str | None = None, page: int | None = None, page_size: int | None = None, ordering: str | None = None, filters: dict[str, Any] | None = None) -> Any:
        """List products with optional search, pagination, ordering and query filters."""
        params=dict(filters or {})
        for k,v in {"search":search,"page":page,"page_size":page_size,"ordering":ordering}.items():
            if v is not None: params[k]=v
        return client.request("GET", "products/", params=params)
    @mcp.tool()
    def create_product(data: dict[str, Any], image_path: str | None = None) -> Any:
        """Create a product; admin JWT required. Include all serializer-required fields such as purchase_price when required by the API."""
        if image_path: return client.upload_file("POST", "products/", image_path, data=data)
        return client.request("POST", "products/", json=data, require_auth=True)
    @mcp.tool()
    def get_product(product_id: int) -> Any:
        """Get public product details by ID."""
        return client.request("GET", f"products/{product_id}/")
    @mcp.tool()
    def update_product(product_id: int, data: dict[str, Any]) -> Any:
        """Fully update a product; admin JWT required."""
        return client.request("PUT", f"products/{product_id}/", json=data, require_auth=True)
    @mcp.tool()
    def partial_update_product(product_id: int, data: dict[str, Any]) -> Any:
        """Partially update a product; admin JWT required."""
        return client.request("PATCH", f"products/{product_id}/", json=data, require_auth=True)
    @mcp.tool()
    def delete_product(product_id: int) -> Any:
        """Soft-delete a product through the existing API; admin JWT required."""
        return client.request("DELETE", f"products/{product_id}/", require_auth=True)
    @mcp.tool()
    def search_products(query: str | None = None, filters: dict[str, Any] | None = None) -> Any:
        """Search products through the existing public search endpoint."""
        params=dict(filters or {})
        if query is not None: params["q"]=query
        return client.request("GET", "products/search/", params=params)
    @mcp.tool()
    def suggest_products(query: str) -> Any:
        """Get public product autocomplete suggestions."""
        return client.request("GET", "products/suggestions/", params={"q":query})
    @mcp.tool()
    def get_low_stock_products(filters: dict[str, Any] | None = None) -> Any:
        """Get low-stock products; admin JWT required."""
        return client.request("GET", "products/low-stock/", params=filters or {}, require_auth=True)
    @mcp.tool()
    def bulk_delete_products(ids: list[int]) -> Any:
        """Soft-delete multiple products by ID; admin JWT required."""
        return client.request("POST", "products/bulk-delete/", json={"ids":ids}, require_auth=True)
    @mcp.tool()
    def upload_product_image(product_id: int, image_path: str, color: str | None = None) -> Any:
        """Upload a product image from a path accessible to the MCP server; admin JWT required."""
        data={"color":color} if color is not None else None
        return client.upload_file("POST", f"products/{product_id}/images/", image_path, data=data)
    @mcp.tool()
    def update_product_image(product_id: int, image_id: int, data: dict[str, Any]) -> Any:
        """Update product image metadata; admin JWT required."""
        return client.request("PATCH", f"products/{product_id}/images/{image_id}/", json=data, require_auth=True)
    @mcp.tool()
    def delete_product_image(product_id: int, image_id: int) -> Any:
        """Delete a product image; admin JWT required."""
        return client.request("DELETE", f"products/{product_id}/images/{image_id}/", require_auth=True)
    @mcp.tool()
    def set_primary_product_image(product_id: int, image_id: int) -> Any:
        """Set a product image as primary; admin JWT required."""
        return client.request("PUT", f"products/{product_id}/images/{image_id}/set-primary/", json={}, require_auth=True)
    @mcp.tool()
    def adjust_product_stock(product_id: int, delta: int, reason: str, note: str = "") -> Any:
        """Adjust product stock atomically through the API; admin JWT required."""
        return client.request("POST", f"products/{product_id}/stock/adjust/", json={"delta":delta,"reason":reason,"note":note}, require_auth=True)
    @mcp.tool()
    def list_product_variants(product_id: int) -> Any:
        """List product variants; admin JWT required."""
        return client.request("GET", f"products/{product_id}/variants/", require_auth=True)
    @mcp.tool()
    def create_product_variant(product_id: int, data: dict[str, Any]) -> Any:
        """Create a product variant; admin JWT required."""
        return client.request("POST", f"products/{product_id}/variants/", json=data, require_auth=True)
    @mcp.tool()
    def update_product_variant(product_id: int, variant_id: int, data: dict[str, Any], partial: bool = True) -> Any:
        """Update a variant; PATCH by default or PUT when partial=false; admin JWT required."""
        return client.request("PATCH" if partial else "PUT", f"products/{product_id}/variants/{variant_id}/", json=data, require_auth=True)
    @mcp.tool()
    def delete_product_variant(product_id: int, variant_id: int) -> Any:
        """Soft-delete a product variant; admin JWT required."""
        return client.request("DELETE", f"products/{product_id}/variants/{variant_id}/", require_auth=True)
    @mcp.tool()
    def adjust_variant_stock(product_id: int, variant_id: int, delta: int, reason: str, note: str = "") -> Any:
        """Adjust variant stock atomically; admin JWT required."""
        return client.request("POST", f"products/{product_id}/variants/{variant_id}/stock/adjust/", json={"delta":delta,"reason":reason,"note":note}, require_auth=True)
    @mcp.tool()
    def check_product_name(name: str, exclude_id: int | None = None) -> Any:
        """Check product-name availability; admin JWT required."""
        params={"name":name}
        if exclude_id is not None: params["exclude_id"]=exclude_id
        return client.request("GET", "products/check-name/", params=params, require_auth=True)
    @mcp.tool()
    def check_product_sku(sku: str, exclude_id: int | None = None) -> Any:
        """Check product-SKU availability; admin JWT required."""
        params={"sku":sku}
        if exclude_id is not None: params["exclude_id"]=exclude_id
        return client.request("GET", "products/check-sku/", params=params, require_auth=True)
