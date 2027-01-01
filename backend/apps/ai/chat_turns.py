# PATH: apps/ai/chat_turns.py
#
# Chat ke "turn" (user message -> AI jawab) ka common code. Customer (consumers.py) aur
# admin (admin_consumers.py) dono yahi use karte hain.
#
# Websocket par client ye bhej sakta hai:
#   {"message": "..."}                                        naya message (pehle jaisa)
#   {"type": "stop"}                                          chal raha jawab rok do
#   {"type": "regenerate", "message_id": <AI msg id, optional>}   aakhri jawab dobara
#   {"type": "edit", "message_id": <user msg id>, "message": "..."}
#
# Purana jawab / purani chat tab tak DB mein salamat rehti hai jab tak naye jawab ka
# kam az kam aik hissa user tak na pahunch jaye.

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from langchain_core.messages import HumanMessage, AIMessage

from apps.ai.models import ChatSession, ChatMessage
from apps.ai.message_sanitization import (
    validate_message, escape_for_storage, unescape_for_context, MessageValidationError,
)
from apps.ai.multi_agent import admin_actions, cart_actions
from apps.ai.multi_agent.tables import tabulate
from apps.ai.rate_limiting import check_all_rate_limits
from apps.ai.ws_auth import extract_token_from_scope, is_token_expired_or_invalid

logger = logging.getLogger(__name__)

MAX_HISTORY_MESSAGES = 40
CHUNK_SIZE_WORDS = 4
FRIENDLY_ERROR_MESSAGE = "Sorry, kuch masla ho gaya hai. Please thodi dair baad dobara koshish karein."


def _chunk_delay():
    """Do chunks ke beech ka waqfa (seconds). .env: AI_CHUNK_DELAY=0.04"""
    try:
        return max(0.0, float(os.getenv("AI_CHUNK_DELAY", "0.04")))
    except ValueError:
        return 0.04


def split_chunks(text):
    words = (text or "").split(' ')
    size = CHUNK_SIZE_WORDS
    return [' '.join(words[i:i + size]) + (' ' if i + size < len(words) else '')
            for i in range(0, len(words), size)] or ['']


class TurnError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Turn:
    mode: str                     # "message" | "edit" | "regenerate"
    session: ChatSession
    user_message: ChatMessage
    text: str                     # asal (unescaped) text jo AI ko jata hai
    history: list = field(default_factory=list)
    file_id: str = None

    @property
    def executes_action(self):
        """'confirm' wala message order / cart / admin ka kaam ASAL mein chala deta hai."""
        return _is_confirm(self.text)


def _is_confirm(text):
    return bool(cart_actions._CONFIRM.match(text or "") or admin_actions._CONFIRM.match(text or ""))


def clear_pending(user_id, session_key):
    """
    Adhoora preview / draft hata do. Stop, edit aur retry par zaroori hai: warna user baad mein
    'confirm' likhe to wo kaam chal sakta hai jo ab chat mein dikh hi nahi raha.
    """
    keys = [f"multi_agent:typo:{session_key}", f"multi_agent:intent:{user_id}:{session_key}",
            f"multi_agent:chatcart:{user_id}:{session_key}",
            f"multi_agent:checkout:{user_id}:{session_key}"]
    if user_id is not None:
        keys += [f"multi_agent:{name}:{user_id}:{session_key}"
                 for name in ("cart", "admin", "direct", "direct_draft", "discount", "batch", "guided")]
    cache.delete_many(keys)


def _history_before(session, message):
    """`message` se pehle ke aakhri MAX_HISTORY_MESSAGES (sirf isi session ke)."""
    rows = list(session.messages.filter(id__lt=message.id).order_by('-id')[:MAX_HISTORY_MESSAGES])
    rows.reverse()
    history = []
    for row in rows:
        text = unescape_for_context(row.message)
        if row.sender != 'user':     # AI ko table se pehle wala asal jawab
            text = (row.metadata or {}).get('plain') or text
        history.append(HumanMessage(content=text) if row.sender == 'user' else AIMessage(content=text))
    return history


def _validate(text):
    try:
        validate_message(text)
    except MessageValidationError as exc:
        raise TurnError("INVALID_MESSAGE", str(exc))


def _require_no_action_since(session, message):
    """Jis message ke baad koi 'confirm' chal chuka ho usay edit / retry nahi kar sakte."""
    later = session.messages.filter(sender='user', id__gte=message.id).values_list('message', flat=True)
    if any(_is_confirm(unescape_for_context(text)) for text in later):
        raise TurnError("ACTION_LOCKED",
                        "Is ke baad aik kaam confirm ho chuka hai, is liye ye message edit ya retry nahi ho sakta.")


def _attachment_of(message):
    meta = message.metadata or {}
    if meta.get('file_id'):
        return meta['file_id']
    if meta.get('attachment_url'):   # is update se pehle ke messages
        raise TurnError("ATTACHMENT_UNAVAILABLE", "Is message ki file dobara upload karke naya message bhejein.")
    return None


def _message_id(data):
    try:
        return int(data.get("message_id"))
    except (TypeError, ValueError):
        return None


def prepare_new(session, data):
    text = data.get("message", "")
    _validate(text)
    file_id = (data.get("attachment") or {}).get("file_id")
    metadata = None
    if file_id:
        from apps.ai.models import ChatUpload
        try:
            upload = ChatUpload.objects.filter(id=file_id).first()
        except (ValueError, TypeError, ValidationError):
            upload = None
        if upload:
            metadata = {'file_id': str(upload.id), 'attachment_url': upload.file.url}
        else:
            file_id = None
    message = ChatMessage.objects.create(
        session=session, sender='user', message=escape_for_storage(text), metadata=metadata,
    )
    _touch(session)
    return Turn("message", session, message, text, _history_before(session, message), file_id)


def prepare_edit(session, data):
    text = data.get("message", "")
    _validate(text)
    if not text.strip():
        raise TurnError("INVALID_MESSAGE", "Message khali nahi ho sakta.")
    message = session.messages.filter(id=_message_id(data), sender='user').first()
    if message is None:
        raise TurnError("NOT_FOUND", "Ye message is chat mein nahi mila.")
    _require_no_action_since(session, message)
    file_id = _attachment_of(message)
    return Turn("edit", session, message, text, _history_before(session, message), file_id)


def prepare_regenerate(session, data):
    """Aakhri user message ka jawab dobara (jawab Stop ki wajah se aaya hi na ho to bhi)."""
    message = session.messages.filter(sender='user').order_by('-id').first()
    if message is None:
        raise TurnError("NOT_FOUND", "Is chat mein abhi koi message nahi.")
    if data.get("message_id") is not None:
        target = session.messages.filter(sender='ai', id__gt=message.id, id=_message_id(data)).first()
        if target is None:
            raise TurnError("NOT_LAST", "Sirf aakhri jawab dobara ban sakta hai.")
    _require_no_action_since(session, message)
    file_id = _attachment_of(message)
    text = unescape_for_context(message.message)
    return Turn("regenerate", session, message, text, _history_before(session, message), file_id)


def _touch(session):
    """Sidebar ki tarteeb ke liye updated_at. .update() is liye ke pin / title overwrite na hon."""
    ChatSession.objects.filter(pk=session.pk).update(updated_at=timezone.now())


@transaction.atomic
def commit(turn, output, metadata, stopped=False):
    """AI jawab save karo; edit / regenerate mein purane ki jagah. AI message ki id deta hai."""
    if turn.mode == "edit":
        turn.user_message.message = escape_for_storage(turn.text)
        turn.user_message.edited_at = timezone.now()
        turn.user_message.save(update_fields=['message', 'edited_at'])
    if turn.mode in ("edit", "regenerate"):
        turn.session.messages.filter(id__gt=turn.user_message.id).delete()
    if stopped:
        metadata = {**(metadata or {}), "stopped": True}
    message = ChatMessage.objects.create(session=turn.session, sender='ai', message=output, metadata=metadata)
    _touch(turn.session)
    return message.id


PREPARE = {"message": prepare_new, "edit": prepare_edit, "regenerate": prepare_regenerate}


class ChatTurnMixin:
    """
    AsyncWebsocketConsumer ke saath use hota hai. Consumer ko ye dena hota hai:
      load_session()                      -> ChatSession ya None (sync)
      generate(turn)                      -> (text, metadata, suggestions) (sync, DB mein message save NAHI karta)
      streams(data)                       -> True ho to chunks mein, warna aik "message"
      send_full(text, metadata, suggestions, message_id, turn)
      send_failure(mode, stream)
    """

    def init_turns(self):
        self.token = getattr(self, 'token', None) or extract_token_from_scope(self.scope)
        self._lock = asyncio.Lock()
        self._tasks = set()
        self._current_stop = None     # chal rahe turn ka stop Event (None = kuch nahi chal raha)
        self._stoppable = False
        self._orphan = None           # stop ke baad background mein khatam hota generation

    async def send_json(self, payload):
        try:
            await self.send(text_data=json.dumps(payload, ensure_ascii=False, default=str))
        except Exception:             # user tab band kar chuka: jawab phir bhi save hoga
            logger.info("chat send fail (socket band)", exc_info=True)

    async def send_error(self, code, message):
        await self.send_json({"type": "error", "code": code, "message": message})

    async def handle_frame(self, text_data):
        try:
            data = json.loads(text_data)
            kind = data.get("type") or "message"
        except (json.JSONDecodeError, TypeError, AttributeError):
            await self.send_json({"type": "error", "message": "Invalid message format — expected JSON."})
            return

        if kind == "stop":
            await self.request_stop()
            return
        if kind == "ping":
            await self.send_json({"type": "pong"})
            return
        if kind not in PREPARE:
            kind = "message"         # purana frontend koi aur "type" bhejta ho to

        if self.token and is_token_expired_or_invalid(self.token):
            await self.send_error("SESSION_EXPIRED", "Session expired, please log in again.")
            await self.close(code=4401)
            return
        if not await self.still_allowed():
            return
        session = await database_sync_to_async(self.load_session)()
        ip = getattr(self, 'client_ip', None)
        if not await sync_to_async(check_all_rate_limits)(self.session_key, getattr(session, 'user_id', None), ip):
            await self.send_error("RATE_LIMITED", "Too many messages — please wait a moment before sending again.")
            return
        # naye messages queue ho jate hain (pehle jaisa); edit / retry chalte jawab ke dauran nahi
        if kind != "message" and self._tasks:
            await self.send_error("BUSY", "Pehle chal raha jawab poora hone dein ya Stop dabayein.")
            return

        task = asyncio.create_task(self._run_turn(kind, data))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def request_stop(self):
        if self._current_stop is None:
            return
        if not self._stoppable:
            await self.send_error("NOT_STOPPABLE", "Ye kaam chal raha hai, isay beech mein nahi roka ja sakta.")
            return
        self._current_stop.set()

    async def _run_turn(self, kind, data):
        async with self._lock:
            stop = asyncio.Event()
            self._current_stop, self._stoppable = stop, True
            stream = self.streams(data)
            try:
                await self._process(kind, data, stop, stream)
            except TurnError as exc:
                await self.send_error(exc.code, exc.message)
            except Exception:
                logger.exception("chat turn fail session_key=%s", self.session_key)
                await self.send_failure(kind, stream)
            finally:
                self._current_stop, self._stoppable = None, False

    async def _process(self, kind, data, stop, stream):
        if self._orphan is not None:           # pichla roka hua generation poora hone do
            await self._orphan
            self._orphan = None

        session = await database_sync_to_async(self.load_session)()
        turn = await database_sync_to_async(PREPARE[kind])(session, data)
        self._stoppable = not turn.executes_action
        user_id = session.user_id
        if kind != "message":
            await sync_to_async(clear_pending)(user_id, self.session_key)

        await self.send_json({"type": "message_start", "mode": kind, "user_message_id": turn.user_message.id})

        generation = asyncio.ensure_future(
            database_sync_to_async(self.generate, thread_sensitive=False)(turn))
        stop_wait = asyncio.ensure_future(stop.wait())
        await asyncio.wait({generation, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
        stop_wait.cancel()

        if stop.is_set():
            self._orphan = asyncio.ensure_future(self._discard(generation, user_id))
            await self._send_stopped(turn, None)
            return

        output, metadata, suggestions = generation.result()
        plain, output = output, tabulate(output)
        saved = {**(metadata or {}), "plain": plain} if output != plain else metadata

        if not stream:
            message_id = await database_sync_to_async(commit)(turn, output, saved)
            await self.send_full(output, metadata, suggestions, message_id, turn)
            await self._send_changes()
            return

        sent = []
        chunks = split_chunks(output)
        delay = _chunk_delay()
        for index, chunk in enumerate(chunks):
            if stop.is_set():
                partial = ''.join(sent)
                message_id = None
                if partial:
                    message_id = await database_sync_to_async(commit)(turn, partial, metadata, True)
                await sync_to_async(clear_pending)(user_id, self.session_key)
                await self._send_stopped(turn, message_id)
                return
            payload = {"type": "message_chunk", "sender": "ai", "chunk": chunk, "done": index == len(chunks) - 1}
            if payload["done"]:
                payload["message_id"] = await database_sync_to_async(commit)(turn, output, saved)
                payload["user_message_id"] = turn.user_message.id
                payload["metadata"] = metadata
                payload["suggestions"] = suggestions
            await self.send_json(payload)
            sent.append(chunk)
            if not payload["done"] and delay:
                await asyncio.sleep(delay)
        await self._send_changes()

    async def _send_changes(self):
        """Cart / wishlist badli ho to frontend ko batao, wo dobara fetch kare."""
        changed = getattr(self, "changed", None)
        if changed:
            await self.send_json({"type": "data_changed", "resources": sorted(changed)})
            changed.clear()

    async def _discard(self, generation, user_id):
        try:
            await generation
        except Exception:
            logger.exception("roka hua generation fail session_key=%s", self.session_key)
        await sync_to_async(clear_pending)(user_id, self.session_key)

    async def _send_stopped(self, turn, message_id):
        """message_id None = kuch save nahi hua (edit / retry mein purani chat jaisi thi waisi hai)."""
        await self.send_json({
            "type": "stopped", "mode": turn.mode,
            "user_message_id": turn.user_message.id, "message_id": message_id,
        })