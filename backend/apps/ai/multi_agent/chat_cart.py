# PATH: apps/ai/multi_agent/chat_cart.py
"""
"Add X to my cart" / "X buy karni hai" (bina model):
variants hon to poochho -> jo chune wo add -> checkout ka khulasa. Variants nahi to seedha add.
"""
import logging
import re
from contextvars import ContextVar

from django.core.cache import cache

from .cart_actions import _matches, _words
from .checkout import try_checkout
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 5 * 60
# guest ki website wali cart ID (X-Cart-Session); consumers.py har turn par set karta hai
guest_cart_key = ContextVar("guest_cart_key", default="")
_CART_ADD = re.compile(r"\b(add|daal\w*|dalo|dal\s*(do|dein|den))\b.*\bcart\b|\bcart\b.*\b(add|daal\w*|dalo|dal\s*(do|dein|den))\b", re.I)
_BUY = re.compile(r"\b(buy|purchase|khar[ie]+d\w*|lena\s+(hai|h)|leni\s+(hai|h))\b", re.I)
_NOT_HERE = re.compile(r"\b(remove|delete|hata\w*|nikal\w*|wishlist|check\s*out|cancel|return|refund|how|kaise|kese|history)\b", re.I)
_QTY = re.compile(r"\b(?:add|buy|purchase)\s+(\d{1,2})\s|\b(\d{1,2})\s*(?:pcs|pieces|units)\b|\bquantity\s*(\d{1,2})\b", re.I)
_FILLER = set("add to my the a an in into of cart mein me main mai karo kar kr kro krdo kardo do dein den de daal daalo "
              "dal buy purchase kharidna khareedna kharidni khareedni khareedo lena leni hai h hain krna krni karna "
              "karni ma mai mene mn meny i want wanna need please plz mujhe mje mjhe maine ne chahiye chahta chahti hn hoon item items "
              "product products this that it ko ye yeh wo woh se quantity pcs pieces units "
              "acha achha accha ok okay thk theek mei meri mera mere apni krne karne kro dalo dalein kardein "
              "aik ek bhi b phr phir ab zra zara order".split())


def _rows(query):
    for text in (query, " ".join(_words(query))):
        data = run_tool("search_products", {"query": text}).get("data")
        rows = data.get("results", []) if isinstance(data, dict) else (data or [])
        if rows:
            return rows
    return []


def _label(variant):
    return variant.get("label") or " ".join(str(variant.get(k) or "") for k in ("color", "size")).strip()


def _pick(text, variants):
    """Chuna hua variant, ya None."""
    said = set(_words(text))
    if text.strip().isdigit() and not any(_words(_label(v)) == _words(text) for v in variants):
        number = int(text.strip())
        return variants[number - 1] if 0 < number <= len(variants) else None
    full = [v for v in variants if _words(_label(v)) and set(_words(_label(v))) <= said]
    if full:
        return max(full, key=lambda v: len(_words(_label(v))))
    wanted = said - _FILLER
    part = [v for v in variants if wanted and wanted <= set(_words(_label(v)))]
    return part[0] if len(part) == 1 else None


def handle(message, user, session_key, english=False):
    """(text, products, suggestions) ya None."""
    def say(en, urdu):
        return en if english else urdu

    text = (message or "").strip()
    logged_in = user is not None and user.is_authenticated
    if logged_in and getattr(user, "role", None) != "customer":
        return None
    key = f"multi_agent:chatcart:{getattr(user, 'id', None)}:{session_key}"
    state = cache.get(key) or {}
    if state:
        cache.delete(key)
    intent = bool(_CART_ADD.search(text) or _BUY.search(text)) and not _NOT_HERE.search(text)

    def add(product_id, name, variant, quantity):
        args = {"product_id": product_id, "quantity": quantity}
        if variant:
            args["variant_id"] = variant["id"]
            name = f"{name} ({_label(variant)})"
        if not logged_in:
            args["session_key"] = guest_cart_key.get()
        try:
            run_tool("add_to_cart", args, user=user)
        except ToolError as exc:
            logger.warning("[multi_agent] add_to_cart fail: %s", exc)
            return say(f"I could not add {name}. It may be out of stock.",
                       f"{name} add nahi ho saka. Shayad stock khatam hai."), [], []
        done = say(f"Added to your cart: {name}, quantity {quantity}.",
                   f"Cart mein add ho gaya: {name}, quantity {quantity}.")
        summary = try_checkout("checkout", user=user, session_key=session_key)
        return (f"{done}\n\n{summary[0]}" if summary else done), [], []

    def options(product_id, name, variants, quantity, cards):
        cache.set(key, {"product_id": product_id, "name": name, "variants": variants, "quantity": quantity}, SECONDS)
        labels = [_label(v) for v in variants]
        listed = "\n".join(f"{n}. {label}" for n, label in enumerate(labels, 1))
        return say(f"Which option of {name} do you want?\n{listed}",
                   f"{name} ka kaunsa option chahiye?\n{listed}"), cards, labels

    # pichle sawal "kaunsa option?" ka jawab
    if state.get("variants") and not intent:
        variant = _pick(text, state["variants"])
        if variant:
            return add(state["product_id"], state["name"], variant, state["quantity"])
        if re.match(r"^(cancel|nahi|no|rehne\s*do)\W*$", text, re.I):
            return say("Okay, nothing was added.", "Theek hai, kuch add nahi hua."), [], []
        return None

    if not intent and not (state.get("ask") and len(text.split()) <= 8 and not _NOT_HERE.search(text)):
        return None
    if not logged_in and not guest_cart_key.get():
        return say("Please log in so I can add items to your cart from chat. You can also add them from the products page.",
                   "Chat se cart mein add karne ke liye login karein. Aap products page se bhi add kar sakte hain."), [], []

    found = _QTY.search(text)
    quantity = int(next(g for g in found.groups() if g)) if found else state.get("quantity", 1)
    cleaned = _QTY.sub(lambda m: "add " if m[1] else " ", text)
    query = " ".join(w for w in re.findall(r"[\w'-]+", cleaned) if w.lower() not in _FILLER)
    if not query:
        cache.set(key, {"ask": True, "quantity": quantity}, SECONDS)
        return say("Which product do you want? Write its name.", "Kaunsa product chahiye? Us ka naam likhein."), [], []

    try:
        rows = _rows(query)
        exact = [r for r in rows if _words(r.get("name")) == _words(query)]
        close = exact or [r for r in rows if _matches(query, r.get("name"))] or rows
        if not close:
            if not intent:
                return None
            return say(f"I could not find '{query}'.", f"'{query}' nahi mila."), [], []
        if len(close) > 1:
            cache.set(key, {"ask": True, "quantity": quantity}, SECONDS)
            names = [r.get("name") for r in close[:5]]
            listed = "\n".join(f"- {n}" for n in names)
            return say(f"Which one?\n{listed}", f"Kaunsa wala?\n{listed}"), [], names
        product = run_tool("get_product", {"product_id": close[0]["id"]}, user=user).get("data") or {}
    except ToolError as exc:
        logger.warning("[multi_agent] chat cart search fail: %s", exc)
        return None

    product_id, name = close[0]["id"], product.get("name") or close[0].get("name")
    variants = [v for v in (product.get("variants") or []) if isinstance(v, dict)]
    if not variants:
        return add(product_id, name, None, quantity)
    stocked = [v for v in variants if v.get("available_stock") is None or int(v["available_stock"]) > 0]
    if not stocked:
        return say(f"{name} is out of stock.", f"{name} out of stock hai."), [], []
    picked = _pick(text, stocked)
    if picked or len(stocked) == 1:
        return add(product_id, name, picked or stocked[0], quantity)
    from .guest_cart import _card
    card = _card({**close[0], **product, "id": product_id, "name": name})
    card["image"] = card["image"] or _card(close[0])["image"]
    return options(product_id, name, stocked, quantity, [card])
