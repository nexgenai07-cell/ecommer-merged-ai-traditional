# PATH: apps/ai/admin_consumers.py

import json
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async

from apps.ai.models import ChatSession
from apps.ai.chat_turns import ChatTurnMixin, FRIENDLY_ERROR_MESSAGE
from apps.ai.ws_auth import extract_token_from_scope, get_user_from_token
from apps.ai.multi_agent.admin_reader import try_admin
from apps.ai import admin_auth
from apps.ai.multi_agent import old_agent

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


class AdminChatConsumer(ChatTurnMixin, AsyncWebsocketConsumer):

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
        self.init_turns()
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
        await self.handle_frame(text_data)   # message / edit / regenerate / stop (chat_turns.py)

    async def still_allowed(self):
        # har message par dobara: admin deactivate / role badla ho to foran band
        if await self.check_admin_session():
            return True
        await self.close(code=4403)
        return False

    def streams(self, data):
        # purana admin frontend aik "message" event leta hai; chunks ke liye "stream": true bhejein
        return data.get("stream") is True

    async def send_full(self, text, metadata, suggestions, message_id, turn):
        await self.send_json({
            "type": "message", "sender": "ai", "message": text,
            "requires_confirmation": bool(metadata and metadata.get('pending_action')),
            "metadata": metadata,
            "suggestions": suggestions,
            "message_id": message_id,
            "user_message_id": turn.user_message.id,
        })

    async def send_failure(self, mode, stream):
        if mode == "message" and not stream:   # pehle jaisa
            await self.send_json({"type": "message", "sender": "ai", "message": FRIENDLY_ERROR_MESSAGE,
                                  "requires_confirmation": False, "metadata": None, "suggestions": [],
                                  "message_id": None})
        else:
            await self.send_json({"type": "error", "message": FRIENDLY_ERROR_MESSAGE})

    def load_session(self):
        return ChatSession.objects.select_related('user').get(session_key=self.session_key)

    def generate(self, turn):
        """(text, metadata, suggestions). Message save chat_turns.py karta hai."""
        user = turn.session.user
        token = getattr(self, 'token', None)
        token_user = get_user_from_token(token) if token else None
        trusted = token_user is not None and token_user.pk == user.pk
        reply = try_admin(
            turn.text, chat_history=turn.history, user=user, session_key=self.session_key,
            verified=True, trusted=trusted, file_id=turn.file_id,
        )
        if reply is None:
            reply = old_agent.admin_help(turn.text, self.session_key)
        return reply