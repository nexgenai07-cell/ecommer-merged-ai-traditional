# PATH: apps/ai/multi_agent/sales.py
"""
"Sale / deals kis par hai?" ka jawab seedha active sales wali API se (koi model nahi,
is liye price ghalat nahi ho sakti): GET /api/v1/products/sales/active/products/

try_sales() None de to aage catalog agent / purana agent chalta hai.
"""
import logging
import re

from .stock import in_stock
from . import base
from .catalog import was_price
from .tool_runner import _load

logger = logging.getLogger("ai.multi_agent")

_SALE = re.compile(r"\b(sales?|deals?|offers?|discounts?|discounted)\b", re.I)
_OTHER_JOB = re.compile(
    r"report|revenue|profit|coupon|code|\bcart\b|wishlist|\border|return|refund|polic|\badd\b|banao|create|delete", re.I)
_EXCEPT = re.compile(r"\b(ilawa|alawa|besides|except|other|else)\b", re.I)
_FILLER = {"sale", "sales", "deal", "deals", "offer", "offers", "discount", "show", "dikhao", "batao", "product",
           "products", "items", "kon", "konsi", "kis", "what", "which", "are", "any", "par", "wali", "hain",
           "hai", "chal", "rahi", "lagi", "abhi", "koi", "aur", "the", "other", "else", "ilawa", "alawa"}


def _words(text):
    found = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found}


def _sale_products():
    _load()   # ecommerce_tools ka API client tayyar karta hai
    from common.api_client import client
    rows, seen = [], set()
    for page in range(1, 101):   # saare pages; 100 sirf hifazati hadd
        data = client.request("GET", "products/sales/active/products/", params={"page": page, "page_size": 50})
        data = data.get("data") if isinstance(data, dict) and "status_code" in data else data
        if not isinstance(data, dict):
            return data or [], len(data or [])
        new = [p for p in data.get("results", []) if p.get("id") not in seen]
        rows += new
        seen.update(p.get("id") for p in new)
        if not new or len(rows) >= data.get("count", 0):
            break
    return rows, len(rows)


def try_sales(user_message, chat_history=None, image=None, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    try:
        text = user_message or ""
        if not base.enabled() or image or not _SALE.search(text) or _OTHER_JOB.search(text):
            return None

        from apps.ai.language_preference import get_language_preference
        english = get_language_preference(session_key) == "english"

        rows, count = _sale_products()
        asked = {w for w in _words(text) if len(w) > 2} - _words(" ".join(_FILLER))
        if _EXCEPT.search(text):
            # "is ke ilawa": jo pichle jawab me dikha chuke, wo chhor do
            last = next((str(m.content) for m in reversed(chat_history or []) if m.type == "ai"), "")
            rows = [p for p in rows if str(p.get("name", "")).lower() not in last.lower()]
            count = len(rows)
        elif asked:
            named = [p for p in rows if asked & _words(p.get("name"))]
            if named:
                rows, count = named, len(named)

        if not rows:
            message = ("There are no other products on sale right now." if english
                       else "Abhi sale par aur koi product nahi hai.")
            return message, [], []

        lines, cards = [], []
        for p in rows:
            price = p.get("final_price") or p.get("sale_price") or p.get("price")
            line = f"- {p.get('name')}: Rs {price}"
            old = was_price(p)
            if old and str(old) != str(price):
                line += f" (was Rs {old})" if english else f" (pehle Rs {old})"
            lines.append(line)
        for p in rows:
            category = p.get("category")
            image_url = p.get("primary_image")
            if isinstance(image_url, dict):
                image_url = image_url.get("image_url") or image_url.get("image") or image_url.get("url")
            cards.append({
                "in_stock": in_stock(p), "product_id": p.get("id"),
                "category_id": category.get("id") if isinstance(category, dict) else category,
                "name": p.get("name"),
                "price": p.get("final_price") or p.get("price"),
                "image": image_url,
            })
        head = f"{count} products are on sale:" if english else f"Abhi {count} products sale par hain:"
        logger.warning("[multi_agent] sales ne jawab diya: %s products", count)
        return head + "\n" + "\n".join(lines), cards, []
    except Exception:
        logger.exception("[multi_agent] sales fail, aage wale agent ko")
        return None