# PATH: apps/stores/serializers.py

from rest_framework import serializers
from .models import Store


class StoreSerializer(serializers.ModelSerializer):
    # Read-only: the QR image is uploaded through the dedicated QR endpoint
    # (API 74.9). Returned here as a full URL (or null) so the store object
    # carries it, as the Admin Settings page expects.
    payment_qr_image = serializers.ImageField(read_only=True)

    class Meta:
        model = Store
        fields = [
            'id', 'name', 'logo', 'subdomain', 'phone', 'address',
            'plan', 'is_active', 'payment_qr_image', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'subdomain', 'plan', 'created_at', 'updated_at']