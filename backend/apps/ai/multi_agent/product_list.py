# PATH: apps/ai/multi_agent/product_list.py
"""
"Sari products dikhao" -> SAARE products aik hi dafa.
"next / baqi dikhao" -> isi chat mein jo dikha chuke, un ke ilawa baqi.
Code se banta hai (bina model).
"""
import difflib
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


_LOW = re.compile(r"\b(cheap\w*|sast[aie]|lowest|(minimum|kam)\s+(price|qeemat|keemat))\b|\bsab\s*se\s*kam\s+(price|qeemat|keemat)", re.I)
_HIGH = re.compile(r"\b(mehng\w*|mahang\w*|expensive|costl\w*|highest\s+price\w*)\b|\bsab\s*se\s*zyada\s+(price|qeemat|keemat)", re.I)
_NOT_PRICE = re.compile(r"\b(orders?|stock|cart|compare|report|delivery|shipping|add|delete|remove|update|change|sell\w*|bik\w*)\b|\d", re.I)
_EXTREME_FILLER = set("mje mjhe mujhe me sab sb se sy sa cheapest cheap sasta sasti saste lowest highest minimum kam zyada price priced "
                      "qeemat keemat mehnga mehngi mehnge mahanga expensive costly costliest most least product products item items "
                      "wala wali wale ka ki ke k konsa konsi kon kaun hai h hain detail details do dein dikhao dikha batao btao "
                      "the a an is what which of show me give tell with in mein store our or aur and b bhi ye".split())


def _amount(p):
    try:
        return float(p.get("final_price") or p.get("price"))
    except (TypeError, ValueError):
        return None


def _extreme(text, user, admin, english):
    """"sab se sasta / mehnga product": sirf wahi product (barabar qeemat wale sab), ya None."""
    wanted = [high for high, pattern in ((False, _LOW), (True, _HIGH)) if pattern.search(text)]
    if not wanted or _NOT_PRICE.search(text):
        return None
    try:
        rows = [p for p in _all_rows("list_products", user) if _amount(p) is not None]
    except ToolError as exc:
        logger.warning("[multi_agent] product list fail: %s", exc)
        return None
    # "sab se sasta shoes": baqi lafz product / category ke naam mein hone chahiyen
    words = [w for w in re.findall(r"[a-z]+", text.lower()) if w not in _EXTREME_FILLER
             and not (len(w) > 4 and difflib.get_close_matches(w, _EXTREME_FILLER, n=1, cutoff=0.85))]

    def label(p):
        category = p.get("category")
        category = category.get("name") if isinstance(category, dict) else p.get("category_name")
        return f"{p.get('name')} {category or ''}".lower()

    rows = [p for p in rows if all(re.search(rf"\b{w}", label(p)) for w in words)]
    if not admin:
        rows = [p for p in rows if in_stock(p) is not False]
    if not rows:
        return None
    sections, cards = [], []
    for high in wanted:
        target = (max if high else min)(_amount(p) for p in rows)
        kind = ("most expensive" if high else "cheapest") if english else ("sab se mehnga" if high else "sab se sasta")
        head = f"The {kind} product:" if english else f"{kind.capitalize()} product ye hai:"
        tables = []
        for p in (p for p in rows if _amount(p) == target):
            _one(p, admin, tables, cards)
        sections.append(f"{head}\n\n" + "\n\n".join(tables))
    return "\n\n".join(sections), None if admin else cards, []


def _one(p, admin, tables, cards):
        """Aik product ki table aur card."""
        category = p.get("category")
        details = [("Name", p.get("name")), ("Price", f"Rs {p.get('final_price') or p.get('price')}")]
        if p.get("final_price") and str(p.get("final_price")) != str(p.get("price")):
            details.append(("Price before sale", f"Rs {p.get('price')}"))
        name = category.get("name") if isinstance(category, dict) else p.get("category_name")
        if name:
            details.append(("Category", name))
        if admin:
            stock = next((p[k] for k in ("available_stock", "total_stock", "stock") if p.get(k) is not None), None)
            details += [(k, v) for k, v in (("Stock", stock), ("SKU", p.get("sku")), ("ID", p.get("id"))) if v is not None]
        tables.append("| Detail | Value |\n|---|---|\n" + "\n".join(
            f"| {k} | {str(v).replace('|', '/')} |" for k, v in details))
        image = p.get("primary_image")
        if isinstance(image, dict):
            image = image.get("image_url") or image.get("image") or image.get("url")
        cards.append({"in_stock": in_stock(p), "product_id": p.get("id"), "name": p.get("name"),
                      "price": p.get("final_price") or p.get("price"), "image": image,
                      "category_id": category.get("id") if isinstance(category, dict) else category})


def handle(text, chat_history, user=None, admin=False, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    text = text or ""
    extreme = _extreme(text, user, admin, language.detect(text, session_key) == "english")
    if extreme is not None:
        return extreme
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