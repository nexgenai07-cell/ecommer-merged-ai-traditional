from django.contrib import admin

# Register your models here.

from .models import PaymentAccount


@admin.register(PaymentAccount)
class PaymentAccountAdmin(admin.ModelAdmin):
    list_display = ("id", "method", "account_holder_name", "account_number", "is_active", "sort_order")
    list_filter = ("method", "is_active")
    search_fields = ("account_holder_name", "account_number", "iban")
