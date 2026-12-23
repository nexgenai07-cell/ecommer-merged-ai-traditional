# PATH: apps/payments/qr_filters.py
#
# ONE shared place for "which QR payments does the admin want to see".
# Used by BOTH the QR Payments page list (qr_admin_views.py) and the CSV
# export (analytics/dashboard_views.py, ?type=qr_payments), so what you
# export is always exactly what is filtered on screen - the same rule the
# other admin pages follow.
#
# Only QR payments whose customer actually SUBMITTED a proof are listed
# (qr_submitted_at is set). Orders that are still waiting for the customer
# to upload a proof have nothing for the admin to review, so they are not
# rows (they are counted separately as "awaiting_proof" in the stats).

from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, Q, Sum
from rest_framework.exceptions import ValidationError

from apps.orders.models import Payment

# status values the page can send -> real Payment.status value.
# "approved" / "pending" are accepted aliases (what admins call them).
# "all" (or nothing / anything unknown) = no status filter.
STATUS_ALIASES = {
    "under_review": "under_review",
    "pending": "under_review",
    "pending_review": "under_review",
    "paid": "paid",
    "approved": "paid",
    "rejected": "rejected",
    "refunded": "refunded",
    "refund_pending": "refund_pending",
}

# ordering param -> real ordering. Fixed whitelist so no arbitrary column
# name can be passed in. Default is newest submission first.
ORDERING_MAP = {
    "submitted_at": "qr_submitted_at",
    "-submitted_at": "-qr_submitted_at",
    "amount": "order__total_amount",
    "-amount": "-order__total_amount",
    "customer_name": "order__customer__name",
    "-customer_name": "-order__customer__name",
}
DEFAULT_ORDERING = "-qr_submitted_at"


def base_qr_queryset():
    """Every QR payment that has a submitted proof, with related rows
    loaded so a page of results needs no extra queries."""
    return (
        Payment.objects.filter(
            payment_method="qr",
            qr_submitted_at__isnull=False,
        )
        .select_related("order", "order__customer", "order__customer__user")
    )


def _parse_amount(params, key):
    raw = (params.get(key) or "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValidationError({key: "Must be a valid number."})
    if not value.is_finite() or value < 0:
        raise ValidationError({key: "Must be a valid non-negative number."})
    return value


def _parse_bool(params, key):
    raw = (params.get(key) or "").strip().lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return None


def _parse_time(params, key):
    raw = (params.get(key) or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%H:%M").time()
    except ValueError:
        raise ValidationError({key: "Use 24-hour HH:MM, e.g. 14:30."})


def _filter_submitted(qs, params, start_date, end_date):
    """One continuous window: start_date start_time -> end_date end_time,
    in Pakistan time (what the wallet / bank app shows)."""
    start_time = _parse_time(params, "start_time")
    end_time = _parse_time(params, "end_time")
    if start_time and not start_date:
        raise ValidationError({"start_time": "Select a start date too."})
    if end_time and not end_date:
        raise ValidationError({"end_time": "Select an end date too."})

    zone = ZoneInfo(getattr(settings, "QR_REPORT_TIME_ZONE", "Asia/Karachi"))
    start = end = None
    if start_date:
        start = datetime.combine(start_date, start_time or time.min, tzinfo=zone)
        qs = qs.filter(qr_submitted_at__gte=start)
    if end_date:
        if end_time:
            end = datetime.combine(end_date, end_time, tzinfo=zone) + timedelta(minutes=1)
        else:
            end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=zone)
        qs = qs.filter(qr_submitted_at__lt=end)
    if start and end and start >= end:
        raise ValidationError({"end_time": "End must be after start."})
    return qs


def apply_qr_filters(qs, params, start_date=None, end_date=None):
    """
    params: request.query_params
    start_date / end_date: already-validated date objects (or None),
    compared against the day the proof was submitted.

    Supported params:
      status      under_review | paid | rejected | refunded | all
                  (aliases: pending, approved)
      account     payment account id | none (not recorded)
      account_method   easypaisa | jazzcash | bank
      start_time / end_time   HH:MM, together with start_date / end_date
      search      order number, customer name / phone / email,
                  transaction id
      min_amount / max_amount   on the order total
      duplicate   true | false   (duplicate-proof warning flag)
      ordering    submitted_at | amount | customer_name (prefix - = desc)
    """
    # 1. status
    status_param = (params.get("status") or "").strip().lower()
    real_status = STATUS_ALIASES.get(status_param)
    if real_status:
        qs = qs.filter(status=real_status)

    # 2. search
    search = (params.get("search") or "").strip()
    if search:
        qs = qs.filter(
            Q(order__order_number__icontains=search)
            | Q(order__customer__name__icontains=search)
            | Q(order__customer__phone__icontains=search)
            | Q(order__customer__email__icontains=search)
            # UPDATED (Oct 2026): the page now shows the account's name /
            # phone (customer_info.py), so search must match those too.
            | Q(order__customer__user__name__icontains=search)
            | Q(order__customer__user__phone__icontains=search)
            | Q(order__contact_phone__icontains=search)
            | Q(qr_transaction_id__icontains=search)
        )

    # 3. date + time range (when the proof was submitted)
    qs = _filter_submitted(qs, params, start_date, end_date)

    # account the customer paid into
    method = (params.get("account_method") or "").strip().lower()
    if method in ("easypaisa", "jazzcash", "bank"):
        qs = qs.filter(paid_to_method=method)
    account = (params.get("account") or "").strip().lower()
    if account == "none":
        qs = qs.filter(paid_to_method="")
    elif account.isdigit():
        qs = qs.filter(paid_to_account_id=int(account))
    elif account and account != "all":
        raise ValidationError({"account": "Send an account id or 'none'."})

    # 4. amount range
    min_amount = _parse_amount(params, "min_amount")
    max_amount = _parse_amount(params, "max_amount")
    if min_amount is not None and max_amount is not None and min_amount > max_amount:
        raise ValidationError({"min_amount": "min_amount cannot be greater than max_amount."})
    if min_amount is not None:
        qs = qs.filter(order__total_amount__gte=min_amount)
    if max_amount is not None:
        qs = qs.filter(order__total_amount__lte=max_amount)

    # 5. duplicate-proof warning
    duplicate = _parse_bool(params, "duplicate")
    if duplicate is not None:
        qs = qs.filter(qr_duplicate_warning=duplicate)

    # 6. ordering (whitelist; "-id" keeps equal values in a stable order)
    ordering = ORDERING_MAP.get(params.get("ordering"), DEFAULT_ORDERING)
    return qs.order_by(ordering, "-id")

# NEW: what "approve all filtered" may approve. Possible duplicates are left
# out on purpose - they are reviewed one by one.
def approvable(qs):
    return qs.filter(
        status="under_review",
        qr_duplicate_warning=False,
        order__status__in=("pending_payment", "on_hold"),
    )


def summarize(qs):
    """Totals of the WHOLE filtered list, not only the visible page."""
    def _totals(part):
        row = part.order_by().aggregate(n=Count("id"), total=Sum("order__total_amount"))
        return row["n"], str((row["total"] or Decimal("0")).quantize(Decimal("0.01")))

    count, total = _totals(qs)
    pending_count, pending_total = _totals(qs.filter(status="under_review"))
    duplicate_count, duplicate_total = _totals(
        qs.filter(status="under_review", qr_duplicate_warning=True)
    )
    ok_count, ok_total = _totals(approvable(qs))
    return {
        "count": count,
        "total_amount": total,
        "under_review_count": pending_count,
        "under_review_amount": pending_total,
        "duplicate_count": duplicate_count,
        "duplicate_amount": duplicate_total,
        "approvable_count": ok_count,
        "approvable_amount": ok_total,
    }
