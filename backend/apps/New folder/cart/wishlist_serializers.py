# PATH: apps/cart/wishlist_serializers.py

from rest_framework import serializers
from .models import Wishlist, WishlistItem
from apps.products.models import Product
from apps.products.card_stats import CardStatsMixin, card_stats_for_products
from apps.products.serializers import BadgeMixin, SaleFieldsMixin, VariantPickMixin


class WishlistProductSerializer(VariantPickMixin, BadgeMixin, SaleFieldsMixin, CardStatsMixin, serializers.ModelSerializer):
    primary_image = serializers.SerializerMethodField()
    # in_stock is a model property already redefined as available_stock > 0
    # (see products/models.py Product.in_stock) — no change needed here.
    in_stock = serializers.ReadOnlyField()
    # NEW (Cross-check, Sep 2026 — PDF Part 2 Item 5): 'stock' was the
    # deprecated single field, frozen since nothing updates it anymore.
    # Spec names "Wishlist items" explicitly among the endpoints that
    # must move to total_stock/reserved_stock/available_stock.
    available_stock = serializers.SerializerMethodField()
    # FIX: 'category' was returning just the raw category ID (e.g. 3) instead
    # of its name. Frontend does product.category?.name, which needs an
    # object/string with a .name — StringRelatedField sends the category's
    # __str__ (its name) as a plain string instead of the numeric ID.
    category = serializers.SerializerMethodField()

    # NEW (Oct 2026): same field names as the product list / detail
    # (average_rating - NOT "rating"), same rules - see products/card_stats.py.
    average_rating = serializers.SerializerMethodField()
    review_count = serializers.SerializerMethodField()
    total_sold = serializers.SerializerMethodField()

    # NEW (Dec 2026 - sale campaigns): sale_price / final_price / sale.
    def to_representation(self, instance):
        data = super().to_representation(instance)
        quote = self._quote(instance)
        data = self._add_sale_fields(data, quote)
        return self._add_badges(data, instance, quote)

    def get_category(self, obj):
        if obj.category:
            return {"id": obj.category.id, "name": obj.category.name}
        return None

    def get_available_stock(self, obj):
        return obj.total_stock - obj.reserved_stock

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "price",
            "original_price",  # FIX: was missing entirely — frontend needs
                                # this for the strikethrough price + discount
                                # badge (PriceDisplay component).
            "primary_image",
            "in_stock",
            "total_stock",
            "reserved_stock",
            "available_stock",
            "category",
            "average_rating",
            "review_count",
            "total_sold",
            "has_variants",
            "requires_selection",
            "default_variant_id",
        ]

    def get_primary_image(self, obj):
        image = obj.primary_image
        if image and image.image:
            return image.image.url
        return None


class WishlistItemSerializer(serializers.ModelSerializer):
    product = WishlistProductSerializer(read_only=True)

    class Meta:
        model = WishlistItem
        fields = [
            "id",
            "product",
            "created_at",
        ]


class WishlistSerializer(serializers.ModelSerializer):
    items = WishlistItemSerializer(many=True, read_only=True)

    class Meta:
        model = Wishlist
        fields = [
            "id",
            "items",
            "created_at",
        ]

    # NEW (Oct 2026): rating / review / sold numbers for every product in
    # the wishlist are loaded ONCE here (2 queries) and shared with the
    # nested product serializers through the serializer context.
    def to_representation(self, instance):
        if not hasattr(self, "_context"):
            self._context = {}
        self._context["card_stats"] = card_stats_for_products(
            item.product_id for item in instance.items.all()
        )
        return super().to_representation(instance)


class AddToWishlistSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()

    def validate_product_id(self, value):
        if not Product.objects.filter(
    id=value,
    is_active=True,
    is_delete=False,
     ).exists():
            raise serializers.ValidationError("Product not found.")
        return value


# NEW: Bulk-remove — accepts a list of wishlist item ids so multiple
# selected items can be deleted in a single request/query instead of
# one DELETE request per item (which is what the frontend was doing
# before, causing items to disappear one-by-one instead of together).
class BulkRemoveFromWishlistSerializer(serializers.Serializer):
    item_ids = serializers.ListField(
        child=serializers.IntegerField(),
        allow_empty=False,
        error_messages={
            "empty": "item_ids cannot be empty.",
        },
    )
