# PATH: apps/notifications/counts.py
#
# NEW (Dec 2026 - sidebar unread counts). The ONE place that decides
#   (a) which notifications an account may see, and
#   (b) how unread counts per type / per section are calculated.
# views.py, the new endpoints and the WebSocket "notification_counts"
# event all use these two functions, so every number always agrees.

from django.db.models import Count, Q

from .live_events import push, user_group
from .models import Notification


def visible_notifications(user):
    """
    Every notification visible to this account (same rules as before; moved
    here from NotificationViewSet.get_base_queryset so it can be reused).

    - Admin/staff: only notifications addressed to their own account.
      "promotion" is what an admin SENDS to customers, so it is never part
      of an admin's inbox. Broadcasts (user=null) are never visible.
    - Customer: own notifications + broadcasts created on/after the day
      the customer registered (new customers must not see old broadcasts).
    Read state is per account because each row belongs to one user (a
    broadcast row is the only shared one, and only customers see it).
    """
    if getattr(user, "role", None) != "customer":
        return (
            Notification.objects.filter(user=user)
            .exclude(type="promotion")
            .order_by("-created_at")
        )

    return Notification.objects.filter(
        Q(user=user) | Q(user__isnull=True, created_at__gte=user.created_at)
    ).order_by("-created_at")


def unread_summary(user):
    """
    ONE grouped query (COUNT ... GROUP BY type, section) - nothing is loaded
    into Python. Returns:
        {"unread_count": int,
         "unread_by_type": {order, promotion, system},
         "unread_by_section": {orders, returns, complaints, qr_payments, other}}
    All keys are always present (0 when empty) and the section values always
    add up to unread_count.
    """
    rows = (
        visible_notifications(user)
        .filter(is_read=False)
        .order_by()  # drop the default ordering, otherwise it joins GROUP BY
        .values("type", "section")
        .annotate(n=Count("id"))
    )

    by_type = {value: 0 for value, _label in Notification.TYPE_CHOICES}
    by_section = {key: 0 for key in Notification.SECTION_KEYS}

    for row in rows:
        if row["type"] in by_type:
            by_type[row["type"]] += row["n"]
        # A blank/unknown section can never be counted outside the five keys.
        section = row["section"] if row["section"] in by_section else "other"
        by_section[section] += row["n"]

    return {
        "unread_count": sum(by_section.values()),
        "unread_by_type": by_type,
        "unread_by_section": by_section,
    }


def push_counts(user, summary=None):
    """
    NEW (Dec 2026): sends ONE "notification_counts" WebSocket event to this
    account only (every open tab/device of it), so all badges stay in sync
    after a read action. Never raises (live_events.push is fail-safe) - a
    live-update problem must never break the actual mark-as-read call.
    Pass `summary` if the caller already has it, to skip a second query.
    """
    try:
        if summary is None:
            summary = unread_summary(user)
        push(
            user_group(user.id),
            "notification_counts",
            {
                "unread_count": summary["unread_count"],
                "unread_by_section": summary["unread_by_section"],
            },
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "notification_counts push failed for user %s", getattr(user, "id", None)
        )