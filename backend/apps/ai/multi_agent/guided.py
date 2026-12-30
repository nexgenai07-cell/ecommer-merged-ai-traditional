# PATH: apps/ai/multi_agent/guided.py
"""
ADMIN ke liye guided kaam, bina model: create / update / delete (product, category, variant),
"sab shipped orders delivered karo", reject ki wajah, poora stock, approved / rejected payments.
Jo maloomat kam ho bot poochta hai; "is / iski product" pichli chat se samajhta hai.
Har badlav pehle preview, "confirm" par hi chalta hai.
"""
import logging
import re
import secrets

from django.core.cache import cache

from .admin_actions import _CANCEL, _CONFIRM, NEEDS_TOKEN, SUGGESTIONS
from .batch import _clauses
from .category_products import _all_rows, _in_category, _named
from .full_list import _fetch, _name, _statuses
from .privacy import public_error
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 10 * 60
_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+", re.I)
_DELETE = re.compile(r"\b(del|delete|remove|khatam\s+kar\w*|hata\w*|mita\w*)\b", re.I)
_UPDATE = re.compile(r"\b(update|change|badal\w*|edit)\b", re.I)
_CREATE = re.compile(r"\b(create|add|new|naya|nya|nayi|banao|bnao|bana\w*|bna\w*)\b", re.I)
_SHOW = re.compile(r"\b(dikha\w*|show|list|batao|btao|details?|sara|sari|sab|all|kitn\w*)\b", re.I)
_QUESTION = re.compile(r"\?|\b(kaise|kese|how|kyun|why|mat|not)\b", re.I)
# ye kaam doosre handlers ke hain
_ELSEWHERE = re.compile(r"\b(orders?|discounts?|coupons?|reviews?|complaints?|returns?|accounts?|campaigns?|sales?|"
                        r"posts?|notifications?|cart|wishlist|payments?|whats\s*app|customers?)\b|ORD-", re.I)
_CONTEXT = re.compile(r"\b(is|iss|us|ye|yeh|wo|woh)\b|\b(iski|iska|iske|uski|uska|uske)\b|\b(this|its|that)\b", re.I)

_FIELDS = {
    "name": r"name|naam|nam", "price": r"price|qeemat|keemat",
    "purchase_price": r"purchase[\s_]*price|cost[\s_]*price|kharid\s*(?:price|qeemat|keemat)", "stock": r"stock|quantity|qty",
    "description": r"description|desc|tafseel", "category": r"category|categroy", "sku": r"sku",
    "active": r"is[\s_]*active|active|status", "color": r"colou?r|rang", "size": r"size",
}
_LABELS = {"name": "Name (naam)", "price": "Price (qeemat, Rs)",
           "purchase_price": "Purchase price (kharid, Rs)", "stock": "Stock (quantity)",
           "description": "Description", "category": "Category (naam)", "sku": "SKU", "active": "Active (haan / nahi)",
           "color": "Color", "size": "Size"}
_ALLOWED = {
    "product": ("name", "price", "purchase_price", "stock", "description", "category", "sku", "active"),
    "category": ("name", "description", "active"),
    "variant": ("color", "size", "price", "purchase_price", "stock"),
}
_REQUIRED = {"product": ("name", "price", "purchase_price", "stock", "category"), "category": ("name",),
             "variant": ("color", "size", "price", "purchase_price", "stock")}
# "SKU: auto generate" jaisa jawab = khud bana do
_AUTO_SKU = re.compile(r"(auto([\s-]*generate\w*)?|generate|khud(\s.*)?)", re.I)


def _table(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |"

    return "\n".join([line(headers), "|" + "---|" * len(headers), *(line(r) for r in rows)])


def _products(user):
    return _all_rows("list_products", user)


def _categories(user):
    return _all_rows("list_categories", user)


def _mentioned(text, rows):
    found = [r for r in rows if r.get("name")
             and re.search(rf"(?<!\w){re.escape(str(r['name']))}(?!\w)", text, re.I)]
    # "shirt" aur "blue shirt" dono mile to lamba naam
    return [r for r in found if not any(r is not o and str(r["name"]).lower() in str(o["name"]).lower()
                                        for o in found)]


def _from_history(history, rows, match):
    """Pichli chat ka sab se taaza message jis mein koi naam aaya ho."""
    for message in reversed(history or []):
        found = match(str(message.content), rows)
        if found:
            return found
    return []


_LEAD = re.compile(r"^((ko|bss|bas|sirf|just)\s+|(update|change)\s+((kr|kar)\s*(k|ke)\s+)?|(kr|kar)\s*(k|ke)\s+)+", re.I)
_TAIL = re.compile(r"\s+((rkh|rakh)\w*(\s+(do|dein|den))?|((update|change|set)\s+)?(kr|kar)\s*(do|dein|k|ke)|krdo|kardo|karo|kro)[\s.!]*$", re.I)


def _clean_name(value):
    """'update kr k Beauty and Care rkh do' -> 'Beauty and Care'"""
    value = _LEAD.sub("", value.strip())
    while _TAIL.search(value):
        value = _TAIL.sub("", value)
    return value.strip(" ,;|.\"'")


def _fields(text, kind):
    """'name: Ali Shoes, price 500' -> {'name': 'Ali Shoes', 'price': '500'}"""
    keys = "|".join(f"(?P<{k}>{_FIELDS[k]})" for k in _ALLOWED[kind])
    marks = list(re.finditer(rf"\b(?:{keys})\b\s*(?:[:=]|\bko\b|\bis\b)?\s*", text, re.I))
    out = {}
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        value = text[mark.end():end]
        value = re.sub(r"\b(kar\s*do|kr\s*do|karo|kro|krdo|kardo|rakh\s*do|hai|h)\s*[.!]*\s*$", "", value.strip(), flags=re.I)
        value = re.sub(r"(\s*[,;|]\s*|\s+(aur|or|and))+$", "", value.strip(), flags=re.I).strip(" ,;|.\"'")
        key = mark.lastgroup
        value = value.lstrip(" :=-")
        if key in ("name", "category"):
            value = _clean_name(value)
        if key in ("price", "purchase_price", "stock"):
            number = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
            value = number.group(0) if number else ""
        if value and not _UPDATE.fullmatch(value):
            out[key] = value
    return out


def _data_for(fields, user):
    """Chat ke fields -> API ke fields. (data, masla)"""
    data = {}
    for key, value in fields.items():
        if key == "category":
            found = _named(value, _categories(user))
            if len(found) != 1:
                names = ", ".join(str(c.get("name")) for c in _categories(user))
                return None, f"'{value}' category nahi mili. In mein se likhein: {names}"
            data["category_id"] = found[0]["id"]
        elif key in ("price", "purchase_price"):
            data[key] = float(value)
        elif key == "stock":
            data[key] = int(float(value))
        elif key == "active":
            data["is_active"] = not re.search(r"nahi|no|false|off|in\s*active|band", value, re.I)
        else:
            data[key] = value
    return data, None


def _make_sku(category, name):
    """'Sports & Accessories', 'Sports Shoes' -> 'SPO-SPO-7K3Q'"""
    def part(value):
        return (re.sub(r"[^A-Za-z0-9]", "", str(value))[:3] or "PRD").upper()

    tail = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
    return f"{part(category)}-{part(name)}-{tail}"


def _current(item, key):
    if key == "category":
        category = item.get("category")
        return (category.get("name") if isinstance(category, dict) else item.get("category_name")) or "-"
    if key == "active":
        return "haan" if item.get("is_active", True) else "nahi"
    value = next((item[k] for k in ((key, "total_stock", "available_stock") if key == "stock" else (key,))
                  if item.get(k) not in (None, "")), "-")
    return value


_NEW_CATEGORY = re.compile(r"\b(new|nay[ia]|naya)\s+categ\w*|\bcategory\s+(b\w*na\w*|create|add)\b|\b(create|add)\s+(a\s+)?(new\s+)?category\b", re.I)
_DETAIL_WORDS = set("mje mjhe mujhe me ki ka ke k detail details do dein dikhao dikha batao btao show the of me give "
                    "product products item items or aur and b bhi please plz".split())


class _Flow:
    def __init__(self, user, session_key, trusted):
        self.user, self.trusted = user, trusted
        self.key = f"multi_agent:guided:{user.id}:{session_key}"
        self.session_key = session_key

    def ask(self, state, message):
        cache.set(self.key, state, SECONDS)
        return message, None, ["cancel"]

    def confirm(self, ops, preview):
        """ops: [(tool, args, kaam ka naam, kamyabi ka jumla)]"""
        if not self.trusted:
            return NEEDS_TOKEN, None, []
        # koi purana preview is "confirm" se na chale
        cache.delete_many([f"multi_agent:{n}:{self.user.id}:{self.session_key}" for n in ("admin", "direct", "batch")])
        cache.set(self.key, {"ops": ops}, SECONDS)
        return f"{preview}\n\nKarne ke liye 'confirm' likhein, warna 'cancel'.", None, SUGGESTIONS

    def run(self, ops):
        results = []
        for tool, args, label, done in ops:
            try:
                data = args.get("data") or {}
                if "category_name" in data:      # category isi confirm mein abhi bani hai
                    found = [c for c in _categories(self.user)
                             if str(c.get("name", "")).lower() == data["category_name"].lower()]
                    if len(found) != 1:
                        raise ToolError("category nahi bani")
                    data = {k: v for k, v in data.items() if k != "category_name"}
                    args = {**args, "data": {**data, "category_id": found[0]["id"]}}
                run_tool(tool, args, user=self.user)
                results.append((label, f"✅ {done}"))
            except ToolError as exc:
                logger.warning("[multi_agent] guided %s fail: %s", tool, exc)
                results.append((label, f"❌ Nahi hua: {public_error(exc)}"))
        if len(results) == 1:
            return results[0][1], None, []
        good = sum(r.startswith("✅") for _, r in results)
        head = (f"✅ Saare {good} kaam mukammal ho gaye hain." if good == len(results)
                else f"⚠️ {len(results)} mein se {good} kaam mukammal hue.")
        return f"{head}\n\n{_table(['Kaam', 'Natija'], results)}", None, []

    # ------------------------------------------------------------ create / update
    def form(self, state, text):
        """state: {kind, mode, id, name, fields, one}"""
        kind, mode = state["kind"], state["mode"]
        found = _fields(text, kind)
        if not found and state.get("one") and text.strip():
            found = _fields(f"{state['one']}: {text}", kind)
        if not found:
            only = [k for k in _ALLOWED[kind] if re.fullmatch(rf"\s*({_FIELDS[k]})\s*(h|hai)?\s*", text, re.I)]
            if only:
                state["one"] = only[0]
                return self.ask(state, f"Naya {_LABELS[only[0]]} likhein.")
        state["fields"] = {**state.get("fields", {}), **found}
        fields = state["fields"]

        if mode == "create":
            missing = [k for k in _REQUIRED[kind] if k not in fields]
            if kind == "variant" and ("color" in fields or "size" in fields):
                missing = [k for k in missing if k not in ("color", "size")]
            if missing:
                state["one"] = missing[0] if len(missing) == 1 else None
                rows = [(_LABELS[k], fields.get(k, "? (zaroori)" if k in _REQUIRED[kind]
                                                 else "(khali chhorein to khud banega)" if k == "sku" else "(marzi)"))
                        for k in _ALLOWED[kind]]
                example = {"product": "name: Sports Shoes, price: 2500, purchase price: 1500, stock: 20, category: testing",
                           "category": "name: Toys, description: Bachon ke khilone",
                           "variant": "color: red, size: M, price: 500, purchase price: 300, stock: 10"}[kind]
                title = f"'{state['name']}' ka naya variant" if kind == "variant" else f"Nayi {kind}"
                return self.ask(state, f"{title} banane ke liye ye batayein:\n\n{_table(['Field', 'Value'], rows)}\n\n"
                                       f"Aise likhein: {example}")
        elif not fields:
            item = state["item"]
            rows = [(_LABELS[k], _current(item, k)) for k in _ALLOWED[kind]]
            return self.ask(state, f"'{state['name']}' {kind} mein kya update karna hai?\n\n"
                                   f"{_table(['Field', 'Abhi'], rows)}\n\nSirf wo likhein jo badalna hai, "
                                   "jaise 'name: Naya Naam' ya 'description: ...'")

        if mode == "create" and kind == "product" and _AUTO_SKU.fullmatch(fields.get("sku", "auto")):
            fields["sku"] = _make_sku(fields["category"], fields["name"])
        data, problem = _data_for(fields, self.user)
        if problem:
            fields.pop("category", None)
            state["one"] = "category"
            return self.ask(state, problem)
        if kind == "variant" and "stock" in data:
            data["total_stock"] = data.pop("stock")

        if mode == "create":
            args = {"data": data}
            if kind == "variant":
                args["product_id"] = state["id"]
            tool = {"product": "create_product", "category": "create_category",
                    "variant": "create_product_variant"}[kind]
            label = fields.get("name") or " / ".join(fields[k] for k in ("color", "size") if k in fields)
            rows = [(_LABELS[k], v) for k, v in fields.items()]
            title = f"'{state['name']}' ka naya variant" if kind == "variant" else f"Nayi {kind}"
            note = "\n\nImage baad mein admin panel se lagayein." if kind != "category" else ""
            return self.confirm([(tool, args, f"{title}: {label}", f"{title} '{label}' ban gaya hai.")],
                                f"{title} (preview):\n\n{_table(['Field', 'Value'], rows)}{note}")

        args = {f"{kind}_id": state["id"], "data": data}
        rows = [(_LABELS[k], _current(state["item"], k), v) for k, v in fields.items()]
        return self.confirm([(f"partial_update_{kind}", args, f"{kind} update: {state['name']}",
                              f"{kind.title()} '{state['name']}' update ho gayi hai.")],
                            f"'{state['name']}' {kind} update hogi:\n\n{_table(['Detail', 'Pehle', 'Ab hoga'], rows)}")

    # ------------------------------------------------------------ aik product ki detail
    def details(self, head):
        if not re.search(r"\bdetails?\b", head, re.I) or _ELSEWHERE.search(head):
            return None
        items = _mentioned(head, _products(self.user))
        rest = head
        for item in items:
            rest = re.sub(re.escape(str(item["name"])), " ", rest, flags=re.I)
        # naam ke ilawa sirf aam lafz hon, warna sawal kuch aur hai
        if not items or set(re.findall(r"[a-z]+", rest.lower())) - _DETAIL_WORDS:
            return None
        tables = [_table(["Detail", "Value"], [(_LABELS[k], _current(item, k)) for k in
                                               ("name", "price", "purchase_price", "stock", "category", "sku", "active")])
                  for item in items]
        return "\n\n".join(tables), None, []

    # ------------------------------------------------------------ aik sath kai products / variants
    def bulk(self, text, history, state=None):
        state = state or {}
        in_form = state.get("mode") == "create" and state.get("kind") in ("product", "variant")
        head = text.split(":", 1)[0]
        if in_form:
            kind = state["kind"]
        elif _QUESTION.search(head) or _DELETE.search(head) or _UPDATE.search(head):
            return None
        elif re.search(r"\bvariants?\b", head, re.I):
            kind = "variant"
        elif re.search(r"\b(name|naam)\s*[:=]", text, re.I):
            kind = "product"
        else:
            return None
        key = r"name|naam" if kind == "product" else r"colou?r|rang"
        starts = [m.start() for m in re.finditer(rf"\b({key})\s*[:=]", text, re.I)]
        new_category = kind == "product" and bool(_NEW_CATEGORY.search(text))
        if not starts or (len(starts) < 2 and not new_category):
            return None
        blocks = [_fields(text[a:b], kind) for a, b in zip(starts, starts[1:] + [len(text)])]
        parent = None
        if kind == "variant":
            if in_form:
                parent = {"id": state["id"], "name": state["name"]}
            else:
                products = _products(self.user)
                found = _mentioned(head, products) or _from_history(history, products, _mentioned)
                if len(found) != 1:
                    return "Kis product ke variants banane hain? Product ka naam bhi likhein.", None, []
                parent = found[0]
        else:
            said = {b["category"].lower(): b["category"] for b in blocks if "category" in b}
            if len(said) == 1:      # aik hi category likhi ho to sab par lagti hai
                for block in blocks:
                    block["category"] = next(iter(said.values()))

        problems = []
        for i, block in enumerate(blocks, 1):
            need = [_LABELS[k] for k in _REQUIRED[kind] if k not in block
                    and not (kind == "variant" and k in ("color", "size") and ("color" in block or "size" in block))]
            if need:
                problems.append(f"{i}. {block.get('name') or block.get('color') or 'item'}: {', '.join(need)}")
        keep = {"kind": kind, "mode": "create", "fields": {}, "name": parent["name"] if parent else ""}
        if parent:
            keep["id"] = parent["id"]
        if problems:
            return self.ask(keep, "Ye cheezein kam hain:\n" + "\n".join(problems) + "\n\nSab items dobara poori tarah likhein.")

        ops, rows, made = [], [], set()
        categories = _categories(self.user) if kind == "product" else []
        for block in blocks:
            if kind == "variant":
                data, problem = _data_for(block, self.user)
                data["total_stock"] = data.pop("stock")
                label = " / ".join(block[k] for k in ("color", "size") if k in block)
                ops.append(("create_product_variant", {"product_id": parent["id"], "data": data},
                            f"Variant: {label}", f"Variant '{label}' ban gaya hai."))
                rows.append((f"{parent['name']} ({label})", block["price"], block["purchase_price"], block["stock"], "-"))
                continue
            category = block["category"]
            exists = [c for c in categories if str(c.get("name", "")).lower() == category.lower()]
            if not exists and new_category:
                if category.lower() not in made:
                    made.add(category.lower())
                    ops.append(("create_category", {"data": {"name": category}}, f"Category: {category}",
                                f"Category '{category}' ban gayi hai."))
                data, problem = _data_for({k: v for k, v in block.items() if k != "category"}, self.user)
                data["category_name"] = category
                category = f"{category} (nayi)"
            else:
                data, problem = _data_for(block, self.user)
            if problem:
                return self.ask(keep, f"{problem}\n\nSab items dobara likhein.")
            if _AUTO_SKU.fullmatch(data.get("sku", "auto")):
                data["sku"] = _make_sku(block["category"], block["name"])
            ops.append(("create_product", {"data": data}, f"Product: {block['name']}",
                        f"Product '{block['name']}' ban gaya hai."))
            rows.append((block["name"], block["price"], block["purchase_price"], block["stock"], category))
        table = _table(["Naam", "Price", "Purchase", "Stock", "Category"], rows)
        return self.confirm(ops, f"Kul {len(ops)} kaam honge:\n\n{table}")

    # ------------------------------------------------------------ delete
    def delete(self, text, history):
        products, categories = _products(self.user), _categories(self.user)
        says_category = bool(re.search(r"categ", text, re.I))
        says_product = bool(re.search(r"\b(products?|items?)\b", text, re.I))
        cats = _named(text, categories)
        items = _mentioned(text, products)
        if not cats and (says_category or (says_product and _CONTEXT.search(text))) and _CONTEXT.search(text):
            if says_category or re.search(r"\b(iski|iska|iske|uski|uska|uske)\b", text, re.I):
                cats = _from_history(history, categories, lambda t, r: _named(t, r) if re.search("categ", t, re.I) else [])
        # "category (b) del karo" = category bhi; "category ke products del karo" = sirf products
        drop_category = bool(cats) and says_category and bool(re.search(
            rf"categ\w*(\s+(b|bhi|ko))*\s+({_DELETE.pattern})|({_DELETE.pattern})\s+(\w+\s+){{0,3}}categ", text, re.I))
        if cats and says_product:
            items = [p for p in products if any(_in_category(p, c) for c in cats)]
        elif not items and says_product and _CONTEXT.search(text) and not cats:
            items = _from_history(history, products, _mentioned)
            if len(items) > 1:
                names = ", ".join(str(p["name"]) for p in items[:10])
                return f"Kaunsa product delete karna hai? Naam likhein: {names}", None, []
        if not drop_category:
            if cats and not says_product:
                drop_category = says_category
        ops = [("delete_product", {"product_id": p["id"]}, f"Product: {p['name']}",
                f"Product '{p['name']}' delete ho gaya hai.") for p in items]
        if drop_category:
            ops += [("delete_category", {"category_id": c["id"]}, f"Category: {c['name']}",
                     f"Category '{c['name']}' delete ho gayi hai.") for c in cats]
        if not ops:
            if cats:
                return (f"{', '.join(str(c['name']) for c in cats)} mein koi product nahi hai. Category delete karni ho "
                        "to likhein: '<naam> category delete karo'."), None, []
            if says_category:
                names = ", ".join(str(c.get("name")) for c in categories)
                return f"Kaunsi category delete karni hai? Naam likhein: {names}", None, []
            if says_product:
                return "Kaunsa product delete karna hai? Us ka naam likhein.", None, []
            return None
        rows = [(i, op[2].split(": ", 1)[0], op[2].split(": ", 1)[1]) for i, op in enumerate(ops, 1)]
        note = ""
        if drop_category and not says_product:
            count = sum(any(_in_category(p, c) for c in cats) for p in products)
            if count:
                note = (f"\n\n⚠️ In categories mein {count} products hain. Unhein bhi delete karna ho to likhein: "
                        "'category aur us ke products delete karo'.")
        return self.confirm(ops, f"⚠️ Ye DELETE hoga (kul {len(ops)}):\n\n{_table(['#', 'Type', 'Naam'], rows)}{note}")

    # ------------------------------------------------------------ orders: aik status se doosre par
    def move_orders(self, text):
        statuses = _statuses(text)
        source, target = statuses[0], statuses[-1]
        reason = re.search(r"\b(?:wajah|reason)\b\s*:\s*(.+)$", text, re.I | re.S)
        if target == "cancelled" and not reason:
            return "Cancel ki wajah bhi likhein: '... cancelled karo wajah: ...'", None, []
        rows = [r for r in _fetch(source, self.user) if str(r.get("status") or source).lower() == source]
        if not rows:
            return f"Abhi koi {source} order nahi hai, is liye kuch badalne ko nahi.", None, []
        data = {"status": target}
        if reason:
            data["cancellation_reason"] = reason.group(1).strip()[:500]
        ops = [("admin_update_order_status", {"order_number": r["order_number"], "data": data}, r["order_number"],
                f"{r['order_number']} ka status '{target}' ho gaya hai.") for r in rows]
        table = _table(["Order", "Customer", "Pehle", "Ab hoga"],
                       [(r["order_number"], _name(r), source, target) for r in rows])
        return self.confirm(ops, f"{len(rows)} orders ka status badlega:\n\n{table}")

    # ------------------------------------------------------------ lists
    def stock(self):
        rows = _products(self.user)
        table = _table(["Product", "Total stock", "Available"],
                       [(p.get("name"), p.get("total_stock", p.get("stock", "-")),
                         p.get("available_stock", p.get("stock", "-"))) for p in rows])
        return f"Inventory: {len(rows)} products ka stock:\n\n{table}", None, ["Check low stock"]

    def payments(self, wanted):
        status = "paid" if wanted == "approved" else "rejected"
        rows = [r for r in _fetch("", self.user) if str(r.get("payment_status")).lower() == status]
        if not rows:
            return f"Koi {wanted} payment nahi mili.", None, []
        table = _table(["Order", "Customer", "Amount", "Payment"],
                       [(r.get("order_number"), _name(r), f"Rs {r.get('total_amount') or r.get('total')}", wanted)
                        for r in rows])
        return f"{len(rows)} {wanted} payments:\n\n{table}", None, ["Pending payments"]

    # ------------------------------------------------------------ naya sawal
    def start(self, text, history):
        head = text.split(":", 1)[0]
        numbers = [n.upper() for n in _ORDER_NO.findall(head)]
        if (numbers and re.search(r"\breject", head, re.I) and re.search(r"\b(payments?|qr)\b", head, re.I)
                and not re.search(r"\b(wajah|reason)\b", text, re.I)):
            return self.ask({"reason_for": text},
                            f"{', '.join(numbers)} ki payment reject karne ki wajah likh dein "
                            "(ye customer ko dikhegi), jaise 'screenshot ghalat hai'.")
        if _QUESTION.search(head):
            return None
        # form ka poora jawab dobara bheja (purana form khatam ho chuka): ye nayi product hai
        if re.match(r"\s*(name|naam)\s*[:=]", text, re.I):
            fields = _fields(text, "product")
            if {"name", "price", "stock", "category"} <= fields.keys():
                return self.form({"kind": "product", "mode": "create", "fields": {}, "name": ""}, text)
        if (re.search(r"\b(sab|sare|saare|sary|saray|sari|all|tamam)\b", head, re.I) and not numbers
                and re.search(r"\borders?\b", head, re.I) and len(_statuses(head)) == 2
                and re.search(r"\b(kar|kr|karo|kro|krdo|kardo|mark|update)\b", head, re.I)):
            return self.move_orders(text)

        detail = self.details(head)
        if detail is not None:
            return detail
        show = bool(_SHOW.search(head))
        change = bool(_DELETE.search(head) or _UPDATE.search(head) or _CREATE.search(head))
        wanted = re.search(r"\b(approved|rejected)\s+(qr\s+)?payments?\b", head, re.I)
        if wanted and show and not change:
            return self.payments(wanted.group(1).lower())
        if (re.search(r"\b(inventory|stock)\b", head, re.I) and show and not change
                and not re.search(r"\b(low|kam|out|khatam|alert)\b|\bkar\s*do\b|\d", head, re.I)
                and not _mentioned(head, _products(self.user))):
            return self.stock()
        if _ELSEWHERE.search(head):
            return None

        deleting, updating = bool(_DELETE.search(head)), bool(_UPDATE.search(head))
        creating = bool(_CREATE.search(head)) and not (deleting or updating)
        if not (deleting or updating or creating) and not re.search(r"\b(kr|kar)\s*(do|dein)\b", head, re.I):
            return None
        if re.search(r"\bvariants?\b", head, re.I):
            if not creating:
                return None
            products = _products(self.user)
            found = _mentioned(head, products) or _from_history(history, products, _mentioned)
            if len(found) != 1:
                return "Kis product ka variant banana hai? Likhein: '<product naam> ka naya variant banao'.", None, []
            return self.form({"kind": "variant", "mode": "create", "id": found[0]["id"], "name": found[0]["name"]}, text)
        if deleting:
            return self.delete(head, history)

        is_category = bool(re.search(r"categ", head, re.I))
        is_product = bool(re.search(r"\b(products?|producyt|items?)\b", head, re.I))
        if creating:
            if not (is_category or is_product):
                return None
            kind = "product" if is_product else "category"
            # "testing category mein naya product": category pehle se bhar do
            fields = {}
            if kind == "product" and is_category:
                found = _named(head, _categories(self.user))
                if len(found) == 1:
                    fields["category"] = str(found[0]["name"])
            state = {"kind": kind, "mode": "create", "fields": fields, "name": ""}
            return self.form(state, text if ":" in text else "")

        products, categories = _products(self.user), _categories(self.user)
        items, cats = _mentioned(head, products), _named(head, categories)
        if is_category and not is_product:
            kind, found = "category", cats or (_from_history(history, categories, _named) if _CONTEXT.search(head) else [])
            rows = categories
        elif cats and updating and not is_product and not items:
            kind, found, rows = "category", cats, categories
        elif is_product or items:
            kind, rows = "product", products
            found = items or (_from_history(history, products, _mentioned) if _CONTEXT.search(head) else [])
        else:
            return None
        if len(found) != 1:
            cache.set(self.key, {"pick": kind}, SECONDS)
            names = ", ".join(str(r.get("name")) for r in (found or rows)[:30])
            return f"Kaunsi {kind} update karni hai? Naam likh kar bhejein, jaise '<naam> {kind} update karo'.\n{names}", None, []
        item = found[0]
        if not updating and not _fields(head, kind):
            return None
        rest = re.sub(rf"(?<!\w){re.escape(str(item['name']))}(?!\w)", " ", text, count=1, flags=re.I)
        rest = re.sub(r"\b(category|product)\s+(ko\s+)?(update|change|edit)\b", " ", rest, flags=re.I)
        return self.form({"kind": kind, "mode": "update", "id": item["id"], "name": item["name"], "item": item}, rest)


def handle(user_message, user, session_key, history=None, trusted=True):
    """(text, None, suggestions) ya None."""
    text = (user_message or "").strip()
    flow = _Flow(user, session_key, trusted)
    state = cache.get(flow.key)
    try:
        if _CONFIRM.match(text):
            if not state or "ops" not in state or not cache.delete(flow.key):
                return None
            return flow.run(state["ops"])
        if state:
            cache.delete(flow.key)
            if _CANCEL.match(text):
                return "❌ Theek hai, ye kaam cancel kar diya gaya hai. Koi badlav nahi hua.", None, []
            if "pick" in state:
                rows = _categories(user) if state["pick"] == "category" else _products(user)
                picked = [r for r in rows if str(r.get("name", "")).lower() == text.lower()]
                if len(picked) == 1:
                    return flow.form({"kind": state["pick"], "mode": "update", "id": picked[0]["id"],
                                      "name": picked[0]["name"], "item": picked[0]}, "")
            new_command = bool(re.search(r"\b(dikha\w*|show|list|delete|del|approve)\b|ORD-", text, re.I))
            if "reason_for" in state and not new_command:
                reason = re.sub(r"^\s*(wajah|reason)\s*:?\s*", "", text, flags=re.I)
                return _reject(state["reason_for"], reason, user, session_key, trusted)
            if "mode" in state and not new_command:
                reply = flow.start(text, history) if _CREATE.search(text) and ":" not in text else None
                return reply or flow.form(state, text)
        many = flow.bulk(text, history, state)
        if many is not None:
            return many
        # alag alag qism ke kai kaam: batch har aik ko alag plan karta hai
        clauses = _clauses(text)
        if len(clauses) > 1 and not all(_DELETE.search(c) for c in clauses):
            return None
        return flow.start(text, history)
    except ToolError as exc:
        logger.warning("[multi_agent] guided fail: %s", exc)
        return f"❌ Data nahi mil saka: {public_error(exc)}", None, []


def _reject(command, reason, user, session_key, trusted):
    from .admin_actions import handle as admin_actions
    from .batch import handle as batch

    full = f"{command} wajah: {reason}"
    return batch(full, user, session_key, trusted=trusted) or admin_actions(full, user, session_key, trusted=trusted)