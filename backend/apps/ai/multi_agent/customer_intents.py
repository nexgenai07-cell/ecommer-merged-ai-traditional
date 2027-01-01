# PATH: apps/ai/multi_agent/customer_intents.py
"""
Guest aur customer ke aam kaam, bina model: madad, login, complaint, return, review,
wishlist, orders (saare pages), payments, aur admin wale kaam par saaf jawab.

Jo maloomat kam ho bot poochta hai. Har badlav ka preview banta hai aur "confirm" par
cart_actions.handle() chalata hai. handle() None de to purana raasta chalta hai.
"""
import difflib
import logging
import os
import re

from django.conf import settings
from django.core.cache import cache

from . import cart_actions, language
from .direct_api import call
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 10 * 60
_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+\b", re.I)
_SHOW = re.compile(r"\b(dikh\w*|dikg\w*|dkha\w*|show|list|batao|btao|bta\w*|see|view|dekh\w*|kon\s*s\w*|kaun\s*s\w*|which)\b", re.I)
_HOW = re.compile(r"\b(kaise|kese|kaisy|kesy|how|tareeq?a|polic\w*)\b", re.I)
_DO = re.compile(r"\b(kar\w*|kr|kro|kre\w*|krn\w*|krw\w*|krdo|do|dein|add|likh\w*|darj|submit|file|make|want|chahiye|deni|dena|place)\b", re.I)
_STOP = re.compile(r"^\s*(cancel|nahi|nhi|no|rehne\s*do|chor\w*|stop)\W*$", re.I)

_HELP = re.compile(
    r"kya\s+(kya\s+)?(kr|kar)\s+s[ak]\w+|what\s+can\s+(i|you)\s+do|(ap|aap|tum|you)\b.{0,15}\bkya\s+(kr|kar)\s+s[ak]\w+|^\s*(help|madad)\W*$", re.I)
_LOGIN = re.compile(r"\b(log\s*-?\s*in|sign\s*-?\s*in)\b", re.I)
_ADMIN_THING = re.compile(
    r"\b(categor\w*|products?|discounts?|coupons?)\b.{0,20}\b(create|bana\w*|delete|update|edit)\b|"
    r"\b(create|bana\w*|delete|update|edit)\b.{0,20}\b(categor\w*|discounts?|coupons?)\b|"
    r"\b(create|add|new|naya|nayi)\b.{0,10}\bcategor\w*", re.I)
_COMPLAINT = re.compile(r"complai?n\w*|complaint|shikayat", re.I)
_RETURN = re.compile(r"\breturn\w*|\bwapas\s+(kar|kr)\w*", re.I)
_REVIEW = re.compile(r"\breviews?\b|\brating\b", re.I)
_MINE = re.compile(r"\b(my|mine|mer[aei]y?|maine|mene)\b|\b(pending|rejected)\b", re.I)
_WISHLIST = re.compile(r"\bwish\s*list\b", re.I)
_PAYMENT = re.compile(r"\bpayments?\b|\bpay\b", re.I)
_ORDERS = re.compile(r"\borders?\b", re.I)
_ALL_ORDERS = re.compile(r"\borders\b|\b(mer[aei]y?|my|sa+r[aeiy]\w*|sab|all|baqi|baki)\b.{0,20}\borders?\b|\borders?\b.{0,20}\b(dikh\w*|dikg\w*|show|list|sary|sare|sab)\b", re.I)
_SELF = re.compile(r"\b(khud|yourself|you\s+do)\b|\b(tum|aap)\s+(hi\s+)?(kro|karo|karein|kr\s*do)\b", re.I)
_PLACE = re.compile(r"\borde(r)?\b.{0,20}\b(kar\w*|kr\w*|place|dena|book)\b|\b(place|want\s+to)\b.{0,10}\border\b|check\s*out", re.I)

_STATUSES = (("refund_pending", r"refund[\s_-]*pending"), ("out_for_delivery", r"out[\s_-]*for[\s_-]*delivery"), ("pending_payment", r"pending[\s_-]*payment"),
             ("delivered", r"delivered|deliver\s+ho\w*"), ("shipped", r"shipped"), ("confirmed", r"confirmed"),
             ("cancelled", r"cancell?ed"), ("processing", r"processing"), ("pending_payment", r"pending"))
_PAY_FILTERS = (("approved", r"approved?|paid|verified", {"paid", "approved"}),
                ("rejected", r"rejected?", {"rejected"}),
                ("pending", r"pending|under\s*review|unpaid|baqi", {"pending", "under_review", "unpaid", "pending_verification"}))


# ------------------------------------------------------------------ chhote madadgaar
def _wanted_status(text):
    """Message me maanga gaya order status, halki spelling ghalti ("dlivered") ke saath bhi."""
    def find(value):
        return next((s for s, p in _STATUSES if re.search(rf"\b({p})\b", value, re.I)), "")

    status = find(text)
    if status:
        return status
    known = ["delivered", "shipped", "confirmed", "cancelled", "processing", "pending"]
    for word in re.findall(r"[a-z]{5,}", text.lower()):
        # "confirm", "cancel" jaise kaam wale lafz status nahi
        if word in ("confirm", "cancel", "deliver", "process"):
            continue
        close = difflib.get_close_matches(word, known, n=1, cutoff=0.84)
        if close:
            return find(close[0])
    return ""


def _table(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |"

    return "\n".join([line(headers), "|" + "---|" * len(headers), *(line(r) for r in rows)])


def _status(value):
    return str(value or "").strip().lower().replace(" ", "_")


def _nice(value):
    return str(value or "-").replace("_", " ")


def _url(path):
    return str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/") + path


def login_url():
    return _url(os.getenv("CHAT_LOGIN_PATH", "/login?redirect=/chat"))


def _rows_of(data):
    if isinstance(data, dict):
        data = data.get("results", data.get("items", data.get("reviews", data.get("accounts", []))))
    return [r for r in (data or []) if isinstance(r, dict)]


def _all_orders(user):
    rows, seen = [], set()
    for page in range(1, 51):
        data = call("GET", "orders/", user, params={"page": page})
        new = [r for r in _rows_of(data) if r.get("order_number") not in seen]
        rows += new
        seen.update(r.get("order_number") for r in new)
        if not new or not isinstance(data, dict) or not data.get("next"):
            break
    return rows


def _order(number, user):
    return run_tool("get_my_order", {"order_number": number}, user=user).get("data") or {}


def _item_name(item):
    product = item.get("product")
    name = item.get("product_name") or item.get("name") or (product.get("name") if isinstance(product, dict) else "")
    variant = item.get("variant")
    label = item.get("variant_label") or (variant.get("label") if isinstance(variant, dict) else "")
    return f"{name} ({label})" if name and label and str(label) not in str(name) else str(name or "-")


def _items_text(order):
    items = order.get("items")
    if isinstance(items, list):
        return ", ".join(_item_name(i) for i in items if isinstance(i, dict)) or "-"
    return "-"


def _total(order):
    value = order.get("total_amount") or order.get("total")
    return f"Rs {value}" if value is not None else "-"


def _orders_table(rows):
    headers = ["Order", "Total", "Status", "Payment", "Items"]
    cells = [[o.get("order_number"), _total(o), _nice(o.get("status")), _nice(o.get("payment_status")),
              _items_text(o)] for o in rows]
    keep = [i for i in range(len(headers)) if i < 3 or any(c[i] not in ("-", "") for c in cells)]
    return _table([headers[i] for i in keep], [[c[i] for i in keep] for c in cells])


class _Turn:
    def __init__(self, text, user, session_key):
        self.text, self.user, self.session_key = text, user, session_key
        self.logged_in = user is not None and user.is_authenticated
        self.key = f"multi_agent:intent:{getattr(user, 'id', None)}:{session_key}"
        self.english = language.detect(text, session_key) == "english"

    def say(self, english, urdu):
        return english if self.english else urdu

    def reply(self, text, chips=None, cards=None):
        return text, cards or [], chips or []

    def ask(self, state, text, chips=None):
        cache.set(self.key, state, SECONDS)
        return self.reply(text, chips or ["cancel"])

    def login_link(self):
        return f"[{self.say('Log in here', 'Yahan login karein')}]({login_url()})"

    def need_login(self, english, urdu):
        return self.reply(self.say(english, urdu) + " " + self.login_link()
                          + self.say(" (you will come back to this chat).", " (login ke baad isi chat mein wapas aayenge)."),
                          ["Log In"])

    def confirm(self, tool, args, label, preview):
        cache.delete(self.key)
        cache.set(cart_actions._key(self.user, self.session_key), {"tool": tool, "args": args, "label": label},
                  cart_actions.PENDING_SECONDS)
        ask = self.say("Write 'confirm' to do it, or 'cancel' to leave it.",
                       "Karne ke liye 'confirm' likhein, chhorne ke liye 'cancel'.")
        return self.reply(f"{preview}\n{ask}", ["confirm", "cancel"])

    # -------------------------------------------------------------- madad / login
    def help(self):
        if not self.logged_in:
            return self.reply(self.say(
                "As a guest you can: search products, see prices, deals and trending items, compare products, "
                "read reviews, and add items to your cart and wishlist.\nAfter login you can also: see orders and payments, "
                "returns, complaints and write reviews (for delivered items).\n",
                "Guest ke tor par aap: products dhoond sakte hain, price, deals aur trending dekh sakte hain, "
                "products compare kar sakte hain, reviews parh sakte hain aur cart aur wishlist mein add kar sakte hain.\n"
                "Login ke baad: orders aur payments, return, complaint aur review (delivered items par).\n")
                + self.login_link(), ["Show deals", "Trending products", "Log In"])
        return self.reply(self.say(
            "I can show your orders, payments, wishlist and reviews, add items to your cart, and help you return "
            "an order, file a complaint or write a review.",
            "Main aap ke orders, payments, wishlist aur reviews dikha sakta hoon, cart mein add kar sakta hoon, "
            "aur return, complaint ya review mein madad kar sakta hoon."),
            ["mere orders dikhao", "meri wishlist dikhao", "mere reviews dikhao"])

    def login(self):
        if self.logged_in:
            return self.reply(self.say("You are already logged in.", "Aap pehle se login hain."))
        return self.need_login("For your safety, never type your password in chat.",
                               "Aap ki hifazat ke liye password chat mein kabhi na likhein.")

    # -------------------------------------------------------------- complaint
    def complaint_start(self):
        if not self.logged_in:
            return self.need_login("Please log in to file a complaint.", "Complaint ke liye login karein.")
        rest = self.text.split(":", 1)[1].strip() if ":" in self.text else ""
        if len(rest) >= 5:
            return self.complaint_preview(rest)
        number = _ORDER_NO.search(self.text)
        return self.ask({"flow": "complaint", "order": number.group(0).upper() if number else ""}, self.say(
            "What is your complaint? Describe the problem (add the order number if it is about an order).",
            "Aap ko kya complaint karni hai? Masla likh dein (order ke baare mein hai to order number bhi likhein)."))

    def complaint_preview(self, message, order=""):
        found = _ORDER_NO.search(message)
        order = found.group(0).upper() if found else order
        kinds = (("payment", r"paym|paise|refund|charge"), ("delivery", r"deliver|late|parcel|nahi\s+(aya|mila)"),
                 ("product", r"product|item|kharab|toot|damage|size|colou?r|quality"), ("order", r"order"))
        kind = next((k for k, p in kinds if re.search(p, message, re.I)), "other")
        data = {"message": message.strip()[:500], "type": kind}
        if order:
            data["order"] = order
        about = f" (order {order})" if order else ""
        return self.confirm("create_complaint", {"data": data}, order, self.say(
            f"Complaint{about}: {data['message']}", f"Complaint darj hogi{about}: {data['message']}"))

    # -------------------------------------------------------------- return
    def _returnable(self):
        delivered = [o for o in _all_orders(self.user) if _status(o.get("status")) == "delivered"]
        out = []
        for row in delivered[:30]:
            detail = row if "can_return" in row else _order(row.get("order_number"), self.user)
            if detail.get("can_return"):
                out.append({**row, **detail})
        return out, len(delivered)

    def return_start(self):
        if not self.logged_in:
            return self.need_login("Please log in to return an order. Returns are for delivered orders, within 7 days.",
                                   "Return ke liye login karein. Sirf delivered order 7 din ke andar return hota hai.")
        number = _ORDER_NO.search(self.text)
        if number:
            return self.return_order(number.group(0).upper())
        rows, delivered = self._returnable()
        if not rows:
            return self.reply(self.say(
                f"None of your orders can be returned right now. You have {delivered} delivered orders; a return is "
                "possible only within 7 days of delivery, once per order.",
                f"Abhi aap ka koi order return nahi ho sakta. Aap ke {delivered} delivered orders hain; return sirf "
                "delivery ke 7 din ke andar, aik order par aik baar hota hai."))
        numbers = [o["order_number"] for o in rows]
        return self.ask({"flow": "return_pick", "numbers": numbers}, self.say(
            "Which order do you want to return? These are eligible:\n\n",
            "Kaunsa order return karna hai? Ye return ho sakte hain:\n\n") + _orders_table(rows), numbers[:5])

    def return_order(self, number, reason=""):
        try:
            detail = _order(number, self.user)
        except ToolError:
            return self.reply(self.say(f"I could not find {number} in your orders.", f"{number} aap ke orders mein nahi mila."))
        if not detail.get("can_return"):
            return self.reply(self.say(
                f"{number} can not be returned (only delivered orders, within 7 days, once).",
                f"{number} return nahi ho sakta (sirf delivered order, 7 din ke andar, aik hi baar)."))
        reason = reason or (self.text.split(":", 1)[1].strip() if ":" in self.text else "")
        if not reason:
            return self.ask({"flow": "return_reason", "order": number}, self.say(
                f"Why do you want to return {number}? Write the reason.", f"{number} return kyun karna hai? Wajah likh dein."))
        return self.confirm("create_order_return", {"order_number": number, "reason": reason[:500]}, number, self.say(
            f"Return request for the WHOLE order {number}. Reason: {reason}",
            f"Order {number} ki POORE order ki return request jayegi. Wajah: {reason}"))

    # -------------------------------------------------------------- reviews
    def my_reviews(self):
        if not self.logged_in:
            return self.need_login("Please log in to see your reviews.", "Apne reviews dekhne ke liye login karein.")
        from apps.products.models import Review

        fields = {f.name: f for f in Review._meta.get_fields()}
        if "user" in fields:
            query = Review.objects.filter(user=self.user)
        elif "customer" in fields:
            query = Review.objects.filter(customer__user=self.user)
        else:
            logger.warning("[multi_agent] Review model mein user / customer field nahi")
            return None

        def state(review):
            value = getattr(review, "status", None)
            if value:
                return _status(value)
            if getattr(review, "is_rejected", False):
                return "rejected"
            return "approved" if getattr(review, "is_approved", False) else "pending"

        wanted = re.search(r"\b(approved|pending|rejected)\b", self.text, re.I)
        wanted = wanted.group(1).lower() if wanted else ""
        rows = [r for r in query.select_related("product").order_by("-id") if not wanted or state(r) == wanted]
        label = f"{wanted} " if wanted else ""
        if not rows:
            return self.reply(self.say(f"You have no {label}reviews.", f"Aap ka koi {label}review nahi hai."))
        table = _table(["Product", "Rating", "Comment", "Status"],
                       [(r.product.name, f"{r.rating}/5", getattr(r, "comment", "") or "-", state(r)) for r in rows])
        return self.reply(self.say(f"Your {len(rows)} {label}reviews:", f"Aap ke {len(rows)} {label}reviews:") + "\n\n" + table)

    def store_reviews(self):
        rows = cache.get("multi_agent:store_reviews")
        if rows is None:
            from .category_products import _all_rows

            rows = []
            for product in _all_rows("list_products", None)[:100]:
                try:
                    data = run_tool("list_product_reviews", {"product_id": product["id"]}).get("data")
                except ToolError:
                    continue
                if isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
                    data = data["data"]
                rows += [{**r, "_product": product.get("name")} for r in _rows_of(data)]
            cache.set("multi_agent:store_reviews", rows, 5 * 60)
        named = [r for r in rows if re.search(rf"(?<!\w){re.escape(str(r['_product']))}(?!\w)", self.text, re.I)]
        rows = named or rows
        if not rows:
            return self.reply(self.say("There are no approved reviews yet.", "Abhi koi approved review nahi hai."))
        average = sum(float(r.get("rating") or 0) for r in rows) / len(rows)
        table = _table(["Product", "Rating", "Review"],
                       [(r["_product"], f"{r.get('rating')}/5", r.get("comment") or "-") for r in rows[:20]])
        return self.reply(self.say(f"Customer reviews: {len(rows)}, average {average:.1f}/5",
                                   f"Customers ke reviews: {len(rows)}, average {average:.1f}/5") + "\n\n" + table,
                          ["Show deals", "Trending products"])

    def review_start(self):
        if not self.logged_in:
            return self.need_login(
                "Please log in to add a review. Only items you bought and received can be reviewed.",
                "Review add karne ke liye login karein. Review sirf us item par hota hai jo aap ne kharida aur deliver ho gaya.")
        items = {}
        delivered = [o for o in _all_orders(self.user) if _status(o.get("status")) == "delivered"]
        for row in delivered[:15]:
            for item in _order(row.get("order_number"), self.user).get("items") or []:
                product = item.get("product")
                pid = product.get("id") if isinstance(product, dict) else product or item.get("product_id")
                name = item.get("product_name") or (product.get("name") if isinstance(product, dict) else None)
                if pid and name:
                    items.setdefault(str(pid), {"id": pid, "name": str(name)})
        items = list(items.values())
        if not items:
            return self.reply(self.say("You can review only delivered items, and none was found.",
                                       "Review sirf delivered item par hota hai, aur aisa koi item nahi mila."))
        names = [i["name"] for i in items]
        listed = "\n".join(f"{n}. {name}" for n, name in enumerate(names, 1))
        return self.ask({"flow": "review_pick", "items": items}, self.say(
            "Which product do you want to review? Write its name or number:\n",
            "Kis product ka review dena hai? Naam ya number likhein:\n") + listed, names[:5])

    # -------------------------------------------------------------- wishlist / orders / payments
    def wishlist(self):
        if self.logged_in:
            rows = _rows_of(run_tool("get_wishlist", {}, user=self.user).get("data"))
        else:
            from .chat_cart import guest_cart_key, guest_wishlist
            if not guest_cart_key.get():
                return self.need_login("Please log in to see your wishlist.", "Wishlist dekhne ke liye login karein.")
            rows = guest_wishlist()
        if not rows:
            return self.reply(self.say("Your wishlist is empty.", "Aap ki wishlist khali hai."))
        cells = []
        for row in rows:
            product = row.get("product") if isinstance(row.get("product"), dict) else row
            price = product.get("final_price") or product.get("price")
            cells.append((product.get("name"), f"Rs {price}" if price is not None else "-"))
        return self.reply(self.say(f"Your wishlist ({len(cells)}):", f"Aap ki wishlist ({len(cells)}):")
                          + "\n\n" + _table(["Product", "Price"], cells))

    def orders(self):
        if not self.logged_in:
            return self.need_login("Please log in to see your orders.", "Apne orders dekhne ke liye login karein.")
        number = _ORDER_NO.search(self.text)
        if number:
            number = number.group(0).upper()
            try:
                order = _order(number, self.user)
            except ToolError:
                return self.reply(self.say(f"I could not find {number}.", f"{number} nahi mila."))
            if not order.get("payment_status"):
                row = next((o for o in _all_orders(self.user) if o.get("order_number") == number), {})
                order = {**order, "payment_status": row.get("payment_status")}
            details = [("Order", number), ("Status", _nice(order.get("status"))),
                       ("Payment", _nice(order.get("payment_status"))), ("Total", _total(order)),
                       ("Items", _items_text(order)), ("Tracking", order.get("tracking_number") or "-")]
            return self.reply(_table(["Detail", "Value"], details))
        status = _wanted_status(self.text)
        rows = _all_orders(self.user)
        if status:
            rows = [o for o in rows if _status(o.get("status")) == status]
        label = f"{_nice(status)} " if status else ""
        if not rows:
            return self.reply(self.say(f"You have no {label}orders.", f"Aap ka koi {label}order nahi hai."))
        return self.reply(self.say(f"All your {len(rows)} {label}orders:", f"Aap ke tamam {len(rows)} {label}orders:")
                          + "\n\n" + _orders_table(rows))

    def payments(self):
        if not self.logged_in:
            return self.need_login("Please log in to see your payments.", "Apni payments dekhne ke liye login karein.")
        found = next((f for f in _PAY_FILTERS if re.search(rf"\b({f[1]})\b", self.text, re.I)), None)
        rows = _all_orders(self.user)
        if found:
            rows = [o for o in rows if _status(o.get("payment_status")) in found[2]]
        label = f"{found[0]} " if found else ""
        if not rows:
            return self.reply(self.say(f"No {label}payments found.", f"Koi {label}payment nahi mili."))
        table = _table(["Order", "Amount", "Payment", "Order status"],
                       [(o.get("order_number"), _total(o), _nice(o.get("payment_status")), _nice(o.get("status")))
                        for o in rows])
        return self.reply(self.say(f"Your {len(rows)} {label}payments:", f"Aap ki {len(rows)} {label}payments:")
                          + "\n\n" + table)

    def pay_help(self):
        text = self.say(
            "How payment works: choose the payment method at checkout, send the amount to the store account "
            "(or scan its QR), then upload the payment screenshot. The store verifies it.\n"
            "Never write a card number, PIN or OTP in chat.",
            "Payment ka tareeqa: checkout par payment method chunein, store ke account mein raqam bhejein "
            "(ya QR scan karein), phir payment ka screenshot upload karein. Store usay verify karta hai.\n"
            "Card number, PIN ya OTP chat mein kabhi na likhein.")
        if not self.logged_in:
            return self.reply(text + "\n" + self.login_link(), ["Log In"])
        accounts = _rows_of(call("GET", "payments/accounts/", self.user))
        if accounts:
            text += "\n\n" + _table(["Method", "Account holder", "Account number", "IBAN"], [
                (a.get("method_display") or a.get("method") or a.get("title"), a.get("account_holder_name") or "-",
                 a.get("account_number") or "-", a.get("iban") or "-") for a in accounts])
        waiting = [o for o in _all_orders(self.user)
                   if _status(o.get("status")) == "pending_payment"
                   or _status(o.get("payment_status")) in ("rejected", "unpaid")
                   and _status(o.get("status")) != "cancelled"]
        if waiting:
            text += "\n\n" + self.say("Orders waiting for payment:", "Jin orders ki payment baqi hai:") \
                    + "\n\n" + _orders_table(waiting)
            text += "\n\n" + f"[{self.say('Open My Orders', 'My Orders kholein')}]({_url(os.getenv('CHAT_ORDERS_PATH', '/orders'))})"
        return self.reply(text)

    def place_order(self):
        from .checkout import checkout_url, try_checkout

        link = f"[{self.say('Open checkout', 'Checkout page kholein')}]({checkout_url()})"
        summary = None
        if self.logged_in:
            summary = try_checkout("checkout", user=self.user, session_key=self.session_key)
        if _SELF.search(self.text):
            note = self.say(
                f"I can't place the order or make the payment from chat yet. Please finish it here: {link}",
                f"Abhi main chat se order place ya payment nahi kar sakta. Yahan mukammal karein: {link}")
            return self.reply((summary[0] + "\n\n" if summary else "") + note)
        if summary and "Subtotal" in summary[0]:
            return self.reply(summary[0])
        # cart khali / guest: pehle poochho kya lena hai (jawab chat_cart sambhalta hai)
        cache.set(f"multi_agent:chatcart:{getattr(self.user, 'id', None)}:{self.session_key}",
                  {"ask": True, "quantity": 1}, SECONDS)
        return self.reply(self.say(f"What would you like to order? Write the product name. If it is already in your cart: {link}",
                                   f"Aap ko kya order karna hai? Product ka naam likhein. Agar cart mein pehle se hai: {link}"),
                          ["Show deals", "Trending products"])

    # -------------------------------------------------------------- pichle sawal ka jawab
    def follow(self, state):
        flow, text = state.get("flow"), self.text
        if flow == "complaint":
            return self.complaint_preview(text, state.get("order", ""))
        if flow == "return_reason":
            return self.return_order(state["order"], text)
        if flow == "return_pick":
            found = _ORDER_NO.search(text)
            if found:
                return self.return_order(found.group(0).upper())
        if flow == "review_pick":
            items = state["items"]
            if text.strip().isdigit() and 0 < int(text) <= len(items):
                item = items[int(text) - 1]
            else:
                hits = [i for i in items if i["name"].lower() in text.lower() or text.strip().lower() in i["name"].lower()]
                exact = [i for i in items if i["name"].lower() == text.strip().lower()]
                item = (exact or hits or [None])[0] if len(exact or hits) == 1 else None
            if item:
                return self.ask({"flow": "review_text", "item": item}, self.say(
                    f"How many stars (1-5) for {item['name']}, and your comment? Example: 5 very good quality",
                    f"{item['name']} ko 1 se 5 mein se kitne star, aur comment? Jaise: 5 bohat achi quality"))
        if flow == "review_text":
            rating = re.search(r"(?<!\d)([1-5])(?!\d)", text)
            if not rating:
                return self.ask(state, self.say("Please write a rating from 1 to 5.", "1 se 5 tak rating zaroor likhein."))
            comment = (text[:rating.start()] + text[rating.end():]).strip(" :,-")
            comment = re.sub(r"^\s*stars?\b[\s:,-]*", "", comment, flags=re.I)[:1000]
            item = state["item"]
            return self.confirm("create_product_review",
                                {"product_id": item["id"], "rating": int(rating.group(1)), "comment": comment},
                                item["name"], self.say(
                    f"Review for {item['name']}: {rating.group(1)} star. {comment}",
                    f"{item['name']} ka review jayega: {rating.group(1)} star. {comment}"))
        return None

    # -------------------------------------------------------------- naya sawal
    def route(self):
        text = self.text
        show, how = bool(_SHOW.search(text)), bool(_HOW.search(text))
        if _HELP.search(text):
            return self.help
        if _LOGIN.search(text) and not _ORDERS.search(text) and not _COMPLAINT.search(text):
            return self.login
        if _ADMIN_THING.search(text):
            return lambda: self.reply(self.say(
                "Only the store admin can create or change categories, products and discounts. " ,
                "Category, product aur discount sirf store admin bana ya badal sakta hai. ")
                + self.say("You can browse, add to cart, and after login order, review and return.",
                           "Aap products dekh sakte, cart mein add kar sakte, aur login ke baad order, review aur return kar sakte hain."))
        if _SELF.search(text) and re.search(r"orde?r|check\s*out", text, re.I) and not _RETURN.search(text):
            return self.place_order
        if _COMPLAINT.search(text):
            if show and re.search(r"\b(my|meri|mere)\b", text, re.I):
                return None       # apni complaints ki list: account agent
            return self.complaint_start
        if _REVIEW.search(text):
            if re.match(r"^\s*review\s+.+\s[1-5]\s*stars?", text, re.I):
                return None       # purana aik line wala tareeqa
            if re.search(r"\b(add|likh\w*|write|submit|post|deni|dena)\b|\b(review|rating)\s+(do|dein|kro|karo|krna|karna)\b", text, re.I):
                return self.review_start
            return self.my_reviews if _MINE.search(text) else self.store_reviews
        if _RETURN.search(text):
            if how and not _ORDER_NO.search(text):
                return lambda: self.reply(self.say(
                    "Return policy: only delivered orders, within 7 days, once per order. Write 'return an order' to start.",
                    "Return policy: sirf delivered order, 7 din ke andar, aik order par aik baar. Shuru karne ke liye 'order return karna hai' likhein."))
            if show and re.search(r"\b(requests?|status|refund)\b", text, re.I):
                return None       # pehle se bani returns: account agent
            return self.return_start
        if _WISHLIST.search(text):
            if re.search(r"\b(add|daal\w*|dal\w*|remove|hata\w*|nikal\w*|save|delete|clear)\b", text, re.I):
                return None
            return self.wishlist
        if re.search(r"\b(qr|easypaisa|jazz\s*cash|bank)\b", text, re.I):
            return None           # payment accounts: direct_api
        # aik order ki tracking / payment status: dono aik hi table me
        if (_ORDER_NO.search(text) and re.search(r"\btrack\w*|\bstatus\b", text, re.I) and not how
                and not re.search(r"\bcancel(?!led)|\b(pay\s+(kar|kr)|reviews?|coupon)", text, re.I)):
            return self.orders
        if _PAYMENT.search(text):
            if how or (_DO.search(text) and not show and not re.search(r"\b(my|meri|mere)\s+payments\b", text, re.I)):
                return self.pay_help
            return self.payments
        if re.search(r"\b(coupon|cart|wishlist|track)\b", text, re.I):
            return None
        if _PLACE.search(text) and not _ORDER_NO.search(text) and not re.search(r"\borders\b|cancel", text, re.I):
            return self.place_order
        if _ORDERS.search(text) and not re.search(r"cancel\s+(kar|kr)|\bcancel\b.{0,10}\border\b", text, re.I):
            if _ORDER_NO.search(text) or _ALL_ORDERS.search(text) or _wanted_status(text):
                return self.orders
        return None


def handle(message, user, session_key):
    """(text, products, suggestions) ya None."""
    text = (message or "").strip()
    if not text or (user is not None and user.is_authenticated and getattr(user, "role", None) != "customer"):
        return None
    turn = _Turn(text, user, session_key)
    state = cache.get(turn.key)

    if turn.logged_in and (cart_actions._CONFIRM.match(text) or cart_actions._CANCEL.match(text)):
        if cache.get(cart_actions._key(user, session_key)):
            cache.delete(turn.key)
            return cart_actions.handle(text, user, session_key, "english" if turn.english else None)

    if state:
        cache.delete(turn.key)
        if _STOP.match(text):
            return turn.reply(turn.say("Okay, nothing was done.", "Theek hai, kuch nahi kiya."))

    try:
        action = turn.route()
        # pichle sawal ka jawab: jab tak koi saaf naya sawal na ho
        if state and (action is None or state["flow"] in ("complaint", "return_reason", "review_text")
                      and not (_SHOW.search(text) or _HELP.search(text))):
            reply = turn.follow(state)
            if reply is not None:
                return reply
        # sirf order number bheja: us order ki tafseel
        if action is None and _ORDER_NO.fullmatch(text.strip(" #.!?")):
            action = turn.orders
        # beech me sirf list dekhi (orders / payments): "kaunsa order return karna hai?" yaad rahe
        if state and state["flow"] == "return_pick" and action in (turn.orders, turn.payments):
            cache.set(turn.key, state, SECONDS)
        if action is None:
            return None
        # "wishlist empty / remove kar do" dikhane ki nahi, hatane ki baat hai (chat_cart)
        if action == turn.wishlist:
            from .chat_cart import _ASKING, _EMPTY, _WISH_REMOVE
            if _WISH_REMOVE.search(text) or (_EMPTY.search(text) and not _ASKING.search(text)):
                return None
        # "isy remove kr do" ke liye yaad rakho ke abhi wishlist dikhayi thi
        topic = f"multi_agent:chatcart:{getattr(user, 'id', None)}:{session_key}:topic"
        if action == turn.wishlist:
            cache.set(topic, True, 5 * 60)
        else:
            cache.delete(topic)
        # koi aur kaam shuru: purana preview "confirm" se na chale
        if turn.logged_in:
            cache.delete(cart_actions._key(user, session_key))
        return action()
    except Exception:
        logger.exception("[multi_agent] customer intent fail")
        return turn.reply(turn.say("I couldn't load that right now, please try again.",
                                   "Ye abhi load nahi ho saka, thori der baad dobara koshish karein."))