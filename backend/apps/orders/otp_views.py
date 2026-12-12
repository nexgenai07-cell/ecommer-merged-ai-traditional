# PATH: apps/orders/otp_views.py
#
# REMOVED (Dec 2026 - no OTP at checkout): placing an order no longer needs
# an emailed code, for guests or logged-in customers (see CheckoutView).
#
# These two endpoints are kept ONLY so a frontend that still calls them
# keeps working until it is updated: they send no email, store nothing and
# always answer "already verified". Delete this file and its two routes in
# urls.py once the frontend no longer calls /checkout/send-otp/ and
# /checkout/verify-otp/.

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.permissions import IsCustomer

_ANSWER = {
    "message": "No verification code is needed to place an order.",
    "already_verified": True,
    "otp_required": False,
}


class SendCheckoutOTPView(APIView):
    """POST /api/v1/orders/checkout/send-otp/  (inert - see module note)"""

    permission_classes = [permissions.IsAuthenticated, IsCustomer]

    def post(self, request):
        return Response(_ANSWER, status=status.HTTP_200_OK)


class VerifyCheckoutOTPView(APIView):
    """POST /api/v1/orders/checkout/verify-otp/  (inert - see module note)"""

    permission_classes = [permissions.IsAuthenticated, IsCustomer]

    def post(self, request):
        return Response(_ANSWER, status=status.HTTP_200_OK)
