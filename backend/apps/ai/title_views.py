# PATH: apps/ai/title_views.py
#
# POST /api/v1/chat/session/{session_key}/title/
# Naam aik hi baar banta hai; user ne rename kar diya ho to kuch nahi badalta.

from rest_framework import permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response

from .mixins import ChatAuthErrorMixin
from .throttles import ChatUserRateThrottle
from .models import ChatSession
from .message_sanitization import unescape_for_context
from .session_views import _title_of
from .title_service import generate_title, SMALL_TALK


def _unique(session, title):
    """Isi user ki doosri chat ka yahi naam ho to ' (2)', ' (3)'."""
    taken = {t.lower() for t in ChatSession.objects.filter(
        user_id=session.user_id, channel=session.channel, is_deleted=False, title__istartswith=title,
    ).exclude(pk=session.pk).values_list('title', flat=True)}
    candidate, number = title, 2
    while candidate.lower() in taken:
        candidate, number = f"{title} ({number})", number + 1
    return candidate


class ChatSessionTitleView(ChatAuthErrorMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ChatUserRateThrottle]

    def post(self, request, session_key):
        session = ChatSession.objects.filter(session_key=session_key, is_deleted=False).first()
        if session is None:
            return Response({'error': 'Session not found.'}, status=status.HTTP_404_NOT_FOUND)
        if session.user_id != request.user.id:
            return Response({'error': 'You do not have permission to change this session.'},
                            status=status.HTTP_403_FORBIDDEN)

        def reply(generated):
            return Response({'session_key': session.session_key, 'title': _title_of(session),
                             'generated': generated})

        if session.title:      # pehle ban chuka ya user ne rename kiya
            return reply(False)

        user_message = None
        for message in session.messages.filter(sender='user').order_by('id')[:5]:
            if not SMALL_TALK.match(unescape_for_context(message.message)):
                user_message = message
                break
        if user_message is None:
            return reply(False)

        ai_message = session.messages.filter(sender='ai', id__gt=user_message.id).order_by('id').first()
        title = generate_title(unescape_for_context(user_message.message),
                               ai_message.message if ai_message else "")
        if not title:
            return reply(False)

        # title='' wali shart: model ke dauran user ne rename kiya ho to us ka naam rahe
        saved = ChatSession.objects.filter(pk=session.pk, title='').update(title=_unique(session, title))
        session.refresh_from_db()
        return reply(bool(saved))