# PATH: apps/categories/admin.py

from django.contrib import admin
from .models import Category


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ['id', 'name', 'store', 'created_at']
    search_fields = ['name']
    list_filter = ['store']
    # "You May Also Like" cross-sell: is category ke saath kaunsi
    # categories suggest hon (Mobile -> Covers, Dress -> Shoes)
    filter_horizontal = ['related_categories']