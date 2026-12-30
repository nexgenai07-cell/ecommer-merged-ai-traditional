# PATH: apps/ai/multi_agent/category_products.py
"""
"<naam> (aur <naam>) ke products dikhao" -> har category ke SAARE products, code se (bina model),
taake koi category ya product chhoot na jaye. Admin aur customer dono.
"""
import difflib
import logging
import re

from .stock import in_stock
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

_PRODUCTS = re.compile(r"\b(products?|items?)\b", re.I)
_CHANGE = re.compile(r"\b(add|create|bana\w*|delete|del|remove|hata\w*|update|change|badal\w*|edit|set|move)\b", re.I)
# "grocery ki b", "aur testing wale": pichle sawal ka silsila
_FOLLOWUP = re.compile(r"\b(b|bhi|bi|aur|also|too|wale|wali|walay)\b", re.I)
# ye sawal is list ke nahi
_OTHER = re.compile(r"\b(cheap\w*|sast\w*|mehng\w*|expensive|lowest|highest|order\w*|sales?|report|revenue|review\w*|"
                    r"compare|cart|stock\s+kam|low\s+stock)\b", re.I)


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


def _named(text, categories):
    """Message mein jitni categories ka zikr hai (poora naam, naam ka aik lafz, ya chhoti spelling ghalti)."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    parts = {}
    for c in categories:
        for word in re.findall(r"[a-z0-9]+", str(c.get("name") or "").lower()):
            if len(word) >= 4:
                parts.setdefault(word, []).append(c)
    found = [c for c in categories
             if c.get("name") and re.search(rf"(?<!\w){re.escape(c['name'])}(?!\w)", text, re.I)]
    for word in words:
        close = [word] if word in parts else (
            difflib.get_close_matches(word, parts, n=1, cutoff=0.83) if len(word) >= 5 else [])
        if close and len(parts[close[0]]) == 1 and parts[close[0]][0] not in found:
            found.append(parts[close[0]][0])
    return found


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


def _card(p):
    category, image = p.get("category"), p.get("primary_image")
    if isinstance(image, dict):
        image = image.get("image_url") or image.get("image") or image.get("url")
    return {"in_stock": in_stock(p), "product_id": p.get("id"), "name": p.get("name"),
            "price": p.get("final_price") or p.get("price"), "image": image,
            "category_id": category.get("id") if isinstance(category, dict) else category}


def handle(text, user, chat_history=None, admin=True):
    """(text, cards, suggestions) ya None."""
    text = text or ""
    if _CHANGE.search(text) or _OTHER.search(text):
        return None
    if not _PRODUCTS.search(text):
        asked = next((str(m.content) for m in reversed(chat_history or []) if m.type != "ai"), "")
        if not (len(text.split()) <= 7 and _FOLLOWUP.search(text) and _PRODUCTS.search(asked)):
            return None
    try:
        named = _named(text, _all_rows("list_categories", user))
        if not named:
            return None
        products = _all_rows("list_products", user)
    except ToolError as exc:
        logger.warning("[multi_agent] category products fail: %s", exc)
        return None

    blocks, cards = [], []
    for category in named:
        rows = [p for p in products if _in_category(p, category)]
        if not rows:
            blocks.append(f"'{category['name']}' category mein koi product nahi hai.")
            continue
        lines = [_line(p) if admin else f"- {p.get('name')}: Rs {p.get('final_price') or p.get('price')}"
                 for p in rows]
        blocks.append(f"'{category['name']}' category mein {len(rows)} products hain:\n" + "\n".join(lines))
        cards += [_card(p) for p in rows]
    return "\n\n".join(blocks), None if admin else cards, []
