# PATH: apps/ai/session_views.py
#
# Requirement 1 — List Past Chat Sessions
# Requirement 2 — Soft Delete a Session
# Rename aur pin: PATCH /api/v1/chat/session/{session_key}/

from django.db.models import F
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response

from apps.users.permissions import IsAdmin
from .models import ChatSession
from .chat_turns import clear_pending
from .message_sanitization import validate_message, unescape_for_context, MessageValidationError

from apps.ai.mixins import ChatAuthErrorMixin
from apps.ai.throttles import ChatUserRateThrottle, ChatAnonRateThrottle


def _title_of(session, first_user_msg=None):
    """Rename kiya hua naam, warna pehla user message."""
    if session.title:
        return session.title
    if first_user_msg is None:
        first_user_msg = session.messages.filter(sender='user').order_by('created_at').first()
    return unescape_for_context(first_user_msg.message)[:40] if first_user_msg else "New Chat"


def _delete_all(user, channel):
    """User ki is channel ki saari chats soft delete (pinned bhi)."""
    qs = ChatSession.objects.filter(user=user, channel=channel, is_deleted=False)
    keys = list(qs.values_list('session_key', flat=True))
    deleted = ChatSession.objects.filter(session_key__in=keys).update(
        is_deleted=True, deleted_at=timezone.now(), is_pinned=False, pinned_at=None)
    for session_key in keys:
        clear_pending(user.id, session_key)   # delete hui chat ka adhoora "confirm" na bache
    return Response({'deleted': deleted}, status=status.HTTP_200_OK)


def _build_session_list_response(request, base_queryset):
    """
    Shared logic for both customer and admin session-list endpoints —
    same response shape, same title/preview generation rules.
    """
    limit = request.query_params.get('limit', 20)
    offset = request.query_params.get('offset', 0)

    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        limit = 20
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0

    # Requirement 1 rules: exclude soft-deleted and guest (user=null) sessions,
    # pinned pehle (jo abhi pin hui wo upar), phir updated_at descending
    qs = base_queryset.filter(is_deleted=False, user__isnull=False).order_by(
        '-is_pinned', F('pinned_at').desc(nulls_last=True), '-updated_at')

    count = qs.count()
    page = qs[offset:offset + limit]

    sessions_data = []
    for session in page:
        first_user_msg = session.messages.filter(sender='user').order_by('created_at').first()
        last_ai_msg = session.messages.filter(sender='ai').order_by('-created_at').first()

        title = _title_of(session, first_user_msg)

        preview = last_ai_msg.message[:60] if last_ai_msg else ""

        sessions_data.append({
            'session_key': session.session_key,
            'title': title,
            'pinned': session.is_pinned,
            'preview': preview,
            'started_at': session.started_at.isoformat(),
            'updated_at': session.updated_at.isoformat(),
            'message_count': session.messages.count(),
        })

    return Response({'count': count, 'sessions': sessions_data}, status=status.HTTP_200_OK)


class ChatSessionListView(ChatAuthErrorMixin, APIView):
    """
    GET    /api/v1/chat/sessions/ — customer's own past sessions.
    DELETE /api/v1/chat/sessions/ — saari chats delete.
    """
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ChatUserRateThrottle, ChatAnonRateThrottle]

    def get(self, request):
        base_qs = ChatSession.objects.filter(user=request.user, channel='customer')
        return _build_session_list_response(request, base_qs)

    def delete(self, request):
        return _delete_all(request.user, 'customer')


class AdminChatSessionListView(ChatAuthErrorMixin, APIView):
    """
    GET    /api/v1/chat/admin/sessions/ — admin's own past sessions.
    DELETE /api/v1/chat/admin/sessions/ — saari chats delete.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]
    throttle_classes = [ChatUserRateThrottle, ChatAnonRateThrottle]

    def get(self, request):
        base_qs = ChatSession.objects.filter(user=request.user, channel='admin')
        return _build_session_list_response(request, base_qs)

    def delete(self, request):
        return _delete_all(request.user, 'admin')


class DeleteChatSessionView(ChatAuthErrorMixin, APIView):
    """
    /api/v1/chat/session/{session_key}/
      PATCH  {"title": "..."} aur / ya {"pinned": true|false}   rename / pin
      DELETE                                                    soft delete (Requirement 2)
    Sirf chat ka maalik.
    """
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ChatUserRateThrottle, ChatAnonRateThrottle]

    def _own_session(self, request, session_key, action):
        session = ChatSession.objects.filter(session_key=session_key, is_deleted=False).first()
        if session is None:
            return None, Response({'error': 'Session not found.'}, status=status.HTTP_404_NOT_FOUND)
        if session.user_id != request.user.id:
            return None, Response({'error': f'You do not have permission to {action} this session.'},
                                  status=status.HTTP_403_FORBIDDEN)
        return session, None

    def patch(self, request, session_key):
        session, problem = self._own_session(request, session_key, 'change')
        if problem:
            return problem

        def bad(message):
            return Response({'error': message}, status=status.HTTP_400_BAD_REQUEST)

        data = request.data
        if not hasattr(data, 'get') or ('title' not in data and 'pinned' not in data):
            return bad("Send 'title' and/or 'pinned'.")
        changes = {}
        if 'title' in data:
            title = data.get('title')
            title = " ".join(title.split()) if isinstance(title, str) else ""
            if not title or len(title) > 100:
                return bad('Title must be 1 to 100 characters.')
            try:
                validate_message(title)
            except MessageValidationError as exc:
                return bad(str(exc))
            changes['title'] = title
        if 'pinned' in data:
            pinned = data.get('pinned')
            if not isinstance(pinned, bool):
                return bad("'pinned' must be true or false.")
            changes['is_pinned'] = pinned
            changes['pinned_at'] = timezone.now() if pinned else None

        # .update(): rename / pin se chat list mein upar nahi aati (updated_at wahi rehta hai)
        ChatSession.objects.filter(pk=session.pk).update(**changes)
        session.refresh_from_db()
        return Response({
            'session_key': session.session_key,
            'title': _title_of(session),
            'pinned': session.is_pinned,
        }, status=status.HTTP_200_OK)

    def delete(self, request, session_key):
        session, problem = self._own_session(request, session_key, 'delete')
        if problem:
            return problem

        session.is_deleted = True
        session.deleted_at = timezone.now()
        session.is_pinned = False
        session.pinned_at = None
        session.save(update_fields=['is_deleted', 'deleted_at', 'is_pinned', 'pinned_at'])

        return Response({
            'session_key': session.session_key,
            'deleted': True,
            'deleted_at': session.deleted_at.isoformat(),
        }, status=status.HTTP_200_OK)