# PATH: apps/ai/multi_agent/checkout.py
"""
"Checkout / order karna hai": chat order KHUD NAHI banati. Login customer ko cart ka khulasa
(MCP tool get_cart) aur checkout page ka link; guest ko cart icon aur link.
Address aur payment customer website ki screen par hi deta hai.
Link: settings.FRONTEND_URL + /checkout
"""
import logging
import re

from django.conf import settings

from . import base
from .tool_runner import run_tool

logger = logging.getLogger("ai.multi_agent")

_CHECKOUT = re.compile(
    r"check[\s-]*out|\bplace\s+(my\s+|the\s+|an?\s+)?order\b|\bbuy\s+now\b|"
    r"\border\s+(karna|karni|kar\s*do|kardo|krna|krdo|kr\s*do|karo|place|book|dena|de\s*do)\b", re.I)
# mojooda order ke kaam: order_actions / my_account / purana agent
_OTHER_JOB = re.compile(r"cancel|return|refund|track|status|kahan|kidhar|history|complain|shikayat|"
                        r"\bORD-|last|pichl|dikha|show", re.I)


def checkout_url():
    return str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/") + "/checkout"


def try_checkout(user_message, user=None, image=None, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    try:
        text = user_message or ""
        if not base.enabled() or image or not _CHECKOUT.search(text) or _OTHER_JOB.search(text):
            return None

        from apps.ai.language_preference import get_language_preference
        english = get_language_preference(session_key) == "english"

        def say(en, urdu):
            return en if english else urdu

        link = f"[{say('Open checkout', 'Checkout page kholein')}]({checkout_url()})"

        if user is None or not user.is_authenticated:
            return (say(f"Check your cart (icon at the top), then open checkout to enter your address and payment: {link}",
                        f"Upar cart icon se apne items dekh lein, phir checkout par address aur payment dein: {link}"),
                    [], [])

        cart = run_tool("get_cart", {}, user=user).get("data") or {}
        items = cart.get("items") or []
        if not items:
            return say("Your cart is empty. Add a product first.",
                       "Aap ki cart khali hai. Pehle koi product add karein."), [], []

        lines = []
        for item in items:
            name = (item.get("product") or {}).get("name", "")
            variant = (item.get("variant") or {}).get("label")
            if variant:
                name += f" ({variant})"
            line = f"- {name} x {item.get('quantity')}: Rs {item.get('total_price')}"
            if item.get("is_available") is False:
                line += say(" (not available)", " (available nahi)")
            lines.append(line)

        totals = [f"Subtotal: Rs {cart.get('subtotal')}"]
        if float(cart.get("discount_amount") or 0) > 0:
            totals.append(say("Discount", "Discount") + f": Rs {cart.get('discount_amount')}")
            totals.append(say("After discount", "Discount ke baad") + f": Rs {cart.get('total')}")
        head = say("Your cart:", "Aap ki cart:")
        foot = say(f"Shipping is added at checkout. Enter address and payment there: {link}",
                   f"Shipping checkout par lagegi. Address aur payment wahan dein: {link}")
        logger.warning("[multi_agent] checkout: %s items", len(items))
        return "\n".join([head, *lines, "", *totals, "", foot]), [], []
    except Exception:
        logger.exception("[multi_agent] checkout fail, purana agent chalega")
        return None
