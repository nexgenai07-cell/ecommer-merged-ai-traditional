# PATH: apps/orders/phone_utils.py
#
# Pakistani mobile numbers for checkout and saved addresses. Every accepted
# number is stored in ONE format: 03XXXXXXXXX (exactly 11 digits).
#
#   +92 300 1234567, 00923001234567, 923001234567, 0300-1234567
#       -> 03001234567

import re

PHONE_ERROR = "Enter a valid Pakistani mobile number, e.g. 03001234567 or +923001234567."


def to_local_phone(value):
    """Strips spaces / dashes and turns a +92 prefix into 0. Does not validate."""
    cleaned = re.sub(r"[\s\-().]", "", value or "")
    for prefix in ("+92", "0092"):
        if cleaned.startswith(prefix):
            return "0" + cleaned[len(prefix):]
    # 92 without "+" only when the length can't be anything else.
    if cleaned.startswith("923") and len(cleaned) == 12:
        return "0" + cleaned[2:]
    return cleaned


def is_valid_local_phone(value):
    return re.fullmatch(r"03[0-9]{9}", value or "") is not None
