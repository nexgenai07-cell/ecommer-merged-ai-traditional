# PATH: apps/ai/multi_agent/cart_actions.py
"""
Step 3b: LOGIN customer ke badlav. Cart yahan; order cancel / return / complaint order_actions.py me.
Preview aur "confirm" dono ka yahin se chalta hai.

Usool:
  * Model sirf itna batata hai ke customer ne KYA kaha (action, product, quantity, variant).
    Product, item id aur price code khud API se nikalta hai.
  * Pehle preview. "confirm" likhne par hi cart badalti hai, "cancel" par kuch nahi.
  * Pending kaam 5 minute rehta hai, sirf usi user + usi chat ka, aur ek hi baar chalta hai.
    Beech me koi aur message aaye to pending khatam.

handle() None de to message cart ke badlav ka nahi (ya masla hua): purana raasta chalega.
"""
import json
import logging
import re

from django.core.cache import cache

from . import base, customer_extras, order_actions
from .ai_client import client
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

PENDING_SECONDS = 5 * 60
SUGGESTIONS = ["confirm", "cancel"]   # website par ye chips ban kar dikhte hain
ORDER_SUGGESTIONS = ["confirm", "cancel"]

_CONFIRM = re.compile(r"^\s*/?(haan\s+|yes\s+)?confirm(\s+(karo|kar\s*do|krdo|kro))?\s*[.!]*\s*$", re.I)
_CANCEL = re.compile(r"^\s*(/?cancel(\s+(karo|kar\s*do|krdo|kro))?|nahi|no|rehne\s*do)\s*[.!]*\s*$", re.I)
_CART = re.compile(r"\bcart\b", re.I)
_CHANGE = re.compile(
    r"\b(add|daal\w*|dal\s*(do|dein|den)|remove|hata\w*|nikal\w*|delete|quantity|qty|update|kam\s+kar\w*|barha\w*)\b",
    re.I)
# ye abhi purana agent hi sambhale
_NOT_HERE = re.compile(r"check\s*out|\border|coupon|wishlist|\bclear\b|\bsab\b|\bsaar[ie]\b|\ball\b|empty|khali", re.I)

PARSE_PROMPT = (
    "Extract the shopping cart change the customer asks for. Reply with ONLY one JSON object: "
    '{"action": "add" | "remove" | "set_quantity" | "none", "product": "<product words copied from the message>", '
    '"quantity": <integer or null>, "variant": "<color and/or size words, or empty>"}. '
    'Use "none" if it is a question or not a cart change. Never invent a product name.'
)


def _key(user, session_key):
    return f"multi_agent:cart:{user.id}:{session_key}"


def _words(text):
    """'Men Shirts' -> ['men', 'shirt'] (chhoti si plural safai)."""
    found = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found]


def _matches(query, text):
    have = set(_words(text))
    wanted = _words(query)
    return bool(wanted) and all(w in have for w in wanted)


def _parse(message):
    messages = [{"role": "system", "content": PARSE_PROMPT}, {"role": "user", "content": message}]
    for model in base.DEFAULT_MODELS:
        try:
            completion = client.with_options(timeout=10).chat.completions.create(
                model=model, messages=messages, temperature=0, max_tokens=600)
            raw = completion.choices[0].message.content or ""
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        except Exception as exc:
            logger.warning("[multi_agent] cart parse %s fail: %s", model, exc)
            continue
        if isinstance(data, dict):
            return data
    return None


def _data(name, args, user):
    return run_tool(name, args, user=user).get("data")


def _cart_items(user):
    data = _data("get_cart", {}, user) or {}
    return data.get("items", []) if isinstance(data, dict) else []


def _item_label(item):
    name = (item.get("product") or {}).get("name", "")
    variant = (item.get("variant") or {}).get("label", "")
    return f"{name} ({variant})" if variant else name


def _plan_add(want, user, say):
    """(pending dict, preview) ya (None, sawal/wajah)."""
    query = want["product"]
    data = _data("search_products", {"query": query}, user)
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    if not rows and _words(query):
        data = _data("search_products", {"query": " ".join(_words(query))}, user)
        rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    if not rows:
        return None, say(f"I could not find '{query}' in the store.", f"'{query}' store mein nahi mila.")

    exact = [r for r in rows if _words(r.get("name")) == _words(query)]
    close = exact or [r for r in rows if _matches(query, r.get("name"))] or rows
    if len(close) > 1:
        names = "\n".join(f"- {r.get('name')}" for r in close[:5])
        return None, say(f"Which one? Write it with the full name, like 'add <name> to cart':\n{names}",
                         f"Kaunsa? Poore naam ke saath likhein, jaise '<naam> cart mein add karo':\n{names}")

    product = _data("get_product", {"product_id": close[0]["id"]}, user) or {}
    name = product.get("name") or close[0].get("name")
    variants = product.get("variants") or []
    variant = None
    if variants:
        wanted = set(_words(want.get("variant")))
        picked = [v for v in variants if wanted and wanted <= set(_words(f"{v.get('color')} {v.get('size')}"))]
        if len(picked) != 1:
            options = "\n".join(f"- {v.get('label')}" for v in (picked or variants)[:10])
            return None, say(f"{name} has options. Write it again with one, like 'add {name} <option> to cart':\n{options}",
                             f"{name} ke options hain. Option ke saath dobara likhein, jaise "
                             f"'{name} <option> cart mein add karo':\n{options}")
        variant = picked[0]

    source = variant or product
    quantity = want["quantity"] or 1
    available = source.get("available_stock")
    if available is not None and quantity > int(available):
        return None, say(f"Only {available} of {name} are available.", f"{name} ke sirf {available} available hain.")
    price = source.get("final_price") or source.get("sale_price") or source.get("price")
    label = f"{name} ({variant.get('label')})" if variant else name

    args = {"product_id": product.get("id") or close[0]["id"], "quantity": quantity}
    if variant:
        args["variant_id"] = variant["id"]
    preview = say(f"Add to cart: {label}, quantity {quantity}, Rs {price} each.",
                  f"Cart mein add hoga: {label}, quantity {quantity}, Rs {price} har aik.")
    return {"tool": "add_to_cart", "args": args, "label": label}, preview


def _plan_change(want, user, say):
    items = [i for i in _cart_items(user) if _matches(f"{want['product']} {want.get('variant') or ''}", _item_label(i))]
    if not items:
        return None, say(f"'{want['product']}' is not in your cart.", f"'{want['product']}' aap ki cart mein nahi hai.")
    if len(items) > 1:
        names = "\n".join(f"- {_item_label(i)}" for i in items[:5])
        return None, say(f"Which one? Write the full name and option:\n{names}",
                         f"Kaunsa? Poora naam aur option likhein:\n{names}")
    item, label = items[0], _item_label(items[0])
    if want["action"] == "remove":
        # "1 shirt nikal do" jab 3 hon: poori line nahi hatani
        if want["quantity"] and want["quantity"] < item.get("quantity", 0):
            want = dict(want, action="set_quantity", quantity=item["quantity"] - want["quantity"])
        else:
            preview = say(f"Remove from cart: {label} (quantity {item.get('quantity')}).",
                          f"Cart se hatega: {label} (quantity {item.get('quantity')}).")
            return {"tool": "remove_cart_item", "args": {"item_id": item["id"]}, "label": label}, preview
    if not want["quantity"]:
        return None, say(f"How many {label} do you want in the cart? Write it with the number.",
                         f"{label} ki quantity kitni karni hai? Number ke saath dobara likhein.")
    preview = say(f"{label}: quantity {item.get('quantity')} -> {want['quantity']}.",
                  f"{label}: quantity {item.get('quantity')} se {want['quantity']} hogi.")
    return {"tool": "update_cart_item", "args": {"item_id": item["id"], "quantity": want["quantity"]},
            "label": label}, preview


def _execute(pending, user, say):
    if pending.get("generic"):   # extended.py wale tools
        try:
            run_tool(pending["tool"], pending["args"], user=user)
        except ToolError as exc:
            logger.warning("[multi_agent] %s fail: %s", pending["tool"], exc)
            return say("That did not work, please try again.", "Ye kaam nahi hua, dobara koshish karein.")
        return say(f"✅ Done, your request is complete: {pending['label']}.",
                   f"✅ Aap ka kaam mukammal ho gaya hai: {pending['label']}.")
    try:
        run_tool(pending["tool"], pending["args"], user=user)
        items = _cart_items(user)
    except ToolError as exc:
        logger.warning("[multi_agent] cart %s fail: %s", pending["tool"], exc)
        return say("That did not work (stock or the item may have changed). Please check your cart and try again.",
                   "Ye kaam nahi hua (shayad stock ya item badal gaya). Apni cart check karke dobara koshish karein.")
    line = next((i for i in items if _item_label(i) == pending["label"]), None)
    now = say(f"Quantity in cart: {line.get('quantity')}.", f"Cart mein quantity: {line.get('quantity')}.") if line \
        else say("It is no longer in your cart.", "Ab ye cart mein nahi hai.")
    return say(f"✅ Your cart has been updated: {pending['label']}. {now}",
               f"✅ Aap ki cart update ho gayi hai: {pending['label']}. {now}")


def handle(user_message, user, session_key, language=None):
    """Returns (text, [], suggestions) ya None."""
    def say(english, urdu):
        return english if language == "english" else urdu

    text = user_message or ""
    key = _key(user, session_key)
    pending = cache.get(key)

    if _CONFIRM.match(text):
        # delete() sirf ek request ko True deta hai: kaam do baar nahi chalta
        if not pending or not cache.delete(key):
            return None
        logger.warning("[multi_agent] confirm: %s", pending["tool"])
        if pending["tool"] in customer_extras.TOOLS:
            run = customer_extras.execute
        else:
            run = order_actions.execute if pending["tool"] in order_actions.TOOLS else _execute
        return run(pending, user, say), [], []
    if pending:
        cache.delete(key)
        if _CANCEL.match(text):
            return say("❌ Okay, this has been cancelled. Nothing was changed.",
                       "❌ Theek hai, ye kaam cancel kar diya gaya hai. Koi badlav nahi hua."), [], []

    extra = customer_extras.intent(text)
    if extra:
        try:
            action, message = customer_extras.plan(extra, text, user, say)
        except ToolError as exc:
            logger.warning("[multi_agent] %s preview fail: %s", extra, exc)
            return None
        if action is None:
            return (message, [], []) if message else None
        cache.set(key, action, PENDING_SECONDS)
        logger.warning("[multi_agent] preview: %s", action["tool"])
        ask = say("Write 'confirm' to do it, or 'cancel' to leave it.",
                  "Karne ke liye 'confirm' likhein, chhorne ke liye 'cancel'.")
        return f"{message}\n{ask}", [], ORDER_SUGGESTIONS

    kind = order_actions.intent(text)
    if kind:
        try:
            action, message = order_actions.plan(kind, text, user, say)
        except ToolError as exc:
            logger.warning("[multi_agent] %s preview fail: %s", kind, exc)
            return None
        if action is None:
            return (message, [], []) if message else None
        cache.set(key, action, PENDING_SECONDS)
        logger.warning("[multi_agent] preview: %s", action["tool"])
        ask = say("Write 'confirm' to do it, or 'cancel' to leave it.",
                  "Karne ke liye 'confirm' likhein, chhorne ke liye 'cancel'.")
        return f"{message}\n{ask}", [], ORDER_SUGGESTIONS

    if not (_CART.search(text) and _CHANGE.search(text)) or _NOT_HERE.search(text):
        return None

    want = _parse(text)
    if not want or want.get("action") not in ("add", "remove", "set_quantity"):
        return None
    product = str(want.get("product") or "").strip()[:80]
    # model ne apni taraf se naam banaya ho to nahi maante
    if not product or not set(_words(product)) <= set(_words(text)):
        return None
    try:
        quantity = int(want.get("quantity") or 0)
    except (TypeError, ValueError):
        quantity = 0
    want = {"action": want["action"], "product": product, "variant": str(want.get("variant") or ""),
            "quantity": quantity if 0 < quantity <= 99 else None}

    plan = _plan_add if want["action"] == "add" else _plan_change
    action, message = plan(want, user, say)
    if action is None:
        return message, [], []
    cache.set(key, action, PENDING_SECONDS)
    logger.warning("[multi_agent] cart preview: %s", action["tool"])
    ask = say("Write 'confirm' to do it or 'cancel' to leave it.", "Karne ke liye 'confirm' likhein, warna 'cancel'.")
    return f"{message}\n{ask}", [], SUGGESTIONS