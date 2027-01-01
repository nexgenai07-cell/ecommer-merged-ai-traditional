# PATH: apps/orders/complaint_views.py

import re

from django.contrib.auth import get_user_model
from django.db.models import Q

from rest_framework import status, permissions, generics
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser

from apps.returns.models import Complaint, ComplaintMessage, Return
from apps.returns.complaint_serializers import (
    ComplaintSerializer,
    CreateComplaintSerializer,
    AdminComplaintStatusSerializer,
    AdminComplaintRespondSerializer,
)
from apps.notifications.utils import create_notification, notify_store_admins
from apps.returns.consumers import broadcast_complaint_message
from .models import Order, Customer
from .return_views import reference_id_from_search
from apps.users.permissions import IsAdmin
from apps.ai.audit import log_manual_admin_action as log_admin_action
from core.pagination import StandardResultsPagination


class CreateComplaintView(generics.ListCreateAPIView):
    """
    POST /api/v1/complaints/ -> creates a complaint
    GET  /api/v1/complaints/ -> lists complaints visible to the user
    """

    serializer_class = ComplaintSerializer
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    pagination_class = StandardResultsPagination

    # FIX (Frontend Bug Report — Complaints list, Sep 2026): status/
    # priority/search were never read from query_params — this always
    # just returned every visible complaint ordered by -created_at,
    # which is why every request returned identical results and the
    # stat cards were all showing the same total. All three are now
    # applied server-side; page/pagination already worked via
    # StandardResultsPagination and needed no change.
    # Admins can see every complaint; customers can see only their own.
    def get_queryset(self):
        if self.request.user.role == "admin":
            qs = Complaint.objects.all()
        else:
            qs = Complaint.objects.filter(customer__user=self.request.user)

        qs = qs.select_related("customer", "order")

        params = self.request.query_params

        # status — final accepted values only.
        status_param = params.get("status")
        if status_param in ("open", "in_progress", "resolved", "closed"):
            qs = qs.filter(status=status_param)

        # priority — final accepted values only.
        priority_param = params.get("priority")
        if priority_param in ("normal", "urgent"):
            qs = qs.filter(priority=priority_param)

        # search — reference/ID number (e.g. "CMP-34" -> id=34) and the
        # complaint's own subject/message text.
        search = params.get("search", "").strip()
        if search:
            search_filter = Q(message__icontains=search)

            # FIX (Sep 2026 — ID search bug report): "#CMP-51", "CMP 51",
            # "#51" etc. now work too, not just "CMP-51" — see
            # reference_id_from_search() in return_views.py. A
            # prefixed/"#" ID matches only that complaint; a bare number
            # also matches the message text.
            ref = reference_id_from_search(search, "cmp")
            if ref:
                ref_id, explicit = ref
                if explicit:
                    search_filter = Q(id=ref_id)
                else:
                    search_filter |= Q(id=ref_id)

            qs = qs.filter(search_filter)

        return qs.order_by("-created_at")

    # Creates a complaint for the current customer's own order.
    def create(self, request, *args, **kwargs):
        serializer = CreateComplaintSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        customer = Customer.objects.filter(user=request.user).first()
        if not customer:
            return Response(
                {"error": "No customer profile found. Place an order first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        order = serializer.validated_data.get("order")

        if order and order.customer.user != request.user:
            return Response(
                {"error": "Invalid order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # NEW (Bug fix, Sep 2026): a customer must not be able to file a
        # complaint about an order that's already cancelled, or that was
        # delivered and then returned (approved return — same "already
        # returned" definition as order_can_return() in serializers.py).
        # A general complaint with no order attached (order=None) is
        # unaffected — this only blocks complaints tied to one specific
        # order.
        if order:
            if order.status == "cancelled":
                return Response(
                    {"error": "Complaints cannot be filed for a cancelled order."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if Return.objects.filter(order=order, status="approved").exists():
                return Response(
                    {"error": "Complaints cannot be filed for a returned order."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        complaint = serializer.save(
            customer=customer,
            order=order,
            status="open",
        )

        # NEW (Notification Triggers Addendum, Item 13): "New complaint
        # filed" — every admin of the store must be notified. If the
        # complaint has an order attached, that order's store is used;
        # otherwise fall back to the store the complaint's own customer
        # profile belongs to. Note: in this codebase a Customer profile is
        # already store-scoped (one profile per user per store, created
        # on that customer's first order in that store — see
        # get_or_create_customer), so customer.store always resolves the
        # correct store directly. The addendum's "no store to notify, if
        # the customer has never ordered anywhere" fallback can't actually
        # occur here, since CreateComplaintView already requires an
        # existing Customer profile (see the "Place an order first" check
        # above) before a complaint can be filed at all.
        #
        # UPDATED (v4.0): a store can now have multiple admins (see the
        # multi-admin migration) instead of a single owner — every admin
        # currently assigned to the store now receives this notification,
        # via notify_store_admins() instead of a single create_notification()
        # call to store.owner.
        target_store = order.store if order else customer.store

        if complaint.order:
            complaint_message = (
                f"Complaint #{complaint.id} has been filed on order "
                f"{complaint.order.order_number}."
            )
        else:
            complaint_message = f"Complaint #{complaint.id} has been filed."

        notify_store_admins(
            target_store,
            title="New complaint filed",
            message=complaint_message,
            notification_type="system",
            reference_type="complaint",
            reference_id=complaint.id,
        )

        return Response(
            ComplaintSerializer(
                complaint,
                context={"request": request},
            ).data,
            status=status.HTTP_201_CREATED,
        )


class ComplaintDetailView(generics.RetrieveAPIView):
    """GET /api/v1/complaints/{id}/"""

    serializer_class = ComplaintSerializer
    permission_classes = [permissions.IsAuthenticated]

    # Admins can open all complaints; customers can open only their own.
    def get_queryset(self):
        if self.request.user.role == "admin":
            return Complaint.objects.all()

        return Complaint.objects.filter(customer__user=self.request.user)

    # Returns one complaint.
    def retrieve(self, request, *args, **kwargs):
        complaint = self.get_object()
        serializer = ComplaintSerializer(
            complaint,
            context={"request": request},
        )
        return Response(serializer.data)


class ComplaintMessageView(APIView):
    """GET / POST /api/v1/complaints/{id}/messages/"""

    permission_classes = [permissions.IsAuthenticated]

    # Shared lookup + access check used by both GET and POST, so a
    # customer can only see/reply to their own complaint and an admin
    # can see/reply to any complaint.
    def _get_complaint_for_user(self, request, pk):
        try:
            complaint = Complaint.objects.select_related(
                "customer__user",
                "customer__store",
                "order__store",
                "resolved_by",
            ).get(id=pk)
        except Complaint.DoesNotExist:
            return None, Response(
                {"error": "Complaint not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        sender_is_admin = request.user.role == "admin"

        if (
            not sender_is_admin
            and complaint.customer.user_id != request.user.id
        ):
            return None, Response(
                {"error": "Complaint not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return complaint, None

    # GET /api/v1/complaints/{id}/messages/
    # Returns the full message thread, chronological, visible to both
    # roles (customer and admin) — API 72.1.
    #
    # FIX (Frontend Bug Report — Complaint chat, Sep 2026): only
    # sender_id/sender_role were returned, never the sender's actual
    # name, so neither the admin dashboard nor the customer side could
    # show "who" sent each message (they only had a raw user id to work
    # with). sender_name is now included, sourced from the custom User
    # model's `.name` field (same field used elsewhere, e.g.
    # get_or_create_customer in orders/views.py).
    def get(self, request, pk):
        complaint, error_response = self._get_complaint_for_user(request, pk)
        if error_response:
            return error_response

        messages = complaint.messages.select_related("sender").order_by(
            "created_at"
        )

        results = [
            {
                "id": msg.id,
                "complaint": complaint.id,
                "sender": msg.sender_id,
                "sender_name": msg.sender.name,
                "sender_role": "admin" if msg.sender.role == "admin" else "customer",
                "message": msg.message,
                "created_at": msg.created_at.isoformat(),
            }
            for msg in messages
        ]

        return Response({"results": results})

    # Adds one private complaint-thread message and creates exactly one
    # notification for the party that did not send that message.
    #
    # NOTE (v4.0): unlike the store-wide notifications above, a reply here
    # is still routed to ONE specific person on purpose — either the
    # customer, or the admin already handling this complaint (or a
    # fallback admin) — not to every admin of the store. This did not use
    # store.owner before and does not need to change for the multi-admin
    # update.
    #
    # FIX (Frontend Bug Report — Complaint chat, Sep 2026): the response
    # after posting a reply returned no sender info at all (not even
    # sender_id/sender_role), so the sender's own message would render
    # without a name/role until the thread was refetched. Now returns the
    # same shape as the GET list (sender, sender_role, sender_name) so
    # the UI can render it immediately and consistently.
    def post(self, request, pk):
        complaint, error_response = self._get_complaint_for_user(request, pk)
        if error_response:
            return error_response

        sender_is_admin = request.user.role == "admin"

        message = request.data.get("message")

        if not isinstance(message, str) or not message.strip():
            return Response(
                {"error": "message is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX (Bug 7): once a complaint is closed its conversation is
        # read-only for BOTH sides (history can still be read via GET).
        if complaint.status == "closed":
            return Response(
                {
                    "error": "This complaint is closed. You can no longer send messages.",
                    "code": "complaint_closed",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # An admin message goes to the customer. A customer message goes
        # to the assigned admin, or the first active admin as fallback.
        if sender_is_admin:
            recipient = complaint.customer.user
        else:
            recipient = (
                complaint.resolved_by
                or get_user_model().objects.filter(
                    role="admin",
                    is_active=True,
                ).first()
            )

        if recipient is None:
            return Response(
                {"error": "No complaint administrator is available."},
                status=status.HTTP_409_CONFLICT,
            )

        complaint_message = ComplaintMessage.objects.create(
            complaint=complaint,
            sender=request.user,
            message=message.strip(),
        )

        create_notification(
            user=recipient,
            store=(
                complaint.order.store
                if complaint.order
                else complaint.customer.store
            ),
            title=f"New reply on complaint #{complaint.id}",
            message=f"There is a new reply on your complaint #{complaint.id}.",
            notification_type="system",
            reference_type="complaint",
            reference_id=complaint.id,
        )

        response_payload = {
            "id": complaint_message.id,
            "complaint": complaint.id,
            "sender": complaint_message.sender_id,
            "sender_name": complaint_message.sender.name,
            "sender_role": "admin" if sender_is_admin else "customer",
            "message": complaint_message.message,
            "created_at": complaint_message.created_at.isoformat(),
        }

        # NEW (Sep 2026 — Complaint chat live updates): pushes this same
        # message to anyone currently connected to
        # ws/complaints/{id}/ (the other party's open chat window), so
        # they see it immediately without refreshing/reopening the tab.
        # A client that sent the message over the socket instead of this
        # REST endpoint already got this via ComplaintConsumer itself —
        # this is only for replies posted through plain REST.
        broadcast_complaint_message(complaint.id, response_payload)

        return Response(
            response_payload,
            status=status.HTTP_201_CREATED,
        )


class AdminComplaintStatusUpdateView(APIView):
    """PUT /api/v1/admin/complaints/{id}/status/"""

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    # NEW (Complaint status workflow, Sep 2026): status changes must now
    # follow a fixed path instead of jumping to any of the 4 values
    # freely:
    #   open        -> in_progress                 (admin starts review)
    #   in_progress -> resolved  OR  back to open   (admin's call)
    #   resolved    -> closed only
    #   closed      -> final; no further changes allowed
    ALLOWED_TRANSITIONS = {
        "open": ["in_progress"],
        "in_progress": ["resolved", "open"],
        "resolved": ["closed"],
        "closed": [],
    }

    # Changes the status of a complaint.
    def put(self, request, pk):
        try:
            complaint = Complaint.objects.get(id=pk)
        except Complaint.DoesNotExist:
            return Response(
                {"error": "Complaint not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = AdminComplaintStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        old_status = complaint.status
        new_status = serializer.validated_data["status"]

        allowed_next = self.ALLOWED_TRANSITIONS.get(old_status, [])

        if new_status != old_status and new_status not in allowed_next:
            if old_status == "closed":
                error_message = (
                    "This complaint is closed and cannot be updated further."
                )
            elif not allowed_next:
                error_message = (
                    f"A '{old_status}' complaint cannot be updated further."
                )
            else:
                error_message = (
                    f"Cannot move a '{old_status}' complaint to "
                    f"'{new_status}'. Allowed next status: "
                    f"{' or '.join(allowed_next)}."
                )

            return Response(
                {"error": error_message},
                status=status.HTTP_400_BAD_REQUEST,
            )

        complaint.status = new_status
        complaint.save()

        # FIX (Bug 7): tell anyone who has this complaint's chat open right
        # now that it was closed, so the input can be disabled live.
        if new_status == "closed" and old_status != "closed":
            try:
                broadcast_complaint_message(
                    complaint.id,
                    {
                        "event": "complaint_closed",
                        "complaint": complaint.id,
                        "status": "closed",
                        "chat_enabled": False,
                    },
                )
            except Exception:
                pass

        # FIX (Frontend Bug Report — Audit Logs, Sep 2026): no admin write
        # endpoint besides Adjust Stock was writing to the shared AuditLog
        # table (API 82 / System Activity Logs). Logged here now.
        # complaint.order can be null (a complaint isn't always tied to an
        # order), so fall back to the acting admin's own store in that case.
        #
        # UPDATED (v4.0): request.user.stores no longer exists — that
        # related_name came from the old Store.owner ForeignKey, which has
        # been removed in favour of Store.admins (a ManyToManyField). The
        # equivalent lookup is now request.user.administered_stores.
        log_admin_action(
            store=complaint.order.store if complaint.order else request.user.administered_stores.first(),
            user=request.user,
            action="update_complaint_status",
            entity="complaint",
            entity_id=complaint.id,
            old_data={"status": old_status},
            new_data={"status": complaint.status},
            request=request,
        )

        return Response({"message": "Complaint status updated."})


class AdminComplaintRespondView(APIView):
    """PUT /api/v1/admin/complaints/{id}/respond/"""

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    # Preserves the legacy admin response endpoint.
    def put(self, request, pk):
        try:
            complaint = Complaint.objects.get(id=pk)
        except Complaint.DoesNotExist:
            return Response(
                {"error": "Complaint not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = AdminComplaintRespondSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        complaint.response = serializer.validated_data["response"]
        complaint.resolved_by = request.user
        complaint.status = "resolved"
        complaint.save()

        return Response(
            {
                "message": "Response sent.",
                "status": complaint.status,
            }
        )


class ComplaintOpenCountView(APIView):
    """
    GET /api/v1/complaints/open-count/

    Returns the count of "open" complaints visible to the current user —
    admins get the count across every complaint they can see, customers
    get the count of their own. Used by the frontend for the Support
    Tickets badge (see Network tab: complaints/open-count/ was 404ing
    because this route/view didn't exist yet).
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if request.user.role == "admin":
            qs = Complaint.objects.filter(status="open")
        else:
            qs = Complaint.objects.filter(
                customer__user=request.user,
                status="open",
            )

        return Response({"count": qs.count()})