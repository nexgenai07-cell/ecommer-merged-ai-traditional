# PATH: apps/ai/multi_agent/multi.py
"""
Aik message mein kai alag cheezein ("cancelled orders aur low stock dikhao"): har hissa alag chalta hai,
jawab aik saath. Aik hi cheez ke kai filters ("shipped aur delivered orders") yahan nahi torte.
"""
import re

MAX_PARTS = 5
_SPLIT = re.compile(r"(\s*,\s*(?:(?:aur|or|and)\s+)?|\s+(?:aur|or|and|phir|then)\s+|\s*;\s*|\n+|(?<=dikhao b)\s+|(?<=dikhao)\s+(?!b\b))", re.I)
_TOPIC = re.compile(
    r"\b(orders?|produc\w*|categor\w*|discounts?|coupons?|reviews?|complaints?|returns?|customers?|low\s+stock|"
    r"sales?\s+report|revenue|profit|pending\s+(qr\s+)?payments?|cart|wishlist|deals?|trending|best[\s-]*sell\w*|inventory|stock|payments?|variants?|accounts?)\b", re.I)
_WRITE = re.compile(
    r"\b(approve|reject|cancel|ship|deliver|delete|remove|hata\w*|update|change|badal\w*|add|create|banao|bana\s*do|"
    r"set|pause|resume|activate|deactivate|mark|resolve|close|bhej\w*|send|lagao|lagado|karo|krdo|kardo|"
    r"(kar|kr)\s+(do|dein))\b", re.I)
_SHOW = re.compile(r"\b(dikha\w*|show|list|batao|btao|do|dein|chahiye|details?)\b", re.I)
_DEPENDS = re.compile(r"\b(us|un|is|in)(ka|ki|ke|\s+k[aie])\b|\b(uska|uski|uske)\b", re.I)


def split(text):
    """[(hissa, likhne_wala)] jab do ya zyada alag cheezein hon, warna None."""
    text = (text or "").strip()
    # ':' ke baad wajah / message hota hai; "us ke" wale hisse akele samajh nahi aate
    if ":" in text or _DEPENDS.search(text):
        return None
    pieces = _SPLIT.split(text)
    parts, carry = [], ""
    for index in range(0, len(pieces), 2):
        carry += pieces[index]
        write = bool(_WRITE.search(carry))
        if write or _TOPIC.search(carry):
            if write and parts and parts[-1][1]:
                parts[-1] = (f"{parts[-1][0]}; {carry.strip()}", True)
            else:
                parts.append((carry.strip(), write))
            carry = ""
        elif index + 1 < len(pieces):
            carry += pieces[index + 1]
    if carry.strip() and parts:
        last, write = parts[-1]
        parts[-1] = (f"{last} {carry.strip()}", write)
    if not 2 <= len(parts) <= MAX_PARTS:
        return None
    # "... dikhao" sirf aakhir mein likha ho to sab par lagta hai; likhne wala kaam aakhir mein
    parts = [(p if w or _SHOW.search(p) else f"{p} dikhao", w) for p, w in parts]
    return sorted(parts, key=lambda item: item[1])
