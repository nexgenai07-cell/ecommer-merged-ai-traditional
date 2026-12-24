# PATH: apps/ai/views.py

# FLOW: Ye REST endpoint hai (WebSocket nahi) — frontend WebSocket
# connect karne SE PEHLE isay POST karta hai taake session_key mil sake.
#
# Request kahan se aati hai:
#   core/urls.py → path('api/v1/chat/', include('apps.ai.urls'))
#   apps/ai/urls.py → path('session/start/', StartChatSessionView.as_view())
#   → yahan (ye function)
#
# → Yahan se aage: ChatSession model mein naya row banta hai, us ka
#   session_key hi wo cheez hai jo frontend WebSocket URL mein use
#   karega (Step 2 se connect karne ke liye).

import uuid
from django.db.models import Q
from rest_framework import generics, permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response

from apps.stores.models import Store
from apps.users.permissions import IsAdmin
from apps.users.models import User
from .models import ChatSession, ChatMessage, AuditLog
from .serializers import ChatSessionSerializer, ChatSessionHistorySerializer, AuditLogSerializer
from core.pagination import StandardResultsPagination

from apps.ai.mixins import ChatAuthErrorMixin
from apps.ai import admin_auth
from rest_framework.exceptions import PermissionDenied
from apps.ai.throttles import ChatUserRateThrottle

class StartChatSessionView(ChatAuthErrorMixin, APIView):
    """
    POST /api/v1/chat/session/start/

    Starts a new chat session.
    - Anonymous users: a new random session_key is generated (frontend saves it
      in localStorage and sends it back on every later request).
    - Logged in users: session is automatically linked to their account.
    """
    # Anyone can start a chat session, even without logging in
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ChatUserRateThrottle]

    def post(self, request):
        # Generate a unique session key — frontend stores this and reuses it
        session_key = uuid.uuid4().hex

        # Single-store setup — always attach the one store that exists
        store = Store.objects.first()

        session = ChatSession.objects.create(
            session_key=session_key,
            store=store,
            # if the user is logged in, link the session to them right away
            user=request.user if request.user.is_authenticated else None,
            channel='customer',
        )

        # FLOW: response mein session_key jata hai → frontend ise
        # WebSocket URL mein daal kar Step 2 (routing.py) ko trigger karega

        return Response(ChatSessionSerializer(session).data, status=status.HTTP_201_CREATED)
    

class ChatSessionHistoryView(ChatAuthErrorMixin, generics.RetrieveAPIView):
    """
    GET /api/v1/chat/session/{session_key}/history/
    FIX (Requirement 2): soft-deleted sessions ab 404 dete hain —
    queryset khud hi is_deleted=False filter karta hai, isliye
    RetrieveAPIView automatically 404 return kar deta hai agar
    session soft-deleted ho chuki hai.
    """
    serializer_class = ChatSessionHistorySerializer
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ChatUserRateThrottle]
    lookup_field = 'session_key'
    queryset = ChatSession.objects.filter(is_deleted=False).prefetch_related('messages')

    def get_object(self):
        session = super().get_object()
        # admin chat ki history sirf usi admin ko
        if admin_auth.is_admin_session(session) and not admin_auth.permitted(
                session.user, self.request.user, "chat history"):
            raise PermissionDenied('You do not have permission to view this session.')
        return session
    

class ClearChatSessionView(ChatAuthErrorMixin, APIView):
    """
    DELETE /api/v1/chat/session/{session_key}/clear/

    Deletes all messages in a session (used when user clicks "clear chat").
    The session itself stays so the same session_key keeps working.
    """
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ChatUserRateThrottle]

    def delete(self, request, session_key):
        try:
            session = ChatSession.objects.get(session_key=session_key)
        except ChatSession.DoesNotExist:
            return Response({'error': 'Session not found.'}, status=status.HTTP_404_NOT_FOUND)

        if admin_auth.is_admin_session(session) and not admin_auth.permitted(session.user, request.user, "chat clear"):
            raise PermissionDenied('You do not have permission to clear this session.')

        # remove all messages but keep the session row itself
        session.messages.all().delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AuditLogListView(generics.ListAPIView):
    """
    GET /api/v1/admin/audit-logs/?page=&entity=&user=&search=

    Lets admin see a history of every action performed (web or WhatsApp).
    Read-only — logs are created internally by the system, not via this API.

    FIX (A6): 'page' was already working via the project's global
    DEFAULT_PAGINATION_CLASS (StandardResultsPagination) — set here
    explicitly now so the shape doesn't silently depend on that global
    setting. 'entity' and 'user' filter server-side; 'search' matches
    the log's action text (the model has no separate "description"
    field — 'action' is it, e.g. "create_product").

    NEW (Follow-up v8, item 2.2): 'action' (create / update / delete) now
    also filters, combined with 'entity' / 'user' / 'search'.
    """
    serializer_class = AuditLogSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdmin]
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        qs = AuditLog.objects.select_related('user').all()
        params = self.request.query_params

        entity = params.get('entity')
        if entity:
            qs = qs.filter(entity=entity)

        # NEW (Follow-up v8, item 2.2): 'action' — powers the 3 stat-card
        # counts (Create/Update/Delete) on the Audit Logs page. The model's
        # 'action' field stores the raw tool name (e.g. "create_product",
        # "update_order", "delete_category" — see ENTITY_MAP in
        # apps/ai/audit.py), not a bare "create"/"update"/"delete", so this
        # matches by prefix rather than exact equality. Only the 3
        # documented values are accepted; anything else is ignored rather
        # than silently returning zero rows.
        action_param = params.get('action')
        if action_param in ('create', 'update', 'delete'):
            qs = qs.filter(action__startswith=f'{action_param}_')

        # FIX (17 Sep 2026 — production crash): the frontend's User filter
        # dropdown (populated from Admin — Audit Log Users, API 82.2,
        # which returns {id, name, email}) is sending the admin's display
        # name (e.g. "Test Admin 2") as the value instead of the numeric
        # id. Passing that straight into user_id=... crashed with a 500
        # (ValueError: Field 'id' expected a number) for every non-numeric
        # value. Now: a numeric value is still treated as the id (so
        # nothing breaks if/when the frontend switches to sending id);
        # anything else is matched against the admin's name instead, so
        # the filter works either way and never crashes on bad input.
        user_param = params.get('user')
        if user_param:
            if user_param.isdigit():
                qs = qs.filter(user_id=user_param)
            else:
                qs = qs.filter(user__name__iexact=user_param)

        search = params.get('search')
        if search:
            qs = qs.filter(Q(action__icontains=search))

        return qs

    # NEW: customer names for the whole page in a few queries, instead of
    # one lookup per row (see apps/ai/audit_customer.py).
    # UPDATED (Oct 2026): also entity_names - the name of the record itself
    # (product / category / discount / customer ...), same few-queries way.
    def list(self, request, *args, **kwargs):
        from .audit_customer import customer_names_for_logs, entity_names_for_logs

        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = page if page is not None else list(queryset)

        serializer = self.get_serializer(items, many=True)
        customer_names = customer_names_for_logs(items)
        serializer.child.context['customer_names'] = customer_names
        serializer.child.context['entity_names'] = entity_names_for_logs(
            items, customer_names=customer_names
        )

        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)


class AuditLogEntityListView(APIView):
    """
    GET /api/v1/admin/audit-logs/entities/

    NEW (Frontend audit, Sep 2026): the Entity filter dropdown above the
    audit log table was only ever populated from whatever log rows
    happened to be on the currently-loaded page, so it never showed
    every real option. 'entity' has no fixed choices on the model
    (free-text, e.g. "product", "order", "category", "inventory"), so
    this returns every distinct value that has ever actually been
    logged, sorted alphabetically.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def get(self, request):
        entities = (
            AuditLog.objects
            .exclude(entity__isnull=True)
            .exclude(entity="")
            .values_list("entity", flat=True)
            .distinct()
            .order_by("entity")
        )
        return Response(list(entities))


class AuditLogUserListView(APIView):
    """
    GET /api/v1/admin/audit-logs/users/

    NEW (Frontend audit, Sep 2026): same issue as the entity dropdown
    above, for the User/Admin filter — only whatever admins happened to
    appear on the currently-loaded page were shown. Returns every admin
    /staff user that has ever performed a logged action (i.e. every
    distinct AuditLog.user), not every admin account in the system, so
    the dropdown only offers options that will actually return results.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def get(self, request):
        user_ids = (
            AuditLog.objects
            .exclude(user__isnull=True)
            .values_list("user_id", flat=True)
            .distinct()
        )
        users = (
            User.objects
            .filter(id__in=user_ids)
            .order_by("name")
            .values("id", "name", "email")
        )
        return Response(list(users))