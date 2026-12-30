# PATH: apps/ai/multi_agent/direct_actions.py
"""
ADMIN ke wo badlav jin ka MCP tool nahi: seedha API.
Koi model nahi. Har badlav pehle PREVIEW dikhata hai, "confirm" par hi chalta hai.
admin_reader.try_admin() isay sirf VERIFIED admin ke liye bulata hai.
"""
import logging
import re

from django.core.cache import cache

from .admin_actions import _CANCEL, _CONFIRM, NEEDS_TOKEN, PENDING_SECONDS, SUGGESTIONS, _change_table
from .direct_api import call
from .privacy import public_error
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+\b", re.I)
_QUESTION = re.compile(r"\?|\b(mat|not|don'?t|kaise|how|kyun|why|kya|dikha\w*|show|list)\b", re.I)
_REASON = re.compile(r"\b(?:wajah|reason)\b\s*:\s*(.+)$", re.I | re.S)
_TID = re.compile(r"\b(?:tid|transaction\s*id|reference|ref)\b\s*[:#=]?\s*([A-Za-z0-9-]*\d[A-Za-z0-9-]*)", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_WHEN = re.compile(r"\b(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})\b")
_IDS = r"\s*(?:ids?\s*)?#?\s*((?:\d+\s*(?:,|and|aur|&)\s*)+\d+)"

_DELETE = r"\b(delete|remove|hata\w*)\b"
_PAUSE = r"\b(pause|deactivate|disable|band|rok\w*)\b"
_RESUME = r"\b(resume|activate|enable|chalu)\b"
_APPROVE = r"\b(approve\w*|manzoor)\b"
_REJECT = r"\breject\w*\b"
_CREATE = r"\b(create|bana\w*|new|naya|nayi)\b"

_ORDER_STATUS = (("out_for_delivery", r"\bout[\s_-]*for[\s_-]*delivery\b"), ("delivered", r"\bdeliver(ed)?\b"),
                 ("shipped", r"\bship(ped)?\b"), ("confirmed", r"\bconfirmed\b|\bconfirm\s+(kar|kr)"),
                 ("cancelled", r"\bcancel(led)?\b"))
_COMPLAINT_STATUS = (("in_progress", r"\bin[\s_-]*progress\b"), ("resolved", r"\bresolved?\b"),
                     ("closed", r"\bclosed?\b"), ("open", r"\bre-?open\b"))


def _has(pattern, text):
    return re.search(pattern, text, re.I) is not None


def _pick(table, text):
    return next((value for value, pattern in table if _has(pattern, text)), None)


def _fields(text):
    """'... name: Eid Sale | discount: 10% | start: 2027-01-01' -> dict."""
    out = {}
    for part in text.split("|"):
        found = re.search(r"\b(name|discount|start|end|caption|hashtags|image)\s*:\s*(.+)$", part.strip(),
                          re.I | re.S)
        if found:
            out[found.group(1).lower()] = found.group(2).strip()
    return out


def _do(method, path, preview, body=None, params=None, done="Aap ka kaam mukammal ho gaya hai."):
    return {"method": method, "path": path, "body": body, "params": params, "done": f"✅ {done}"}, preview


def _say(message):
    return None, message


# ------------------------------------------------------------------ har plan: (action, preview) / (None, sawal) / None
def _orders(text, head, user):
    numbers = sorted({n.upper() for n in _ORDER_NO.findall(text)})
    if not numbers:
        return None

    if len(numbers) == 1:
        number = numbers[0]
        base = f"admin/orders/{number}"
        if _has(r"\brefund\b", head) and _has(r"\b(complete|sent|mark|bhej\w*|ho\s*ga\w*|kar\s*do)\b", head):
            tid = _TID.search(text)
            if not tid or len(tid.group(1)) < 4:
                return _say(f"Refund ki Transaction ID likhein: '{number} refund bhej diya TID: ABC12345'")
            return _do("POST", f"{base}/refund/",
                       f"{number} ka refund SENT mark hoga, TID: {tid.group(1)}. Ye wapas nahi hoga.",
                       body={"refund_transaction_reference": tid.group(1), "refund_method": "manual"},
                       done=f"{number} ka refund sent mark ho gaya hai.")
        email = _EMAIL.search(text)
        if email and _has(r"\be-?mail\b", head.replace(email.group(0), "")):
            return _do("PATCH", f"{base}/guest-email/",
                       f"{number} ke guest account ki email '{email.group(0)}' hogi aur naye links jayenge.",
                       body={"email": email.group(0)}, done=f"{number} ki email theek ho gayi hai aur naye links bhej diye gaye hain.")
        if _has(r"\blink\b", head) and _has(r"\b(resend|send|dobara|phir|bhej\w*)\b", head):
            return _do("POST", f"{base}/resend-link/", f"{number} ka order link customer ko dobara bheja jayega.",
                       done=f"{number} ka order link customer ko bhej diya gaya hai.")
        return None

    if _has(r"\b(payment|qr|refund|return)\b", head):
        return None
    status = _pick(_ORDER_STATUS, head)
    if not status:
        return None
    body = {"order_numbers": numbers, "status": status}
    if status == "cancelled":
        reason = _REASON.search(text)
        if not reason:
            return _say("Cancel ki wajah likhein: '... cancel karo wajah: ...'")
        body["cancellation_reason"] = reason.group(1).strip()[:500]
    rows = []
    for number in numbers:
        try:
            current = run_tool("get_admin_order_details", {"order_number": number}, user=user).get("data") or {}
        except ToolError:
            current = {}
        rows.append((number, current.get("status") or "-", status))
    table = _change_table(rows).replace("| Detail |", "| Order |", 1)
    return _do("POST", "admin/orders/bulk-status/",
               f"{len(numbers)} orders ka status '{status}' hoga:\n\n{table}", body=body,
               done=f"{len(numbers)} orders ({', '.join(numbers)}) ka status '{status}' ho gaya hai.")


def _bulk(text, head, user):
    found = re.search(r"\breturns?" + _IDS, head, re.I)
    if found:
        status = "approved" if _has(_APPROVE, head) else "rejected" if _has(_REJECT, head) else None
        path, noun = "admin/returns/bulk-status/", "returns"
    else:
        found = re.search(r"\bcomplaints?" + _IDS, head, re.I)
        if not found:
            return None
        status = _pick(_COMPLAINT_STATUS, head)
        path, noun = "admin/complaints/bulk-status/", "complaints"
    if not status:
        return None
    ids = [int(n) for n in re.findall(r"\d+", found.group(1))]
    return _do("POST", path, f"{noun} {', '.join(map(str, ids))} ka status '{status}' hoga.",
               body={"ids": ids, "status": status},
               done=f"{noun.title()} {', '.join(map(str, ids))} ka status '{status}' ho gaya hai.")


def _approve_filtered(text, head, user):
    if not (_has(_APPROVE, head) and _has(r"\bpayments\b", head) and _has(r"\b(sab|all|sare|saare)\b", head)):
        return None
    account = re.search(r"\baccount\s*#?\s*(\d+)\b", text, re.I)
    dates = _DATE.findall(text)
    if not account or len(dates) != 2:
        return _say("Aise likhein: 'account 2 ke sab payments approve karo 2027-01-01 se 2027-01-05'")
    params = {"account": account.group(1), "start_date": min(dates), "end_date": max(dates)}
    data = call("GET", "admin/payments/qr/", user, params=params)
    summary = (data or {}).get("summary") if isinstance(data, dict) else None
    if not summary or not summary.get("approvable_count"):
        return _say("Is account aur tareekh mein approve karne layak koi payment nahi mili.")
    count, total = summary["approvable_count"], summary["approvable_amount"]
    return _do("POST", "admin/payments/qr/approve-filtered/",
               f"Account {params['account']}, {params['start_date']} se {params['end_date']}: {count} payments, "
               f"total Rs {total} APPROVE hongi.\nPehle account statement se total mila lein.",
               body={"expected_count": count, "expected_total": str(total)}, params=params,
               done=f"{count} payments (total Rs {total}) approve ho gayi hain.")


def _payment_account(text, head, user):
    found = re.search(r"\bpayment\s+account\s*#?\s*(\d+)\b", head, re.I)
    if not found:
        return None
    path = f"admin/payments/accounts/{found.group(1)}/"
    if _has(_DELETE, head):
        action = "DELETE"
    elif _has(_PAUSE, head):
        action = "band"
    elif _has(_RESUME, head):
        action = "chalu"
    else:
        return None
    account = call("GET", path, user) or {}
    info = f"{account.get('method_display', '')} {account.get('title', '')} ({account.get('account_number', '')})"
    if action == "DELETE":
        return _do("DELETE", path, f"Payment account DELETE hoga: {info}. Ye wapas nahi aayega.",
                   done=f"Payment account {info} delete ho gaya hai.")
    return _do("PATCH", path, f"Payment account {action} hoga: {info}", body={"is_active": action == "chalu"},
               done=f"Payment account {info} {action} ho gaya hai.")


def _social(text, head, user):
    found = re.search(r"\bpost\s*#?\s*(\d+)\b", head, re.I)
    if found:
        number = found.group(1)
        base = f"social/posts/{number}/"
        if _has(r"\bschedule\b", head):
            when = _WHEN.search(text)
            if not when:
                return _say(f"Waqt likhein: 'post {number} schedule 2027-01-05 18:00'")
            stamp = f"{when.group(1)}T{when.group(2).zfill(5)}:00"
            return _do("PUT", base + "schedule/", f"Post {number} {when.group(1)} {when.group(2)} par schedule hogi.",
                       body={"scheduled_at": stamp}, done=f"Post {number} schedule ho gayi hai.")
        if _has(_APPROVE, head):
            return _do("PUT", base + "approve/", f"Post {number} APPROVE ho kar scheduled ho jayegi.", body={},
                       done=f"Post {number} approve ho gayi hai.")
        if _has(_REJECT, head):
            return _do("PUT", base + "reject/", f"Post {number} REJECT hogi.", body={},
                       done=f"Post {number} reject ho gayi hai.")
        if _has(_DELETE, head):
            return _do("DELETE", base, f"Post {number} DELETE hogi. Ye wapas nahi aayegi.",
                       done=f"Post {number} delete ho gayi hai.")
        return None

    platform = re.search(r"\b(instagram|facebook|both)\b", head, re.I)
    if not (platform and _has(r"\bpost\b", head) and _has(_CREATE, head)):
        return None
    data = _fields(text)
    if not all(data.get(k) for k in ("caption", "hashtags", "image")):
        return _say("Aise likhein: 'instagram post banao | caption: ... | hashtags: #a #b | image: https://...'")
    body = {"platform": platform.group(1).lower(), "caption": data["caption"], "hashtags": data["hashtags"],
            "image_url": data["image"]}
    return _do("POST", "social/posts/create/",
               f"Nayi {body['platform']} post banegi:\n{body['caption']}\n{body['hashtags']}", body=body,
               done="Nayi post ban gayi hai.")


def _campaign(text, head, user):
    if not _has(r"\bcampaign\b|\bsale\s*#?\s*\d+", head):
        return None
    found = re.search(r"\b(?:campaign|sale)\s*#?\s*(\d+)\b", head, re.I)
    if not found:
        if not _has(_CREATE, head):
            return None
        data = _fields(text)
        value = re.search(r"\d+(?:\.\d+)?", data.get("discount", ""))
        if not (data.get("name") and value and data.get("start") and data.get("end")):
            return _say("Aise likhein: 'campaign banao | name: Eid Sale | discount: 10% | start: 2027-01-01 | "
                        "end: 2027-01-05' (ye poore store par lagegi)")
        kind = "percent" if "%" in data["discount"] else "fixed"
        body = {"name": data["name"], "discount_type": kind, "discount_value": value.group(0), "scope": "all",
                "starts_at": data["start"], "ends_at": data["end"]}
        shown = f"{value.group(0)}%" if kind == "percent" else f"Rs {value.group(0)}"
        return _do("POST", "products/sales/",
                   f"POORE STORE par campaign '{data['name']}' banegi: {shown} off, "
                   f"{data['start']} se {data['end']}.", body=body, done=f"Campaign '{data['name']}' ban gayi hai.")

    number = found.group(1)
    base = f"products/sales/{number}/"
    product = re.search(r"\bproduct\s*#?\s*(\d+)\b", head, re.I)
    if product:
        if _has(_DELETE, head):
            return _do("DELETE", f"{base}products/{product.group(1)}/",
                       f"Campaign {number} se product {product.group(1)} nikal jayega.",
                       done=f"Product {product.group(1)} campaign {number} se nikal diya gaya hai.")
        if _has(r"\b(add|daal\w*|dal\w*|shamil)\b", head):
            body = {"product_id": int(product.group(1))}
            value = re.search(r"\bdiscount\s*:?\s*(\d+(?:\.\d+)?)", text, re.I)
            if value:
                body["discount_value"] = value.group(1)
            return _do("POST", base + "products/",
                       f"Campaign {number} mein product {product.group(1)} add hoga"
                       + (f" (discount {value.group(1)})." if value else "."), body=body,
                       done=f"Product {product.group(1)} campaign {number} mein add ho gaya hai.")
        return None
    if _has(_DELETE, head):
        return _do("DELETE", base, f"Campaign {number} DELETE hogi.", done=f"Campaign {number} delete ho gayi hai.")
    if _has(_PAUSE, head):
        return _do("PATCH", base, f"Campaign {number} PAUSE hogi.", body={"is_active": False},
                   done=f"Campaign {number} pause ho gayi hai.")
    if _has(_RESUME, head):
        return _do("PATCH", base, f"Campaign {number} dobara chalu hogi.", body={"is_active": True},
                   done=f"Campaign {number} dobara chalu ho gayi hai.")
    return None


def _onboarding(text, head, user):
    if not _has(r"\bonboarding\b|\bsetup\s+(card|guide)\b", head):
        return None
    path = "stores/me/onboarding/dismiss/"
    if _has(r"\b(hide|dismiss|chupa\w*|band)\b", head):
        return _do("POST", path, "Setup guide card chup jayega.", done="Setup guide card chhupa diya gaya hai.")
    if _has(r"\b(unhide|wapas|restore)\b", head):
        return _do("DELETE", path, "Setup guide card dobara nazar aayega.", done="Setup guide card wapas aa gaya hai.")
    return None


def _whatsapp(text, head, user):
    if not (_has(r"\bwhats\s*app\b", head) and _has(r"\b(send|bhej\w*)\b", head)):
        return None
    phone = re.search(r"(?<!\d)(?:\+?92|0)(3\d{9})(?!\d)", head)
    message = text.split(":", 1)[1].strip() if ":" in text else ""
    if not phone or not message:
        return _say("Aise likhein: 'whatsapp bhejo 03001234567: aap ka order tayyar hai'")
    number = "92" + phone.group(1)
    return _do("POST", "whatsapp/send/", f"+{number} ko ye WhatsApp message jayega:\n{message}",
               body={"phone_number": number, "message": message}, done=f"+{number} ko WhatsApp message bhej diya gaya hai.")


# whatsapp sab se pehle: message ke andar likhe lafz doosre plan ko na jagayein
_PLANS = (_whatsapp, _approve_filtered, _payment_account, _social, _campaign, _onboarding, _bulk, _orders)


def _plan(text, user):
    head = text.split(":", 1)[0]
    if _QUESTION.search(head):
        return None
    for planner in _PLANS:
        planned = planner(text, head, user)
        if planned is not None:
            return planned
    return None


def _failures(data):
    """Bulk endpoints ke jawab mein jo items nahi badle, un ki wajah."""
    if not isinstance(data, dict):
        return ""
    lines = [f"- {f.get('id')}: {f.get('error')}" for f in (data.get("failed") or [])[:10] if isinstance(f, dict)]
    lines += [f"- {i}: nahi mila" for i in (data.get("missing_ids") or [])[:10]]
    return "\nYe nahi huay:\n" + "\n".join(lines) if lines else ""


# ------------------------------------------------------------------ naya payment (QR) account: details + QR image
_ACC_WORD = r"\b(qr|payment|easypaisa|jazz\s*cash|bank)\b.{0,20}\baccounts?\b"
_ACC_NEW = r"\b(add|create|bana\w*|new|naya|nya|nayi)\b"
_ACC_FIELD = re.compile(r"^\s*(method|type|name|number|bank|iban|title)\s*[:=]\s*(.+?)\s*$", re.I)
_ACC_HELP = ("Kaunsa account add karna hai: easypaisa, jazzcash ya bank?\n\n"
             "| Method | Zaroori cheezein |\n|---|---|\n"
             "| easypaisa | name, number, QR image |\n"
             "| jazzcash | name, number, QR image |\n"
             "| bank | name, number, bank, iban, QR image |\n\n"
             "QR image attach karein aur aise likhein: 'method: easypaisa | name: Ali Khan | number: 03001234567'")


def _upload(file_id, user):
    """Chat mein attach ki hui image: (naam, bytes, mime), ya None."""
    from apps.ai.models import ChatUpload
    upload = ChatUpload.objects.filter(id=file_id).first()
    if upload is None or upload.uploaded_by_id not in (None, user.id):
        return None
    with upload.file.open("rb") as stream:
        content = stream.read()
    # Storage ke naam mein extension ghayab / ghalat ho sakti hai (jaise "...2.45.12 PM"),
    # is liye naam image ke asli bytes se banta hai. Upload sirf JPEG / PNG / WEBP leta hai.
    if content.startswith(b"\x89PNG"):
        ext, mime = "png", "image/png"
    elif content.startswith(b"\xff\xd8"):
        ext, mime = "jpg", "image/jpeg"
    elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        ext, mime = "webp", "image/webp"
    else:
        return None
    return f"payment-qr.{ext}", content, mime


def _account_draft(text, user, session_key, file_id, trusted):
    """Jo maloomat kam ho wo poochta hai. (text, None, suggestions) ya None."""
    key = f"multi_agent:direct_draft:{user.id}:{session_key}"
    draft = cache.get(key)
    starting = ((_has(_ACC_WORD, text) or (_has(r"\baccounts?\b", text)
                                           and not _has(r"social|insta|facebook|customer|guest", text)))
                and _has(_ACC_NEW, text) and not _has(r"\b(kaise|how|kyun|why)\b", text))
    fields = {}
    for part in re.split(r"[|\n]", text):
        found = _ACC_FIELD.match(part)
        if found:
            name = found.group(1).lower()
            fields["method" if name == "type" else name] = found.group(2)
    # "method: ... | number: ..." akela bhi naya account shuru karta hai
    starting = starting or (draft is None and "method" in fields and "number" in fields)

    if draft is None and not starting:
        return None
    if draft is not None and _CANCEL.match(text):
        cache.delete(key)
        return "Theek hai, account nahi banaya.", None, []
    if not (starting or fields or file_id or _has(r"\b(easypaisa|jazz\s*cash|bank)\b", text)):   # koi aur baat: adhoora account chhor do
        cache.delete(key)
        return None
    if not trusted:
        return NEEDS_TOKEN, None, []

    draft = {} if starting or draft is None else draft
    draft.update(fields)
    if file_id:
        draft["file_id"] = str(file_id)
    method = re.sub(r"\s", "", draft.get("method", "")).lower()
    if not method:
        found = re.search(r"\b(easypaisa|jazz\s*cash|bank)\b", text, re.I)
        method = re.sub(r"\s", "", found.group(1)).lower() if found else ""
    if method:
        draft["method"] = method
    cache.set(key, draft, 10 * 60)

    needed = ["method", "name", "number"] + (["bank", "iban"] if method == "bank" else [])
    missing = [f for f in needed if not draft.get(f)]
    if method and method not in ("easypaisa", "jazzcash", "bank"):
        missing = ["method (easypaisa, jazzcash ya bank)"]
    if "file_id" not in draft:
        missing.append("QR image (attach karein)")
    if missing:
        if starting and not fields:
            return _ACC_HELP, None, ["cancel"]
        return "Abhi ye baqi hai: " + ", ".join(missing), None, ["cancel"]

    body = {"method": method, "account_holder_name": draft["name"], "account_number": draft["number"]}
    for source, target in (("bank", "bank_name"), ("iban", "iban"), ("title", "title")):
        if draft.get(source):
            body[target] = draft[source]
    action = {"method": "POST", "path": "admin/payments/accounts/", "body": None, "params": None,
              "data": body, "file_id": draft["file_id"], "done": "✅ Naya payment account ban gaya hai."}
    cache.delete(key)
    cache.delete(f"multi_agent:admin:{user.id}:{session_key}")
    cache.set(f"multi_agent:direct:{user.id}:{session_key}", action, PENDING_SECONDS)
    shown = "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in body.items())
    return (f"Naya payment account banega (QR image ke sath):\n{shown}\n"
            "Karne ke liye 'confirm' likhein, warna 'cancel'."), None, SUGGESTIONS


def handle(user_message, user, session_key, trusted=True, file_id=None):
    """(text, None, suggestions) ya None."""
    text = (user_message or "").strip()
    key = f"multi_agent:direct:{user.id}:{session_key}"
    pending = cache.get(key)

    if _CONFIRM.match(text):
        # delete() sirf ek request ko True deta hai: kaam do baar nahi chalta
        if not pending or not cache.delete(key):
            return None
        if not trusted:
            return NEEDS_TOKEN, None, []
        try:
            extra = {}
            if pending.get("file_id"):
                image = _upload(pending["file_id"], user)
                if image is None:
                    return "QR image nahi mili, dobara attach karein.", None, []
                extra = {"files": {"qr_image": image}, "data": pending["data"]}
            data = call(pending["method"], pending["path"], user, params=pending["params"], body=pending["body"],
                        **extra)
        except Exception as exc:
            logger.warning("[multi_agent] direct action %s fail: %s", pending["path"], exc)
            return f"❌ Ye kaam nahi hua: {public_error(exc)}", None, []
        logger.warning("[multi_agent] direct action: %s %s by user %s", pending["method"], pending["path"], user.id)
        failed = _failures(data)
        done = f"⚠️ {data.get('message')}" if failed and isinstance(data, dict) else pending["done"]
        return f"{done}{failed}", None, []
    if pending:
        cache.delete(key)
        if _CANCEL.match(text):
            return "❌ Theek hai, ye kaam cancel kar diya gaya hai. Koi badlav nahi hua.", None, []

    drafted = _account_draft(text, user, session_key, file_id, trusted)
    if drafted is not None:
        return drafted

    try:
        planned = _plan(text, user)
    except Exception as exc:
        logger.warning("[multi_agent] direct preview fail: %s", exc)
        return f"Data nahi mil saka: {public_error(exc)}", None, []
    if planned is None:
        return None
    if not trusted:
        return NEEDS_TOKEN, None, []
    action, message = planned
    if action is None:
        return message, None, []
    # admin_actions ka purana pending hata do, warna baad ka "confirm" usay chala sakta hai
    cache.delete(f"multi_agent:admin:{user.id}:{session_key}")
    cache.set(key, action, PENDING_SECONDS)
    return f"{message}\nKarne ke liye 'confirm' likhein, warna 'cancel'.", None, SUGGESTIONS