# PATH: apps/ai/multi_agent/order_actions.py
"""
Step 3b (doosra hissa): LOGIN customer ka order cancel, return aur complaint.

cart_actions.handle() hi preview rakhta hai aur "confirm" par execute() bulata hai.
Order number sirf customer ke message se (ya "last order" par us ki apni list se) aata hai.
Wajah / complaint ke lafz customer ke apne hone chahiyein.
"""
import json
import logging
import re

from . import base
from .ai_client import client
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

TOOLS = ("cancel_my_order", "create_order_return", "create_complaint")

_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+\b", re.I)
_LAST = re.compile(r"\b(last|latest|akhri|aakhri|pichl[aei])\b", re.I)
# sawal ya maloomat: badlav nahi
_QUESTION = re.compile(r"\b(kaise|kese|how|what|kya|can\s+i|polic\w*|status|dikha\w*|show|list)\b|\?", re.I)
_CANCEL = re.compile(r"\bcancel", re.I)
_ORDER = re.compile(r"\border\b|\bORD-", re.I)
_RETURN = re.compile(r"\breturn\w*\b.*\b(kar\w*|krn\w*|krw\w*|chahiye|want)|\b(want\s+to|please)\s+return|^\s*return\b", re.I)
_COMPLAINT = re.compile(
    r"(complain\w*|shikayat).*\b(kar\w*|krn\w*|darj|likh\w*|file|submit)|\b(file|register|make|raise|submit)\b.*complain", re.I)

TYPES = ("order", "payment", "product", "delivery", "other")

PARSE_PROMPT = (
    "The customer wants to return an order or file a complaint. Reply with ONLY one JSON object: "
    '{"reason": "<the problem or reason, copied word for word from the message, or empty if none given>", '
    '"type": "order" | "payment" | "product" | "delivery" | "other"}. Never invent or translate the reason.'
)


def intent(text):
    """'cancel' | 'return' | 'complaint' | None (sirf lafz dekh kar)."""
    if _QUESTION.search(text):
        return None
    if _COMPLAINT.search(text):
        return "complaint"
    if _RETURN.search(text):
        return "return"
    if _CANCEL.search(text) and _ORDER.search(text):
        return "cancel"
    return None


def _data(name, args, user):
    return run_tool(name, args, user=user).get("data")


def _parse(message):
    messages = [{"role": "system", "content": PARSE_PROMPT}, {"role": "user", "content": message}]
    for model in base.DEFAULT_MODELS:
        try:
            completion = client.with_options(timeout=10).chat.completions.create(
                model=model, messages=messages, temperature=0, max_tokens=800)
            raw = completion.choices[0].message.content or ""
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        except Exception as exc:
            logger.warning("[multi_agent] order parse %s fail: %s", model, exc)
            continue
        if isinstance(data, dict):
            return data
    return None


def _own_words(reason, message):
    words = lambda t: re.findall(r"\w+", t.lower())
    said = set(words(message))
    return bool(words(reason)) and all(w in said for w in words(reason))


def _order_number(text, user):
    found = _ORDER_NO.search(text)
    if found:
        return found.group(0).upper()
    if _LAST.search(text):
        data = _data("list_my_orders", {}, user) or {}
        rows = data.get("results", []) if isinstance(data, dict) else data
        if rows:
            return rows[0].get("order_number")
    return None


def plan(kind, text, user, say):
    """(pending dict, preview) ya (None, sawal/wajah) ya (None, None) = purana raasta."""
    number = _order_number(text, user)
    if not number and kind != "complaint":
        verb = "return" if kind == "return" else "cancel"
        because = " because <reason>" if kind == "return" else ""
        return None, say(f"Which order? Write it like '{verb} order ORD-2026-00001{because}'.",
                         f"Kaunsa order? Aise likhein: 'order ORD-2026-00001 {verb} karo{because}'.")

    order = None
    if number:
        try:
            order = _data("get_my_order", {"order_number": number}, user)
        except ToolError:
            return None, say(f"I could not find {number} in your orders.", f"{number} aap ke orders mein nahi mila.")

    if kind == "cancel":
        if not order.get("can_cancel"):
            return None, say(f"{number} can not be cancelled now (status: {order.get('status')}).",
                             f"{number} ab cancel nahi ho sakta (status: {order.get('status')}).")
        preview = say(
            f"Order {number} (Rs {order.get('total_amount')}, status {order.get('status')}) will be cancelled. "
            "If it was paid, a refund is started.",
            f"Order {number} (Rs {order.get('total_amount')}, status {order.get('status')}) CANCEL hoga. "
            "Payment ho chuki hai to refund process shuru hoga.")
        return {"tool": "cancel_my_order", "args": {"order_number": number}, "label": number}, preview

    if kind == "return" and not order.get("can_return"):
        return None, say(f"{number} is not eligible for return (only delivered orders, within 7 days, once).",
                         f"{number} return nahi ho sakta (sirf delivered order, 7 din ke andar, aik hi baar).")

    parsed = _parse(text)
    if parsed is None:
        return None, None
    reason = str(parsed.get("reason") or "").strip()[:500]
    if not _own_words(reason, text):
        example = (f"'return {number} because <reason>'" if kind == "return"
                   else "'complaint karni hai: <masla>'")
        return None, say(f"Please write it again with the reason in the same message: {example}",
                         f"Wajah bhi isi message mein likh kar dobara bhejein: {example}")

    if kind == "return":
        preview = say(f"Return request for the WHOLE order {number}. Reason: {reason}",
                      f"Order {number} ki POORE order ki return request jayegi. Wajah: {reason}")
        return {"tool": "create_order_return", "args": {"order_number": number, "reason": reason},
                "label": number}, preview

    data = {"message": reason, "type": parsed.get("type") if parsed.get("type") in TYPES else "other"}
    if number:
        data["order"] = number
    about = f" (order {number})" if number else ""
    preview = say(f"Complaint{about}, type {data['type']}: {reason}",
                  f"Complaint darj hogi{about}, type {data['type']}: {reason}")
    return {"tool": "create_complaint", "args": {"data": data}, "label": number or ""}, preview


def execute(pending, user, say):
    try:
        run_tool(pending["tool"], pending["args"], user=user)
    except ToolError as exc:
        logger.warning("[multi_agent] %s fail: %s", pending["tool"], exc)
        return say("That could not be done. The order may have changed; please check it in My Orders.",
                   "Ye kaam nahi ho saka. Shayad order ki haalat badal gayi hai; My Orders mein check karein.")
    label = pending["label"]
    if pending["tool"] == "cancel_my_order":
        return say(f"Done. Order {label} is cancelled.", f"Ho gaya. Order {label} cancel ho gaya.")
    if pending["tool"] == "create_order_return":
        return say(f"Done. Return request for {label} is submitted and waiting for approval.",
                   f"Ho gaya. {label} ki return request bhej di gayi hai, approval ka intezar hai.")
    return say("Done. Your complaint is submitted.", "Ho gaya. Aap ki complaint darj ho gayi hai.")
