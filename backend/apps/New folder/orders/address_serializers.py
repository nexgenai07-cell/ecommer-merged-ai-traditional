# PATH: apps/orders/address_serializers.py

import re

from rest_framework import serializers
from .models import Address
from .phone_utils import PHONE_ERROR, is_valid_local_phone, to_local_phone
from .locations import check_city_province

# Reused as-is from serializers.py (checkout) so address-book validation
# matches checkout validation exactly.
# Phone rules live in phone_utils.py.
POSTAL_CODE_RE = re.compile(r'^\d{4,6}$')
CITY_RE = re.compile(r'^[A-Za-z\s]+$')
CITY_MAX_LENGTH = 30


# GET /api/v1/addresses/ list items, and the response shape for
# create/update/set-default.
class AddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = Address
        fields = [
            "id",
            "label",
            "shipping_address",
            "city",
            "postal_code",
            "phone",
            "is_default",
        ]


# POST /api/v1/addresses/ (create) and PUT /api/v1/addresses/{id}/ (edit) —
# same fields for both, per the spec ("Same fields as create.").
class AddressWriteSerializer(serializers.ModelSerializer):
    # NEW (Bug 9): the province dropdown value. Not stored (the Address
    # model has no province column) - it is only used to check that the
    # city really is in the selected province, same as checkout does.
    province = serializers.CharField(
        write_only=True, required=False, allow_blank=True, max_length=50
    )

    class Meta:
        model = Address
        fields = [
            "label",
            "shipping_address",
            "city",
            "postal_code",
            "phone",
            "is_default",
        ]
        extra_kwargs = {
            "city": {"max_length": CITY_MAX_LENGTH},
            "postal_code": {"required": False, "allow_blank": True},
            "phone": {"required": False, "allow_blank": True},
            "is_default": {"required": False, "default": False},
        }

    def validate(self, attrs):
        province = (attrs.pop("province", "") or "").strip()
        city_sent = "city" in attrs
        city = (attrs.get("city") if city_sent else getattr(self.instance, "city", "")) or ""
        city = city.strip()

        # Nothing to compare when no city is being set and no province sent.
        if not city or not (city_sent or province):
            return attrs

        if not province:
            raise serializers.ValidationError({"province": "Please select your province."})

        _canonical, error = check_city_province(city, province)
        if error:
            raise serializers.ValidationError({"province": error})
        return attrs

    def validate_label(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Label cannot be blank.")
        return value

    def validate_shipping_address(self, value):
        value = value.strip()
        if len(value) < 8:
            raise serializers.ValidationError(
                "Shipping address looks too short — please enter a full address."
            )
        return value

    def validate_city(self, value):
        value = value.strip()
        if value and not CITY_RE.match(value):
            raise serializers.ValidationError(
                "City name should contain letters only (no numbers or symbols)."
            )
        return value

    def validate_postal_code(self, value):
        value = (value or "").strip()
        if value and not POSTAL_CODE_RE.match(value):
            raise serializers.ValidationError(
                "Postal code should be 4-6 digits (leave blank if unknown)."
            )
        return value

    def validate_phone(self, value):
        if not (value or "").strip():
            return ""  # optional
        cleaned = to_local_phone(value)
        if not is_valid_local_phone(cleaned):
            raise serializers.ValidationError(PHONE_ERROR)
        return cleaned