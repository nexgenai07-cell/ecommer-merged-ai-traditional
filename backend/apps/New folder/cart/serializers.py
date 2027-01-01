# PATH: apps/cart/serializers.py

from rest_framework import serializers
from .models import Cart, CartItem
from apps.products.models import Product, ProductVariant
from apps.products.card_stats import CardStatsMixin, card_stats_for_products
from apps.products.pricing import (
    PriceBook, coupon_discount, coupon_eligible_subtotal, lines_subtotal,
)


class CartProductSerializer(CardStatsMixin, serializers.ModelSerializer):
    """
    NEW — small nested product summary used inside cart items.
    FIX: doc documents cart items as
      { "id":1, "product": {"id":1,"name":"","price":"","primary_image":"","stock":50}, ... }
    but 'product' was previously just a raw product ID (DRF's default
    PrimaryKeyRelatedField), with name/price/image/stock scattered as
    separate flat fields (product_name, product_price, ...) instead.
    Frontend code written against the documented shape (item.product.name,
    item.product.price, etc.) would get "undefined" for all of these.

    FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): 'stock' was the
    deprecated single-field, which nothing in the codebase updates
    anymore (checkout/confirm/cancel only ever touch total_stock/
    reserved_stock now), so it was frozen/meaningless here. Spec names
    "Cart items" explicitly among the endpoints that must move to
    total_stock/reserved_stock/available_stock.
    """
    primary_image = serializers.SerializerMethodField()
    available_stock = serializers.SerializerMethodField()
    # NEW (Oct 2026): same card figures as the product list (see
    # products/card_stats.py), filled in bulk by CartSerializer.
    average_rating = serializers.SerializerMethodField()
    review_count = serializers.SerializerMethodField()
    total_sold = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'name', 'price', 'primary_image', 'total_stock',
            'reserved_stock', 'available_stock',
            'average_rating', 'review_count', 'total_sold',
        ]

    def get_primary_image(self, obj):
        img = obj.primary_image
        return img.image.url if img and img.image else None

    def get_available_stock(self, obj):
        return obj.total_stock - obj.reserved_stock


class CartVariantSerializer(serializers.ModelSerializer):
    """
    NEW (Oct 2026 — product variants): small nested summary of the variant
    (color / size-kit) the customer picked, inside a cart item.
    """
    label = serializers.CharField(read_only=True)
    available_stock = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = ['id', 'color', 'color_hex', 'size', 'label', 'price', 'available_stock']

    def get_available_stock(self, obj):
        return obj.total_stock - obj.reserved_stock


# NEW (Oct 2026 — per-color images): the image to show for one cart line —
# the picked variant's COLOR image (its primary, else its first) when that
# color has images, otherwise the product's general primary image. Reads
# product.images.all() once (already ordered general-first by ProductImage).
def _cart_item_image_url(item):
    images = list(item.product.images.all())
    if not images:
        return None

    chosen = None
    color = item.variant.color if item.variant_id else ""
    if color:
        group = [i for i in images if (i.color or "").lower() == color.lower()]
        chosen = next((i for i in group if i.is_primary), group[0] if group else None)

    if chosen is None:
        chosen = next((i for i in images if i.is_primary), images[0])

    if not chosen.image:
        return None
    return chosen.image.url.replace("http://", "https://")


class CartItemSerializer(serializers.ModelSerializer):
    # FIX: 'product' is now the nested object described above, instead of
    # a bare ID.
    product = CartProductSerializer(read_only=True)
    # NEW (Oct 2026 — product variants): null for a product without
    # variants. For a variant item, use unit_price / available_stock below
    # rather than product.price / product.available_stock (those belong
    # to the product as a whole).
    variant = CartVariantSerializer(read_only=True)
    # NEW (Oct 2026 — per-color images): image of the picked color (falls
    # back to the product's primary image). Use this instead of
    # product.primary_image for a variant line.
    image = serializers.SerializerMethodField()
    unit_price = serializers.SerializerMethodField()
    available_stock = serializers.SerializerMethodField()
    is_available = serializers.SerializerMethodField()
    # FIX: renamed from 'subtotal' to 'total_price' to match the documented
    # field name exactly (API 32 — Get Cart).
    total_price = serializers.SerializerMethodField()

    # NEW (Dec 2026 - sale campaigns): unit_price / total_price are the
    # sale price while a sale is live. regular_unit_price is the price to
    # strike through; sale is null for a line that is not on sale.
    regular_unit_price = serializers.SerializerMethodField()
    discount_percent = serializers.SerializerMethodField()
    sale = serializers.SerializerMethodField()

    class Meta:
        model = CartItem
        fields = [
            'id', 'product', 'variant', 'image', 'quantity',
            'unit_price', 'total_price',
            'regular_unit_price', 'discount_percent', 'sale',
            'available_stock', 'is_available',
            'created_at',
        ]

    # UPDATED (Oct 2026 — product variants): price of the picked variant
    # when there is one, otherwise the product's price (see
    # CartItem.unit_price / total_price in models.py).
    def get_image(self, obj):
        return _cart_item_image_url(obj)

    def _quote(self, obj):
        quotes = self.context.get("quotes") or {}
        if obj.id in quotes:
            return quotes[obj.id]
        return PriceBook().quote(obj.product, obj.variant if obj.variant_id else None)

    def get_unit_price(self, obj):
        return self._quote(obj).final

    def get_total_price(self, obj):
        return self._quote(obj).final * obj.quantity

    def get_regular_unit_price(self, obj):
        return self._quote(obj).regular

    def get_discount_percent(self, obj):
        return self._quote(obj).percent_off

    def get_sale(self, obj):
        sale = self._quote(obj).sale
        if sale is None:
            return None
        return {
            "id": sale.id,
            "name": sale.name,
            "ends_at": serializers.DateTimeField().to_representation(sale.ends_at),
            "allow_coupons": sale.allow_coupons,
        }

    def get_available_stock(self, obj):
        return obj.available_stock

    def get_is_available(self, obj):
        return obj.is_available


class CartCouponSerializer(serializers.Serializer):
    """NEW — small nested coupon summary, used instead of a bare coupon_code string."""
    code = serializers.CharField()
    type = serializers.CharField()
    value = serializers.DecimalField(max_digits=10, decimal_places=2)


class CartSerializer(serializers.ModelSerializer):
    items = CartItemSerializer(many=True, read_only=True)
    subtotal = serializers.SerializerMethodField()
    discount_amount = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()
    # FIX: doc's Get Cart response has "coupon": null (or a coupon object
    # when applied) — the field was previously named 'coupon_code' and was
    # just a plain string, not the documented shape. Now it's a proper
    # nested object (or null when no coupon is applied).
    coupon = serializers.SerializerMethodField()

    # NEW (Dec 2026 - sale campaigns)
    sale_savings = serializers.SerializerMethodField()
    coupon_eligible_subtotal = serializers.SerializerMethodField()

    class Meta:
        model = Cart
        fields = [
            'id', 'items', 'coupon', 'subtotal', 'discount_amount', 'total',
            'sale_savings', 'coupon_eligible_subtotal', 'created_at', 'updated_at',
        ]

    # NEW (Oct 2026): rating / review / sold numbers for every product in
    # the cart are loaded ONCE here and shared with the nested product
    # serializers through the serializer context.
    def to_representation(self, instance):
        if not hasattr(self, "_context"):
            self._context = {}
        self._context["card_stats"] = card_stats_for_products(
            item.product_id for item in instance.items.all()
        )
        # Price every line once, shared by the items and the totals.
        priced = instance.priced_items()
        self._context["quotes"] = {item.id: quote for item, quote in priced}
        self._priced = priced
        return super().to_representation(instance)

    def _lines(self, obj):
        priced = getattr(self, "_priced", None)
        if priced is None:
            priced = obj.priced_items()
        return [(quote, item.quantity) for item, quote in priced]

    def get_subtotal(self, obj):
        return lines_subtotal(self._lines(obj))

    def get_discount_amount(self, obj):
        return coupon_discount(obj.coupon, self._lines(obj))

    def get_sale_savings(self, obj):
        return sum((q.regular - q.final) * qty for q, qty in self._lines(obj))

    def get_coupon_eligible_subtotal(self, obj):
        return coupon_eligible_subtotal(self._lines(obj))

    def get_total(self, obj):
        return self.get_subtotal(obj) - self.get_discount_amount(obj)

    def get_coupon(self, obj):
        if not obj.coupon:
            return None
        return CartCouponSerializer(obj.coupon).data


class AddToCartSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    # NEW (Oct 2026 — product variants): compulsory when the product has
    # variants (color / size-kit), must be left out for a product that
    # has none.
    variant_id = serializers.IntegerField(required=False, allow_null=True)
    quantity = serializers.IntegerField(min_value=1, default=1)

    def validate(self, data):
        try:
            product = Product.objects.get(
                id=data['product_id'], is_active=True, is_delete=False
            )
        except Product.DoesNotExist:
            raise serializers.ValidationError({'product_id': 'Product not found.'})

        variant_id = data.get('variant_id')
        variant = None

        if product.has_variants:
            # NEW (quick add): with only one active variant there is nothing
            # to choose, so it is used automatically.
            if variant_id is None:
                active = list(
                    product.variants.filter(is_active=True, is_delete=False)[:2]
                )
                if len(active) == 1:
                    variant_id = active[0].id
            if variant_id is None:
                raise serializers.ValidationError({
                    'variant_id': 'Please choose a variant (color / size) for this product.'
                })
            try:
                variant = product.variants.get(
                    id=variant_id, is_active=True, is_delete=False
                )
            except ProductVariant.DoesNotExist:
                raise serializers.ValidationError({
                    'variant_id': 'This variant was not found or is no longer available.'
                })
            available_stock = variant.available_stock
        else:
            if variant_id is not None:
                raise serializers.ValidationError({
                    'variant_id': 'This product has no variants.'
                })
            # FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): was checking
            # product.stock, the deprecated field nothing updates anymore —
            # this validation was effectively broken (comparing against a
            # frozen/stale number) for every real product. available_stock
            # (total_stock - reserved_stock) is what checkout itself checks.
            available_stock = product.available_stock

        if available_stock < data['quantity']:
            raise serializers.ValidationError({
                'quantity': f'Only {available_stock} units available in stock.'
            })

        data['product'] = product
        data['variant'] = variant
        return data


class UpdateCartItemSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=0)  # 0 means remove

    def validate_quantity(self, value):
        cart_item = self.context.get('cart_item')

        # NEW (Oct 2026 — product variants): the picked variant was
        # deactivated / deleted after it was added — the customer can
        # still remove it (quantity 0) but not raise or keep a quantity.
        if (
            value > 0
            and cart_item
            and cart_item.variant_id
            and not (cart_item.variant.is_active and not cart_item.variant.is_delete)
        ):
            raise serializers.ValidationError(
                'This variant is no longer available. Please remove it from your cart.'
            )

        # FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): same stock ->
        # available_stock fix as AddToCartSerializer above.
        # UPDATED (Oct 2026 — product variants): cart_item.available_stock
        # is the variant's stock for a variant item, the product's
        # otherwise.
        if value > 0 and cart_item and value > cart_item.available_stock:
            raise serializers.ValidationError(
                f'Only {cart_item.available_stock} units available in stock.'
            )
        return value


class ApplyCouponSerializer(serializers.Serializer):
    code = serializers.CharField()
