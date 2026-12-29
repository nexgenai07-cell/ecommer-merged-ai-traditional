# PATH: apps/ai/multi_agent/trending.py
"""
"Trending / best selling kya hai?" ka jawab, bina model ke.

Ranking purane get_trending_products wali: cancelled orders chhor kar sab se zyada bikne wale.
Public MCP tool is ke liye nahi hai, is liye ginti ORM se; har product ki detail
MCP tool get_product se. Customer ko bikri ki ginti kabhi nahi dikhai jati.
"""
import logging
import re

from django.db.models import Sum

from .stock import in_stock
from . import base
from .catalog import was_price
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

_TRENDING = re.compile(
    r"trending|\bpopular\b|best[\s-]*sell\w*|top[\s-]*sell\w*|most\s+(sold|bought|popular)|"
    r"(sab|sb)\s*se\s*(zyada|ziada)\s*(bik|kharid|khareed)\w*", re.I)
_OTHER_JOB = re.compile(r"\bcart\b|wishlist|report|revenue|profit|(my|mera|mere|meri)\s+order", re.I)
LIMIT = 5


def _top_product_ids():
    from apps.orders.models import OrderItem
    rows = (OrderItem.objects
            .exclude(order__status="cancelled")
            .values("product_id")
            .annotate(total_units=Sum("quantity"))
            .order_by("-total_units")[:LIMIT * 3])   # kuch band / out of stock ho sakte hain
    return [row["product_id"] for row in rows if row["product_id"]]


def _stock(product):
    for key in ("available_stock", "stock", "total_stock"):
        if product.get(key) is not None:
            return product[key]
    return None


def _image(product):
    images = [i for i in (product.get("images") or []) if isinstance(i, dict)]
    primary = next((i for i in images if i.get("is_primary")), images[0] if images else {})
    image = primary.get("image_url") or product.get("primary_image") or product.get("image")
    if isinstance(image, dict):
        return image.get("image_url") or image.get("image")
    return image


def try_trending(user_message, image=None, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    try:
        text = user_message or ""
        if not base.enabled() or image or not _TRENDING.search(text) or _OTHER_JOB.search(text):
            return None

        from apps.ai.language_preference import get_language_preference
        english = get_language_preference(session_key) == "english"

        lines, cards = [], []
        for product_id in _top_product_ids():
            try:
                product = run_tool("get_product", {"product_id": product_id}).get("data") or {}
            except ToolError:
                continue   # delete ya band product
            stock = _stock(product)
            if product.get("is_active") is False or (stock is not None and int(stock) <= 0):
                continue
            price = product.get("final_price") or product.get("sale_price") or product.get("price")
            old = was_price(product)
            line = f"- {product.get('name')}: Rs {price}"
            if old and float(old) > float(price):
                line += f" (was Rs {old})" if english else f" (pehle Rs {old})"
            lines.append(line)
            category = product.get("category")
            cards.append({
                "in_stock": in_stock(product), "product_id": product.get("id"),
                "category_id": category.get("id") if isinstance(category, dict) else category,
                "name": product.get("name"),
                "price": price,
                "image": _image(product),
            })
            if len(cards) == LIMIT:
                break

        if not cards:
            return ("No trending products yet." if english else "Abhi trending products ka data nahi hai."), [], []
        head = "Trending products right now:" if english else "Abhi ye products sab se zyada pasand kiye ja rahe hain:"
        logger.warning("[multi_agent] trending ne jawab diya: %s products", len(cards))
        return head + "\n" + "\n".join(lines), cards, []
    except Exception:
        logger.exception("[multi_agent] trending fail, aage wale agent ko")
        return None
