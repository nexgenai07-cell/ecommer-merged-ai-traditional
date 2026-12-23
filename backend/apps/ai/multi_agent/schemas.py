# PATH: apps/ai/multi_agent/schemas.py
"""Model ko dikhne wale tools. Abhi sirf catalog (guest); baqi agle steps me."""


def _fn(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required)},
    }}


SCHEMAS = {s["function"]["name"]: s for s in (
    _fn("search_products",
        "Search the store's products by keyword. To list ALL products pass an empty query.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_product", "Full details of ONE product by numeric id taken from an earlier tool result.",
        {"product_id": {"type": "integer"}}, ["product_id"]),
    _fn("list_categories", "List the store's product categories.",
        {"search": {"type": "string"}}),
    _fn("suggest_products", "Product name suggestions for a partial query.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_product_reviews", "Public reviews of ONE product by id taken from an earlier tool result.",
        {"product_id": {"type": "integer"}}, ["product_id"]),
)}
