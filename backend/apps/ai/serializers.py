# PATH: apps/ai/serializers.py

from rest_framework import serializers
from .models import ChatSession, ChatMessage, AuditLog
from .message_sanitization import unescape_for_context


class ChatMessageSerializer(serializers.ModelSerializer):
    """Used to show individual messages inside a chat session's history."""

    # user ka text DB mein HTML-escaped hota hai; copy / edit ke liye asal text do
    message = serializers.SerializerMethodField()

    class Meta:
        model = ChatMessage
        fields = ['id', 'sender', 'message', 'metadata', 'rating', 'edited_at', 'created_at']
        # id and created_at are set automatically, never sent by the client
        read_only_fields = ['id', 'created_at']

    def get_message(self, obj):
        return unescape_for_context(obj.message) if obj.sender == 'user' else obj.message


class ChatSessionSerializer(serializers.ModelSerializer):
    """Lightweight serializer — used when listing sessions, no messages included."""

    class Meta:
        model = ChatSession
        fields = ['id', 'session_key', 'user', 'store', 'started_at', 'updated_at']
        read_only_fields = ['id', 'started_at', 'updated_at']


class ChatSessionHistorySerializer(serializers.ModelSerializer):
    """Full serializer — used for the 'history' endpoint, includes all messages."""

    # nested messages, ordered oldest -> newest (handled by Meta.ordering on ChatMessage)
    messages = ChatMessageSerializer(many=True, read_only=True)

    class Meta:
        model = ChatSession
        fields = ['id', 'session_key', 'user', 'store', 'title', 'is_pinned',
                  'started_at', 'updated_at', 'messages']


class AuditLogSerializer(serializers.ModelSerializer):
    """Read-only serializer — audit logs are created by the system, not via API input."""

    # shows the admin's email instead of just their numeric id, easier to read
    user_email = serializers.CharField(source='user.email', read_only=True, default='system')

    # NEW (Sep 2026 — Audit Logs table bug): the table only had the
    # numeric user id to show ("USER: 88"), with no way to know which
    # admin that was. User.name already exists (used elsewhere, e.g.
    # AuditLogUserListView's {id, name, email}) so it's exposed here too
    # — 'System' default matches user_email's fallback for the same
    # user=None case (e.g. an automated/system-triggered action).
    user_name = serializers.CharField(source='user.name', read_only=True, default='System')

    # NEW: name of the CUSTOMER the action was about (complaint / return /
    # order / payment / notification sent to one customer), shown next to
    # the Entity ID. Null for entities with no customer (product,
    # category, ...). See apps/ai/audit_customer.py.
    customer_name = serializers.SerializerMethodField()

    # NEW (Oct 2026): name of the ENTITY the row is about, for EVERY entity
    # type - the customer's name for order / payment / return / complaint /
    # notification (same as customer_name above), the product's name for
    # product / inventory, the category's name for category, the code for
    # discount. Read live from the record, matched on entity + entity_id,
    # so a rename shows on old rows too. entity_label is the ready-made
    # text for the Entity ID column: "7 - Product name", or just "7" when
    # no name can be found. See apps/ai/audit_customer.py.
    entity_name = serializers.SerializerMethodField()
    entity_label = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = [
            'id', 'user', 'user_name', 'user_email', 'action', 'entity', 'entity_id',
            'customer_name', 'entity_name', 'entity_label',
            'old_data', 'new_data', 'ip_address', 'source', 'created_at',
        ]
        read_only_fields = fields  # nothing on AuditLog should be editable through the API

    def get_customer_name(self, obj):
        # The list view pre-computes names for the whole page in a few
        # queries; a single-object call falls back to a one-off lookup.
        names = self.context.get('customer_names')
        if names is None:
            from .audit_customer import customer_names_for_logs
            names = customer_names_for_logs([obj])
        return names.get((obj.entity, obj.entity_id))

    def _entity_names(self, obj):
        names = self.context.get('entity_names')
        if names is None:
            from .audit_customer import entity_names_for_logs
            names = entity_names_for_logs([obj])
        return names

    def get_entity_name(self, obj):
        return self._entity_names(obj).get((obj.entity, obj.entity_id))

    def get_entity_label(self, obj):
        if obj.entity_id is None:
            return ""
        name = self.get_entity_name(obj)
        return f"{obj.entity_id} \u2014 {name}" if name else str(obj.entity_id)