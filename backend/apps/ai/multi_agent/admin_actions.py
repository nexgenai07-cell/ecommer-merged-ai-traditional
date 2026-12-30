# PATH: apps/ai/multi_agent/admin_actions.py
"""
Step 4b: ADMIN ke badlav jo purane admin agent me nahi:
QR payment approve / reject, return approve / reject, complaint reply / status.

Yahan koi model nahi: order number aur complaint number seedha message se aate hain.
Pehle preview, "confirm" par kaam. admin_reader.try_admin() isay sirf VERIFIED admin ke
liye bulata hai. Audit log aap ki API ke admin views khud likhte hain.
"""
import logging
import re

from django.core.cache import cache

from .privacy import public_error
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

PENDING_SECONDS = 5 * 60
SUGGESTIONS = ["confirm", "cancel"]
# token ke baghair sirf wohi badlav jo purana admin agent karta tha
BASIC_TOOLS = ("create_product", "partial_update_product", "delete_product", "adjust_product_stock",
               "create_category", "partial_update_category", "delete_category", "admin_update_order_status")
NEEDS_TOKEN = ("Is kaam ke liye login token zaroori hai jo abhi chat ke saath nahi aa raha. "
               "Filhal ye admin panel se karein.")

_CONFIRM = re.compile(r"^\s*/?(haan\s+|yes\s+)?confirm(\s+(karo|kar\s*do|krdo|kro))?\s*[.!]*\s*$", re.I)
_CANCEL = re.compile(r"^\s*(/?cancel(\s+(karo|kar\s*do))?|nahi|no|rehne\s*do)\s*[.!]*\s*$", re.I)
_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+\b", re.I)
_APPROVE = re.compile(r"\b(approve\w*|manzoor)\b", re.I)
_REJECT = re.compile(r"\breject\w*\b", re.I)
_NOT_A_COMMAND = re.compile(r"\?|\b(mat|not|don'?t|kaise|how|kyun|why|kya|dikha\w*|show|list)\b", re.I)
_REASON = re.compile(r"(?:\b(?:wajah|reason|because|kyunke)\b\s*:?|:)\s*(.+)$", re.I | re.S)
_COMPLAINT = re.compile(r"\bcomplaint\s*(?:#|no\.?|number)?\s*(\d+)\b", re.I)
_REPLY = re.compile(r"\b(?:reply|jawab|respond)\b[^:]*:\s*(.+)$", re.I | re.S)
_STATUS = (("in_progress", r"in[\s_-]*progress"), ("resolved", r"\bresolved?\b"),
           ("closed", r"\bclosed?\b"), ("open", r"\bre-?open\b"))


def _data(name, args, user):
    return run_tool(name, args, user=user).get("data")


def _rows(data):
    return data.get("results", []) if isinstance(data, dict) else (data or [])


def _action(tool, args, preview, done):
    return {"tool": tool, "args": args, "done": f"✅ {done}"}, preview


def _change_table(rows):
    """[(detail, pehle, ab)] -> markdown table."""
    lines = ["| Detail | Pehle | Ab hoga |", "|---|---|---|"]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _plan(text, user):
    """(pending, preview), ya (None, wajah), ya None agar ye command hi nahi."""
    complaint = _COMPLAINT.search(text)
    if complaint:
        number = int(complaint.group(1))
        reply = _REPLY.search(text)
        if reply:
            message = reply.group(1).strip()[:1000]
            return _action("admin_respond_to_complaint", {"complaint_id": number, "response": message},
                           f"Complaint {number} par ye jawab jayega aur wo RESOLVED ho jayegi:\n{message}",
                           f"Complaint {number} par jawab bhej diya gaya hai aur wo resolve ho gayi hai.")
        if _NOT_A_COMMAND.search(text):
            return None
        for status, pattern in _STATUS:
            if re.search(pattern, text, re.I):
                return _action("admin_update_complaint_status", {"complaint_id": number, "status": status},
                               f"Complaint {number} ka status '{status}' hoga.",
                               f"Complaint {number} ka status '{status}' ho gaya hai.")
        return None

    head = text.split(":", 1)[0]
    approve, reject = bool(_APPROVE.search(head)), bool(_REJECT.search(head))
    is_payment = re.search(r"\b(payment|qr)\b", head, re.I)
    is_return = re.search(r"\breturn\b", head, re.I)
    if not (approve or reject) or not (is_payment or is_return) or _NOT_A_COMMAND.search(head):
        return None
    if approve and reject:
        return None, "Approve ya reject, aik likhein."
    numbers = {n.upper() for n in _ORDER_NO.findall(text)}
    if len(numbers) != 1:
        return None, "Aik order number likhein, jaise 'ORD-2026-00001 payment approve karo'."
    order_number = numbers.pop()

    if is_return:
        rows = [r for r in _rows(_data("list_returns", {"params": {"page_size": 100}}, user))
                if r.get("order_number") == order_number and r.get("status") == "pending"]
        if len(rows) != 1:
            return None, f"{order_number} ki koi pending return request nahi mili."
        item, status = rows[0], "approved" if approve else "rejected"
        table = _change_table([("Order", order_number, order_number),
                               ("Customer", item.get("customer_name"), item.get("customer_name")),
                               ("Wajah", item.get("reason"), item.get("reason")),
                               ("Return status", "Pending", status.title())])
        return _action("admin_update_return_status", {"return_id": item["id"], "status": status},
                       f"{order_number} ki return {status.upper()} hogi:\n\n{table}\n\nYe faisla badla nahi ja sakta.",
                       f"{order_number} ki return {status} ho gayi hai.")

    queue = _rows(_data("admin_list_pending_qr_payments", {"page_size": 100}, user))
    payment = next((r for r in queue if r.get("order_number") == order_number), None)
    if not payment:
        return None, f"{order_number} review wali pending payments mein nahi hai."
    amount = f"Rs {payment.get('amount')}"
    tid = payment.get("transaction_id") or "nahi di"
    reason = _REASON.search(text)
    if not approve and not reason:
        return None, f"Reject ki wajah likhein: '{order_number} payment reject karo wajah: ...'"
    after = "Approved" if approve else "Rejected"
    info = _change_table([("Order", order_number, order_number), ("Amount", amount, amount),
                          ("Transaction ID", tid, tid), ("Payment status", "Review pending", after)])
    warning = payment.get("duplicate_warning")
    if warning:
        if warning is True:
            warning = "ye payment proof / transaction ID pehle bhi istemal hua ho sakta hai, dhyan se check karein."
        info += f"\n\n⚠️ WARNING: {warning}"
    if payment.get("screenshot_url"):
        info += f"\n\nScreenshot: {payment['screenshot_url']}"
    if approve:
        return _action("admin_approve_qr_payment", {"order_number": order_number},
                       f"Payment APPROVE hogi:\n\n{info}\n\nPehle screenshot aur bank statement check kar lein.",
                       f"{order_number} ki payment ({amount}) kamyabi se approve ho gayi hai.")
    reason = reason.group(1).strip()[:500]
    return _action("admin_reject_qr_payment", {"order_number": order_number, "reason": reason},
                   f"Payment REJECT hogi:\n\n{info}\n\nWajah (customer ko dikhegi): {reason}\n"
                   "Teesri rejection par order hamesha ke liye cancel ho jata hai.",
                   f"{order_number} ki payment ({amount}) reject ho gayi hai.")


def handle(user_message, user, session_key, trusted=True):
    """(text, None, suggestions) ya None."""
    text = (user_message or "").strip()
    key = f"multi_agent:admin:{user.id}:{session_key}"
    pending = cache.get(key)

    if _CONFIRM.match(text):
        # delete() sirf ek request ko True deta hai: kaam do baar nahi chalta
        if not pending or not cache.delete(key):
            return None
        if not trusted and pending["tool"] not in BASIC_TOOLS:
            return NEEDS_TOKEN, None, []
        try:
            data = _data(pending["tool"], pending["args"], user)
        except ToolError as exc:
            logger.warning("[multi_agent] admin %s fail: %s", pending["tool"], exc)
            return f"❌ Ye kaam nahi hua: {public_error(exc)}", None, []
        logger.warning("[multi_agent] admin confirm: %s by user %s", pending["tool"], user.id)
        done = pending.get("done") or "✅ Aap ka kaam mukammal ho gaya hai."
        if isinstance(data, dict) and data.get("permanently_cancelled"):
            done += " Ye teesri rejection thi, order cancel ho gaya."
        return done, None, []
    if pending:
        cache.delete(key)
        if _CANCEL.match(text):
            return "❌ Theek hai, ye kaam cancel kar diya gaya hai. Koi badlav nahi hua.", None, []

    try:
        planned = _plan(text, user)
    except ToolError as exc:
        logger.warning("[multi_agent] admin preview fail: %s", exc)
        return f"Data nahi mil saka: {public_error(exc)}", None, []
    if planned is None:
        return None
    if not trusted:
        return NEEDS_TOKEN, None, []
    action, message = planned
    if action is None:
        return message, None, []
    cache.set(key, action, PENDING_SECONDS)
    logger.warning("[multi_agent] admin preview: %s", action["tool"])
    return f"{message}\nKarne ke liye 'confirm' likhein, warna 'cancel'.", None, SUGGESTIONS