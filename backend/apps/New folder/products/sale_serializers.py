# PATH: apps/products/sale_serializers.py

import json
from datetime import time
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from apps.categories.models import Category
from .models import Product, Sale, SaleItem


def sale_status(sale, now=None):
    now = now or timezone.now()
    if sale.ends_at <= now:
        return "ended"
    if not sale.is_active:
        return "paused"
    if sale.starts_at > now:
        return "scheduled"
    return "live"


def banner_url(sale):
    if not sale.banner:
        return None
    return sale.banner.url.replace("http://", "https://")


def check_discount(discount_type, value, field="discount_value"):
    if value <= 0:
        raise serializers.ValidationError({field: "Discount must be greater than 0."})
    if discount_type == "percent" and value >= 100:
        raise serializers.ValidationError({field: "Percentage must be less than 100."})


class SaleItemWriteSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    discount_value = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )


# Checks product-wise discounts against the sale and the product price.
# Returns [(product, discount_value_or_None), ...]
def resolve_items(rows, *, store, discount_type, default_value):
    ids = [r["product_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise serializers.ValidationError({"items": "The same product is listed twice."})
    products = {
        p.id: p
        for p in Product.objects.filter(id__in=ids, store=store, is_delete=False)
    }
    missing = [i for i in ids if i not in products]
    if missing:
        raise serializers.ValidationError({"items": f"Products not found: {missing}"})

    resolved = []
    for row in rows:
        product = products[row["product_id"]]
        own = row.get("discount_value")
        value = default_value if own is None else own
        check_discount(discount_type, value, field="items")
        if discount_type == "fixed" and value >= product.price:
            raise serializers.ValidationError(
                {"items": f"Discount Rs. {value} is not less than the price of "
                          f"{product.name} (Rs. {product.price})."}
            )
        resolved.append((product, own))
    return resolved


class SaleSerializer(serializers.ModelSerializer):
    """Admin create / update / read of a sale."""

    banner = serializers.ImageField(write_only=True, required=False)
    banner_url = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    category_ids = serializers.ListField(
        child=serializers.IntegerField(), write_only=True, required=False
    )
    items = SaleItemWriteSerializer(many=True, write_only=True, required=False)
    categories = serializers.SerializerMethodField()
    products = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = [
            "id", "name", "subtitle", "banner", "banner_url",
            "discount_type", "discount_value", "scope",
            "category_ids", "categories", "items", "products",
            "starts_at", "ends_at", "is_active", "allow_coupons", "priority", "status",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    # With a banner file the request is multipart, where lists arrive as
    # JSON text: category_ids='[1,2]', items='[{"product_id": 5}]'.
    def to_internal_value(self, data):
        data = {key: data.get(key) for key in data}
        for key in ("category_ids", "items"):
            if isinstance(data.get(key), str):
                try:
                    data[key] = json.loads(data[key] or "[]")
                except ValueError:
                    raise serializers.ValidationError({key: "Invalid JSON."})
        return super().to_internal_value(data)

    def get_banner_url(self, obj):
        return banner_url(obj)

    def get_status(self, obj):
        return sale_status(obj)

    def get_categories(self, obj):
        return [{"id": c.id, "name": c.name} for c in obj.categories.all()]

    def get_products(self, obj):
        return [
            {
                "product_id": i.product_id,
                "name": i.product.name,
                "price": str(i.product.price),
                "discount_value": None if i.discount_value is None else str(i.discount_value),
            }
            for i in obj.items.all()
            if not i.product.is_delete
        ]

    def validate(self, data):
        instance = self.instance
        store = (
            instance.store if instance
            else self.context["request"].user.administered_stores.first()
        )
        if store is None:
            raise serializers.ValidationError("You are not an admin of any store.")

        def final(field):
            return data[field] if field in data else getattr(instance, field, None)

        discount_type = final("discount_type")
        value = final("discount_value")
        scope = final("scope")
        starts_at = final("starts_at")
        ends_at = final("ends_at")

        check_discount(discount_type, value)

        # A date without a time means "until the end of that day"
        # (same rule as coupons).
        if "ends_at" in data and timezone.localtime(ends_at).time() == time.min:
            ends_at = timezone.localtime(ends_at).replace(
                hour=23, minute=59, second=59, microsecond=999999
            )
            data["ends_at"] = ends_at

        if ends_at <= starts_at:
            raise serializers.ValidationError({"ends_at": "End must be after start."})
        if "ends_at" in data and ends_at <= timezone.now():
            raise serializers.ValidationError({"ends_at": "End must be in the future."})

        if scope == "categories":
            if "category_ids" in data:
                ids = set(data["category_ids"])
                categories = list(
                    Category.objects.filter(id__in=ids, store=store, is_delete=False)
                )
                if len(categories) != len(ids):
                    raise serializers.ValidationError({"category_ids": "Category not found."})
                data["category_ids"] = categories
                count = len(categories)
            else:
                count = instance.categories.count() if instance else 0
            if not count:
                raise serializers.ValidationError({"category_ids": "Select at least one category."})

        if scope == "products":
            if "items" in data:
                rows = data["items"]
            else:
                # Re-check the saved products if the type / value changed.
                rows = [
                    {"product_id": i.product_id, "discount_value": i.discount_value}
                    for i in instance.items.filter(product__is_delete=False)
                ] if instance else []
            if not rows:
                raise serializers.ValidationError({"items": "Select at least one product."})
            resolved = resolve_items(
                rows, store=store, discount_type=discount_type, default_value=value
            )
            if "items" in data:
                data["items"] = resolved

        data["_store"] = store
        return data

    def _save_targets(self, sale, categories, items):
        if sale.scope != "categories":
            sale.categories.clear()
        elif categories is not None:
            sale.categories.set(categories)

        if sale.scope != "products":
            sale.items.all().delete()
        elif items is not None:
            sale.items.all().delete()
            SaleItem.objects.bulk_create(
                [SaleItem(sale=sale, product=p, discount_value=v) for p, v in items]
            )

    @transaction.atomic
    def create(self, validated_data):
        validated_data["store"] = validated_data.pop("_store")
        categories = validated_data.pop("category_ids", None)
        items = validated_data.pop("items", None)
        sale = Sale.objects.create(**validated_data)
        self._save_targets(sale, categories, items)
        return sale

    @transaction.atomic
    def update(self, instance, validated_data):
        validated_data.pop("_store")
        categories = validated_data.pop("category_ids", None)
        items = validated_data.pop("items", None)
        sale = super().update(instance, validated_data)
        self._save_targets(sale, categories, items)
        # Drop prefetched rows so the response shows the new selection.
        sale._prefetched_objects_cache = {}
        return sale


# Public (customer) shape of a live sale, used by the home page banner.
def public_sale(sale, max_percent):
    to_text = serializers.DateTimeField().to_representation
    return {
        "id": sale.id,
        "name": sale.name,
        "subtitle": sale.subtitle,
        "banner_url": banner_url(sale),
        "discount_type": sale.discount_type,
        "discount_value": str(Decimal(sale.discount_value)),
        "max_discount_percent": max_percent,
        "allow_coupons": sale.allow_coupons,
        "starts_at": to_text(sale.starts_at),
        "ends_at": to_text(sale.ends_at),
    }