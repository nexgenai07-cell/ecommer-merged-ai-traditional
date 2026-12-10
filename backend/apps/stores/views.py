# PATH: apps/stores/views.py

from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AdminOnboardingState, Store
from .onboarding import build_onboarding
from .serializers import StoreSerializer
from apps.users.permissions import IsAdmin


class MyStoreView(generics.RetrieveUpdateAPIView):
    """
    GET /api/v1/stores/me/  -> view current store details (any authenticated user)
    PUT /api/v1/stores/me/  -> update store details (admin only)

    Single-store setup — always returns the one store that exists.
    """
    serializer_class = StoreSerializer

    def get_object(self):
        return Store.objects.first()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsAdmin()]


def _admin_store(user):
    # Same pattern as categories/products: admin ka apna store.
    return user.administered_stores.first()


class OnboardingView(APIView):
    """
    GET /api/v1/stores/me/onboarding/  (admin only)

    Admin dashboard ka "Get your store ready - X of 9 done" card.
    Step ka done/pending status har request par live DB se nikalta hai.

    Response:
      {
        "store_id": 1, "completed": 6, "total": 9, "percent": 67,
        "all_done": false, "next_step": "discount",
        "dismissed": false,
        "groups": [{"key", "label", "steps": [
            {"key", "group", "title", "description", "done",
             "target", "details": [...]}]}]
      }
    "dismissed" us admin ke apne X button ka state hai (per-user).
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def get(self, request):
        store = _admin_store(request.user)
        if store is None:
            return Response(
                {"detail": "This admin user is not associated with any store."},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = build_onboarding(store)
        state = AdminOnboardingState.objects.filter(user=request.user).first()
        data["dismissed"] = bool(state and state.dismissed_at)
        return Response(data)


class OnboardingDismissView(APIView):
    """
    POST   /api/v1/stores/me/onboarding/dismiss/  -> card chhupa do (X button)
    DELETE /api/v1/stores/me/onboarding/dismiss/  -> dobara dikhao

    Sirf usi admin ke liye jo call kare - baqi admins ka card nahi chhupta.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request):
        AdminOnboardingState.objects.update_or_create(
            user=request.user,
            defaults={"dismissed_at": timezone.now()},
        )
        return Response({"dismissed": True})

    def delete(self, request):
        AdminOnboardingState.objects.update_or_create(
            user=request.user,
            defaults={"dismissed_at": None},
        )
        return Response({"dismissed": False})