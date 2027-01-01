# PATH: apps/ai/multi_agent/chat_checkout.py
"""
Chat se checkout (guest aur login customer), bina model. Website wale hi endpoints chalte hain,
is liye stock, price, coupon aur duplicate order ke rules wahi rehte hain.

details -> shipping -> khulasa -> "confirm" -> order (QR) -> chat me payment screenshot -> upload
Card number / PIN chat me kabhi nahi maanga jata. Card payment website par hoti hai.
"""
import base64
import json
import logging
import re
import urllib.error
import urllib.request
import uuid

from django.conf import settings
from django.core.cache import cache
from rest_framework_simplejwt.tokens import AccessToken

from apps.orders.locations import canonical_province, check_city_province, provinces_for_city

from . import live
from .chat_cart import guest_cart_key
from .checkout import checkout_url
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 15 * 60
SHIPPING = {"standard": 299, "express": 999}   # orders.Order.SHIPPING_COSTS jaisa
_START = re.compile(
    r"\b(khud|yourself|yahin|yahan\s+se|chat\s+(se|mein|me)|(aap|ap|tum)\s+hi)\b.*(order|check\s*out)|"
    r"(order|check\s*out).*\b(khud|yourself|yahin|chat\s+(se|mein|me)|(aap|ap|tum)\s+hi)\b|"
    r"\border\s+place\b|\bplace\s+(my\s+|the\s+|an?\s+)?order\b|\bcheck\s*out\s+(kr|kar)\w*", re.I)
_NOT_START = re.compile(r"\b(cancel|return|refund|track|status|kaise|kese|how|history)\b|\bORD-", re.I)
_STOP = re.compile(r"^\s*(cancel|stop|rehne\s*do|chor\s*do)\W*$", re.I)
_LEAVE = re.compile(r"\b(dikh\w*|show|cart|wishlist|track|deals?|trending|help)\b|\?\s*$", re.I)
_YES = re.compile(r"^\s*(haan|han|hn|ji|yes|ok(ay)?|confirm)(\s+(kar|kr)\s*(do|o))?\W*$", re.I)

LABELS = {
    "name": ("Full name", "Poora naam"), "email": ("Email", "Email"),
    "phone": ("Phone (03XXXXXXXXX)", "Phone (03XXXXXXXXX)"),
    "shipping_address": ("Full address", "Poora address"), "city": ("City", "City"),
    "province": ("Province", "Province"),
    "shipping_method": ("Delivery: standard (Rs 299) or express (Rs 999)",
                        "Delivery: standard (Rs 299) ya express (Rs 999)"),
}
FIELDS = ("shipping_address", "city", "province")
_EMAIL = re.compile(r"[^@\s,;:=]+@[^@\s,;]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+92|0)[\s-]?3\d{2}[\s-]?\d{7}(?!\d)")
_DELIVERY = re.compile(r"\b(standard|express)\b(\s+delivery)?", re.I)
_LABEL = re.compile(r"(?<![\w])(full\s*name|name|naam|e-?mail|phone(?:\s*(?:number|no))?|mobile|number|"
                    r"(?:full\s+|delivery\s+|shipping\s+)?address|city|province|delivery)\s*[:=]", re.I)


def _field(label):
    label = label.lower()
    for word, field in (("mail", "email"), ("address", "shipping_address"), ("na", "name"), ("city", "city"),
                        ("province", "province"), ("delivery", "shipping_method")):
        if word in label:
            return field
    return "phone"


def _parse(text, data, missing):
    """Aik message se jitni details mil sakti hain. Label wali pehle, baqi andaze se."""
    found = {}
    marks = list(_LABEL.finditer(text))
    rest = text[:marks[0].start()] if marks else text
    for i, mark in enumerate(marks):
        value = text[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        field = _field(mark.group(1))
        if field != "shipping_address":
            value, _, more = value.strip().replace("\n", ",").partition(",")
            rest += "\n" + more
        found[field] = value.strip(" ,;\n")

    for field, pattern in (("email", _EMAIL), ("phone", _PHONE), ("shipping_method", _DELIVERY)):
        match = pattern.search(rest)
        if match:
            found.setdefault(field, match.group(0))
            rest = rest[:match.start()] + "," + rest[match.end():]

    others = []
    for chunk in (c.strip(" .-") for c in re.split(r"[\n,;]", rest)):
        if not chunk:
            continue
        if "city" not in found and provinces_for_city(chunk) and not any(ch.isdigit() for ch in chunk):
            found["city"] = chunk
        elif "province" not in found and canonical_province(chunk):
            found["province"] = chunk
        else:
            others.append(chunk)
    # naam: sirf jab maanga gaya ho aur chunk sirf alfaz ka ho
    if "name" in missing and "name" not in found:
        for chunk in others:
            if re.fullmatch(r"[^\W\d_]+(?:[ .'-]+[^\W\d_]+){0,3}", chunk) and len(chunk) >= 2:
                found["name"] = chunk
                others.remove(chunk)
                break
    if "shipping_address" in missing and "shipping_address" not in found:
        address = ", ".join(others)
        if len(address) >= 8:
            found["shipping_address"] = address
            others = []
    if ("city" in missing and "shipping_address" not in missing and "city" not in found
            and len(others) == 1 and not any(ch.isdigit() for ch in others[0])):
        found["city"] = others[0]
    return {k: v for k, v in found.items() if v}


def _merge(data, found):
    """found ko check karke data me daalo. Ghalat values ke paighaam wapas."""
    problems = []
    for field, value in found.items():
        if field == "email":
            value = value.lower() if _EMAIL.fullmatch(value) else ""
        elif field == "phone":
            value = re.sub(r"[\s-]", "", value)
            value = value if re.fullmatch(r"(\+92|0)3\d{9}", value) else ""
        elif field == "shipping_method":
            match = _DELIVERY.search(value)
            value = match.group(1).lower() if match else ""
        elif field == "shipping_address":
            value = value if len(value) >= 8 else ""
        elif field == "province":
            value = canonical_province(value) or ""
        if value:
            data[field] = value
        else:
            data.pop(field, None)
            problems.append(LABELS[field][1].split(" (")[0].split(":")[0] + " sahi nahi lag raha.")
    city = data.get("city")
    if city:
        allowed = provinces_for_city(city)
        if not data.get("province") and allowed and len(allowed) == 1:
            data["province"] = next(iter(allowed))
        elif data.get("province"):
            _, error = check_city_province(city, data["province"])
            if error:
                data.pop("province")
                problems.append(error)
    return problems


def _key(user, session_key):
    return f"multi_agent:checkout:{getattr(user, 'id', None)}:{session_key}"


def _logged_in(user):
    return user is not None and user.is_authenticated


def _request(method, path, user, headers=None, body=None, content_type="application/json"):
    """(status, data). Website wale API par, user ke JWT ya guest ki cart ID ke saath."""
    head = {"Accept": "application/json", "Content-Type": content_type, **(headers or {})}
    if _logged_in(user):
        head["Authorization"] = f"Bearer {AccessToken.for_user(user)}"
    elif guest_cart_key.get():
        head["X-Cart-Session"] = guest_cart_key.get()
    url = settings.INTERNAL_API_URL.rstrip("/") + "/api/v1/" + path
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=head, method=method),
                                    timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except (OSError, ValueError) as exc:
        logger.warning("[multi_agent] checkout %s fail: %s", path, exc)
        return 0, {}


def _cart(user):
    extra = {} if _logged_in(user) else {"session_key": guest_cart_key.get()}
    return run_tool("get_cart", extra, user=user).get("data") or {}


def _problem(data):
    """API ke error jawab se aik saaf jumla."""
    if not isinstance(data, dict):
        return ""
    if data.get("error"):
        return str(data["error"])
    return " ".join(str(v[0] if isinstance(v, list) and v else v) for v in data.values())[:300]


def handle(message, user, session_key, image=None, english=False):
    """(text, products, suggestions) ya None (message checkout ka nahi)."""
    def say(en, urdu):
        return en if english else urdu

    def reply(text, chips=None):
        return text, [], chips or []

    if _logged_in(user) and getattr(user, "role", None) != "customer":
        return None
    text = (message or "").strip()
    key = _key(user, session_key)
    state = cache.get(key)

    def missing_fields():
        data = state["data"]
        needed = [] if data.get("address_id") else ["phone", *FIELDS]
        if not _logged_in(user):
            needed = ["name", "email", *needed]
        return [f for f in [*needed, "shipping_method"] if not data.get(f)]

    def ask(note=""):
        state["step"] = "details"
        cache.set(key, state, SECONDS)
        missing = missing_fields()
        listed = "\n".join(f"- {say(*LABELS[f])}" for f in missing)
        intro = say("Please send these details together in one message:", "Ye details aik hi message mein bhej dein:")
        example = ""
        if len(missing) > 3:
            sample = "Ali Khan, ali@example.com, " if "name" in missing else ""
            example = say("\n\nExample: ", "\n\nMisal: ") + sample + "03001234567, House 5 Street 2 Model Town, Lahore, Punjab, standard"
        body = f"{intro}\n\n{listed}{example}"
        return reply(f"{note}\n\n{body}" if note else body, ["cancel"])

    def next_step(note=""):
        return ask(note) if missing_fields() else preview(note)

    def preview(note=""):
        try:
            cart = _cart(user)
        except ToolError as exc:
            logger.warning("[multi_agent] checkout cart fail: %s", exc)
            return reply(say("I could not load your cart, try again.", "Cart load nahi hui, dobara koshish karein."))
        items = cart.get("items") or []
        if not items:
            cache.delete(key)
            return reply(say("Your cart is empty. Add a product first.", "Aap ki cart khali hai. Pehle product add karein."))
        data = state["data"]
        shipping = SHIPPING[data["shipping_method"]]
        goods = cart.get("total") if cart.get("total") is not None else cart.get("subtotal")
        total = state.get("new_total") or f"{float(goods or 0) + shipping:.2f}"
        data["expected_total"] = total
        state["idempotency_key"] = uuid.uuid4().hex
        state["step"] = "confirm"
        cache.set(key, state, SECONDS)
        lines = []
        for item in items:
            name = (item.get("product") or {}).get("name", "")
            variant = (item.get("variant") or {}).get("label")
            lines.append(f"- {name}{f' ({variant})' if variant else ''} x {item.get('quantity')}")
        if data.get("address_id"):
            details = [f"Address: {state['saved_address']}"]
        else:
            details = [f"Address: {data['shipping_address']}", f"City: {data['city']}",
                       f"Province: {data['province']}", f"Phone: {data['phone']}"]
        if not _logged_in(user):
            details = [f"{say('Name', 'Naam')}: {data['name']}", f"Email: {data['email']}", *details]
        details += [f"Delivery: {data['shipping_method']} (Rs {shipping})", f"Total: Rs {total}",
                    "Payment: QR / bank transfer"]
        check = "" if _logged_in(user) else say(" (this also confirms your email is correct)",
                                               " (is se email ke sahi hone ki bhi tasdeeq hogi)")
        body = (f"{say('Your order', 'Aap ka order')}:\n\n" + "\n".join(lines) + "\n\n" + "\n\n".join(details)
                + "\n\n" + say("Write 'confirm' to place the order", "Order place karne ke liye 'confirm' likhein")
                + check + say(". To change something, send it like  city: Multan",
                              ". Kuch badalna ho to aise likhein:  city: Multan"))
        return reply(f"{note}\n\n{body}" if note else body, ["confirm", "cancel"])

    # ------------------------------------------------------------ payment screenshot
    if state and state["step"] == "proof":
        if image:
            return _upload(state, key, image, user, say)
        if text.isdigit() and 0 < int(text) <= len(state.get("accounts", [])):
            state["account_id"] = state["accounts"][int(text) - 1]
            cache.set(key, state, SECONDS)
            return reply(say("Now attach the payment screenshot.", "Ab payment ka screenshot attach karein."))
        if not _START.search(text):
            return None
        state = None

    # ------------------------------------------------------------ naya checkout
    if not state:
        if image or not _START.search(text) or _NOT_START.search(text):
            return None
        if not _logged_in(user) and not guest_cart_key.get():
            return None
        state = {"data": {}, "step": "start"}
        cache.delete(f"multi_agent:cart:{getattr(user, 'id', None)}:{session_key}")
        try:
            if not (_cart(user).get("items") or []):
                return reply(say("Your cart is empty. Add a product first.",
                                 "Aap ki cart khali hai. Pehle product add karein."))
        except ToolError as exc:
            logger.warning("[multi_agent] checkout cart fail: %s", exc)
            return None
        if _logged_in(user):
            _, found = _request("GET", "addresses/", user)
            rows = found if isinstance(found, list) else (found.get("results") or found.get("data") or [])
            saved = next((r for r in rows if isinstance(r, dict) and r.get("is_default")), None)
            if saved:
                state.update(step="saved", address_id=saved.get("id"),
                             saved_address=f"{saved.get('shipping_address')}, {saved.get('city')}"
                                           f" ({saved.get('phone') or '-'})")
                cache.set(key, state, SECONDS)
                return reply(say(f"Deliver to your saved address?\n{state['saved_address']}",
                                 f"Saved address par bhejein?\n{state['saved_address']}"),
                             [say("yes", "haan"), say("new address", "naya address"), "cancel"])
        return next_step()

    # ------------------------------------------------------------ pichle sawal ka jawab
    step, data = state["step"], state["data"]
    if _STOP.match(text) or (step == "confirm" and re.match(r"^\s*(nahi|nhi|no)\W*$", text, re.I)):
        cache.delete(key)
        return reply(say("Okay, no order was placed.", "Theek hai, koi order place nahi hua."))
    if image or _LEAVE.search(text):
        cache.delete(key)
        return None
    if step == "saved":
        if _YES.match(text):
            data["address_id"] = state["address_id"]
        elif not re.search(r"new|naya|nayi|dusra|doosra|nahi|nhi|\bno\b", text, re.I):
            return reply(say("Write yes or new address.", "'haan' ya 'naya address' likhein."),
                         [say("yes", "haan"), say("new address", "naya address"), "cancel"])
        return next_step()
    if step == "confirm":
        if _YES.match(text):
            return _place(state, key, user, say, ask, preview)
        found = _parse(text, data, [])
        if not found:
            return reply(say("Write 'confirm' to place it, or 'cancel'.", "'confirm' ya 'cancel' likhein."),
                         ["confirm", "cancel"])
        if data.get("address_id") and set(found) & {"phone", *FIELDS}:
            data.pop("address_id")
        state.pop("new_total", None)
    else:
        found = _parse(text, data, missing_fields())
    problems = _merge(data, found)
    if not found:
        problems = [say("I could not read that.", "Ye samajh nahi aaya.")]
    return next_step("\n".join(problems))


def _place(state, key, user, say, ask, preview):
    data = dict(state["data"], payment_method="qr", idempotency_key=state["idempotency_key"])
    if not _logged_in(user):
        data["email_confirmed"] = True
    # delete() sirf aik request ko True deta hai: "confirm" do baar na chale
    if not cache.delete(key):
        return None
    path = "orders/checkout/" if _logged_in(user) else "orders/guest/checkout/"
    status, result = _request("POST", path, user, body=json.dumps(data).encode())

    if status == 201:
        return _placed(state, key, result, user, say)
    cache.set(key, state, SECONDS)
    if status == 409 and result.get("new_total"):
        state["new_total"] = result["new_total"]
        return preview(say("The price changed. Please check the new total.", "Price badal gayi hai, naya total dekh lein."))
    if status in (0, 423) or status >= 500:
        return (say("I could not get an answer. Write 'confirm' again; it will not create a second order.",
                    "Jawab nahi mila. Dobara 'confirm' likhein, doosra order nahi banega."), [], ["confirm", "cancel"])
    bad = [f for f in ("name", "email", "phone", "province", "city", "shipping_address") if f in result]
    # backend: kisi bhi field me ghalti ho to sath "Phone number is required" bhi aa jata hai
    if len(bad) > 1 and "required" in _problem({"phone": result.get("phone", "")}):
        bad.remove("phone")
    if bad:
        for field in bad:
            state["data"].pop(field, None)
        state["data"].pop("address_id", None)
        return ask(" ".join(_problem({f: result[f]}) for f in bad))
    cache.delete(key)
    return (say("The order was not placed. ", "Order place nahi hua. ") + _problem(result)
            + f"\n[{say('Open checkout', 'Checkout page kholein')}]({checkout_url()})"), [], []


def _placed(state, key, order, user, say):
    live.mark("cart")
    number = order.get("order_number")
    accounts = order.get("payment_accounts") or []
    rows = [f"| {n} | {a.get('method_display') or a.get('method') or a.get('title')} | "
            f"{a.get('account_holder_name') or '-'} | {a.get('account_number') or '-'} |"
            for n, a in enumerate(accounts, 1)]
    table = ("\n\n| # | Method | Name | Account |\n|---|---|---|---|\n" + "\n".join(rows)) if rows else ""
    cache.set(key, {"step": "proof", "data": {}, "order": number, "token": order.get("order_access_token"),
                    "accounts": [a.get("id") for a in accounts]}, SECONDS)
    choose = say("\nWrite the # of the account you paid into, then attach the screenshot.",
                 "\nJis account mein payment ki us ka # likhein, phir screenshot attach karein.") if len(rows) > 1 else ""
    link = order.get("order_access_url")
    extra = f"\n[{say('Open your order', 'Apna order kholein')}]({link})" if link else ""
    return (say(f"✅ Order {number} is created. Send Rs {order.get('total_amount')} within 10 minutes and attach "
                "the payment screenshot here. Without it the order is cancelled automatically.",
                f"✅ Order {number} ban gaya hai. 10 minute ke andar Rs {order.get('total_amount')} bhejein aur "
                "payment ka screenshot yahin attach karein, warna order khud cancel ho jayega.")
            + table + choose + extra), [], []


def _upload(state, key, image, user, say):
    boundary = uuid.uuid4().hex
    mime = image.get("mime_type") or "image/jpeg"
    fields = {"order_number": state["order"]}
    if state.get("account_id"):
        fields["account_id"] = state["account_id"]
    body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode()
                    for n, v in fields.items())
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="screenshot"; '
             f'filename="proof.{mime.split("/")[-1]}"\r\nContent-Type: {mime}\r\n\r\n').encode()
    body += base64.b64decode(image["base64"]) + f"\r\n--{boundary}--\r\n".encode()
    headers = {} if _logged_in(user) else {"X-Order-Token": str(state.get("token") or "")}
    status, result = _request("POST", "payments/qr/proof/", user, headers=headers, body=body,
                              content_type=f"multipart/form-data; boundary={boundary}")
    if status == 200:
        cache.delete(key)
        live.mark("cart")
        return (say(f"Payment proof received for {state['order']}. The store will verify it.",
                    f"{state['order']} ka payment proof mil gaya hai. Store verify karega."), [], [])
    return (say("The screenshot was not uploaded. ", "Screenshot upload nahi hua. ") + _problem(result)), [], []