# PATH: apps/ai/multi_agent/product_list.py
"""
"Sari products dikhao" -> SAARE products aik hi dafa.
"next / baqi dikhao" -> isi chat mein jo dikha chuke, un ke ilawa baqi.
Code se banta hai (bina model).
"""
import logging
import re

from .stock import in_stock
from . import language
from .category_products import _all_rows, _line
from .tool_runner import ToolError

logger = logging.getLogger("ai.multi_agent")

_ALL = re.compile(
    r"\b(all|sari|saari|sare|saare|sab|tamam|poor[iey])\b.{0,15}\b(products?|items?)\b|"
    r"^\W*((show|view|list)\s+(all\s+)?(the\s+)?)?(products?|items?)(\s+(dikhao|dikha\s*do|show))?\W*$", re.I)
_NEXT = re.compile(r"\b(next|baqi|baki|remaining|agl[aei]|reh\s*g\w+|rehte)\b", re.I)
_BARE = re.compile(r"^\W*((aur|or)\s+)?(dikhao|dikha\s*do|next|more|aur|show)\W*$", re.I)
# in lafzon wala sawal kisi aur cheez ka hai
_OTHER = re.compile(r"categor|sale|deal|discount|offer|trend|order|stock|cart|wishlist|review|complain|payment|"
                    r"return|customer|report|compare|add|delete|remove|update|change|price|\d", re.I)


def _last_list(chat_history, rows):
    """Isi chat ke aakhri list wale jawab mein jo products dikh chuke: (ids, jawab)."""
    for message in reversed(chat_history or []):
        if message.type != "ai":
            continue
        text = str(message.content)
        ids = {int(n) for n in re.findall(r"\(id:?\s*(\d+)\)", text)}
        if not ids:
            lines = [line.lower() for line in text.splitlines() if line.startswith("- ")]
            ids = {p.get("id") for p in rows
                   if any(line.startswith(f"- {str(p.get('name')).lower()}:") for line in lines)}
        if len(ids) >= 2:
            return ids, text
    return set(), ""


def handle(text, chat_history, user=None, admin=False, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    text = text or ""
    bare = bool(_BARE.match(text))
    wants_next = bare or (bool(_NEXT.search(text)) and re.search(r"product|item|dikha|show|next", text, re.I))
    if _OTHER.search(text) or not (wants_next or _ALL.search(text)):
        return None
    try:
        rows = _all_rows("list_products", user)
    except ToolError as exc:
        logger.warning("[multi_agent] product list fail: %s", exc)
        return None

    english = language.detect(text, session_key) == "english"
    if wants_next:
        shown, previous = _last_list(chat_history, rows)
        if not shown:
            return None
        # sirf "dikhao": tabhi jab pichle jawab ne baqi dikhane ka kaha ho
        if bare and not re.search(r"baqi|agle|more|remaining", previous, re.I):
            return None
        rows = [p for p in rows if p.get("id") not in shown]
        if not rows:
            done = "You've already seen all the products." if english else "Saare products dikha diye hain."
            return done, [], []
        head = f"The remaining {len(rows)} products:" if english else f"Baqi {len(rows)} products ye hain:"
    else:
        if not rows:
            return ("There are no products yet." if english else "Abhi koi product nahi hai."), [], []
        head = f"All {len(rows)} products:" if english else f"Store mein kul {len(rows)} products hain:"

    if admin:
        return head + "\n" + "\n".join(_line(p) for p in rows), None, []

    lines, cards = [], []
    for p in rows:
        price = p.get("final_price") or p.get("price")
        lines.append(f"- {p.get('name')}: Rs {price}")
        category, image = p.get("category"), p.get("primary_image")
        if isinstance(image, dict):
            image = image.get("image_url") or image.get("image") or image.get("url")
        cards.append({"in_stock": in_stock(p), "product_id": p.get("id"), "name": p.get("name"), "price": price, "image": image,
                      "category_id": category.get("id") if isinstance(category, dict) else category})
    return head + "\n" + "\n".join(lines), cards, []