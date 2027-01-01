# PATH: apps/orders/customer_serializers.py

from decimal import Decimal

from rest_framework import serializers
from .models import Customer, Order
from .net_revenue import net_spent, sold_count
from .customer_contact import resolve_customer_name, resolve_customer_phone


# Converts customer information into API responses for the admin panel.
class CustomerAdminSerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(
        source="user.email",
        read_only=True,
    )
    total_orders = serializers.SerializerMethodField()
    total_spent = serializers.SerializerMethodField()

    # NEW (Sep 2026 — Admin Customers page missing phone bug): phone used
    # to read straight off Customer.phone — a one-time snapshot copied
    # from User.phone the moment the Customer row was first created
    # (either by the new-user signal at registration, or
    # get_or_create_customer() on the customer's first order — see
    # apps/users/signals.py). If the account's phone was empty at that
    # exact moment (e.g. Google sign-up, which never collects a phone,
    # or the phone was only added afterward via profile edit), this
    # column stayed permanently blank even once the account's real phone
    # was set — nothing re-syncs Customer.phone after creation.
    # obj.user.phone is the live, always-current value for any customer
    # who has an account, so it's preferred here; obj.phone remains the
    # fallback for a guest-checkout customer (user=None — see
    # Customer.user's null=True/blank=True comment in models.py).
    phone = serializers.SerializerMethodField()

    # NEW (Oct 2026): name also follows the account (User.name) first, same
    # shared rule as the CSV export - see customer_contact.py.
    name = serializers.SerializerMethodField()

    class Meta:
        model = Customer
        fields = [
            "id",
            "user",
            "user_email",
            "name",
            "phone",
            "email",
            "address",
            "total_orders",
            "total_spent",
            "created_at",
        ]

    # NEW (Sep 2026 — Admin Customers page missing phone bug)
    # UPDATED (Oct 2026): uses the shared resolver so the Customers CSV
    # export shows exactly the same phone as this list.
    def get_phone(self, obj):
        return resolve_customer_phone(obj)

    def get_name(self, obj):
        return resolve_customer_name(obj)

    # Returns total number of orders that actually count as "placed" —
    # i.e. the customer has paid for them.
    #
    # FIX (Sep 2026 — Total Spent / Revenue consistency): previously
    # excluded only "cancelled" + "pending_payment", which still counted
    # "on_hold" orders (payment under review, not confirmed yet) as
    # placed. Now uses Order.REVENUE_STATUSES (confirmed / shipped /
    # out_for_delivery / delivered) as an explicit include-list instead,
    # so this can never silently start counting a new not-yet-paid
    # status again if one gets added later.
    # UPDATED (Bug fix, Sep 2026 — returned/refunded orders still counted
    # as revenue): status__in=REVENUE_STATUSES alone isn't enough anymore
    # — an order that was delivered and then RETURNED stays
    # status="delivered" forever (there is no separate "returned" Order
    # status), but its payment is flipped to "refunded" the moment the
    # return is approved (see AdminReturnStatusUpdateView). Excluding
    # payment__status="refunded" here removes that money the same way a
    # cancelled+refunded order was already excluded via status alone.
    # UPDATED (Dec 2026 - partial return fix): a PARTIAL return no longer
    # removes the whole order — see apps/orders/net_revenue.py.
    def get_total_orders(self, obj):
        return sold_count(obj.orders.all())

    # Returns total amount actually spent — only orders in
    # Order.REVENUE_STATUSES count (confirmed / shipped /
    # out_for_delivery / delivered). Cancelled orders are excluded, which
    # also correctly excludes refunds: a refund always sets
    # order.status = "cancelled" (there's no separate "refunded" order
    # status — see AdminOrderStatusUpdateView), so a refunded order's
    # amount is automatically removed from total_spent the moment the
    # refund happens.
    #
    # FIX (Cross-check, Sep 2026 — PDF Part 4): sum()'s default start
    # value is Python int 0, so when a customer has no qualifying orders
    # this returned plain int 0 (JSON number) instead of the
    # spec-required string "0.00" — meaning the field's JSON type
    # depended on whether the customer had orders. Decimal("0.00") as an
    # explicit start value makes this always return a Decimal (=> always
    # a JSON string).
    # UPDATED (Bug fix, Sep 2026): see get_total_orders above — a
    # returned order's refunded payment must not count as spent either.
    # UPDATED (Dec 2026 - partial return fix): full return -> order is left
    # out (as before); partial return -> only the refunded amount
    # (Return.refund_amount) is taken off, the rest still counts as spent.
    def get_total_spent(self, obj):
        return net_spent(obj.orders.all())