# PATH: apps/ai/multi_agent/compare.py
"""
"A aur B compare karo" ka jawab, bina model ke: har product MCP tools (search_products,
get_product) se aata hai, is liye price aur details ghalat nahi ban sakti.
"in dono ko compare karo" par pichle jawab ki list ke pehle do products liye jate hain.
"""
import logging
import re

from .stock import in_stock
from . import base
from .cart_actions import _matches, _words
from .catalog import was_price
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

_COMPARE = re.compile(r"\bcompar\w*|\bvs\b\.?|\bversus\b|\bmuqabl\w*|\bdifference\b|\bfarq\b|\bfark\b", re.I)
_OTHER_JOB = re.compile(r"\border|report|revenue|profit|\bcart\b", re.I)
_SPLIT = re.compile(r"\s+(?:and|aur|or|ya|vs\.?|versus|with|se|&)\s+|\s*,\s*", re.I)
_FILLER = re.compile(
    r"\b(compare|comparison|compar\w*|karo|kro|kar|do|dein|karein|ka|ki|ke|k|mein|me|main|difference|farq|fark|"
    r"between|muqabla|batao|btao|btaen|dikhao|please|plz|kya|hai|h|the|a|an|products?|in|dono|these|them|ko|kon|"
    r"konsa|behtar|better)\b", re.I)


def _parts(text):
    """'shirt aur jeans compare karo' -> ['shirt', 'jeans']"""
    names = []
    for part in _SPLIT.split(f" {text} "):
        name = " ".join(_FILLER.sub(" ", part).split()).strip(" ?.!-")
        if name:
            names.append(name)
    return names


def _previous(chat_history):
    """Pichle AI jawab ki '- Name: Rs ...' lines se naam."""
    for message in reversed(chat_history or []):
        if message.type == "ai":
            return re.findall(r"^\s*[-*•]\s*\**(.+?)\**\s*:\s*Rs", str(message.content), re.M)[:2]
    return []


def _find(name):
    """(product detail, []) ya (None, milte julte naam)."""
    data = run_tool("search_products", {"query": name}).get("data")
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    if not rows and _words(name):
        data = run_tool("search_products", {"query": " ".join(_words(name))}).get("data")
        rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    exact = [r for r in rows if _words(r.get("name")) == _words(name)]
    close = exact or [r for r in rows if _matches(name, r.get("name"))] or rows
    if len(close) != 1:
        return None, [r.get("name") for r in close[:5]]
    return run_tool("get_product", {"product_id": close[0]["id"]}).get("data") or None, []


def _price(product):
    return product.get("final_price") or product.get("sale_price") or product.get("price")


def _block(product, english):
    price, old = _price(product), was_price(product)
    line = f"Rs {price}"
    if old and float(old) > float(price):
        line += f" (was Rs {old})" if english else f" (pehle Rs {old})"
    category = product.get("category")
    available = product.get("in_stock")
    if available is None:
        available = (product.get("available_stock") or product.get("stock") or 0) > 0
    lines = [f"**{product.get('name')}**", f"- {'Price' if english else 'Qeemat'}: {line}"]
    if isinstance(category, dict) and category.get("name"):
        lines.append(f"- Category: {category['name']}")
    lines.append(f"- Stock: {'available' if available else ('out of stock' if english else 'khatam')}")
    if product.get("review_count"):
        lines.append(f"- Rating: {product.get('average_rating')} ({product['review_count']} reviews)")
    features = [f.get("title") for f in (product.get("features") or []) if isinstance(f, dict) and f.get("title")]
    if features:
        lines.append(f"- Features: {', '.join(features[:4])}")
    elif product.get("description"):
        lines.append(f"- {str(product['description'])[:160]}")
    return "\n".join(lines)


def _card(product):
    images = [i for i in (product.get("images") or []) if isinstance(i, dict)]
    primary = next((i for i in images if i.get("is_primary")), images[0] if images else {})
    category = product.get("category")
    return {
        "in_stock": in_stock(product), "product_id": product.get("id"),
        "category_id": category.get("id") if isinstance(category, dict) else category,
        "name": product.get("name"),
        "price": _price(product),
        "image": primary.get("image_url") or product.get("primary_image"),
    }


def try_compare(user_message, chat_history=None, image=None, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    try:
        text = user_message or ""
        if not base.enabled() or image or not _COMPARE.search(text) or _OTHER_JOB.search(text):
            return None

        from apps.ai.language_preference import get_language_preference
        english = get_language_preference(session_key) == "english"

        names = _parts(text) or _previous(chat_history)
        if len(names) < 2:
            return (("Write two product names, like 'compare shoes and jeans'." if english else
                     "Do products ke naam likhein, jaise 'shoes aur jeans compare karo'."), [], [])

        products = []
        for name in names[:3]:
            product, options = _find(name)
            if not product:
                if options:
                    listed = "\n".join(f"- {o}" for o in options)
                    return ((f"Which '{name}'? Write the full name:\n{listed}" if english else
                             f"'{name}' se kaunsa? Poora naam likhein:\n{listed}"), [], [])
                return ((f"I could not find '{name}'." if english else f"'{name}' nahi mila."), [], [])
            products.append(product)

        cheapest = min(products, key=lambda p: float(_price(p)))
        summary = (f"Cheapest: {cheapest.get('name')}." if english
                   else f"Sab se sasta: {cheapest.get('name')}.")
        text_out = "\n\n".join(_block(p, english) for p in products) + "\n\n" + summary
        logger.warning("[multi_agent] compare ne jawab diya: %s products", len(products))
        return text_out, [_card(p) for p in products], []
    except (ToolError, ValueError, TypeError):
        logger.exception("[multi_agent] compare fail, aage wale agent ko")
        return None
    except Exception:
        logger.exception("[multi_agent] compare fail, aage wale agent ko")
        return None
