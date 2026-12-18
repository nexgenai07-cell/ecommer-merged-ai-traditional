# PATH: apps/orders/address_sync.py
#
# NEW (Bug 12): an order keeps its own copy (snapshot) of the delivery
# address, so editing the address afterwards used to change nothing on the
# order. Rule now:
#   * orders that have NOT shipped yet (order_placed, pending_payment,
#     on_hold, confirmed) and were placed with the address being edited
#     follow the edit, so the order detail page shows the new address and
#     the admin ships to the right place;
#   * shipped / out_for_delivery / delivered / cancelled / returned orders
#     keep the address they were sent to (it is a record of what happened).

import logging

from .models import Order

logger = logging.getLogger(__name__)

# Statuses in which the parcel has not left the store yet.
EDITABLE_ADDRESS_STATUSES = ("order_placed", "pending_payment", "on_hold", "confirmed")


def sync_open_orders_address(
    customer,
    old_address,
    old_city,
    new_address,
    new_city,
    new_postal_code=None,
    old_phone=None,
    new_phone=None,
):
    """Copies the edited address onto this customer's not-yet-shipped orders
    that were placed with the OLD address. Returns the number of orders
    updated. Never raises (an address edit must not fail because of this)."""
    if not (old_address or "").strip():
        return 0

    try:
        orders = Order.objects.filter(
            customer=customer,
            status__in=EDITABLE_ADDRESS_STATUSES,
            shipping_address=old_address,
            city=old_city or "",
        )
        updated = 0
        for order in orders:
            fields = ["shipping_address", "city", "updated_at"]
            order.shipping_address = new_address
            order.city = new_city or ""
            if new_postal_code is not None:
                order.postal_code = new_postal_code or ""
                fields.append("postal_code")
            if new_phone and old_phone and order.contact_phone == old_phone:
                order.contact_phone = new_phone
                fields.append("contact_phone")
            # .save() (not .update()) so the live order_update push fires.
            order.save(update_fields=fields)
            updated += 1
        return updated
    except Exception:
        logger.exception("could not sync edited address to open orders")
        return 0
