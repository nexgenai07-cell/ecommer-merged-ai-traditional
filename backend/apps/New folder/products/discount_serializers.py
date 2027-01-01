# PATH: apps/products/discount_serializers.py

from datetime import time

from rest_framework import serializers
from django.utils import timezone

from .models import Discount, Product, ProductVariant
from .pricing import PriceBook, coupon_lines_problem, lines_subtotal

# Serializes discount data for creating, updating,
# and retrieving discount coupons.
class DiscountSerializer(serializers.ModelSerializer):
    # NEW (Dec 2026 - server-side coupon status): the coupon's status
    # used to be worked out in the browser by comparing end_date with the
    # computer's own clock, so changing the laptop's time changed the badge
    # (an expired coupon looked "active" again). These two fields are
    # computed here with the SERVER clock (timezone.now()), the same clock
    # checkout and /discounts/validate/ use, so the frontend only has to
    # display them and must not compare dates itself.
    #   status             -> "active" | "inactive" | "expired"
    #                         (same rules as the ?status= list filter)
    #   is_currently_valid -> True only if is_active AND start_date <= now
    #                         <= end_date (same rule as coupon validation)
    status = serializers.SerializerMethodField()
    is_currently_valid = serializers.SerializerMethodField()

    class Meta:
        model = Discount
        fields = [
            "id",
            "code",
            "type",
            "value",
            "min_order_amount",
            "start_date",
            "end_date",
            "is_active",
            "status",
            "is_currently_valid",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "status",
            "is_currently_valid",
            "created_at",
            "updated_at",
        ]

    def get_status(self, obj):
        if not obj.is_active:
            return "inactive"
        if obj.end_date < timezone.now():
            return "expired"
        return "active"

    def get_is_currently_valid(self, obj):
        return bool(
            obj.is_active
            and obj.start_date <= timezone.now() <= obj.end_date
        )

        # NOTE (ticket: Discount Delete — soft delete): "is_active" is
        # intentionally NOT in read_only_fields. This is what makes the
        # RESTORE flow work with no new endpoint — PUT /discounts/{id}/
        # with {"is_active": true} in the body reactivates a
        # soft-deleted coupon via this serializer. Confirmed already
        # correct; left as-is.

    # Prevents duplicate discount codes — only among discounts that are
    # still "alive" (is_delete=False). A soft-deleted discount's code no
    # longer blocks a new discount from reusing it, matching the
    # is_delete=False condition on the DB-level unique constraint (see
    # products/migrations/0018_discount_code_reuse_after_soft_delete.py).
    def validate_code(self, value):
        qs = Discount.objects.filter(code=value, is_delete=False)

        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)

        if qs.exists():
            raise serializers.ValidationError(
                "A discount with this code already exists."
            )

        return value

    # Validates the discount's date range.
    #
    # FIX (bug report, Sep 2026) — three issues fixed here together:
    #
    # 1. Past start_date: creating (or editing) a discount with a
    #    start_date before today's date was previously allowed with no
    #    check at all. Now blocked, whenever "start_date" is actually
    #    being submitted. Compared by DATE only (not exact time), so a
    #    discount starting "today" is still allowed even if the picked
    #    time is earlier than the current moment.
    #
    # 2. Same-day / few-hours discounts couldn't be created: when the
    #    frontend sends only a DATE for end_date (no time), Django was
    #    storing it as 00:00:00 (midnight / start of that day). So a
    #    discount with start_date = today 10:00 AM and end_date = today
    #    (00:00:00) looked like "end is before start" and got rejected
    #    by the check below.
    #
    # 3. Discounts expiring at 12:00 AM instead of 11:59 PM: for the
    #    same reason as #2 — an end_date of "today" stored as midnight
    #    means the coupon is technically already "expired" the moment
    #    the day starts, not when it ends.
    #
    # Fix: if end_date's time component is exactly midnight (meaning
    # only a date was picked, no specific time), we treat that as
    # "valid through the end of that day" and bump it to 23:59:59.999999
    # before running the start < end check and saving. If the frontend
    # DOES send a specific end time (e.g. "today, 6:00 PM" for an
    # hours-long discount), that exact time is respected and left as-is.
    def validate(self, data):
        now = timezone.now()

        start = data.get(
            "start_date",
            getattr(self.instance, "start_date", None),
        )
        end = data.get(
            "end_date",
            getattr(self.instance, "end_date", None),
        )

        # --- Fix 1: no past start dates ---
        if "start_date" in data and start:
            if timezone.localtime(start).date() < timezone.localtime(now).date():
                raise serializers.ValidationError(
                    {"start_date": "Start date cannot be in the past."}
                )

        # --- Fix 2 & 3: end_date with no time = end of that day ---
        if end is not None:
            local_end = timezone.localtime(end)
            if local_end.time() == time.min:
                end = local_end.replace(
                    hour=23, minute=59, second=59, microsecond=999999
                )
                data["end_date"] = end

        if start and end and start >= end:
            raise serializers.ValidationError(
                "End date must be after start date."
            )

        return data

    # Automatically assigns the logged-in admin's store
    # before creating the discount.
    def create(self, validated_data):
        request = self.context["request"]
        # UPDATED (v4.0): related_name changed from 'stores' to
        # 'administered_stores' — see Store.admins M2M.
        validated_data["store"] = request.user.administered_stores.first()
        return super().create(validated_data)


class CouponLineSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    variant_id = serializers.IntegerField(required=False, allow_null=True)
    quantity = serializers.IntegerField(min_value=1, default=1)


# Validates coupon codes during checkout
# before applying any discount.
class DiscountValidateSerializer(serializers.Serializer):
    """
    Used for POST /api/v1/discounts/validate/
    """

    code = serializers.CharField()
    order_amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
    )
    # NEW (Dec 2026 - sale campaigns): send the items (e.g. Buy Now) so
    # sale items are treated correctly; order_amount is then calculated here.
    items = CouponLineSerializer(many=True, required=False)

    def _lines(self, rows):
        book = PriceBook()
        lines = []
        for row in rows:
            product = Product.objects.filter(
                id=row["product_id"], is_active=True, is_delete=False
            ).first()
            variant = None
            if product and row.get("variant_id"):
                variant = ProductVariant.objects.filter(
                    id=row["variant_id"], product=product,
                    is_active=True, is_delete=False,
                ).first()
            if not product or (row.get("variant_id") and not variant):
                raise serializers.ValidationError({"items": "Product not found."})
            lines.append((book.quote(product, variant), row["quantity"]))
        return lines

    # Checks whether the coupon exists, is active,
    # has not expired, and satisfies the minimum
    # order amount before allowing its use.
    #
    # NOTE (ticket: Discount Delete — soft delete): this query already
    # filters is_active=True, so a soft-deleted coupon (is_active=False)
    # already falls into the DoesNotExist branch below and is rejected
    # with "Invalid or inactive coupon code." Confirmed already correct;
    # no change needed here.
    def validate(self, data):
        try:
            # Only ACTIVE discounts are valid.
            discount = Discount.objects.get(
                code=data["code"],
                is_active=True,
                is_delete=False,
            )
        except Discount.DoesNotExist:
            raise serializers.ValidationError(
                {
                    "code": "Invalid or inactive coupon code."
                }
            )

        now = timezone.now()

        if not (discount.start_date <= now <= discount.end_date):
            raise serializers.ValidationError(
                {
                    "code": "This coupon has expired or is not active yet."
                }
            )

        if data.get("items"):
            lines = self._lines(data["items"])
            data["lines"] = lines
            data["order_amount"] = lines_subtotal(lines)
            problem = coupon_lines_problem(discount, lines)
            if problem:
                raise serializers.ValidationError({"code": problem})
        elif data.get("order_amount") is None:
            raise serializers.ValidationError(
                {"order_amount": "Send order_amount or items."}
            )

        if (
            discount.min_order_amount
            and data["order_amount"] < discount.min_order_amount
        ):
            raise serializers.ValidationError(
                {
                    "order_amount": (
                        f"Minimum order amount of Rs. "
                        f"{discount.min_order_amount} required for this coupon."
                    )
                }
            )

        data["discount"] = discount
        return data