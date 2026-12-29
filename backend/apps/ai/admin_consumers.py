# PATH: apps/ai/admin_consumers.py

import json
import logging  # NEW — server-side error logging ke liye
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from langchain_core.messages import HumanMessage, AIMessage

from apps.ai.models import ChatSession, ChatMessage
from apps.ai.rate_limiting import check_all_rate_limits
from apps.ai.message_sanitization import validate_message, escape_for_storage, unescape_for_context, MessageValidationError
from apps.ai.ws_auth import extract_token_from_scope, is_token_expired_or_invalid, get_user_from_token
from apps.ai.multi_agent.admin_reader import try_admin
from apps.ai import admin_auth
from apps.ai.multi_agent import old_agent

MAX_HISTORY_MESSAGES = 40

logger = logging.getLogger(__name__)
FRIENDLY_ERROR_MESSAGE = "Sorry, kuch masla ho gaya hai. Please thodi dair baad dobara koshish karein."

# NEW — CRITICAL FIX: production mein dekha gaya ke agent kabhi kabhi
# (weaker fallback model ke sath) ussi turn mein propose_* ke turant baad
# khud hi confirm_pending_action bhi call kar deta hai (jo prompt rule 5
# "NEVER call confirm_pending_action speculatively" ki violation hai).
# registry.py ka `created_this_turn` guard is confirm ko rok deta hai
# (theek hai), lekin model us internal guard-error ko ("...could not be
# processed...") seedha admin ko sunata dikha deta tha — confusing. Isi
# tarah, jab admin baad mein "haan" kehta, model kabhi wahi preview text
# DOBARA likh deta (bina real confirm_pending_action call kiye) — jo bhi
# thora alag/inconsistent ho sakta tha.
#
# Fix: jab bhi is turn ka metadata mein ek REAL pending_action ho (matlab
# koi propose_* tool actually chala aur ek asal action_id bana), hum
# admin ko HAMESHA ek clean, deterministic preview khud (Python se)
# render karte hain seedha pending_action['preview'] dict se — model ke
# apne freeform text ko is case mein ignore kar dete hain. Isse preview
# hamesha us EXACT action_id se guaranteed match karta hai jo confirm
# hoga, aur koi bhi internal error-text kabhi admin tak nahi pahunchta.
_ACTION_TYPE_LABELS = {
    'create_product': 'Naya product create karne ka preview',
    'update_product': 'Product update karne ka preview',
    'delete_product': 'Product delete karne ka preview',
    'create_category': 'Nayi category create karne ka preview',
    'update_category': 'Category update karne ka preview',
    'delete_category': 'Category delete karne ka preview',
    'update_inventory': 'Stock update karne ka preview',
    'update_order': 'Order status update karne ka preview',
    'cancel_order': 'Order cancel karne ka preview',
}


class AdminChatConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.session_key = self.scope['url_route']['kwargs']['session_key']

        # DEBUG — session_key mix-up track karne ke liye (admin bot)
        print(f"[ADMIN-BOT][CONNECT] session_key={self.session_key}")

        self.token = extract_token_from_scope(self.scope)
        is_authorized = await self.check_admin_session()
        if not is_authorized:
            await self.close(code=4403)
            return

        client = self.scope.get('client')
        self.client_ip = client[0] if client else None

        self.room_group_name = f"admin_chat_{self.session_key}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

        await self.send(text_data=json.dumps({
            "type": "connected",
            "message": "Admin WebSocket connected successfully",
            "session_key": self.session_key,
            "suggestions": [
                "View products", "Check inventory",
                "View sales report", "Check low stock",
            ],
        }))

    async def disconnect(self, close_code):
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    @sync_to_async
    def check_admin_session(self):
        session = ChatSession.objects.select_related('user').filter(session_key=self.session_key).first()
        if session is None or session.is_deleted:
            return False
        if session.user is None or getattr(session.user, 'role', None) != 'admin':
            return False
        token = getattr(self, 'token', None)
        return admin_auth.permitted(session.user, get_user_from_token(token) if token else None, "admin websocket")

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except (json.JSONDecodeError, TypeError):
            await self.send(text_data=json.dumps({"type": "error", "message": "Invalid message format — expected JSON."}))
            return

        # DEBUG — session_key mix-up track karne ke liye (admin bot)
        print(f"[ADMIN-BOT][MESSAGE] session_key={self.session_key} message={data.get('message', '')!r}")

        if getattr(self, 'token', None) and is_token_expired_or_invalid(self.token):
            await self.send(text_data=json.dumps({
                "type": "error", "code": "SESSION_EXPIRED",
                "message": "Session expired, please log in again.",
            }))
            await self.close(code=4401)
            return

        # har message par dobara: admin deactivate / role badla ho to foran band
        if not await self.check_admin_session():
            await self.close(code=4403)
            return

        user_id = await self.get_session_user_id()
        allowed = await sync_to_async(check_all_rate_limits)(self.session_key, user_id, getattr(self, 'client_ip', None))
        if not allowed:
            await self.send(text_data=json.dumps({
                "type": "error", "code": "RATE_LIMITED",
                "message": "Too many messages — please wait a moment before sending again.",
            }))
            return

        user_message = data.get("message", "")
        file_id = (data.get("attachment") or {}).get("file_id")

        try:
            validate_message(user_message)
        except MessageValidationError as e:
            await self.send(text_data=json.dumps({"type": "error", "message": str(e)}))
            return

        try:
            response_text, metadata, suggestions, ai_message_id = await self.get_agent_response(user_message, file_id)
        except Exception:
            logger.exception("AdminChatConsumer.get_agent_response failed for session_key=%s", self.session_key)
            response_text, metadata, suggestions, ai_message_id = FRIENDLY_ERROR_MESSAGE, None, [], None

        requires_confirmation = bool(metadata and metadata.get('pending_action'))

        await self.send(text_data=json.dumps({
            "type": "message", "sender": "ai", "message": response_text,
            "requires_confirmation": requires_confirmation,
            "metadata": metadata,
            "suggestions": suggestions,
            # NEW — FIX: pehle frontend ke paas is AI message ka koi real
            # numeric ID nahi hota tha, is liye feedback (thumbs up/down)
            # bhejte waqt session_key (UUID) jaisi galat cheez
            # /api/v1/chat/message/<int:message_id>/feedback/ mein daal
            # deta tha — jo URL pattern se match hi nahi karti (404 aata
            # tha). Ab asal ChatMessage.id yahan diya ja raha hai.
            "message_id": ai_message_id,
        }))

    @sync_to_async
    def get_session_user_id(self):
        session = ChatSession.objects.filter(session_key=self.session_key).first()
        return session.user_id if session else None

    @sync_to_async
    def get_agent_response(self, user_message, file_id=None):
        chat_session = ChatSession.objects.select_related('user').get(session_key=self.session_key)
        user = chat_session.user

        ChatMessage.objects.create(session=chat_session, sender='user', message=escape_for_storage(user_message))

        # CRITICAL FIX: pehle ye `session__user=user, session__channel='admin'`
        # se query hota tha — jo is USER ke SAARE admin sessions (alag browser
        # tabs, purani testing sessions, etc.) ka history ek sath mila deta
        # tha, is CURRENT conversation tak scoped nahi tha. Isi wajah se model
        # ko kabhi-kabhi bilkul unrelated purani conversations ka context mil
        # jata tha (jaise ek purani test session mein poocha gaya "what is
        # date today", ya kisi aur session mein discuss huay products) aur wo
        # unhe current turn ke sath confuse kar deta tha. Ab sirf ISI session
        # (`chat_session`) ka history milta hai — bilkul isolated.
        previous_messages = list(
            ChatMessage.objects.filter(session=chat_session)
            .order_by('-created_at')[1:MAX_HISTORY_MESSAGES + 1]
        )
        previous_messages.reverse()

        chat_history = []
        for msg in previous_messages:
            text = unescape_for_context(msg.message)
            if msg.sender == 'user':
                chat_history.append(HumanMessage(content=text))
            else:
                chat_history.append(AIMessage(content=text))

        token = getattr(self, 'token', None)
        token_user = get_user_from_token(token) if token else None
        trusted = token_user is not None and token_user.pk == user.pk
        reply = try_admin(
            user_message, chat_history=chat_history, user=user, session_key=self.session_key,
            verified=True, trusted=trusted, file_id=file_id,
        )
        if reply is None:
            reply = old_agent.admin_help(user_message, self.session_key)
        output, metadata, suggestions = reply

        ai_message = ChatMessage.objects.create(session=chat_session, sender='ai', message=output, metadata=metadata)

        return output, metadata, suggestions, ai_message.id