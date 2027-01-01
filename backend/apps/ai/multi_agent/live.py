# PATH: apps/ai/multi_agent/live.py
"""
Is turn me chat ne cart / wishlist badli? chat_turns.py jawab ke baad frontend ko
{"type": "data_changed", "resources": ["cart"]} bhejta hai taake page refresh na karna pare.
"""
from contextvars import ContextVar

_changed = ContextVar("chat_changed", default=None)

_TOOLS = {"add_to_cart": "cart", "update_cart_item": "cart", "remove_cart_item": "cart", "clear_cart": "cart",
          "apply_coupon": "cart", "remove_coupon": "cart", "add_to_wishlist": "wishlist",
          "remove_from_wishlist": "wishlist", "bulk_remove_from_wishlist": "wishlist", "clear_wishlist": "wishlist"}


def start():
    """Turn ke shuru me bulayein; jo set milta hai us me badli hui cheezein aati jati hain."""
    changed = set()
    _changed.set(changed)
    return changed


def mark(resource):
    changed = _changed.get()
    if changed is not None:
        changed.add(resource)


def mark_tool(name):
    if name in _TOOLS:
        mark(_TOOLS[name])