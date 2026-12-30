# PATH: apps/ai/multi_agent/customer_extras.py
"""
Login customer ke baqi chhote badlav: wishlist add / remove, coupon lagana / hatana, product review.
Koi model nahi. Preview aur "confirm" cart_actions.handle() chalata hai.
"""
import re

from .tool_runner import run_tool

TOOLS = ("add_to_wishlist", "remove_from_wishlist", "apply_coupon", "remove_coupon", "create_product_review")

_ADD = re.compile(r"\b(add|daal\w*|dal|save|lagao|lagado|laga|apply|use)\b", re.I)
_REMOVE = re.compile(r"\b(remove|hata\w*|nikal\w*|delete)\b", re.I)
_QUESTION = re.compile(r"\?|\b(kaise|how|kya|kon\w*|which|dikha\w*|show|mat|not)\b", re.I)
_REVIEW = re.compile(r"^\s*review\s+(.+?)\s+([1-5])\s*stars?\s*(?::\s*(.*))?$", re.I | re.S)
_FILLER = {"wishlist", "coupon", "code", "mein", "me", "main", "se", "add", "karo", "kar", "do", "dein", "den",
           "remove", "hata", "hatao", "hataen", "nikal", "nikalo", "delete", "daal", "daalo", "dal", "save",
           "lagao", "lagado", "laga", "apply", "use", "to", "from", "my", "meri", "mera", "the", "in", "ko",
           "please", "plz", "se", "wala", "wali"}


def intent(text):
    if _REVIEW.match(text):
        return "review"
    if _QUESTION.search(text) or not (_ADD.search(text) or _REMOVE.search(text)):
        return None
    for kind in ("wishlist", "coupon"):
        if re.search(rf"\b{kind}\b", text, re.I):
            return kind
    return None


def _rest(text):
    return [w for w in re.findall(r"[\w'-]+", text) if w.lower() not in _FILLER]


def _data(name, args, user):
    return run_tool(name, args, user=user).get("data")


def _find_product(query, user, say):
    from .cart_actions import _matches, _words
    data = _data("search_products", {"query": query}, user)
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    if not rows:
        return None, say(f"I could not find '{query}'.", f"'{query}' nahi mila.")
    exact = [r for r in rows if _words(r.get("name")) == _words(query)]
    close = exact or [r for r in rows if _matches(query, r.get("name"))] or rows
    if len(close) > 1:
        names = "\n".join(f"- {r.get('name')}" for r in close[:5])
        return None, say(f"Write the full product name:\n{names}", f"Poora product naam likhein:\n{names}")
    return close[0], None


def plan(kind, text, user, say):
    """(pending, preview), ya (None, wajah), ya (None, None) = purana raasta."""
    if kind == "review":
        name, rating, comment = _REVIEW.match(text).groups()
        product, problem = _find_product(name.strip(), user, say)
        if not product:
            return None, problem
        comment = (comment or "").strip()[:1000]
        preview = say(f"Review for {product['name']}: {rating} star. {comment}",
                      f"{product['name']} ka review jayega: {rating} star. {comment}")
        args = {"product_id": product["id"], "rating": int(rating), "comment": comment}
        return {"tool": "create_product_review", "args": args, "label": product["name"]}, preview

    words = _rest(text)
    removing = bool(_REMOVE.search(text))

    if kind == "coupon":
        if removing:
            return ({"tool": "remove_coupon", "args": {}, "label": "coupon"},
                    say("The coupon will be removed from your cart.", "Cart se coupon hat jayega."))
        if len(words) != 1:
            return None, say("Write it like 'apply coupon CODE'.", "Aise likhein: 'coupon CODE lagao'.")
        code = words[0].upper()
        return ({"tool": "apply_coupon", "args": {"code": code}, "label": code},
                say(f"Coupon {code} will be applied to your cart.", f"Coupon {code} cart par lagega."))

    query = " ".join(words)
    if not query:
        return None, None
    if removing:
        from .cart_actions import _matches
        items = [i for i in (_data("get_wishlist", {}, user) or {}).get("items", [])
                 if _matches(query, (i.get("product") or {}).get("name"))]
        if len(items) != 1:
            return None, say(f"Write the exact name of the wishlist item ('{query}' matched {len(items)}).",
                             f"Wishlist wale product ka poora naam likhein ('{query}' se {len(items)} mile).")
        label = items[0]["product"]["name"]
        return ({"tool": "remove_from_wishlist", "args": {"item_id": items[0]["id"]}, "label": label},
                say(f"Remove from wishlist: {label}.", f"Wishlist se hatega: {label}."))
    product, problem = _find_product(query, user, say)
    if not product:
        return None, problem
    return ({"tool": "add_to_wishlist", "args": {"product_id": product["id"]}, "label": product["name"]},
            say(f"Add to wishlist: {product['name']}.", f"Wishlist mein add hoga: {product['name']}."))


def execute(pending, user, say):
    from .tool_runner import ToolError
    try:
        run_tool(pending["tool"], pending["args"], user=user)
    except ToolError as exc:
        if pending["tool"] == "create_product_review":
            return say("The review was not accepted. Only products you have bought can be reviewed, once.",
                       "Review accept nahi hua. Sirf khareede hue product par aik baar review de sakte hain.")
        if pending["tool"] == "apply_coupon":
            return say("This coupon could not be applied (invalid, expired or below the minimum amount).",
                       "Ye coupon nahi laga (ghalat, expire ya minimum amount se kam).")
        return say("That did not work, please try again.", "Ye kaam nahi hua, dobara koshish karein.")
    name = pending["label"]
    english, urdu = {
        "add_to_wishlist": (f"{name} has been added to your wishlist.", f"{name} wishlist mein add ho gaya hai."),
        "remove_from_wishlist": (f"{name} has been removed from your wishlist.", f"{name} wishlist se hata diya gaya hai."),
        "apply_coupon": (f"Coupon {name} has been applied.", f"Coupon {name} lag gaya hai."),
        "remove_coupon": ("The coupon has been removed.", "Coupon hata diya gaya hai."),
        "create_product_review": (f"Your review for {name} has been submitted.", f"{name} ka review bhej diya gaya hai."),
    }[pending["tool"]]
    return say(f"✅ {english}", f"✅ {urdu}")
