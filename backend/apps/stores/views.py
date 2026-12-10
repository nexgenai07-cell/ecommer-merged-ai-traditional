# PATH: ecommerce/apps/stores/views.py
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AdminOnboardingState, Store


class MyStoreView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        store = Store.objects.filter(admins=request.user, is_active=True).first()
        if not store:
            store = Store.objects.filter(is_active=True).first()
        if not store:
            return Response({'detail': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'id': store.id,
            'name': store.name,
            'subdomain': store.subdomain,
            'phone': store.phone,
            'address': store.address,
            'plan': store.plan,
            'is_active': store.is_active,
            'logo': request.build_absolute_uri(store.logo.url) if store.logo else None,
            'payment_qr_image': (
                request.build_absolute_uri(store.payment_qr_image.url)
                if store.payment_qr_image
                else None
            ),
        })


class OnboardingView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        state, _ = AdminOnboardingState.objects.get_or_create(user=request.user)
        return Response({
            'dismissed': state.dismissed_at is not None,
            'dismissed_at': state.dismissed_at,
        })


class OnboardingDismissView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        state, _ = AdminOnboardingState.objects.get_or_create(user=request.user)
        state.dismissed_at = timezone.now()
        state.save(update_fields=['dismissed_at'])
        return Response({
            'dismissed': True,
            'dismissed_at': state.dismissed_at,
        })