# PATH: apps/ai/multi_agent/chat_cart.py
"""
"Add X to my cart" / "X buy karni hai" (bina model):
variants hon to poochho -> jo chune wo add -> checkout ka khulasa. Variants nahi to seedha add.
"""
import json
import logging
import re
import urllib.request
from contextvars import ContextVar

from django.conf import settings
from django.core.cache import cache

from . import live
from .cart_actions import _matches, _words
from .checkout import try_checkout
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 5 * 60
LAST_SECONDS = 30 * 60   # aakhri add hui item itni der yaad rehti hai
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

_QUANTITY_WORD = re.compile(r"\bquant\w*|\bqty\b", re.I)
_QUESTION = re.compile(r"\b(kitn\w*|how\s+many|kya|what)\b|\?", re.I)
_SKIP_NAME = _FILLER | set("set change update badal badlo bana do dein qty ki ka ke isko iski iska is us uski uska "
                          "usko kardein karein krdein make to of the please".split())


def _change_quantity(text, state, key, user, session_key, say):
    """"iski quantity 3 kr do": pichli add hui (ya naam wali) cart item ki quantity badlo."""
    last_key = f"{key}:last"
    asked = state.get("set_quantity")
    number = re.search(r"(?<![\w-])(\d{1,2})(?![\w-])", text)
    if _QUANTITY_WORD.search(text) and number and not _QUESTION.search(text):
        quantity = int(number.group(1))
    elif asked:
        quantity = asked
    else:
        return None
    if not quantity:
        return None

    logged_in = user is not None and user.is_authenticated
    extra = {} if logged_in else {"session_key": guest_cart_key.get()}
    by_hand = say("Please change the quantity from the cart icon at the top.",
                  "Quantity upar cart icon se badal lein."), [], []
    if not logged_in and not extra["session_key"]:
        return by_hand
    try:
        data = run_tool("get_cart", dict(extra), user=user).get("data") or {}
        items = data.get("items") or []
        if not items:
            return by_hand

        def label(item):
            name = (item.get("product") or {}).get("name", "")
            variant = (item.get("variant") or {}).get("label")
            return f"{name} ({variant})" if variant else name

        said = " ".join(w for w in re.findall(r"[a-z][\w'-]*", text.lower())
                        if w not in _SKIP_NAME and not _QUANTITY_WORD.match(w))
        wanted = said or (cache.get(last_key) or "")
        found = [i for i in items if label(i) == wanted]
        found = found or [i for i in items if wanted and _matches(wanted, label(i))]
        if not found and not said and len(items) == 1:
            found = items
        if len(found) != 1:
            cache.set(key, {"set_quantity": quantity}, SECONDS)
            names = [label(i) for i in (found or items)]
            listed = "\n".join(f"- {n}" for n in names)
            return say(f"Which item?\n{listed}", f"Kis item ki?\n{listed}"), [], names[:5]
        name = label(found[0])
        run_tool("update_cart_item", {"item_id": found[0]["id"], "quantity": quantity, **extra}, user=user)
    except ToolError as exc:
        logger.warning("[multi_agent] quantity change fail: %s", exc)
        return by_hand
    cache.set(last_key, name, LAST_SECONDS)
    summary = try_checkout("checkout", user=user, session_key=session_key)
    done = say(f"{name}: quantity is now {quantity}.", f"{name} ki quantity {quantity} ho gayi hai.")
    return (f"{done}\n\n{summary[0]}" if summary else done), [], []


_CART = re.compile(r"\bcart\b", re.I)
_SEE = re.compile(r"\b(dikh\w*|dikg\w*|dkha\w*|dekh\w*|show|view|see|list|batao|btao|kya|what)\b|"
                  r"^\W*(my|meri|mera)?\s*cart\W*$", re.I)
_NOT_SEE = re.compile(r"\b(add|daal\w*|dalo|remove|hata\w*|nikal\w*|delete|clear|empty|khali|coupon|kaise|kese|how|"
                      r"check\s*out|order)\b", re.I)
_WISH = re.compile(r"\bwish\s*list\b", re.I)
_WISH_ADD = re.compile(r"\b(add|daal\w*|dalo|dal|save)\b", re.I)
_WISH_WORDS = _FILLER | set("wishlist wish list save kuch some ok okay acha achha ab new nayi naye mai mei".split())


def _show_cart(user, say):
    logged_in = user is not None and user.is_authenticated
    extra = {} if logged_in else {"session_key": guest_cart_key.get()}
    by_icon = say("Tap the cart icon at the top to see your cart.", "Cart dekhne ke liye upar cart icon dabayein."), [], []
    if not logged_in and not extra["session_key"]:
        return by_icon
    try:
        cart = run_tool("get_cart", dict(extra), user=user).get("data") or {}
    except ToolError as exc:
        logger.warning("[multi_agent] show cart fail: %s", exc)
        return by_icon
    items = cart.get("items") or []
    if not items:
        return say("Your cart is empty.", "Aap ki cart khali hai."), [], ["Show deals", "Trending products"]
    lines = [say("| Product | Quantity | Price |", "| Product | Quantity | Price |"), "|---|---|---|"]
    for item in items:
        name = (item.get("product") or {}).get("name", "")
        variant = (item.get("variant") or {}).get("label")
        name = f"{name} ({variant})" if variant else name
        lines.append(f"| {name} | {item.get('quantity')} | Rs {item.get('total_price')} |")
    text = say("Your cart:", "Aap ki cart:") + "\n\n" + "\n".join(lines) + f"\n\nSubtotal: Rs {cart.get('subtotal')}"
    return text, [], ["checkout"]


def _guest_api(method, path, body=None):
    """Website wala hi endpoint, guest ki X-Cart-Session ke saath. Masla ho to ToolError."""
    base_url = settings.INTERNAL_API_URL.rstrip("/") + "/api/v1/"
    request = urllib.request.Request(
        base_url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Cart-Session": guest_cart_key.get(), "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.loads(response.read() or b"{}")
        if method != "GET":
            live.mark("wishlist")
        return data
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def guest_wishlist():
    """Guest ki wishlist ke items (list)."""
    data = _guest_api("GET", "wishlist/")
    for _ in range(3):
        if isinstance(data, dict):
            data = data.get("data", data.get("items", data.get("results", data.get("wishlist"))))
    if not isinstance(data, list):
        raise ToolError("wishlist response samajh nahi aaya")
    return data


def _add_wish(product_id, user):
    if user is not None and user.is_authenticated:
        run_tool("add_to_wishlist", {"product_id": product_id}, user=user)
    else:
        _guest_api("POST", "wishlist/add/", {"product_id": product_id})


_WISH_REMOVE = re.compile(r"\b(remove|delete|hata\w*|nikal\w*)\b", re.I)
_REMOVE_WORDS = _WISH_WORDS | set("remove delete empty clear khali saaf saf hata hatao hatado hataen hatayen nikal nikalo nikaal nikaalo from".split())


_IT = re.compile(r"\b(isy|isay|ise|isko|iski|usy|usko|use|ye|yeh|this|it)\b", re.I)
_EMPTY = re.compile(r"\b(empty|clear|khali|saaf|saf)\b", re.I)
_ALL = re.compile(r"\b(all|sab|sa+r[aeiy]\w*|tamam|everything)\b", re.I)
_ASKING = re.compile(r"\?|\b(kya|kaise|kese|how|what)\b|\bhai\b", re.I)
TOPIC_SECONDS = 5 * 60   # abhi wishlist dekhi thi: "isy remove kr do" usi ki baat hai


def _wish_items(user):
    if user is None or not user.is_authenticated:
        items = guest_wishlist()
    else:
        items = run_tool("get_wishlist", {}, user=user).get("data")
        for _ in range(3):
            if isinstance(items, dict):
                items = items.get("data", items.get("items", items.get("results", items.get("wishlist"))))
        if not isinstance(items, list):
            raise ToolError("wishlist response samajh nahi aaya")
    return [i for i in items if isinstance(i, dict) and i.get("id")]


def _delete_wish(item_id, user):
    if user is not None and user.is_authenticated:
        run_tool("remove_from_wishlist", {"item_id": item_id}, user=user)
    else:
        _guest_api("DELETE", f"wishlist/remove/{int(item_id)}/")


def _wish_remove(text, state, key, user, say):
    """Wishlist se aik ya sab items hatao. None = ye remove ki baat nahi."""
    about = bool(_WISH.search(text))
    recent = cache.get(f"{key}:topic") is True and not _CART.search(text)
    verb = bool(_WISH_REMOVE.search(text))
    empty = bool(_EMPTY.search(text)) and not _ASKING.search(text)
    asked = (about and (verb or empty)) or (recent and verb and bool(_IT.search(text) or _ALL.search(text))) \
        or (recent and empty)
    picking = state.get("wishlist_remove")
    if not asked and not picking:
        return None
    if (user is None or not user.is_authenticated) and not guest_cart_key.get():
        return say("Please refresh the page and try again.", "Page refresh karke dobara koshish karein."), [], []

    def name_of(item):
        return str((item.get("product") or {}).get("name") or item.get("product_name") or item.get("name"))

    try:
        items = _wish_items(user)
        everything = asked and (empty or bool(_ALL.search(text)))
        if asked and not items:
            return say("Your wishlist is empty.", "Aap ki wishlist khali hai."), [], []
        if everything:
            targets = items
        else:
            said = text.strip()
            if asked:
                said = " ".join(w for w in re.findall(r"[\w'-]+", text)
                                if w.lower() not in _REMOVE_WORDS and not _IT.fullmatch(w))
            if said.isdigit():
                ids = picking[int(said) - 1:int(said)] if picking and int(said) > 0 else []
                found = [i for i in items if i["id"] in ids]
            elif said:
                exact = [i for i in items if _words(name_of(i)) == _words(said)]
                found = exact or [i for i in items if _matches(said, name_of(i))]
            else:
                found = list(items) if len(items) == 1 else []
            if len(found) != 1:
                if not asked and not found:
                    return None   # koi aur baat shuru ho gayi
                choices = found or items
                cache.set(key, {"wishlist_remove": [i["id"] for i in choices]}, SECONDS)
                names = [name_of(i) for i in choices]
                listed = "\n".join(f"{n}. {name}" for n, name in enumerate(names, 1))
                return (say(f"Which one should I remove? Write its name or number:\n{listed}",
                            f"Kaunsa hatana hai? Naam ya number likhein:\n{listed}"), [], names[:5])
            targets = found
        for item in targets:
            _delete_wish(item["id"], user)
        left = {i["id"] for i in _wish_items(user)}
        if any(i["id"] in left for i in targets):
            raise ToolError("item abhi bhi wishlist me hai")
    except ToolError as exc:
        logger.warning("[multi_agent] wishlist remove fail: %s", exc)
        return say("I could not remove it. Please check the Wishlist page.",
                   "Hata nahi saka. Wishlist page check kar lein."), [], []
    if everything:
        return say("Your wishlist is now empty.", "Aap ki wishlist khali kar di gayi hai."), [], []
    name = name_of(targets[0])
    return say(f"{name} has been removed from your wishlist.", f"{name} wishlist se hata diya gaya hai."), [], []


_ADD_VERB = re.compile(r"\b(add|daal\w*|dalo|dal)\b", re.I)
_GENERIC = re.compile(r"\b(items?|products?|cart)\b", re.I)
_CHAT_WORDS = {"ok", "okay", "acha", "achha", "ab", "kuch", "mujhe", "some", "aur", "or", "mai", "mei"}


def _cart_remove(text, state, key, user, say):
    """Cart se aik ya sab items hatao. None = ye remove ki baat nahi."""
    about = bool(_CART.search(text))
    recent = cache.get(f"{key}:topic") == "cart"
    verb = bool(_WISH_REMOVE.search(text))
    empty = bool(_EMPTY.search(text)) and not _ASKING.search(text)
    asked = not re.search(r"\b(coupon|order|quantity)\b", text, re.I) and (
        (about and (verb or empty)) or (recent and verb and bool(_IT.search(text) or _ALL.search(text)))
        or (recent and empty))
    picking = state.get("cart_remove")
    if not asked and not picking:
        return None
    logged_in = user is not None and user.is_authenticated
    extra = {} if logged_in else {"session_key": guest_cart_key.get()}
    if not logged_in and not extra["session_key"]:
        return say("Please refresh the page and try again.", "Page refresh karke dobara koshish karein."), [], []

    def name_of(item):
        name = (item.get("product") or {}).get("name", "")
        variant = (item.get("variant") or {}).get("label")
        return f"{name} ({variant})" if variant else name

    try:
        items = (run_tool("get_cart", dict(extra), user=user).get("data") or {}).get("items") or []
        everything = asked and (empty or bool(_ALL.search(text)))
        if asked and not items:
            return say("Your cart is empty.", "Aap ki cart khali hai."), [], []
        if everything:
            run_tool("clear_cart", dict(extra), user=user)
            return say("Your cart is now empty.", "Aap ki cart khali kar di gayi hai."), [], []
        said = text.strip()
        if asked:
            said = " ".join(w for w in re.findall(r"[\w'-]+", text)
                            if w.lower() not in _REMOVE_WORDS | _CHAT_WORDS | {"cart"} and not _IT.fullmatch(w))
        if said.isdigit():
            ids = picking[int(said) - 1:int(said)] if picking and int(said) > 0 else []
            found = [i for i in items if i["id"] in ids]
        elif said:
            exact = [i for i in items if _words(name_of(i)) == _words(said)]
            found = exact or [i for i in items if _matches(said, name_of(i))]
        else:
            found = list(items) if len(items) == 1 else []
        if len(found) != 1:
            if not asked and not found:
                return None
            choices = found or items
            cache.set(key, {"cart_remove": [i["id"] for i in choices]}, SECONDS)
            names = [name_of(i) for i in choices]
            listed = "\n".join(f"{n}. {name}" for n, name in enumerate(names, 1))
            return (say(f"Which one should I remove? Write its name or number:\n{listed}",
                        f"Kaunsa hatana hai? Naam ya number likhein:\n{listed}"), [], names[:5])
        run_tool("remove_cart_item", {"item_id": found[0]["id"], **extra}, user=user)
    except ToolError as exc:
        logger.warning("[multi_agent] cart remove fail: %s", exc)
        return say("I could not remove it. Please use the cart icon.", "Hata nahi saka. Cart icon se hata lein."), [], []
    name = name_of(found[0])
    return say(f"{name} has been removed from your cart.", f"{name} cart se hata diya gaya hai."), [], []


def _ask_what_to_add(text, key, say):
    """"cart mein items add karo" (naam ke baghair): products dikha kar poochho. None = naam diya hai."""
    if not (_ADD_VERB.search(text) and _GENERIC.search(text)):
        return None
    if any(w.lower() not in _FILLER | _CHAT_WORDS | {"cart"} for w in re.findall(r"[\w'-]+", text)):
        return None
    try:
        data = run_tool("list_products", {"page": 1, "page_size": 10}).get("data")
    except ToolError as exc:
        logger.warning("[multi_agent] list_products fail: %s", exc)
        return None
    if isinstance(data, dict) and "status_code" in data:
        data = data.get("data")
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    names = [str(r.get("name")) for r in rows[:10]]
    if not names:
        return None
    cache.set(key, {"pick": names}, SECONDS)
    listed = "\n".join(f"{n}. {name}" for n, name in enumerate(names, 1))
    return (say(f"Which product should I add? Write its name or number:\n{listed}",
                f"Kaunsa product cart mein add karun? Naam ya number likhein:\n{listed}"), [], names[:5])


def _wishlist(text, state, key, user, say):
    """Naam ke baghair "wishlist mein add karo": products dikhao, phir chuna hua add karo."""
    logged_in = user is not None and user.is_authenticated
    removed = _wish_remove(text, state, key, user, say)
    if removed is not None:
        return removed
    picking = state.get("wishlist")
    asked = bool(_WISH.search(text) and _WISH_ADD.search(text))
    if not asked and not picking:
        return None
    try:
        if asked:
            named = [w for w in re.findall(r"[\w'-]+", text) if w.lower() not in _WISH_WORDS]
            if named and logged_in:
                return None   # naam diya hai: preview / confirm wala raasta
            if not logged_in and not guest_cart_key.get():
                return say("Please refresh the page and try again.", "Page refresh karke dobara koshish karein."), [], []
            if named:   # guest ne naam diya
                query = " ".join(named)
                matches = _rows(query)
                exact = [r for r in matches if _words(r.get("name")) == _words(query)]
                matches = exact or [r for r in matches if _matches(query, r.get("name"))]
                if len(matches) == 1:
                    _add_wish(matches[0]["id"], user)
                    name = matches[0].get("name")
                    return say(f"{name} has been added to your wishlist.",
                               f"{name} wishlist mein add ho gaya hai."), [], []
            data = run_tool("list_products", {"page": 1, "page_size": 10}).get("data")
            if isinstance(data, dict) and "status_code" in data:
                data = data.get("data")
            rows = data.get("results", []) if isinstance(data, dict) else (data or [])
            rows = rows[:10]
            if not rows:
                return None
            names = [str(r.get("name")) for r in rows]
            listed = "\n".join(f"{n}. {name}" for n, name in enumerate(names, 1))
            cache.set(key, {"wishlist": [{"id": r.get("id"), "name": str(r.get("name"))} for r in rows]}, SECONDS)
            return (say(f"Which product do you want in your wishlist? Write its name or number:\n{listed}",
                        f"Kaunsa product wishlist mein add karna hai? Naam ya number likhein:\n{listed}"),
                    [], names[:5])

        answer = text.strip()
        if answer.isdigit():
            found = picking[int(answer) - 1:int(answer)] if int(answer) > 0 else []
        else:
            found = [p for p in picking if p["name"].lower() == answer.lower()]
            if not found and len(answer.split()) <= 6:
                found = [r for r in _rows(answer) if _matches(answer, r.get("name"))]
        if len(found) != 1:
            return None
        _add_wish(found[0]["id"], user)
    except ToolError as exc:
        logger.warning("[multi_agent] wishlist add fail: %s", exc)
        return say("I could not add it to your wishlist.", "Wishlist mein add nahi ho saka."), [], []
    name = found[0]["name"]
    return say(f"{name} has been added to your wishlist.", f"{name} wishlist mein add ho gaya hai."), [], []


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
    text = re.sub(r"\b(cart|wishlist)(mein|mei|main|me|se)\b", r"\1 \2", text, flags=re.I)
    picked = state.get("pick")
    if picked:
        answer = text.lower()
        name = (picked[int(answer) - 1] if answer.isdigit() and 0 < int(answer) <= len(picked)
                else next((n for n in picked if n.lower() == answer), None))
        if name:
            text, state = f"{name} cart mein add kro", {}
    # abhi wishlist dekhi thi aur sirf "items add kro" kaha: wishlist hi murad hai
    if (cache.get(f"{key}:topic") is True and _ADD_VERB.search(text) and _GENERIC.search(text)
            and not _CART.search(text) and not _WISH.search(text)
            and all(w.lower() in _FILLER | _CHAT_WORDS for w in re.findall(r"[\w'-]+", text))):
        text = "wishlist mein items add kro"
    wished = _wishlist(text, state, key, user, say)
    if wished is not None:
        cache.set(f"{key}:topic", True, TOPIC_SECONDS)
        return wished
    removed = _cart_remove(text, state, key, user, say)
    if removed is not None:
        cache.set(f"{key}:topic", "cart", TOPIC_SECONDS)
        return removed
    if _CART.search(text):
        cache.set(f"{key}:topic", "cart", TOPIC_SECONDS)
    asked_what = _ask_what_to_add(text, key, say)
    if asked_what is not None:
        return asked_what
    if _CART.search(text) and _SEE.search(text) and not _NOT_SEE.search(text):
        return _show_cart(user, say)
    intent = bool(_CART_ADD.search(text) or _BUY.search(text)) and not _NOT_HERE.search(text)
    # sirf "X kharidna hai": card dikhao; "cart mein add karo" kaha ho tabhi add / variant poochho
    adding = bool(_CART_ADD.search(text) or state.get("add"))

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
        cache.set(f"{key}:last", name, LAST_SECONDS)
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

    if not intent:
        changed = _change_quantity(text, state, key, user, session_key, say)
        if changed is not None:
            return changed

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
    if adding and not logged_in and not guest_cart_key.get():
        return say("Please log in so I can add items to your cart from chat. You can also add them from the products page.",
                   "Chat se cart mein add karne ke liye login karein. Aap products page se bhi add kar sakte hain."), [], []

    found = _QTY.search(text)
    quantity = int(next(g for g in found.groups() if g)) if found else state.get("quantity", 1)
    cleaned = _QTY.sub(lambda m: "add " if m[1] else " ", text)
    query = " ".join(w for w in re.findall(r"[\w'-]+", cleaned) if w.lower() not in _FILLER)
    if not query:
        cache.set(key, {"ask": True, "quantity": quantity, "add": adding}, SECONDS)
        return say("Which product do you want? Write its name.", "Kaunsa product chahiye? Us ka naam likhein."), [], []

    try:
        rows = _rows(query)
        exact = [r for r in rows if _words(r.get("name")) == _words(query)]
        close = exact or [r for r in rows if _matches(query, r.get("name"))] or rows
        if not close:
            if not intent:
                return None
            return say(f"I could not find '{query}'.", f"'{query}' nahi mila."), [], []
        if not adding:
            from .guest_cart import _card
            cards = [_card(r) for r in close[:4]]
            if len(close) == 1:
                detail = run_tool("get_product", {"product_id": close[0]["id"]}, user=user).get("data") or {}
                full = _card({**close[0], **detail, "id": close[0]["id"]})
                full["image"] = full["image"] or cards[0]["image"]
                cards = [full]
            return say("Here it is. Tap 'Add to Cart' on the card.",
                       "Ye rahi detail. Lena ho to card par 'Add to Cart' dabayein."), cards, []
        if len(close) > 1:
            cache.set(key, {"ask": True, "quantity": quantity, "add": True}, SECONDS)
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