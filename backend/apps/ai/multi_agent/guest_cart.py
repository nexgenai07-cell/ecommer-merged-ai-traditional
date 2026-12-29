# PATH: apps/ai/multi_agent/guest_cart.py
"""
GUEST ki cart. Website guest cart ko apni ID (X-Cart-Session) se pehchanti hai jo chat ko nahi
milti, is liye chat khud cart nahi badalti: product ka card dikhati hai, jis ke "Add to Cart"
button se item sahi cart me jata hai. Login customer ka kaam cart_actions.py karta hai.
"""
import logging
import re

from .stock import in_stock
from . import base
from .tool_runner import run_tool

logger = logging.getLogger("ai.multi_agent")

_CART = re.compile(r"\bcart\b", re.I)
_ADD = re.compile(r"\b(add|daal\w*|dal\s*(do|dein|den)|buy|khareed\w*)\b", re.I)
_OTHER_JOB = re.compile(r"check\s*out|\border\b|wishlist|coupon", re.I)
_FILLER = {"cart", "mein", "me", "main", "add", "karo", "kar", "kr", "do", "dein", "den", "daal", "daalo", "dal",
           "to", "my", "meri", "mera", "the", "a", "in", "ko", "please", "plz", "isko", "ise", "usko", "use",
           "ye", "yeh", "wo", "woh", "this", "that", "it", "buy", "kharidna", "khareedna", "hai", "h", "se",
           "wala", "wali", "mujhe", "mje", "i", "want", "chahiye", "1", "2", "3"}


def _previous(chat_history):
    """Pichle AI jawab me sirf aik product tha to us ka naam."""
    for message in reversed(chat_history or []):
        if message.type == "ai":
            names = re.findall(r"^\s*[-*•]\s*\**(.+?)\**\s*:\s*Rs", str(message.content), re.M)
            return names[0] if len(names) == 1 else ""
    return ""


def _card(product):
    category = product.get("category")
    image = product.get("primary_image")
    if isinstance(image, dict):
        image = image.get("image_url") or image.get("image")
    return {
        "in_stock": in_stock(product), "product_id": product.get("id"),
        "category_id": category.get("id") if isinstance(category, dict) else category,
        "name": product.get("name"),
        "price": product.get("final_price") or product.get("price"),
        "image": image,
    }


def try_guest_cart(user_message, chat_history=None, user=None, image=None, session_key=""):
    """(text, products_metadata, suggestions) ya None."""
    try:
        text = user_message or ""
        if (not base.enabled() or image or (user is not None and user.is_authenticated)
                or not _CART.search(text) or _OTHER_JOB.search(text)):
            return None

        from apps.ai.language_preference import get_language_preference
        english = get_language_preference(session_key) == "english"

        def say(en, urdu):
            return en if english else urdu

        if not _ADD.search(text):
            return (say("To see or change your cart, tap the cart icon at the top. After you log in I can do it here too.",
                        "Cart dekhne ya badalne ke liye upar cart icon dabayein. Login karne ke baad main yahan bhi kar sakta hoon."),
                    [], [])

        query = " ".join(w for w in re.findall(r"[\w'-]+", text) if w.lower() not in _FILLER) or _previous(chat_history)
        if not query:
            return say("Which product? Write its name.", "Kaunsa product? Us ka naam likhein."), [], []

        data = run_tool("search_products", {"query": query}).get("data")
        rows = data.get("results", []) if isinstance(data, dict) else (data or [])
        if not rows and query.endswith("s"):
            data = run_tool("search_products", {"query": query[:-1]}).get("data")
            rows = data.get("results", []) if isinstance(data, dict) else (data or [])
        if not rows:
            return say(f"I could not find '{query}'.", f"'{query}' nahi mila."), [], []

        cards = [_card(p) for p in rows[:4]]
        if all(c["in_stock"] is False for c in cards):
            names = ", ".join(str(c["name"]) for c in cards)
            return (say(f"{names} is out of stock right now.", f"{names} abhi out of stock hai."), cards, [])
        lines = "\n".join(f"- {c['name']}: Rs {c['price']}" for c in cards)
        logger.warning("[multi_agent] guest cart: %s cards", len(cards))
        return (say(f"Tap 'Add to Cart' on the card below. Choose size or colour if asked.\n{lines}",
                    f"Neeche card par 'Add to Cart' dabayein. Size ya color poocha jaye to chun lein.\n{lines}"),
                cards, [])
    except Exception:
        logger.exception("[multi_agent] guest cart fail, aage wale agent ko")
        return None
