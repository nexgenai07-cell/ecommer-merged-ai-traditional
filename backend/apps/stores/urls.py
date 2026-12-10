# PATH: apps/stores/urls.py

from django.urls import path
from .views import MyStoreView, OnboardingDismissView, OnboardingView

urlpatterns = [
    path('me/', MyStoreView.as_view(), name='my-store'),
    path('me/onboarding/', OnboardingView.as_view(), name='store-onboarding'),
    path(
        'me/onboarding/dismiss/',
        OnboardingDismissView.as_view(),
        name='store-onboarding-dismiss',
    ),
]