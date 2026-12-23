# PATH: apps/products/views.py
import json
import logging
from decimal import Decimal, InvalidOperation

from rest_framework import viewsets, permissions, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.parsers import MultiPartParser, FormParser
from django.db.models import Q, F, Case, When, Value, IntegerField, Min, Max

from .services import (
    adjust_stock as adjust_stock_service,
    adjust_variant_stock as adjust_variant_stock_service,
    sync_product_stock_from_variants,
    create_base_variant,
)
from .models import Product, ProductImage, ProductHistory, ProductVariant, StockMovement
from .card_stats import annotate_card_stats
from .search import FuzzySearchFilter, apply_product_search
from .image_validation import get_product_image_error
from .recommendations import get_recommended_products
from .pricing import PriceBook
from .serializers import (
    ProductListSerializer,
    ProductDetailSerializer,
    ProductCreateUpdateSerializer,
    ProductImageSerializer,
    ProductVariantSerializer,
    ProductVariantWriteSerializer,
    LowStockProductSerializer,
    StockAdjustSerializer,
)
from apps.categories.remote_image import download_image_from_url
from apps.users.permissions import IsAdmin
from apps.ai.audit import log_manual_admin_action as log_admin_action
from core.pagination import StandardResultsPagination


class ProductViewSet(viewsets.ModelViewSet):
    """
    GET    /api/v1/products/             -> list (anyone)
    POST   /api/v1/products/             -> create (admin only); optional "variants" list creates them in the same request; optional images: "images" (files) + "image_colors" (same order, "" = general) and/or "image_urls"
    GET    /api/v1/products/{id}/        -> retrieve (anyone)
    PUT    /api/v1/products/{id}/        -> update (admin only)
    DELETE /api/v1/products/{id}/        -> soft delete (admin only)

    GET    /api/v1/products/search/      -> filtered search (anyone)
    GET    /api/v1/products/price-range/ -> lowest/highest price for the Price Range slider (anyone)
    GET    /api/v1/products/suggestions/ -> navbar type-ahead dropdown (anyone)
    GET    /api/v1/products/low-stock/   -> below threshold (admin only)
    GET    /api/v1/products/{id}/related/ -> "You May Also Like" cards (anyone)
    GET    /api/v1/products/cart-suggestions/?product_ids=1,2 -> cart page "You Might Also Like" (anyone)

    POST   /api/v1/products/{id}/images/                       -> add image (admin only); form field "image" (file) OR "image_url" (any website's image URL); optional form field "color" = a variant color of this product
    PATCH  /api/v1/products/{id}/images/{image_id}/             -> move an image to another color / back to general (admin only)
    DELETE /api/v1/products/{id}/images/{image_id}/             -> remove image (admin only)
    PUT    /api/v1/products/{id}/images/{image_id}/set-primary/ -> set primary within the image's color group (admin only)

    POST   /api/v1/products/{id}/stock/adjust/                  -> atomic stock adjustment (admin only; not for products with variants)

    GET    /api/v1/products/{id}/variants/                      -> list variants incl. inactive (admin only; customers get variants in product detail)
    POST   /api/v1/products/{id}/variants/                      -> create a variant (admin only)
    PUT/PATCH /api/v1/products/{id}/variants/{variant_id}/      -> update a variant (admin only)
    DELETE /api/v1/products/{id}/variants/{variant_id}/         -> soft delete a variant (admin only)
    POST   /api/v1/products/{id}/variants/{variant_id}/stock/adjust/ -> atomic variant stock adjustment (admin only)

    GET    /api/v1/products/check-name/                         -> live name-availability check (admin only)
    GET    /api/v1/products/check-sku/                           -> live SKU-availability check (admin only)
    """
    filter_backends = [FuzzySearchFilter]
    search_fields = ['name', 'description']
    # FIX: pagination_class add ki gayi — pehle koi pagination class kahin
    # set nahi thi (na globally, na yahan), isliye GET /products/ plain
    # array bhejta tha jab ke doc {count, next, previous, results} promise
    # karta hai. Ye standard list() action (list/retrieve/create/update/
    # destroy) ke liye hai — @action se bane custom endpoints (search,
    # low-stock) is class ko automatically use nahi karte, unhe neeche
    # manually paginate_queryset() call karke lagaya gaya hai.
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        qs = Product.objects.filter(
            is_delete=False
        ).select_related(
            'category'
        ).prefetch_related(
            'images'
        )

        if self.action in ['list', 'retrieve', 'search', 'suggestions', 'related', 'cart_suggestions']:
            if not (
                self.request.user.is_authenticated
                and self.request.user.role == 'admin'
            ):
                qs = qs.filter(is_active=True)

        # NEW (Oct 2026 - storefront product cards): average_rating,
        # review_count and total_sold are computed inside this queryset
        # (correlated subqueries - no joins), so filters, ordering,
        # distinct() and pagination behave exactly as before and a page of
        # products costs no extra query per product.
        if self.action in ['list', 'search', 'suggestions', 'related', 'cart_suggestions']:
            qs = annotate_card_stats(qs)
            # default_variant_id etc. without a query per card
            qs = qs.prefetch_related('variants')

        return qs

    def get_serializer_class(self):
        if self.action in ('list', 'search', 'suggestions'):
            return ProductListSerializer
        if self.action in ['create', 'update', 'partial_update']:
            return ProductCreateUpdateSerializer
        if self.action == 'adjust_stock':
            return StockAdjustSerializer
        return ProductDetailSerializer

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'search', 'suggestions', 'related', 'cart_suggestions', 'price_range']:
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), IsAdmin()]

    def perform_destroy(self, instance):
        """
        Soft delete product.

        FIX (Bug report, Sep 2026): a soft-deleted product's row is never
        actually removed from the DB (is_delete=True is just a flag), so
        CartItem's on_delete=CASCADE never fires — every customer who had
        this product in their cart kept it there forever, and (until the
        CheckoutView fix) could even still check out with it. Any
        CartItem referencing this product is now deleted right here, the
        moment an admin deletes the product, so it disappears from every
        customer's cart immediately.
        """
        from django.db import transaction

        with transaction.atomic():
            instance.is_active = False
            instance.is_delete = True
            instance.save(
                update_fields=[
                    "is_active",
                    "is_delete",
                ]
            )

            # Local import to avoid a module-load-time dependency between
            # the products and cart apps (same pattern as the local
            # ValidationError import elsewhere in this codebase).
            from apps.cart.models import CartItem

            CartItem.objects.filter(product=instance).delete()

        # FIX (Frontend Bug Report — Audit Logs, Sep 2026): Create/Update/
        # Delete Product never wrote to the shared AuditLog table that
        # powers Admin — List Audit Logs (API 82) and the System Activity
        # Logs widget — only Adjust Stock did (and to a different,
        # product-specific StockMovement table). Logged here now.
        log_admin_action(
            store=instance.store,
            user=self.request.user,
            action="delete_product",
            entity="product",
            entity_id=instance.id,
            old_data={"name": instance.name, "is_active": True, "is_delete": False},
            new_data={"name": instance.name, "is_active": False, "is_delete": True},
            request=self.request,
        )

    # Most variants accepted in one "Add Product" request.
    MAX_VARIANTS_ON_CREATE = 100

    def _parse_variants(self, request):
        """
        "variants" of the create request: a real list (JSON body) or a JSON
        string (multipart/form-data, needed when an image file is sent).
        Missing / empty means a product without variants.
        """
        raw = request.data.get("variants")
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return []
            try:
                raw = json.loads(raw)
            except ValueError:
                raise DRFValidationError({"variants": ["Send a valid JSON list."]})
        if raw is None:
            return []
        if not isinstance(raw, list) or not all(isinstance(i, dict) for i in raw):
            raise DRFValidationError({"variants": ["Must be a list of objects."]})
        if len(raw) > self.MAX_VARIANTS_ON_CREATE:
            raise DRFValidationError(
                {"variants": [f"At most {self.MAX_VARIANTS_ON_CREATE} variants are allowed."]}
            )
        return raw

    def _parse_base_variant(self, request):
        """Optional "base_variant": {"color", "color_hex", "size"} (or a JSON string)."""
        raw = request.data.get("base_variant")
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return None
            try:
                raw = json.loads(raw)
            except ValueError:
                raise DRFValidationError({"base_variant": ["Send a valid JSON object."]})
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise DRFValidationError({"base_variant": ["Must be an object."]})
        return raw

    def _record_initial_variant_stock(self, request, product, variant):
        if variant.total_stock > 0:
            StockMovement.objects.create(
                product=product,
                variant=variant,
                changed_by=request.user,
                old_stock=0,
                new_stock=variant.total_stock,
                delta=variant.total_stock,
                reason='restock',
                note='Initial stock of new variant',
            )

    def _create_variants(self, request, product, rows):
        """Must run inside a transaction: one bad row cancels everything."""
        variants = []
        for number, row in enumerate(rows, start=1):
            serializer = ProductVariantWriteSerializer(
                data=row,
                context={'request': request, 'product': product},
            )
            try:
                serializer.is_valid(raise_exception=True)
            except DRFValidationError as exc:
                raise DRFValidationError(
                    {"variants": {f"Variant {number}": exc.detail}}
                )
            variant = serializer.save(product=product)
            self._record_initial_variant_stock(request, product, variant)
            variants.append(variant)
        sync_product_stock_from_variants(product)
        return variants

    # NEW (Dec 2026 - per-variant images on "Add Product"): most images
    # accepted in one "Add Product" request (the admin form shows "x/24").
    MAX_IMAGES_ON_CREATE = 24

    def _parse_list_field(self, request, key):
        """
        A list sent either as a JSON list / JSON string ('["", "Black"]') or,
        in multipart/form-data, as the same field repeated. Missing = [].
        """
        data = request.data
        raw = data.getlist(key) if hasattr(data, "getlist") else data.get(key)
        if raw is None:
            return []
        if isinstance(raw, str):
            raw = [raw]
        if len(raw) == 1 and isinstance(raw[0], str) and raw[0].strip().startswith("["):
            try:
                raw = json.loads(raw[0])
            except ValueError:
                raise DRFValidationError({key: ["Send a valid JSON list."]})
        if not isinstance(raw, (list, tuple)):
            raise DRFValidationError({key: ["Must be a list."]})
        return list(raw)

    def _collect_create_images(self, request, variant_rows):
        """
        All images sent with the create request, as [(file, color), ...] in
        the order they were sent. color "" = a general image (shown for every
        color); otherwise it is one of the colors in `variants`, stored with
        the spelling of the first variant that uses it.

        Accepted fields (all optional, any mix):
          image            one file            (old behaviour, still works)
          image_url        one website URL     (old behaviour, still works)
          image_color      color of the two fields above
          images           several files       (multipart: repeat the field)
          image_colors     colors of `images`, same order, "" = general
          image_urls       list of URLs or {"url": ..., "color": ...} objects

        Everything is validated / downloaded BEFORE the product is saved, so
        a bad image or color never leaves a half-created product behind.
        Raises DRFValidationError (400) on any problem.
        """
        colors = {}
        for row in variant_rows:
            name = str(row.get("color") or "").strip()
            if name:
                colors.setdefault(name.lower(), name)

        def _color(raw, field):
            raw = str(raw or "").strip()
            if not raw:
                return ""
            found = colors.get(raw.lower())
            if found:
                return found
            hint = (
                f"Available colors: {', '.join(colors.values())}."
                if colors
                else "None of the variants has a color, so images can only be general."
            )
            raise DRFValidationError(
                {field: [f"'{raw}' is not a color of this product's variants. {hint}"]}
            )

        def _check(file, field):
            error = get_product_image_error(file)
            if error:
                raise DRFValidationError({"error": error, field: [error]})

        def _download(url, field):
            try:
                return download_image_from_url(url)
            except DRFValidationError as exc:
                detail = exc.detail
                message = detail[0] if isinstance(detail, list) and detail else detail
                raise DRFValidationError({"error": str(message), field: [str(message)]})

        found = []

        # Old single-image fields.
        single_color = _color(request.data.get("image_color"), "image_color")
        single = request.FILES.get("image")
        if single:
            _check(single, "image")
            found.append((single, single_color))
        else:
            url = (request.data.get("image_url") or "").strip()
            if url:
                found.append((_download(url, "image_url"), single_color))

        # Several files + their colors.
        files = request.FILES.getlist("images")
        file_colors = self._parse_list_field(request, "image_colors")
        if len(file_colors) > len(files):
            raise DRFValidationError(
                {"image_colors": ["More colors than images were sent."]}
            )
        for index, file in enumerate(files):
            _check(file, "images")
            raw = file_colors[index] if index < len(file_colors) else ""
            found.append((file, _color(raw, "image_colors")))

        # Several website URLs (each a string, or {"url", "color"}).
        for item in self._parse_list_field(request, "image_urls"):
            if isinstance(item, dict):
                url, raw = str(item.get("url") or "").strip(), item.get("color")
            else:
                url, raw = str(item or "").strip(), ""
            if url:
                found.append((_download(url, "image_urls"), _color(raw, "image_urls")))

        if len(found) > self.MAX_IMAGES_ON_CREATE:
            raise DRFValidationError(
                {"images": [f"At most {self.MAX_IMAGES_ON_CREATE} images are allowed."]}
            )
        return found

    def create(self, request, *args, **kwargs):
        from django.db import transaction

        variant_rows = self._parse_variants(request)

        # NEW (base variant): the product's own price / cost / stock become
        # variant #1, and the rows in "variants" follow as #2, #3, ...
        base = self._parse_base_variant(request)
        if base is not None:
            base_row = {
                key: base[key] for key in ("color", "color_hex", "size") if base.get(key)
            }
            for key in ("price", "original_price", "purchase_price", "total_stock"):
                value = request.data.get(key)
                if value not in (None, ""):
                    base_row[key] = value
            variant_rows = [base_row] + variant_rows

        context = self.get_serializer_context()
        context["has_new_variants"] = bool(variant_rows)
        serializer = self.get_serializer(data=request.data, context=context)
        serializer.is_valid(raise_exception=True)

        # UPDATED (Dec 2026): any number of images, each general or tied to
        # one variant color (see _collect_create_images). Downloads, size /
        # type checks and color checks all happen BEFORE the product is
        # saved, so a bad image never leaves a half-created product behind.
        images = self._collect_create_images(request, variant_rows)

        variants = []
        with transaction.atomic():
            if variant_rows:
                # Stock of a product with variants is the sum of the
                # variants' stock, so product-level stock is ignored.
                for key in ("total_stock", "reserved_stock", "stock"):
                    serializer.validated_data.pop(key, None)
            product = serializer.save()
            if variant_rows:
                variants = self._create_variants(request, product, variant_rows)
                product.refresh_from_db()

        # The FIRST image of each color group (general images are one group)
        # becomes that group's primary image.
        seen_groups = set()
        failed_images = 0
        for file, color in images:
            try:
                ProductImage.objects.create(
                    product=product,
                    image=file,
                    color=color,
                    is_primary=color not in seen_groups,
                )
                seen_groups.add(color)
            except Exception:
                failed_images += 1
                logging.getLogger(__name__).exception(
                    "product image upload failed on create (product %s)", product.id
                )

        log_admin_action(
            store=product.store,
            user=request.user,
            action="create_product",
            entity="product",
            entity_id=product.id,
            new_data={
                "name": product.name,
                "price": str(product.price),
                "total_stock": product.total_stock,
            },
            request=request,
        )
        for variant in variants:
            self._log_variant_action(
                request, product, "create_variant", variant.id,
                new_data={
                    "product": product.name,
                    "variant": variant.label,
                    "price": str(variant.price),
                    "total_stock": variant.total_stock,
                },
            )

        response_serializer = ProductDetailSerializer(
            product,
            context={"request": request},
        )

        data = dict(response_serializer.data)
        if failed_images:
            data["image_errors"] = (
                f"{failed_images} image(s) could not be uploaded. "
                "The product was created; add them again from the edit page."
            )

        return Response(data, status=status.HTTP_201_CREATED)

    # FIX (Frontend Bug Report — Audit Logs, Sep 2026): this is the method
    # ModelViewSet.update() actually calls — the "update" method defined
    # further below is dead code (it's nested inside create() above due to
    # an indentation bug, so it never runs; the default
    # UpdateModelMixin.update() handles PUT/PATCH instead, which calls
    # perform_update()). Logs the update here rather than relying on that
    # dead code path.
    def perform_update(self, serializer):
        instance = serializer.instance
        old_data = {
            "name": instance.name,
            "price": str(instance.price),
            "total_stock": instance.total_stock,
            "is_active": instance.is_active,
        }

        product = serializer.save()

        new_data = {
            "name": product.name,
            "price": str(product.price),
            "total_stock": product.total_stock,
            "is_active": product.is_active,
        }

        # UPDATED (Oct 2026): nothing tracked changed -> no entry. Stops the
        # useless "No field changes" rows (e.g. Publish pressed right after
        # a stock adjustment, which now has its own audit entry).
        if old_data == new_data:
            return

        log_admin_action(
            store=product.store,
            user=self.request.user,
            action="update_product",
            entity="product",
            entity_id=product.id,
            old_data=old_data,
            new_data=new_data,
            request=self.request,
        )

        def update(self, request, *args, **kwargs):
            instance = self.get_object()

            old_price = instance.price
            # BUG FIX (cross-check, Sep 2026 — PDF Part 2 Item 5): this used
            # to read/compare instance.stock, the DEPRECATED field that
            # nothing else in the app writes to anymore (stock changes go
            # through total_stock). Since instance.stock never changes,
            # `instance.stock != old_stock` below was always False, so a
            # ProductHistory row was NEVER created when an admin adjusted
            # stock via this endpoint (stock_to_add) — silently breaking the
            # audit trail for this path even though total_stock really did
            # change. Reading/comparing total_stock instead fixes it. Also
            # dropped the dead `data["stock"] = ...` line — "stock" isn't in
            # ProductCreateUpdateSerializer.Meta.fields, so it was silently
            # ignored anyway; the serializer's own update() already applies
            # stock_to_add to total_stock correctly.
            old_stock = instance.total_stock

            # Copy request data because request.data is immutable
            data = request.data.copy()

            # Amount to add to existing stock
            stock_to_add = int(data.get("stock_to_add", 0) or 0)

            serializer = self.get_serializer(
                instance,
                data=data,
                partial=kwargs.pop("partial", False),
            )

            serializer.is_valid(raise_exception=True)
            self.perform_update(serializer)

            instance.refresh_from_db()

            if instance.price != old_price or instance.total_stock != old_stock:
                ProductHistory.objects.create(
                    product=instance,
                    changed_by=request.user,
                    old_price=old_price,
                    new_price=instance.price,
                    old_stock=old_stock,
                    new_stock=instance.total_stock,
                    reason=f"Added {stock_to_add} units" if stock_to_add > 0 else "Product updated",
                )

            return Response(serializer.data)

    def _parse_price_range(self, request):
        """
        Reads and validates ?min_price= / ?max_price= from the request.

        Returns (min_price_value, max_price_value, error_response):
          - on success  -> (Decimal-or-None, Decimal-or-None, None)
          - on failure  -> (None, None, Response(400)) — the caller just
                           has to `return` that response as-is.

        NEW (Sep 2026): pulled out of search() into this helper so the
        exact same validation + short user-friendly messages are shared by
        /products/search/ and /products/low-stock/ (which now also
        accepts min_price / max_price).
        """
        # FIX (Price range filter bug report, Sep 2026): min_price /
        # max_price were passed straight into the queryset with no
        # validation at all — negative values (e.g. min_price=-500) were
        # silently accepted, and a "reversed" range (min_price greater
        # than max_price, e.g. min_price=10000&max_price=5000) was also
        # silently accepted and just returned zero results instead of
        # telling the caller their range was invalid. Both are now
        # rejected with a clear 400 error before touching the queryset.
        #
        # FIX (User-friendly error messages, Sep 2026): the reversed-range
        # message used to be a long technical string ("...The range must
        # go from the smaller value to the larger value, e.g.
        # min_price=5000&max_price=10000.") that the admin panel showed
        # as-is in its toast. All three messages below are now short,
        # plain-language sentences meant to be shown directly to the user.
        # The response shape ({"error": "..."}) and 400 status are
        # unchanged, so nothing on the frontend needs to change. Also
        # rejects NaN / Infinity, which Decimal() accepts but which would
        # otherwise crash the comparisons below with a 500.
        min_price = request.query_params.get('min_price')
        max_price = request.query_params.get('max_price')

        min_price_value = None
        if min_price is not None and min_price != '':
            try:
                min_price_value = Decimal(min_price)
                if not min_price_value.is_finite():
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                return None, None, Response(
                    {"error": "Please enter a valid minimum price."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if min_price_value < 0:
                return None, None, Response(
                    {"error": "Minimum price cannot be negative."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        max_price_value = None
        if max_price is not None and max_price != '':
            try:
                max_price_value = Decimal(max_price)
                if not max_price_value.is_finite():
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                return None, None, Response(
                    {"error": "Please enter a valid maximum price."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if max_price_value < 0:
                return None, None, Response(
                    {"error": "Maximum price cannot be negative."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if (
            min_price_value is not None
            and max_price_value is not None
            and min_price_value > max_price_value
        ):
            return None, None, Response(
                {"error": "Minimum price cannot be greater than maximum price."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return min_price_value, max_price_value, None


    def _is_admin_request(self):
        user = self.request.user
        return bool(user.is_authenticated and getattr(user, 'role', None) == 'admin')

    @action(detail=False, methods=['get'], url_path='price-range')
    def price_range(self, request):
        """
        GET /api/v1/products/price-range/

        NEW (Dec 2026 - dynamic price slider): returns the lowest and
        highest price across the catalogue the storefront can actually
        show (active, not deleted products), so the Price Range filter's
        slider can use the real maximum instead of a hardcoded 100,000.

            {"min_price": 150, "max_price": 290000}

        Prices are rounded outwards (min down, max up) to whole rupees so
        a product priced 899.50 is never cut off by the slider's ends.
        Returns {"min_price": 0, "max_price": 0} when there are no products.
        """
        from math import ceil, floor

        products = Product.objects.filter(is_delete=False, is_active=True)

        # NEW (Dec 2026 - sale campaigns): customers get the range of what
        # they actually pay; the admin panel keeps the regular price.
        price_field = 'price'
        if not self._is_admin_request():
            products = PriceBook().annotate_effective_price(products)
            price_field = 'effective_price'

        bounds = products.aggregate(
            lowest=Min(price_field), highest=Max(price_field)
        )

        lowest = bounds['lowest']
        highest = bounds['highest']

        return Response({
            'min_price': floor(lowest) if lowest is not None else 0,
            'max_price': ceil(highest) if highest is not None else 0,
        })

    @action(detail=False, methods=['get'], url_path='search')
    def search(self, request):
        """
        GET /api/v1/products/search/?q=phone&category_id=1&min_price=1000&max_price=50000&in_stock=true&ordering=-created_at&page=1

        FIXES applied here (Bug Report — /api/v1/products/search/):
          1. category_id — was reading request.query_params.get('category')
             (missing '_id'), so the frontend's ?category_id=6 was NEVER
             read and the filter never applied. Fixed to read 'category_id'.
          2. ordering — was not handled at all despite being a documented
             query param; now applies it via .order_by(), with a safe
             whitelist so random field names can't be passed in.
          3. pagination — was returning a plain array via
             Response(serializer.data); now uses paginate_queryset() /
             get_paginated_response() so the shape matches the documented
             {count, next, previous, results}, same as the standard list().
          4. FIX (A1): 'q' ab sirf name/description nahi, sku bhi match
             karta h — ?q=ELE-BUL-A1C9 ab us product ko dhoond leta h
             chahe wo string name mei kahin na ho.
          4b. UPDATED (Sep 2026 — search scope change, backend request): SKU
             ab 'q' mein match nahi hota — frontend ka navbar placeholder
             ab sirf "Search by product name or category" kehta hai, is
             liye backend bhi sirf name/category tak scope kar diya gaya
             hai (SKU pehle hi hata diya gaya tha; is round mein
             `description` bhi hata di gayi hai, kyunki frontend ka
             scope sirf do cheezon — product name aur category — tak
             hi limit karna tha, taake koi bhi teesra field match na ho
             jo placeholder se match na kare).
          5. FIX (A1): 'in_stock=false' pehle silently ignore ho raha tha
             (sirf 'true' check hota tha), is liye out-of-stock filter
             kabhi lagta hi nahi tha aur count hamesha poore catalog ka
             aata tha. Ab 'false' explicitly stock<=0 pe filter karta h.
          6. FIX (A1/E3): 'category_id' ab multiple values accept karta h
             — comma-separated (?category_id=5,8) aur repeated
             (?category_id=5&category_id=8) dono formats chalte hain.
          7. NEW (Follow-up v8, item 1): 'status' param — out_of_stock /
             low_stock / healthy — for the Inventory Alerts page. Combines
             with every other filter above in a single request.
        """
        qs = self.get_queryset()

        # 'q' matches product name + category name, typos included
        # (see search.py).
        q = request.query_params.get('q', '').strip()
        if q:
            qs = apply_product_search(qs, q)

        # FIX (Bug 1 / A1 / E3): 'category_id' ab sahi se padha ja raha hai,
        # aur ek se zyada values bhi accept karta h.
        category_id_values = request.query_params.getlist('category_id')
        category_ids = []
        for raw in category_id_values:
            category_ids.extend([v.strip() for v in raw.split(',') if v.strip()])
        if category_ids:
            qs = qs.filter(category_id__in=category_ids).distinct()

        # Price range validation lives in _parse_price_range() so that
        # /search/ and /low-stock/ share exactly the same rules and
        # error messages. See the FIX notes inside that method.
        min_price_value, max_price_value, price_error = self._parse_price_range(request)
        if price_error is not None:
            return price_error

        # NEW (Dec 2026 - sale campaigns): customers filter and sort by
        # the sale price they see; the admin panel by the regular price.
        price_field = 'price'
        if not self._is_admin_request():
            qs = PriceBook().annotate_effective_price(qs)
            price_field = 'effective_price'

        if min_price_value is not None:
            qs = qs.filter(**{f'{price_field}__gte': min_price_value})

        if max_price_value is not None:
            qs = qs.filter(**{f'{price_field}__lte': max_price_value})

        # FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): this filter was
        # still reading the deprecated 'stock' field, which nothing in the
        # codebase writes to anymore (checkout/confirm/cancel/reinstate
        # all only touch total_stock/reserved_stock now), so 'stock' sits
        # frozen at whatever it was on creation and this filter was
        # effectively broken for every real product. available_stock
        # isn't a DB column, so it's expressed with F() instead.
        in_stock = request.query_params.get('in_stock')
        if in_stock is not None:
            if in_stock.lower() == 'true':
                qs = qs.filter(total_stock__gt=F('reserved_stock'))
            elif in_stock.lower() == 'false':
                qs = qs.filter(total_stock__lte=F('reserved_stock'))

        # NEW (Follow-up v8, item 1): 'status' — combined stock-health
        # filter for the admin Inventory Alerts page. Separate from
        # 'in_stock' above (that one only knows zero-vs-not-zero; this one
        # also needs the per-product low_stock_threshold to tell "low" from
        # "healthy" apart), so both params can keep working independently.
        #   out_of_stock -> available_stock == 0
        #   low_stock    -> available_stock > 0 AND available_stock <= low_stock_threshold
        #   healthy      -> available_stock > low_stock_threshold
        # Unknown/garbage values are ignored rather than erroring, same
        # convention as 'ordering' below.
        # FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): same 'stock' ->
        # available_stock (total_stock - reserved_stock) fix as in_stock
        # above.
        # FIX (Frontend audit, Sep 2026): 'status' now accepts 2+ values
        # at once — comma-separated (?status=out_of_stock,low_stock) and
        # repeated (?status=out_of_stock&status=low_stock) both work, the
        # same way category_id already does above — so Inventory Alerts
        # can select multiple status tabs in a single request instead of
        # looping one request per status and merging in the browser.
        status_values = request.query_params.getlist('status')
        statuses = []
        for raw in status_values:
            statuses.extend([v.strip() for v in raw.split(',') if v.strip()])

        if statuses:
            qs = qs.annotate(
                _available_stock=F('total_stock') - F('reserved_stock')
        )
        status_filter = Q()
        if 'out_of_stock' in statuses:
            status_filter |= Q(_available_stock__lte=0)
        if 'low_stock' in statuses:
            status_filter |= Q(
            _available_stock__gt=0,
            _available_stock__lte=F('low_stock_threshold'),
        )
    # FIX: "healthy" aur "in_stock" dono accept karo — frontend jo bhi
    # naam bheje "In Stock" k liye, dono handle ho jayen
        if 'healthy' in statuses or 'in_stock' in statuses:
            status_filter |= Q(_available_stock__gt=F('low_stock_threshold'))

        qs = qs.filter(status_filter)  # FIX: unconditional — empty Q() bhi
                                     # sahi filter hai jab statuses non-empty ho


        # FIX: 'ordering' param ab handle ho raha hai (pehle ignore hota tha).
        # Sirf inhi fields pe ordering allow hai — kisi bhi arbitrary column
        # name se sort karne ki request ko silently ignore kar dete hain
        # taake koi unexpected DB error na aaye.
        allowed_ordering_fields = {
            'created_at', '-created_at',
            'price', '-price',
            'name', '-name',
        }
        ordering = request.query_params.get('ordering')
        if ordering in allowed_ordering_fields:
            if ordering.lstrip('-') == 'price':
                ordering = ordering.replace('price', price_field)
            qs = qs.order_by(ordering, 'id')
        elif q:
            # Exact / partial matches first, then fuzzy ones.
            qs = qs.order_by('_match_rank', '-created_at', 'id')

        # FIX (Bug 2): pagination ab standard list() jaisi hi hai.
        page = self.paginate_queryset(qs)
        if page is not None:
            serializer = ProductListSerializer(
                page, many=True, context=self.get_serializer_context()
            )
            return self.get_paginated_response(serializer.data)

        serializer = ProductListSerializer(
            qs, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='suggestions')
    def suggestions(self, request):
        """
        GET /api/v1/products/suggestions/?q=auto

        NEW (Sep 2026 — navbar search-suggestions bug fix):
        The navbar's type-ahead dropdown was showing products with no
        relation to what the customer typed (e.g. "auto" returning a
        microwave, "machine" returning shoes and a suit). Root cause:
        there was no backend endpoint built for a dropdown at all —
        /search/ exists but returns the full paginated catalog matching
        `q`, not a short ranked list meant for a live dropdown. This is
        a dedicated, lightweight endpoint for that dropdown:
          - only returns products that actually match `q` (name or
            category name) — nothing unrelated is ever returned
          - ranked by relevance: name starts with `q` first, then name
            contains `q`, then category matches
          - capped at 6 results, no pagination — a dropdown doesn't need
            {count, next, previous}, just a short list
          - empty/missing `q` returns an empty list instead of dumping
            the whole catalog into the dropdown

        UPDATED (Sep 2026 — search scope change, backend request): SKU
        removed from matching and from the relevance ranking, to match
        the navbar's "Search by product name or category" placeholder.
        """
        q = request.query_params.get('q', '').strip()
        if not q:
            return Response([])

        qs = apply_product_search(self.get_queryset(), q).order_by(
            '_match_rank', 'name'
        )[:6]

        serializer = ProductListSerializer(
            qs, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='related')
    def related(self, request, pk=None):
        """
        GET /api/v1/products/{id}/related/?limit=4  ("You May Also Like", anyone)

        UPDATED (Dec 2026 - Bug 14): this used to return only products of
        the SAME category (an empty list when the category had a single
        product). It now uses get_recommended_products():
          1. products of related categories (Category.related_categories,
             e.g. Mobile -> Covers, Dress -> Shoes)
          2. the remaining products of the same category
          3. the store's best sellers / newest (the list is never empty)
        The product itself is never included. Same card shape as the
        product list. Not paginated.
        """
        product = self.get_object()
        limit = self._parse_suggestion_limit(request)

        picked = get_recommended_products(
            self.get_queryset(), [product], limit
        )

        serializer = ProductListSerializer(
            picked, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    def _parse_suggestion_limit(self, request):
        try:
            limit = int(request.query_params.get('limit', 4))
        except (TypeError, ValueError):
            limit = 4
        return max(1, min(limit, 12))

    @action(detail=False, methods=['get'], url_path='cart-suggestions')
    def cart_suggestions(self, request):
        """
        GET /api/v1/products/cart-suggestions/?product_ids=63,64&limit=4
        (cart page "You Might Also Like", anyone - guest carts work too)

        NEW (Dec 2026 - Bug 14): looks at ALL products in the cart and
        suggests products (related categories -> same category -> best
        sellers). Products already in the cart are never suggested. If
        product_ids is missing (empty cart) the store's best sellers are
        returned.
        """
        limit = self._parse_suggestion_limit(request)

        ids = []
        for raw in request.query_params.getlist('product_ids'):
            for value in raw.split(','):
                value = value.strip()
                if value.isdigit():
                    ids.append(int(value))

        sources = list(
            Product.objects.filter(pk__in=ids, is_delete=False)
        ) if ids else []

        picked = get_recommended_products(
            self.get_queryset(), sources, limit
        )

        serializer = ProductListSerializer(
            picked, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='low-stock',
            permission_classes=[permissions.IsAuthenticated, IsAdmin])
    def low_stock(self, request):
        """
        GET /api/v1/products/low-stock/ — products at or below their threshold

        FIX (Postman testing — 09 Jul 2026): doc ke mutabiq response mein
        sirf id, name, stock, low_stock_threshold hone chahiye. Pehle ye
        ProductListSerializer use kar raha tha jismein low_stock_threshold
        field hi nahi thi (wo serializer public product listing ke liye
        bana hai), is liye field kabhi response mein aati hi nahi thi.
        Ab isके liye alag, chota LowStockProductSerializer use ho raha hai
        jo sirf doc-required fields return karta hai.

        FIX (Frontend bug report, Sep 2026): the "chota" serializer above
        had no price / category / image / sku / is_active, so the admin
        Products table showed Rs. 0, blank category, no image and "No" on
        website whenever Status = Low Stock was selected. It now returns
        every field ProductListSerializer does (the original 4 doc fields
        are all still there), and this endpoint also accepts
        min_price / max_price / ordering like /products/search/ does.

        FIX (Frontend audit, Sep 2026): this endpoint used to return the
        FULL unpaginated list with no search/category params, so
        selecting "Low Stock" together with a text search or a category
        filter made the frontend download everything and do the
        search-match, category-match, and pagination itself in the
        browser. Now accepts the same q / category_id / page / page_size
        params as /products/search/, applied server-side before the
        Python low-stock comparison below (which still has to happen in
        Python since available_stock/low_stock_threshold isn't a single
        DB column to filter/order by directly).
        """
        # FIX (Frontend bug report, Sep 2026): select_related/prefetch_related
        # added because the serializer below now returns category and
        # primary_image too — without them every row would trigger its own
        # extra DB queries.
        qs = Product.objects.filter(
            is_active=True,
            is_delete=False,
        ).select_related('category').prefetch_related('images')
        # NEW (Oct 2026): card fields without a query per product.
        qs = annotate_card_stats(qs)

        q = request.query_params.get('q', '').strip()
        if q:
            # Same matching rules as /products/search/.
            qs = apply_product_search(qs, q)

        category_id_values = request.query_params.getlist('category_id')
        category_ids = []
        for raw in category_id_values:
            category_ids.extend([v.strip() for v in raw.split(',') if v.strip()])
        if category_ids:
            qs = qs.filter(category_id__in=category_ids)

        # FIX (Frontend bug report, Sep 2026): price range and sorting
        # were completely ignored here, so picking Status = "Low Stock"
        # together with a Price range / Sort on the admin Products page
        # returned EVERY low-stock product, unfiltered and unsorted.
        # Same validation/messages as /products/search/.
        min_price_value, max_price_value, price_error = self._parse_price_range(request)
        if price_error is not None:
            return price_error

        if min_price_value is not None:
            qs = qs.filter(price__gte=min_price_value)

        if max_price_value is not None:
            qs = qs.filter(price__lte=max_price_value)

        # Same whitelist as /products/search/. 'id' is added as a
        # tie-breaker so products with an equal price/name don't jump
        # between pages. The Python list comprehension below keeps the
        # queryset order, so the sort survives the low-stock comparison.
        allowed_ordering_fields = {
            'created_at', '-created_at',
            'price', '-price',
            'name', '-name',
        }
        ordering = request.query_params.get('ordering')
        if ordering in allowed_ordering_fields:
            qs = qs.order_by(ordering, 'id')
        elif q:
            qs = qs.order_by('_match_rank', '-created_at', 'id')

        # FIX (Cross-check, Sep 2026 — PDF Part 2 Item 5): was comparing
        # p.stock (the deprecated field, frozen since nothing updates it
        # anymore) against the threshold, so this endpoint was comparing
        # stale/zero data instead of real stock. Uses available_stock
        # (total_stock - reserved_stock), same as everywhere else post
        # Reserved Stock change.
        low_stock_products = [p for p in qs if p.available_stock <= p.low_stock_threshold]

        # IMPORTANT: pagination is opt-in, gated on `page` actually being
        # sent — same reasoning as CategoryViewSet.list(). This endpoint
        # has two consumers: the small admin-dashboard "red-alert"
        # widget (documented as expecting a plain array, no wrapper) and
        # the fuller Low Stock admin table (which needs search/
        # category_id/pagination and will send page/page_size). Calling
        # paginate_queryset() unconditionally would always return the
        # {count, next, previous, results} shape and silently truncate
        # the dashboard widget to one page — so it's only used when the
        # caller explicitly asks for a page.
        if "page" in request.query_params:
            page = self.paginate_queryset(low_stock_products)
            serializer = LowStockProductSerializer(
                page, many=True, context=self.get_serializer_context()
            )
            return self.get_paginated_response(serializer.data)

        serializer = LowStockProductSerializer(
            low_stock_products, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    # NEW (Oct 2026 — per-color images): validates the optional "color"
    # an image is attached to. It must be a color one of this product's
    # variants really has (so a typo can't create a color that no variant
    # can ever show), and is stored with the variant's own spelling /
    # casing so it always matches. Blank / missing = a general image.
    # Returns (color, error_response_or_None).
    # NEW (Dec 2026 - "new things" #2): product image from a website URL.
    # The server downloads it itself (so browser CORS rules do not matter);
    # the SSRF / size / content-type checks live in
    # apps/categories/remote_image.py.
    def _remote_image_from_request(self, request):
        """Returns (file, None), (None, None) when no image_url was sent,
        or (None, error_response)."""
        url = (request.data.get('image_url') or '').strip()
        if not url:
            return None, None
        try:
            return download_image_from_url(url), None
        except DRFValidationError as exc:
            detail = exc.detail
            message = detail[0] if isinstance(detail, list) and detail else detail
            return None, Response(
                {'error': str(message)}, status=status.HTTP_400_BAD_REQUEST
            )

    def _resolve_image_color(self, product, raw_color):
        raw_color = (raw_color or "").strip()
        if not raw_color:
            return "", None

        canonical = (
            product.variants.filter(is_delete=False, color__iexact=raw_color)
            .values_list("color", flat=True)
            .first()
        )
        if canonical:
            return canonical, None

        available = list(
            product.variants.filter(is_delete=False)
            .exclude(color="")
            .values_list("color", flat=True)
            .distinct()
        )
        hint = (
            f"Available colors: {', '.join(available)}."
            if available
            else "This product has no variants with a color yet — create the color variants first."
        )
        return None, Response(
            {"error": f"'{raw_color}' is not a color of this product. {hint}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=True, methods=['post'], url_path='images',
            permission_classes=[permissions.IsAuthenticated, IsAdmin],
            parser_classes=[MultiPartParser, FormParser])
    def upload_image(self, request, pk=None):
        """
        POST /api/v1/products/{id}/images/ — multipart form, field name: image
        (file) OR image_url (the URL of an image on any website; the server
        downloads it and saves it to Cloudinary).

        Optional form field `color`: attach the image to one color of this
        product (must match a variant color, e.g. "Black"). Leave it out
        for a general image.
        """
        product = self.get_object()
        image_file = request.FILES.get('image')

        if not image_file:
            image_file, error = self._remote_image_from_request(request)
            if error:
                return error

        if not image_file:
            return Response({'error': 'No image file or image_url provided.'}, status=status.HTTP_400_BAD_REQUEST)

        # FIX (Bug 14): clear 400 instead of a server error for a file over 5 MB.
        image_error = get_product_image_error(image_file)
        if image_error:
            return Response(
                {'error': image_error, 'image': [image_error]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        color, error = self._resolve_image_color(product, request.data.get('color'))
        if error:
            return error

        # The first image of each color group (general images count as
        # their own group) becomes that group's primary automatically.
        is_first_image = not product.images.filter(color=color).exists()

        try:
            product_image = ProductImage.objects.create(
                product=product,
                image=image_file,
                color=color,
                is_primary=is_first_image,
            )
        except Exception:
            # Storage (Cloudinary) refused / was unreachable: say so clearly
            # instead of a bare 500.
            import logging
            logging.getLogger(__name__).exception("product image upload failed (product %s)", product.id)
            return Response(
                {'error': 'The image could not be uploaded. Please try again, or use a different image.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(
            ProductImageSerializer(product_image, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['patch', 'delete'], url_path='images/(?P<image_id>[^/.]+)',
            permission_classes=[permissions.IsAuthenticated, IsAdmin])
    def delete_image(self, request, pk=None, image_id=None):
        """
        DELETE /api/v1/products/{id}/images/{image_id}/
        PATCH  /api/v1/products/{id}/images/{image_id}/  body: {"color": "Black"} (or "" for a general image)
        """
        product = self.get_object()
        try:
            image = product.images.get(id=image_id)
        except (ProductImage.DoesNotExist, ValueError):
            return Response({'error': 'Image not found.'}, status=status.HTTP_404_NOT_FOUND)

        if request.method == 'PATCH':
            if 'color' not in request.data:
                return Response(
                    {'error': 'Send "color" (a variant color, or "" for a general image).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            new_color, error = self._resolve_image_color(product, request.data.get('color'))
            if error:
                return error

            old_color = image.color
            if new_color != old_color:
                was_primary = image.is_primary

                # In its new group it is only the primary if that group
                # has none yet.
                image.color = new_color
                image.is_primary = not product.images.filter(
                    color=new_color, is_primary=True
                ).exists()
                image.save(update_fields=['color', 'is_primary'])

                # The group it left needs a primary again.
                if was_primary:
                    next_image = product.images.filter(color=old_color).first()
                    if next_image:
                        next_image.is_primary = True
                        next_image.save(update_fields=['is_primary'])

            return Response(
                ProductImageSerializer(image, context={'request': request}).data
            )

        was_primary = image.is_primary
        color = image.color
        image.delete()

        # If we deleted a primary image, promote another one of the SAME
        # color group automatically.
        if was_primary:
            next_image = product.images.filter(color=color).first()
            if next_image:
                next_image.is_primary = True
                next_image.save()

        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(
        detail=True,
        methods=["post"],
        url_path="stock/adjust",
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def adjust_stock(self, request, pk=None):
        serializer = StockAdjustSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        product = self.get_object()

        # NEW (Oct 2026 — product variants): a product with variants gets
        # its stock from the variants, so it can't be adjusted directly.
        if product.has_variants:
            return Response(
                {
                    "error": (
                        "This product has variants, so its stock is the sum "
                        "of its variants' stock. Adjust a variant's stock "
                        "instead: POST /products/{id}/variants/{variant_id}/stock/adjust/"
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # UPDATED (Oct 2026): request is passed so the audit entry written
        # inside the service records the admin's IP; a rejected adjustment
        # (stock would go below 0) is now a clean 400 like the variant
        # endpoint, and writes nothing.
        try:
            result = adjust_stock_service(
                product=product,
                delta=serializer.validated_data["delta"],
                reason=serializer.validated_data["reason"],
                changed_by=request.user,
                note=serializer.validated_data.get("note", ""),
                request=request,
            )
        except ValueError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result)

    # ============================================================
    # NEW (Oct 2026 — product variants): admin endpoints. Customers
    # don't need their own variants endpoint — active variants come
    # back inside GET /products/{id}/ (see ProductDetailSerializer).
    # ============================================================
    def _product_stock_summary(self, product):
        product.refresh_from_db()
        return {
            "id": product.id,
            "total_stock": product.total_stock,
            "reserved_stock": product.reserved_stock,
            "available_stock": product.total_stock - product.reserved_stock,
        }

    def _log_variant_action(self, request, product, action_name, variant_id, old_data=None, new_data=None):
        # An audit-log hiccup must never undo or break the variant change
        # itself, so it's logged and swallowed.
        try:
            log_admin_action(
                store=product.store,
                user=request.user,
                action=action_name,
                entity="product_variant",
                entity_id=variant_id,
                old_data=old_data,
                new_data=new_data,
                request=request,
            )
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "audit log failed for %s (variant %s)", action_name, variant_id
            )

    def _get_variant(self, product, variant_id):
        try:
            return product.variants.get(id=variant_id, is_delete=False)
        except (ProductVariant.DoesNotExist, ValueError):
            return None

    @action(
        detail=True,
        methods=['get', 'post'],
        url_path='variants',
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def variants(self, request, pk=None):
        """
        GET  /api/v1/products/{id}/variants/  -> every non-deleted variant (admin)
        POST /api/v1/products/{id}/variants/  -> create a variant (admin)

        POST body: color, size (at least one), color_hex (optional),
        price, original_price (optional), purchase_price (required),
        total_stock (starting stock),
        is_active (optional).
        """
        from django.db import transaction

        product = self.get_object()

        if request.method == 'GET':
            qs = product.variants.filter(is_delete=False).order_by('id')
            return Response(
                {
                    "product": self._product_stock_summary(product),
                    "variants": ProductVariantSerializer(
                        qs, many=True, context={'request': request}
                    ).data,
                }
            )

        with transaction.atomic():
            # Lock the product row so two admins can't race the
            # "first variant" switch below.
            product = Product.objects.select_for_update().get(pk=product.pk)
            is_first_variant = not product.has_variants

            # The first variant turns the product from "stock typed in by
            # hand" into "stock = sum of variants". Units reserved by
            # pending orders were reserved against the product itself, so
            # that switch is only safe when nothing is reserved.
            if is_first_variant and product.reserved_stock > 0:
                return Response(
                    {
                        "error": (
                            f"{product.reserved_stock} unit(s) of this product "
                            "are reserved for pending orders. Add variants "
                            "after those orders are paid or cancelled."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # NEW (base variant): store the product as variant #1 before the
            # new one. A validation error below rolls this back too.
            base = None
            if not product.variants.exists():
                base = create_base_variant(
                    product, request.data, self._parse_base_variant(request)
                )

            serializer = ProductVariantWriteSerializer(
                data=request.data,
                context={'request': request, 'product': product},
            )
            serializer.is_valid(raise_exception=True)
            variant = serializer.save(product=product)

            # Once a product has variants, a variant must be chosen to buy
            # it — so cart lines added BEFORE it had variants (no variant
            # picked) can't be valid anymore. Removed from carts here.
            # (With a base variant they were moved to it above.)
            if is_first_variant:
                from apps.cart.models import CartItem

                CartItem.objects.filter(
                    product=product, variant__isnull=True
                ).delete()

            self._record_initial_variant_stock(request, product, variant)

            sync_product_stock_from_variants(
                product,
                changed_by=request.user,
                log=is_first_variant,
                reason='correction',
                note='Stock is now managed by variants',
            )

        if base is not None:
            self._log_variant_action(
                request, product, "create_variant", base.id,
                new_data={
                    "product": product.name,
                    "variant": base.label,
                    "price": str(base.price),
                    "total_stock": base.total_stock,
                },
            )

        self._log_variant_action(
            request, product, "create_variant", variant.id,
            new_data={
                "product": product.name,
                "variant": variant.label,
                "price": str(variant.price),
                "total_stock": variant.total_stock,
            },
        )

        return Response(
            {
                "variant": ProductVariantSerializer(
                    variant, context={'request': request}
                ).data,
                "product": self._product_stock_summary(product),
            },
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=True,
        methods=['put', 'patch', 'delete'],
        url_path=r'variants/(?P<variant_id>[^/.]+)',
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def variant_detail(self, request, pk=None, variant_id=None):
        """
        PUT/PATCH /api/v1/products/{id}/variants/{variant_id}/ -> update
        DELETE    /api/v1/products/{id}/variants/{variant_id}/ -> soft delete

        Stock can't be changed by PUT/PATCH — use the variant stock
        adjust endpoint.
        """
        from django.db import transaction

        product = self.get_object()
        variant = self._get_variant(product, variant_id)
        if variant is None:
            return Response(
                {"error": "Variant not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if request.method == 'DELETE':
            with transaction.atomic():
                variant = ProductVariant.objects.select_for_update().get(pk=variant.pk)

                if variant.reserved_stock > 0:
                    return Response(
                        {
                            "error": (
                                f"{variant.reserved_stock} unit(s) of this "
                                "variant are reserved for pending orders. "
                                "Delete it after those orders are paid or cancelled."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                old_data = {
                    "variant": variant.label,
                    "price": str(variant.price),
                    "total_stock": variant.total_stock,
                }

                variant.is_active = False
                variant.is_delete = True
                variant.save(update_fields=["is_active", "is_delete", "updated_at"])

                # A deleted variant can't be bought anymore, so it
                # disappears from every customer's cart right away — same
                # thing perform_destroy does for a deleted product (the
                # soft delete never fires CartItem's CASCADE).
                from apps.cart.models import CartItem

                CartItem.objects.filter(variant=variant).delete()

                sync_product_stock_from_variants(
                    product,
                    changed_by=request.user,
                    log=True,
                    reason='correction',
                    note=f'Variant deleted: {variant.label}',
                )

            self._log_variant_action(
                request, product, "delete_variant", variant.id, old_data=old_data,
            )

            return Response(
                {"product": self._product_stock_summary(product)},
                status=status.HTTP_200_OK,
            )

        partial = request.method == 'PATCH'
        old_color = variant.color
        old_data = {
            "variant": variant.label,
            "price": str(variant.price),
            "is_active": variant.is_active,
        }

        with transaction.atomic():
            serializer = ProductVariantWriteSerializer(
                variant,
                data=request.data,
                partial=partial,
                context={'request': request, 'product': product},
            )
            serializer.is_valid(raise_exception=True)
            variant = serializer.save()

            # NEW (Oct 2026 — per-color images): renaming a color
            # ("Blck" -> "Black") must carry that color's images with it,
            # otherwise they would be left pointing at a color nothing
            # uses anymore. Only done when this was the LAST variant still
            # using the old color — if other variants keep it, its images
            # stay where they are.
            if (
                old_color
                and variant.color.lower() != old_color.lower()
                and not product.variants.filter(
                    is_delete=False, color__iexact=old_color
                ).exists()
            ):
                product.images.filter(color__iexact=old_color).update(
                    color=variant.color
                )

            # is_active changes which variants count toward the
            # product's stock total.
            sync_product_stock_from_variants(product)

        self._log_variant_action(
            request, product, "update_variant", variant.id,
            old_data=old_data,
            new_data={
                "variant": variant.label,
                "price": str(variant.price),
                "is_active": variant.is_active,
            },
        )

        return Response(
            {
                "variant": ProductVariantSerializer(
                    variant, context={'request': request}
                ).data,
                "product": self._product_stock_summary(product),
            }
        )

    @action(
        detail=True,
        methods=['post'],
        url_path=r'variants/(?P<variant_id>[^/.]+)/stock/adjust',
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def adjust_variant_stock(self, request, pk=None, variant_id=None):
        """
        POST /api/v1/products/{id}/variants/{variant_id}/stock/adjust/
        Same body as the product stock adjust: delta, reason, note.
        """
        product = self.get_object()
        variant = self._get_variant(product, variant_id)
        if variant is None:
            return Response(
                {"error": "Variant not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = StockAdjustSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            result = adjust_variant_stock_service(
                variant=variant,
                delta=serializer.validated_data["delta"],
                reason=serializer.validated_data["reason"],
                changed_by=request.user,
                note=serializer.validated_data.get("note", ""),
            )
        except ValueError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result)

    @action(
        detail=True,
        methods=['put'],
        url_path='images/(?P<image_id>[^/.]+)/set-primary',
        permission_classes=[permissions.IsAuthenticated, IsAdmin]
    )
    def set_primary_image(self, request, pk=None, image_id=None):
        """
        PUT /api/v1/products/{id}/images/{image_id}/set-primary/
        """
        product = self.get_object()

        try:
            image = product.images.get(id=image_id)
        except ProductImage.DoesNotExist:
            return Response(
                {"error": "Image not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Remove primary flag from the images of the SAME color group
        # only (UPDATED Oct 2026 — per-color images; for a product with no
        # colors this is every image, exactly as before).
        product.images.filter(color=image.color).update(is_primary=False)

        # Make selected image primary
        image.is_primary = True
        image.save()

        return Response(
            {
                "message": "Primary image updated.",
                "image_id": image.id,
            },
            status=status.HTTP_200_OK,
        )

    @action(
        detail=False,
        methods=["get"],
        url_path="check-name",
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def check_name(self, request):
        """
        GET /api/v1/products/check-name/?name=Perfume&exclude_id=15

        Checks whether a product name already exists.

        Matching:
        - case-insensitive
        - trimmed
        - exclude_id ignored when editing the same product
        """
        name = request.query_params.get("name")

        if name is None:
            return Response(
                {"detail": "name query parameter is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        name = name.strip()

        if not name:
            return Response(
                {"detail": "name query parameter cannot be empty."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX (Consistency check while documenting soft-delete name/SKU
        # reuse, Sep 2026): scoped to is_delete=False to match the real
        # create/update uniqueness check — otherwise this endpoint could
        # say a name is "taken" for a soft-deleted product, even though
        # creating it would actually succeed.
        qs = Product.objects.filter(name__iexact=name, is_delete=False)

        exclude_id = request.query_params.get("exclude_id")

        if exclude_id:
            qs = qs.exclude(pk=exclude_id)

        return Response(
            {"exists": qs.exists()},
            status=status.HTTP_200_OK,
        )

    @action(
        detail=False,
        methods=["get"],
        url_path="check-sku",
        permission_classes=[permissions.IsAuthenticated, IsAdmin],
    )
    def check_sku(self, request):
        """
        GET /api/v1/products/check-sku/?sku=SKU123&exclude_id=15

        Checks whether a product SKU already exists.

        Matching:
        - exact stored value
        - case-sensitive
        - exclude_id ignored when editing the same product
        """
        sku = request.query_params.get("sku")

        if sku is None:
            return Response(
                {"detail": "sku query parameter is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sku = sku.strip()

        if not sku:
            return Response(
                {"detail": "sku query parameter cannot be empty."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX (Consistency check while documenting soft-delete name/SKU
        # reuse, Sep 2026): scoped to is_delete=False to match the real
        # create/update uniqueness check — otherwise this endpoint could
        # say a SKU is "taken" for a soft-deleted product, even though
        # creating it would actually succeed.
        qs = Product.objects.filter(sku=sku, is_delete=False)

        exclude_id = request.query_params.get("exclude_id")

        if exclude_id:
            qs = qs.exclude(pk=exclude_id)

        return Response(
            {"exists": qs.exists()},
            status=status.HTTP_200_OK,
        )
