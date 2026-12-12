# PATH: apps/orders/urls.py

from django.urls import path

from .views import (
    AdminOrderDetailView,
    CheckoutView,
    CheckoutPrefillView,
    SaveAddressView,
    OrderListView,
    OrderDetailView,
    OrderCancelView,
    OrderTrackView,
    AdminOrderListView,
    AdminOrderStatusUpdateView,
    AdminOrderFilterView,
)
from .customer_stats_views import (
    MyDashboardSummaryView,
    MyOrderStatsView,
    MyOrderStatusCountsView,
)
from .otp_views import SendCheckoutOTPView, VerifyCheckoutOTPView
# NEW (Dec 2026 - refund flow + guest admin tools)
from .refund_views import AdminCompleteRefundView, AdminPendingRefundsView
from .admin_guest_views import AdminFixGuestEmailView, AdminResendGuestLinkView
# NEW (Dec 2026 - guest checkout)
from .guest_checkout import (
    GuestCheckoutView,
    GuestOrderAccessView,
    GuestOrderLinkRequestView,
    GuestResendSetPasswordView,
)
from .return_views import (
    CreateReturnView,
    ReturnListView,
    ReturnDetailView,
    AdminReturnStatusUpdateView,
)
from .complaint_views import (
    CreateComplaintView,
    ComplaintDetailView,
    ComplaintMessageView,
    ComplaintOpenCountView,
    AdminComplaintStatusUpdateView,
    AdminComplaintRespondView,
)
# NEW (Sep 2026 — Bulk Actions): real bulk endpoints for admin pages.
from .bulk_views import (
    AdminOrderBulkStatusUpdateView,
    AdminReturnBulkStatusUpdateView,
    AdminComplaintBulkStatusUpdateView,
)


# Mount at /api/v1/orders/
urlpatterns = [
    path("checkout/", CheckoutView.as_view(), name="checkout"),
    # NEW (Dec 2026 - guest checkout). Kept above the "<str:order_number>/"
    # patterns below on purpose.
    path("guest/checkout/", GuestCheckoutView.as_view(), name="guest-checkout"),
    path(
        "guest/resend-set-password/",
        GuestResendSetPasswordView.as_view(),
        name="guest-resend-set-password",
    ),
    path(
        "guest/order-link/",
        GuestOrderLinkRequestView.as_view(),
        name="guest-order-link",
    ),
    path("guest/access/", GuestOrderAccessView.as_view(), name="guest-order-access"),
    path(
        "checkout/prefill/",
        CheckoutPrefillView.as_view(),
        name="checkout-prefill",
    ),
    # NEW (Sep 2026 — Checkout OTP verification): must be called, in this
    # order, before POST checkout/ will succeed.
    path(
        "checkout/send-otp/",
        SendCheckoutOTPView.as_view(),
        name="checkout-send-otp",
    ),
    path(
        "checkout/verify-otp/",
        VerifyCheckoutOTPView.as_view(),
        name="checkout-verify-otp",
    ),
    path(
        "save-address/",
        SaveAddressView.as_view(),
        name="save-address",
    ),
    # NEW (Sep 2026): must stay ABOVE "<str:order_number>/" below — since
    # that pattern matches any string, "stats/" would otherwise be
    # swallowed by it and never reach MyOrderStatsView.
    path("stats/", MyOrderStatsView.as_view(), name="order-stats"),
    # NEW (Dec 2026): full dashboard insights (orders, payments, returns,
    # complaints) - also must stay ABOVE "<str:order_number>/".
    path(
        "dashboard-summary/",
        MyDashboardSummaryView.as_view(),
        name="order-dashboard-summary",
    ),
    # NEW (Dec 2026): My Orders tab counts - must also stay ABOVE
    # "<str:order_number>/" for the same reason as "stats/" above.
    path(
        "status-counts/",
        MyOrderStatusCountsView.as_view(),
        name="order-status-counts",
    ),
    path("", OrderListView.as_view(), name="order-list"),
    path(
        "<str:order_number>/",
        OrderDetailView.as_view(),
        name="order-detail",
    ),
    path(
        "<str:order_number>/cancel/",
        OrderCancelView.as_view(),
        name="order-cancel",
    ),
    path(
        "<str:order_number>/track/",
        OrderTrackView.as_view(),
        name="order-track",
    ),
    path(
        "<str:order_number>/return/",
        CreateReturnView.as_view(),
        name="order-return-create",
    ),
]


# Mount at /api/v1/admin/orders/
admin_order_urlpatterns = [
    path("", AdminOrderListView.as_view(), name="admin-order-list"),
    # NEW (Sep 2026 — Bulk Actions): must stay ABOVE "<str:order_number>/"
    # below — that pattern matches any single string, so "bulk-status/"
    # would otherwise be swallowed by it (same reason "filter/" is above).
    path(
        "bulk-status/",
        AdminOrderBulkStatusUpdateView.as_view(),
        name="admin-order-bulk-status",
    ),
    path(
        "filter/",
        AdminOrderFilterView.as_view(),
        name="admin-order-filter",
    ),
    # NEW (Dec 2026 - refund flow): above "<str:order_number>/" on purpose.
    path(
        "refunds/pending/",
        AdminPendingRefundsView.as_view(),
        name="admin-refunds-pending",
    ),
    path(
        "<str:order_number>/refund/",
        AdminCompleteRefundView.as_view(),
        name="admin-order-refund",
    ),
    # NEW (Dec 2026 - guest checkout admin tools)
    path(
        "<str:order_number>/resend-link/",
        AdminResendGuestLinkView.as_view(),
        name="admin-order-resend-link",
    ),
    path(
        "<str:order_number>/guest-email/",
        AdminFixGuestEmailView.as_view(),
        name="admin-order-guest-email",
    ),
    path(
        "<str:order_number>/",
        AdminOrderDetailView.as_view(),
        name="admin-order-detail",
    ),
    path(
        "<str:order_number>/status/",
        AdminOrderStatusUpdateView.as_view(),
        name="admin-order-status",
    ),
]


# Mount at /api/v1/returns/
return_urlpatterns = [
    path("", ReturnListView.as_view(), name="return-list"),
    path("<int:pk>/", ReturnDetailView.as_view(), name="return-detail"),
]


# Mount at /api/v1/admin/returns/
admin_return_urlpatterns = [
    # NEW (Sep 2026 — Bulk Actions): approve/reject many returns at once.
    path(
        "bulk-status/",
        AdminReturnBulkStatusUpdateView.as_view(),
        name="admin-return-bulk-status",
    ),
    path(
        "<int:pk>/status/",
        AdminReturnStatusUpdateView.as_view(),
        name="admin-return-status",
    ),
]


# Mount at /api/v1/complaints/
complaint_urlpatterns = [
    path("", CreateComplaintView.as_view(), name="complaint-create-list"),
    # NEW (Sep 2026 — Support Tickets open-count badge): must stay ABOVE
    # "<int:pk>/" below for the same reason "stats/" stays above
    # "<str:order_number>/" in urlpatterns — a literal path segment has
    # to be matched before a dynamic one that could otherwise shadow it.
    path(
        "open-count/",
        ComplaintOpenCountView.as_view(),
        name="complaint-open-count",
    ),
    path(
        "<int:pk>/",
        ComplaintDetailView.as_view(),
        name="complaint-detail",
    ),
    path(
        "<int:pk>/messages/",
        ComplaintMessageView.as_view(),
        name="complaint-message-create",
    ),
]


# Mount at /api/v1/admin/complaints/
admin_complaint_urlpatterns = [
    # NEW (Sep 2026 — Bulk Actions): update status of many complaints at once.
    path(
        "bulk-status/",
        AdminComplaintBulkStatusUpdateView.as_view(),
        name="admin-complaint-bulk-status",
    ),
    path(
        "<int:pk>/status/",
        AdminComplaintStatusUpdateView.as_view(),
        name="admin-complaint-status",
    ),
    path(
        "<int:pk>/respond/",
        AdminComplaintRespondView.as_view(),
        name="admin-complaint-respond",
    ),
]