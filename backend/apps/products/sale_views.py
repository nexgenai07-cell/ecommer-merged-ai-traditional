# PATH: apps/products/sale_views.py
#
# Admin:
#   GET/POST          /api/v1/products/sales/            (?status=&search=)
#   GET/PATCH/DELETE  /api/v1/products/sales/{id}/
#   POST              /api/v1/products/sales/{id}/products/              add / update one product
#   DELETE            /api/v1/products/sales/{id}/products/{product_id}/ remove one product
# Public:
#   GET /api/v1/products/sales/active/            home page section (?limit=12)
#   GET /api/v1/products/sales/active/products/   "Shop the Sale" page (?sale_id=&page=)

import logging

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ai.audit import log_manual_admin_action as log_admin_action
from apps.notifications.live_events import push, PUBLIC_GROUP
from apps.users.permissions import IsAdmin
from core.pagination import StandardResultsPagination

from .card_stats import annotate_card_stats
from .models import Product, Sale, SaleItem
from .pricing import PriceBook
from .sale_serializers import (
    SaleItemWriteSerializer,
    SaleSerializer,
    public_sale,
    resolve_items,
)
from .serializers import ProductListSerializer

logger = logging.getLogger(__name__)


# Tells open storefronts to reload the sale section and prices.
#
# UPDATED (Bug 13): the event now says WHAT happened (action / active / dates
# / product_ids), every product in the sale also gets a product_detail_update
# so open product pages and lists re-read their price, and customers who have
# one of those products in their cart get cart_price_update.
MAX_SALE_PRODUCT_PUSH = 200


def broadcast_sale(sale, action="updated"):
    def send():
        try:
            from .signals import broadcast_product_detail, notify_carts_price_changed

            product_ids = []
            if sale.scope == "products":
                product_ids = list(
                    sale.items.values_list("product_id", flat=True)[:MAX_SALE_PRODUCT_PUSH]
                )
            push(
                PUBLIC_GROUP,
                "sale_update",
                {
                    "sale_id": sale.id,
                    "store_id": sale.store_id,
                    "action": action,
                    "scope": sale.scope,
                    "is_active": bool(sale.is_active and not sale.is_delete),
                    "starts_at": sale.starts_at.isoformat() if sale.starts_at else None,
                    "ends_at": sale.ends_at.isoformat() if sale.ends_at else None,
                    "product_ids": product_ids,
                },
            )
            for product_id in product_ids:
                broadcast_product_detail(product_id, sale.store_id)
            # Customers who have an affected product in their cart: selected
            # products, every product of the selected categories, or (whole
            # store) every product in any cart.
            if sale.scope == "products":
                notify_carts_price_changed(product_ids, "sale_changed")
            elif sale.scope == "categories":
                notify_carts_price_changed(
                    reason="sale_changed",
                    category_ids=list(sale.categories.values_list("id", flat=True)),
                )
            else:
                notify_carts_price_changed(reason="sale_changed", all_products=True)
        except Exception:
            logger.exception("sale live push failed for sale %s", sale.id)

    transaction.on_commit(send)


class SaleViewSet(viewsets.ModelViewSet):
    serializer_class = SaleSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdmin]
    pagination_class = StandardResultsPagination
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]

    def get_queryset(self):
        qs = (
            Sale.objects.filter(is_delete=False, store__admins=self.request.user)
            .prefetch_related("categories", "items__product")
            .order_by("-created_at")
        )
        params = self.request.query_params
        if params.get("search"):
            qs = qs.filter(name__icontains=params["search"])

        now = timezone.now()
        wanted = params.get("status")
        if wanted == "live":
            qs = qs.filter(is_active=True, starts_at__lte=now, ends_at__gt=now)
        elif wanted == "scheduled":
            qs = qs.filter(is_active=True, starts_at__gt=now)
        elif wanted == "paused":
            qs = qs.filter(is_active=False, ends_at__gt=now)
        elif wanted == "ended":
            qs = qs.filter(ends_at__lte=now)
        return qs

    def _log(self, sale, action_name):
        # create_sale / update_sale / delete_sale -> created / updated / deleted
        live_action = {"create_sale": "created", "delete_sale": "deleted"}.get(action_name, "updated")
        log_admin_action(
            store=sale.store,
            user=self.request.user,
            action=action_name,
            entity="sale",
            entity_id=sale.id,
            new_data={
                "name": sale.name,
                "discount_type": sale.discount_type,
                "discount_value": str(sale.discount_value),
                "scope": sale.scope,
                "starts_at": sale.starts_at.isoformat(),
                "ends_at": sale.ends_at.isoformat(),
                "is_active": sale.is_active,
                "allow_coupons": sale.allow_coupons,
            },
            request=self.request,
        )
        broadcast_sale(sale, live_action)

    def perform_create(self, serializer):
        self._log(serializer.save(), "create_sale")

    def perform_update(self, serializer):
        self._log(serializer.save(), "update_sale")

    # Soft delete, same as products / coupons.
    def perform_destroy(self, instance):
        instance.is_active = False
        instance.is_delete = True
        instance.save(update_fields=["is_active", "is_delete", "updated_at"])
        self._log(instance, "delete_sale")

    # "Add to sale" button on a single product.
    @action(detail=True, methods=["post"], url_path="products")
    def add_product(self, request, pk=None):
        sale = self.get_object()
        if sale.scope != "products":
            return Response(
                {"error": "This sale is not a 'selected products' sale."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        row = SaleItemWriteSerializer(data=request.data)
        row.is_valid(raise_exception=True)
        [(product, value)] = resolve_items(
            [row.validated_data],
            store=sale.store,
            discount_type=sale.discount_type,
            default_value=sale.discount_value,
        )
        SaleItem.objects.update_or_create(
            sale=sale, product=product, defaults={"discount_value": value}
        )
        self._log(sale, "update_sale")
        return Response(self.get_serializer(self.get_queryset().get(pk=sale.pk)).data)

    @action(detail=True, methods=["delete"], url_path=r"products/(?P<product_id>\d+)")
    def remove_product(self, request, pk=None, product_id=None):
        sale = self.get_object()
        deleted, _ = sale.items.filter(product_id=product_id).delete()
        if not deleted:
            return Response(
                {"error": "This product is not in the sale."},
                status=status.HTTP_404_NOT_FOUND,
            )
        self._log(sale, "update_sale")
        return Response(status=status.HTTP_204_NO_CONTENT)


def sellable_products():
    return (
        Product.objects.filter(is_delete=False, is_active=True)
        .select_related("category")
        .prefetch_related("images")
    )


def max_percent(book, sale):
    products = book.filter_products(
        Product.objects.filter(is_delete=False, is_active=True), [sale]
    ).only("id", "price", "store_id", "category_id")
    return max((book.quote(p, sale=sale).percent_off for p in products), default=0)


# Only products that really get a cheaper price, in stock first.
def sale_product_list(book, sales):
    qs = book.filter_products(sellable_products(), sales)
    qs = annotate_card_stats(qs).filter(total_stock__gt=F("reserved_stock"))
    qs = qs.order_by("-_card_total_sold", "-created_at")
    return [p for p in qs if book.quote(p).sale is not None]


class ActiveSaleView(APIView):
    """
    Home page section. When nothing is live: sale=null, products=[] -
    the frontend hides the whole section.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        try:
            limit = min(max(int(request.query_params.get("limit", 12)), 1), 50)
        except ValueError:
            limit = 12

        book = PriceBook()
        sales, hero, products = [], None, []
        # Priority order; a sale with nothing to sell is not shown.
        for sale in book.sales:
            found = sale_product_list(book, [sale])
            if not found:
                continue
            data = public_sale(sale, max_percent(book, sale))
            sales.append(data)
            if hero is None:
                hero, products = data, found[:limit]

        context = {"request": request, "price_book": book}
        return Response(
            {
                "server_time": serializers.DateTimeField().to_representation(book.now),
                "sale": hero,
                "sales": sales,
                "products": ProductListSerializer(products, many=True, context=context).data,
            }
        )


class ActiveSaleProductsView(APIView):
    """All products on sale (or in one sale with ?sale_id=), paginated."""

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        book = PriceBook()
        sales = book.sales
        sale_id = request.query_params.get("sale_id")
        if sale_id:
            sales = [s for s in sales if str(s.id) == sale_id]

        paginator = StandardResultsPagination()
        page = paginator.paginate_queryset(sale_product_list(book, sales), request, view=self)
        context = {"request": request, "price_book": book}
        return paginator.get_paginated_response(
            ProductListSerializer(page, many=True, context=context).data
        )