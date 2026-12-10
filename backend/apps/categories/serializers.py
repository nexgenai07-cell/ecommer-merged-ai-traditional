# PATH: apps/categories/serializers.py

from rest_framework import serializers
from .models import Category
from .remote_image import download_image_from_url


class OptionalBooleanField(serializers.BooleanField):
    """
    DRF's BooleanField treats a MISSING key in multipart/form-data as False.
    That silently set is_active=False whenever the admin edited a category
    (image upload => multipart) without sending is_active.
    With default_empty_html = empty, a missing key is simply skipped, so the
    existing value stays unchanged.
    """
    default_empty_html = serializers.empty


class CategorySerializer(serializers.ModelSerializer):
    image = serializers.ImageField(required=False)
    image_url = serializers.SerializerMethodField(read_only=True)
    # NEW (Bug 6): kisi bhi website se drag-drop ki gayi image ka URL.
    # Backend khud download karke Cloudinary par upload karta hai.
    remote_image_url = serializers.URLField(
        write_only=True,
        required=False,
        allow_blank=True,
    )
    product_count = serializers.SerializerMethodField()
    is_active = OptionalBooleanField(required=False)

    class Meta:
        model = Category
        fields = [
            "id",
            "name",
            "description",
            "image",
            "image_url",
            "remote_image_url",
            "is_active",
            "product_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "created_at",
            "updated_at",
        ]

    def get_image_url(self, obj):
        if obj.image:
            return obj.image.url.replace("http://", "https://")
        return None

    def get_product_count(self, obj):
        return obj.products.filter(is_active=True).count()

    def validate(self, attrs):
        remote_url = attrs.pop("remote_image_url", None)

        # Agar asli file bhi aayi hai to wohi use hogi, URL ignore.
        if remote_url and not attrs.get("image"):
            attrs["image"] = download_image_from_url(remote_url)

        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        # UPDATED (v4.0): related_name changed from 'stores' to
        # 'administered_stores' — see Store.admins M2M.
        validated_data["store"] = request.user.administered_stores.first()
        return super().create(validated_data)

    def validate_name(self, value):
        qs = Category.objects.filter(
            name=value,
            is_delete=False,
        )

        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)

        if qs.exists():
            raise serializers.ValidationError(
                "A category with this name already exists."
            )

        return value