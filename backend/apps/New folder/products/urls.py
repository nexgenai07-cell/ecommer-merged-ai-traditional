# PATH: apps/products/urls.py

from rest_framework.routers import DefaultRouter
from django.urls import path

from .views import ProductViewSet
from .bulk_views import ProductBulkDeleteView
from .sale_views import SaleViewSet, ActiveSaleView, ActiveSaleProductsView

router = DefaultRouter()
router.register('', ProductViewSet, basename='product')

# NEW (Sep 2026 — Bulk Actions): "bulk-delete/" must come BEFORE the router
# urls — the router's "<pk>/" pattern matches any single string, so it
# would otherwise swallow "bulk-delete/".
# NEW (Dec 2026 - sale campaigns): same rule - these must come before the
# product router, otherwise "<pk>/" would swallow "sales/".
sale_list = SaleViewSet.as_view({'get': 'list', 'post': 'create'})
sale_detail = SaleViewSet.as_view({
    'get': 'retrieve', 'put': 'update', 'patch': 'partial_update', 'delete': 'destroy',
})

urlpatterns = [
    path('sales/', sale_list, name='sale-list'),
    path('sales/active/', ActiveSaleView.as_view(), name='sale-active'),
    path('sales/active/products/', ActiveSaleProductsView.as_view(), name='sale-active-products'),
    path('sales/<int:pk>/', sale_detail, name='sale-detail'),
    path('sales/<int:pk>/products/', SaleViewSet.as_view({'post': 'add_product'}), name='sale-add-product'),
    path('sales/<int:pk>/products/<int:product_id>/', SaleViewSet.as_view({'delete': 'remove_product'}), name='sale-remove-product'),
    path(
        'bulk-delete/',
        ProductBulkDeleteView.as_view(),
        name='product-bulk-delete',
    ),
] + router.urls