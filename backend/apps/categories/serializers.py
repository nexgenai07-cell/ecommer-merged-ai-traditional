# PATH: apps/categories/serializers.py

from django.db import transaction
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

    # FIX (Dec 2026 - related categories bug): these two fields were
    # documented (API 23-26, v5.25) and the model/migration/admin already
    # had Category.related_categories, but the serializer never exposed
    # them - so the ids sent by the frontend were silently dropped on save
    # and nothing was returned.
    #   related_categories   read-only  [{"id": 21, "name": "covers"}]
    #                        (active, non-deleted only, sorted by name)
    #   related_category_ids write-only list of ids. Field left out = keep
    #                        the current list, [] = clear the list.
    related_categories = serializers.SerializerMethodField()
    related_category_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        write_only=True,
        required=False,
        allow_empty=True,
    )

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
            "related_categories",
            "related_category_ids",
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

    def get_related_categories(self, obj):
        # .all() is served from prefetch_related("related_categories") set in
        # CategoryViewSet.get_queryset(), so the list endpoint does not run
        # one extra query per category.
        related = [
            c for c in obj.related_categories.all()
            if c.is_active and not c.is_delete
        ]
        related.sort(key=lambda c: (c.name or "").lower())
        return [{"id": c.id, "name": c.name} for c in related]

    def validate_related_category_ids(self, value):
        # remove duplicates, keep the order the admin sent
        ids = list(dict.fromkeys(value))

        if self.instance is not None and self.instance.pk in ids:
            raise serializers.ValidationError(
                "A category cannot be related to itself."
            )

        # Only categories of the SAME store that are not deleted can be chosen.
        if self.instance is not None:
            store = self.instance.store
        else:
            request = self.context.get("request")
            store = (
                request.user.administered_stores.first()
                if request is not None and request.user.is_authenticated
                else None
            )

        found = set(
            Category.objects.filter(
                pk__in=ids, is_delete=False, store=store
            ).values_list("pk", flat=True)
        )
        missing = [i for i in ids if i not in found]
        if missing:
            raise serializers.ValidationError(
                "Category id(s) not found: "
                + ", ".join(str(i) for i in missing)
                + "."
            )
        return ids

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
        related_ids = validated_data.pop("related_category_ids", None)
        with transaction.atomic():
            category = super().create(validated_data)
            if related_ids is not None:
                category.related_categories.set(related_ids)
        return category

    def update(self, instance, validated_data):
        # None  -> field was not sent: keep the current related categories
        # []    -> clear the list
        related_ids = validated_data.pop("related_category_ids", None)
        with transaction.atomic():
            category = super().update(instance, validated_data)
            if related_ids is not None:
                category.related_categories.set(related_ids)
        return category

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