# PATH: apps/ai/admin.py

from django.contrib import admin
from django.contrib import messages
from .models import ChatSession, ChatMessage, AuditLog


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    readonly_fields = ['sender', 'message', 'metadata', 'created_at']
    can_delete = False


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'session_key', 'user', 'store', 'started_at', 'updated_at']
    search_fields = ['session_key', 'user__email']
    list_filter = ['store']
    inlines = [ChatMessageInline]


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ['id', 'session', 'sender', 'short_message', 'created_at']
    list_filter = ['sender']
    search_fields = ['message']

    def short_message(self, obj):
        return obj.message[:50]
    short_message.short_description = 'Message'


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'action', 'entity', 'entity_id', 'source', 'created_at']
    list_filter = ['action', 'entity', 'source']
    search_fields = ['action', 'entity']
