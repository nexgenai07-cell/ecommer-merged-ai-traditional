# PATH: apps/ai/multi_agent/category_products.py
"""
ADMIN: "<naam> category ke products dikhao" -> us category ke SAARE products, code se (bina model),
taake koi product chhoot na jaye.
"""
import logging
import re

from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

_ASK = re.compile(r"(?=.*categor)(?=.*(product|item))", re.I | re.S)
_CHANGE = re.compile(r"\b(add|create|bana\w*|delete|del|remove|hata\w*|update|change|badal\w*|edit|set|move)\b", re.I)


def _all_rows(tool, user):
    rows, seen = [], set()
    for page in range(1, 101):
        data = run_tool(tool, {"page": page, "page_size": 100}, user=user).get("data")
        if isinstance(data, dict) and "status_code" in data:
            data = data.get("data")
        batch = data.get("results", []) if isinstance(data, dict) else (data or [])
        new = [r for r in batch if r.get("id") not in seen]
        rows += new
        seen.update(r.get("id") for r in new)
        if not new or not isinstance(data, dict) or not data.get("next") and len(rows) >= data.get("count", 0):
            break
    return rows


def _in_category(product, category):
    value = product.get("category")
    if isinstance(value, dict):
        value = value.get("id")
    if value is None:
        value = product.get("category_id")
    if value is None:
        value = product.get("category_name")
    return str(value).lower() in (str(category.get("id")), str(category.get("name")).lower())


def _line(p):
    price, final = p.get("price"), p.get("final_price")
    parts = [f"Rs {price}"]
    if final and str(final) != str(price):
        parts = [f"Rs {final} (pehle Rs {price})"]
    stock = next((p[k] for k in ("available_stock", "total_stock", "stock") if p.get(k) is not None), None)
    if stock is not None:
        parts.append(f"stock {stock}")
    if p.get("sku"):
        parts.append(f"SKU {p['sku']}")
    return f"- {p.get('name')} (id {p.get('id')}): " + ", ".join(parts)


def handle(text, user):
    """(text, None, suggestions) ya None."""
    if not _ASK.search(text or "") or _CHANGE.search(text):
        return None
    try:
        named = [c for c in _all_rows("list_categories", user)
                 if c.get("name") and re.search(rf"(?<!\w){re.escape(c['name'])}(?!\w)", text, re.I)]
        if not named:
            return None
        category = max(named, key=lambda c: len(c["name"]))
        rows = [p for p in _all_rows("list_products", user) if _in_category(p, category)]
    except ToolError as exc:
        logger.warning("[multi_agent] category products fail: %s", exc)
        return None
    if not rows:
        return f"'{category['name']}' category mein koi product nahi hai.", None, []
    head = f"'{category['name']}' category mein {len(rows)} products hain:"
    return head + "\n" + "\n".join(_line(p) for p in rows), None, []