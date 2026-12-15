# PATH: apps/notifications/views.py

from django.contrib.auth import get_user_model
from django.db.models import Max, Q
from rest_framework import viewsets, permissions, mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from core.pagination import StandardResultsPagination
from .models import Notification
from .serializers import NotificationSerializer
from .utils import create_notification
from .customer_names import customer_names_for
from .counts import visible_notifications, unread_summary, push_counts
from apps.ai.audit import log_manual_admin_action as log_admin_action
from .email_broadcast import get_email_recipients, send_notification_email
from apps.users.permissions import IsAdmin


class NotificationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    GET  /api/v1/notifications/                 -> list current user's notifications
    GET  /api/v1/notifications/{id}/             -> retrieve a single notification
    PUT  /api/v1/notifications/{id}/read/        -> mark one as read
    POST /api/v1/notifications/mark-all-read/    -> mark all of the user's unread notifications as read
    GET  /api/v1/notifications/unread-references/?section=orders -> ids of items with unread notifications
    POST /api/v1/notifications/mark-read-by-reference/           -> mark all notifications of one order/return/complaint as read
    """

    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsPagination

    # Returns every notification visible to the logged-in user. This
    # intentionally does not apply type/is_read/section filters because
    # list() uses it to calculate the unread counts correctly.
    # The visibility rules (customer vs admin, broadcasts, promotion) now
    # live in counts.visible_notifications() so the counts, the new
    # endpoints and the WebSocket event all share exactly the same rule.
    def get_base_queryset(self):
        return visible_notifications(self.request.user)

    # Applies optional notification-list filters:
    # ?type=order|promotion|system
    # ?is_read=true|false
    # ?section=orders|returns|complaints|qr_payments|other  (list only)
    def get_queryset(self):
        queryset = self.get_base_queryset()

        notification_type = self.request.query_params.get("type")
        if notification_type in {"order", "promotion", "system"}:
            queryset = queryset.filter(type=notification_type)

        is_read = self.request.query_params.get("is_read")
        if is_read == "true":
            queryset = queryset.filter(is_read=True)
        elif is_read == "false":
            queryset = queryset.filter(is_read=False)

        # NEW (Dec 2026): section filter. Only for the list endpoint, so a
        # stray ?section= can never break retrieve / mark-read.
        section = self.request.query_params.get("section")
        if section is not None and self.action == "list":
            if section not in Notification.SECTION_KEYS:
                # Same error shape as the other endpoints of this app
                # (see Send Notification): {"error", "accepted_values"}.
                raise ValidationError(
                    {
                        "error": f"Invalid section '{section}'.",
                        "accepted_values": Notification.SECTION_KEYS,
                    }
                )
            queryset = queryset.filter(section=section)

        return queryset

    # Returns paginated notifications plus the user's total unread count.
    # unread_count is calculated before filters/pagination are applied.
    #
    # NEW (Frontend audit, Sep 2026): added `unread_by_type` — a count
    # per notification type (order/promotion/system), computed the same
    # unfiltered way as unread_count. Previously only the "Unread" tab
    # could show a real count badge; Orders/Promotions/System tabs had
    # no count at all since the backend only ever returned one grand
    # total. Additive only — unread_count and results are unchanged.
    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        # NEW (Dec 2026): one grouped query for unread_count,
        # unread_by_type and unread_by_section (see counts.py).
        summary = unread_summary(request.user)

        # NEW: customer names for admin notifications, looked up for the
        # whole page at once (see customer_names.py).
        def names_for(items):
            if getattr(request.user, "role", None) == "customer":
                return None
            return customer_names_for(items)

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            serializer.child.context["customer_names"] = names_for(page)
            response = self.get_paginated_response(serializer.data)
            response.data["unread_count"] = summary["unread_count"]
            response.data["unread_by_type"] = summary["unread_by_type"]
            response.data["unread_by_section"] = summary["unread_by_section"]
            return response

        items = list(queryset)
        serializer = self.get_serializer(items, many=True)
        serializer.child.context["customer_names"] = names_for(items)
        return Response(
            {
                "unread_count": summary["unread_count"],
                "unread_by_type": summary["unread_by_type"],
                "unread_by_section": summary["unread_by_section"],
                "results": serializer.data,
            }
        )

    # Marks one notification as read.
    @action(detail=True, methods=["put"], url_path="read")
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        notification.is_read = True
        notification.save(update_fields=["is_read"])
        # NEW (Dec 2026): keep every open tab/device in sync.
        push_counts(request.user)
        return Response(NotificationSerializer(notification).data)

    # Marks all unread notifications visible to the current user as read.
    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request):
        updated_count = self.get_base_queryset().filter(is_read=False).update(
            is_read=True
        )
        # NEW (Dec 2026): keep every open tab/device in sync.
        push_counts(request.user)
        return Response(
            {
                "message": "All notifications marked as read.",
                "updated_count": updated_count,
            }
        )

    # NEW (Dec 2026): GET /api/v1/notifications/unread-references/?section=orders
    # Which items (orders / returns / complaints / QR payments) still have an
    # UNREAD notification for this account - the frontend highlights those
    # rows on its list pages. Same visibility and per-account read state as
    # the list endpoint. Not paginated: capped at 500 ids, newest first.
    UNREAD_REFERENCES_LIMIT = 500

    @action(detail=False, methods=["get"], url_path="unread-references")
    def unread_references(self, request):
        section = request.query_params.get("section")
        if section not in Notification.SECTION_KEYS:
            return Response(
                {
                    "error": "section is required and must be a valid section.",
                    "accepted_values": Notification.SECTION_KEYS,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # "other" has no reference (broadcasts, general messages) - nothing
        # to highlight.
        if section == "other":
            return Response(
                {
                    "section": section,
                    "count": 0,
                    "truncated": False,
                    "reference_ids": [],
                }
            )

        limit = self.UNREAD_REFERENCES_LIMIT
        rows = (
            self.get_base_queryset()
            .filter(is_read=False, section=section)
            .exclude(reference_id__isnull=True)
            .exclude(reference_id="")
            .order_by()  # drop default ordering so GROUP BY stays per reference
            .values("reference_id")
            .annotate(latest=Max("created_at"))
            .order_by("-latest")[: limit + 1]
        )
        reference_ids = [row["reference_id"] for row in rows]
        truncated = len(reference_ids) > limit
        reference_ids = reference_ids[:limit]

        return Response(
            {
                "section": section,
                "count": len(reference_ids),
                "truncated": truncated,
                "reference_ids": reference_ids,
            }
        )

    # NEW (Dec 2026): POST /api/v1/notifications/mark-read-by-reference/
    # Body: {"reference_type": "order", "reference_id": "ORD-2026-00017"}
    # Marks every UNREAD notification of THIS account for that item as read,
    # in one UPDATE. Nothing unread (or unknown reference) is NOT an error:
    # 200 with updated_count 0, because the frontend calls this every time
    # an item is opened. Only the caller's own notifications are touched.
    @action(detail=False, methods=["post"], url_path="mark-read-by-reference")
    def mark_read_by_reference(self, request):
        data = request.data if hasattr(request.data, "get") else {}
        reference_type = data.get("reference_type")
        reference_id = data.get("reference_id")

        if reference_type not in ("order", "return", "complaint"):
            return Response(
                {
                    "error": "reference_type must be order, return or complaint.",
                    "accepted_values": ["order", "return", "complaint"],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Return / complaint ids are numbers, so a number is accepted and
        # turned into text (reference_id is stored as text).
        if isinstance(reference_id, int) and not isinstance(reference_id, bool):
            reference_id = str(reference_id)
        if not isinstance(reference_id, str) or not reference_id.strip():
            return Response(
                {"error": "reference_id must be a non-empty string."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        reference_id = reference_id.strip()

        updated_count = (
            self.get_base_queryset()
            .filter(
                is_read=False,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            .update(is_read=True)
        )

        # The new totals, after the update, so the frontend can refresh
        # every badge without another request.
        summary = unread_summary(request.user)
        push_counts(request.user, summary)

        return Response(
            {
                "updated_count": updated_count,
                "unread_count": summary["unread_count"],
                "unread_by_section": summary["unread_by_section"],
            }
        )


class SendNotificationView(APIView):
    """
    POST /api/v1/notifications/send/

    Admin-only endpoint for manually creating a notification — either to
    one specific user (pass "user": <user_id>), or a broadcast visible to
    every logged-in user (omit "user", or pass null — NotificationViewSet.
    get_base_queryset() already shows user=null notifications to everyone).

    FIX (Sep 2026 — "Send Notification" button not working for a specific
    user): reference_type and reference_id were being treated as
    REQUIRED here ("... are required", 400) even though the model
    defines both as null=True/blank=True — genuinely optional by design.
    The frontend's Send Notification form only ever collects
    user/title/message/type/channel — it has no order/return/complaint/
    product to reference, since this is a free-form admin message, not
    tied to any record. So EVERY request from that form was failing this
    check with 400, which is exactly why the button appeared to do
    nothing (this affected both the specific-user case and the broadcast
    case equally, since the check ran regardless of whether "user" was
    provided).

    Also switched from calling Notification.objects.create() directly to
    the shared create_notification() helper (utils.py), so a manually
    sent notification gets the same "no Store configured yet -> log and
    return None instead of crashing" safety net every other notification
    path in the app already has, instead of raising an unhandled error.

    reference_type/reference_id are each optional independently (both
    omitted = a general/broadcast notification), but are validated as
    required-together: if exactly one is given without the other, this
    now returns 400 instead of silently saving a half-filled reference.
    """

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    # Validates and creates a manually sent notification.
    def post(self, request):
        user_id = request.data.get("user")
        title = request.data.get("title")
        message = request.data.get("message")
        notif_type = request.data.get("type", "system")
        reference_type = request.data.get("reference_type")
        reference_id = request.data.get("reference_id")
        sent_via = request.data.get("sent_via", "web")

        if not title or not message:
            return Response(
                {"error": "title and message are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # NEW (Sep 2026 — Send Notification, broadcast fix follow-up):
        # reference_type/reference_id are each optional on their own (a
        # general/broadcast notification has neither), but if one is
        # given the other must be too — a half-filled reference would
        # save a dangling pointer that breaks deep-linking (clicking the
        # notification to open the referenced order/return/complaint)
        # later, with no error raised at the time it happened.
        if bool(reference_type) != bool(reference_id):
            return Response(
                {
                    "error": (
                        "reference_type and reference_id must be provided "
                        "together, or both left out for a general "
                        "notification."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if notif_type not in dict(Notification.TYPE_CHOICES):
            return Response(
                {
                    "error": f"Invalid type '{notif_type}'.",
                    "accepted_values": list(dict(Notification.TYPE_CHOICES)),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if sent_via not in dict(Notification.SENT_VIA_CHOICES):
            return Response(
                {
                    "error": f"Invalid sent_via '{sent_via}'.",
                    "accepted_values": list(dict(Notification.SENT_VIA_CHOICES)),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # user is optional (null = broadcast). If given, it must resolve
        # to a real user — resolved to an actual User instance here
        # because create_notification()/Notification.user is a
        # ForeignKey and can't be assigned a raw id directly.
        target_user = None
        if user_id is not None:
            target_user = get_user_model().objects.filter(id=user_id).first()
            if target_user is None:
                return Response(
                    {"error": f"No user found with id {user_id}."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        notification = create_notification(
            user=target_user,
            title=title,
            message=message,
            notification_type=notif_type,
            sent_via=sent_via,
            reference_type=reference_type,
            reference_id=reference_id,
        )

        if notification is None:
            return Response(
                {
                    "error": (
                        "Could not create notification — no store is "
                        "configured on this platform yet."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        response_data = dict(NotificationSerializer(notification, context={"request": request}).data)

        # NEW: record this send in the Audit Logs (who sent it, to whom, by
        # which channel, from which IP). Uses the same fail-safe helper as
        # the other admin actions - a logging problem can never stop the
        # notification from going out.
        log_admin_action(
            store=notification.store,
            user=request.user,
            action="create_notification",
            entity="notification",
            entity_id=notification.id,
            new_data={
                "title": title,
                "type": notif_type,
                "sent_via": sent_via,
                "audience": "specific_user" if target_user else "all_customers",
                "recipient": (
                    {"id": target_user.id, "name": target_user.name}
                    if target_user else None
                ),
            },
            request=request,
        )

        # NEW: "Email" channel now really sends an email (specific user ->
        # that user's email; broadcast -> every active customer). The
        # in-app notification above is still created exactly as before.
        # Delivery happens in a background thread (see
        # email_broadcast.py), so this response is never delayed.
        if sent_via == "email":
            recipients = get_email_recipients(target_user)
            response_data["email_recipients"] = send_notification_email(
                recipients,
                title,
                message,
                store=notification.store,
            )

        return Response(
            response_data,
            status=status.HTTP_201_CREATED,
        )