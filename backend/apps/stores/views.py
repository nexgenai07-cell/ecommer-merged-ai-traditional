# PATH: apps/stores/views.py

from django.http import Http404
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.permissions import IsAdmin

from .models import AdminOnboardingState, Store
from .onboarding import build_onboarding
from .serializers import StoreSerializer


def _get_store(user):
    """Same store lookup as MyStoreView: the admin's own store, else the
    single active store (single-store setup)."""
    store = Store.objects.filter(admins=user, is_active=True).first()
    if not store:
        store = Store.objects.filter(is_active=True).first()
    if not store:
        store = Store.objects.first()
    return store


class MyStoreView(generics.RetrieveUpdateAPIView):
    """
    GET /api/v1/stores/me/  -> view current store details (API 21, any
                               authenticated user)
    PUT /api/v1/stores/me/  -> update name / logo / phone / address
                               (API 22, admin only; PATCH also works)

    Single-store setup - the admin's own store, otherwise the one store
    that exists. The response always carries payment_qr_image (full URL or
    null) next to the other store fields.
    """
    serializer_class = StoreSerializer

    def get_object(self):
        store = _get_store(self.request.user)
        if store is None:
            raise Http404('Store not found.')
        return store

    def get_permissions(self):
        if self.request.method == 'GET':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsAdmin()]


class OnboardingView(APIView):
    """
    GET /api/v1/stores/me/onboarding/  (admin only)

    The admin dashboard's "Get your store ready - X of 9 done" card
    (API 22.1). The done / pending state of each step is calculated from
    the live data on every request (see apps/stores/onboarding.py).

    Response: store_id, completed, total, percent, all_done, next_step,
    groups (store_team, catalog, sales -> 9 steps) and dismissed - whether
    the logged-in admin pressed the X on the card (per admin).
    dismissed_at is kept as an extra field for existing frontend code.
    """
    permission_classes = [IsAuthenticated, IsAdmin]

    def get(self, request):
        store = _get_store(request.user)
        if store is None:
            return Response(
                {'detail': 'This admin user is not associated with any store.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = build_onboarding(store)
        state = AdminOnboardingState.objects.filter(user=request.user).first()
        dismissed_at = state.dismissed_at if state else None
        data['dismissed'] = dismissed_at is not None
        data['dismissed_at'] = dismissed_at
        return Response(data)


class OnboardingDismissView(APIView):
    """
    POST   /api/v1/stores/me/onboarding/dismiss/  -> hide the card (X button)
    DELETE /api/v1/stores/me/onboarding/dismiss/  -> show the card again
    Admin only; affects only the logged-in admin (API 22.2).
    """
    permission_classes = [IsAuthenticated, IsAdmin]

    def post(self, request):
        state, _ = AdminOnboardingState.objects.get_or_create(user=request.user)
        state.dismissed_at = timezone.now()
        state.save(update_fields=['dismissed_at'])
        return Response({
            'dismissed': True,
            'dismissed_at': state.dismissed_at,
        })

    def delete(self, request):
        # API 22.2: show the setup guide card again
        state, _ = AdminOnboardingState.objects.get_or_create(user=request.user)
        state.dismissed_at = None
        state.save(update_fields=['dismissed_at'])
        return Response({
            'dismissed': False,
            'dismissed_at': None,
        })