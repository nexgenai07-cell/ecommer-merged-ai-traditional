# PATH: apps/users/views.py
from datetime import timedelta
from threading import Thread
from rest_framework import status, generics, permissions
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError

from django.contrib.auth.tokens import default_token_generator
from django.utils import timezone
from django.utils.http import (
    urlsafe_base64_encode,
    urlsafe_base64_decode,
)
from django.utils.encoding import force_bytes, force_str
from .email_service import send_verification_with_resend, send_2fa_code_email
from .twofactor_views import generate_otp
from django.conf import settings

from user_agents import parse as parse_user_agent
from apps.cart.views import merge_guest_cart_into_user_cart

from .models import (
    User,
    UserSession,
    EmailVerification,
    TwoFactorAuth,
)

from .serializers import (
    RegisterSerializer,
    LoginSerializer,
    UserProfileSerializer,
    PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer,
    DeleteAccountSerializer,
    UserSessionSerializer,
)


# Generates JWT access and refresh tokens for an authenticated user.
def get_tokens_for_user(user):
    refresh = RefreshToken.for_user(user)
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
    }


# Retrieves the client's IP address from the incoming request.
def get_client_ip(request):
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


# Stores information about the user's current login session,
# including device, browser, IP address, and JWT token IDs.
def create_session_record(request, user, refresh_token, access_token=None):
    ua_string = request.META.get("HTTP_USER_AGENT", "")
    ua = parse_user_agent(ua_string)

    device = (
        ua.device.family
        if ua.device.family != "Other"
        else f"{ua.os.family} Device"
    )

    browser = f"{ua.browser.family} {ua.browser.version_string}"

    UserSession.objects.create(
        user=user,
        refresh_jti=str(refresh_token["jti"]),
        access_jti=(
            str(access_token["jti"])
            if access_token is not None
            else ""
        ),
        device=device,
        browser=browser,
        ip_address=get_client_ip(request),
        location="Unknown",
    )


# Generates an email verification token and sends
# a verification link to the user's email.
def send_verification_email(user):
    verification = EmailVerification.create_for_user(user)

    verify_link = (
        f"{settings.FRONTEND_URL}/verify-email/"
        f"{verification.token}/"
    )

    return send_verification_with_resend(
        user.email,
        verify_link,
    )


# Handles new user registration and sends an email
# verification link after creating the account.
class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.save()

        # Send verification email in the background so registration
        # does not wait for the email server response.
        Thread(
            target=self._send_verification_email,
            args=(user,),
            daemon=True,
        ).start()

        return Response(
            {
                "message": (
                    "Registration successful. "
                    "Please check your email to verify your account."
                ),
                "user": UserProfileSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )

    @staticmethod
    def _send_verification_email(user):
        try:
            send_verification_email(user)
        except Exception as exc:
            print("Verification email failed:", exc)


# Authenticates users, verifies email status,
# checks two-factor authentication, and returns JWT tokens.
class LoginView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.validated_data["user"]

        # Get Remember Me value from validated serializer data.
        remember_me = serializer.validated_data.get(
            "remember_me",
            False
        )

        # Do not allow login if account is deactivated
        if user.is_delete or not user.is_active:
            return Response(
                {
                    "account_deactivated": True,
                    "email": user.email,
                    "message": (
                        "This account has been deleted. "
                        "Would you like to reactivate it?"
                    ),
                },
                status=status.HTTP_200_OK,
            )

        # Do not allow login until email is verified
        if not user.email_verified:
            return Response(
                {
                    "email_not_verified": True,
                    "email": user.email,
                    "message": (
                        "Please verify your email before logging in."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        # Check whether 2FA is enabled
        two_fa = TwoFactorAuth.objects.filter(
            user=user,
            is_enabled=True,
        ).first()

        # UPDATED: 2FA is now email-based instead of an authenticator app.
        # Before returning "require_2fa", we generate a fresh 6-digit code,
        # save it (with a 10-minute expiry) on the TwoFactorAuth row, and
        # email it to the user right here. The frontend then collects that
        # code and posts it to /2fa/login-verify/ to finish logging in.
        if two_fa:
            code = generate_otp()
            two_fa.otp_code = code
            two_fa.otp_expires_at = timezone.now() + timedelta(minutes=10)
            two_fa.save()

            send_2fa_code_email(user, code)

            # IMPORTANT:
            # Do not issue tokens yet.
            # Remember Me is returned so the second 2FA step
            # knows which token lifetime the user selected.
            return Response(
                {
                    "message": (
                        "A verification code has been sent to your email."
                    ),
                    "require_2fa": True,
                    "user_id": user.id,
                    "remember_me": remember_me,
                },
                status=status.HTTP_200_OK,
            )

        # Create refresh token
        refresh = RefreshToken.for_user(user)

        # Remember Me controls how long the refresh token remains valid.
        #
        # Remember Me = True  → 30 days
        # Remember Me = False → 7 days
        if remember_me:
            refresh.set_exp(
                lifetime=timedelta(days=30)
            )
        else:
            refresh.set_exp(
                lifetime=timedelta(days=7)
            )

        access = refresh.access_token

        # Create login session
        create_session_record(
            request,
            user,
            refresh,
            access_token=access,
        )
         # Merge guest cart into the user's account cart.
        merge_guest_cart_into_user_cart(request, user)

        return Response(
            {
                "message": "Login successful.",
                "user": UserProfileSerializer(user).data,
                "tokens": {
                    "access": str(access),
                    "refresh": str(refresh),
                },
                "remember_me": remember_me,
            },
            status=status.HTTP_200_OK,
        )
        

# Logs out the current user by blacklisting the provided refresh token
# and removing that device's UserSession row.
class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        refresh_token = request.data.get("refresh")

        if not refresh_token:
            return Response(
                {"error": "Refresh token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
        except TokenError:
            return Response(
                {"error": "Invalid or expired refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX: this only ever blacklisted the JWT — it never touched the
        # matching UserSession row, so a device the user just logged out
        # of kept showing up in GET /sessions/ (the "Active Sessions"
        # list) until RevokeAllSessionsView or RevokeSessionView ran.
        # Deleting the row here, matched by the same refresh_jti, keeps
        # the sessions list accurate immediately after a normal logout.
        UserSession.objects.filter(
            user=request.user,
            refresh_jti=str(token["jti"]),
        ).delete()

        return Response(
            {"message": "Logged out successfully."},
            status=status.HTTP_200_OK,
        )


# Sends a password reset link to the user's
# registered email address.
class PasswordResetRequestView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        user = User.objects.get(email=email)

        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)

        reset_link = (
            f"{settings.FRONTEND_URL}/reset-password/"
            f"{uid}/{token}/"
        )

        # UPDATED (v4.0): the verification email now has a styled button
        # instead of a plain link — button_text makes it say "Reset
        # Password" here instead of the default "Verify Me".
        send_verification_with_resend(
            email,
            reset_link,
            subject="Password Reset Request",
            message=(
                f"Click the link to reset your password:\n\n"
                f"{reset_link}\n\n"
                "This link is valid for 24 hours."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=True,
            button_text="Reset Password",
            html_intro="Click the button below to reset your password.",
        )

        return Response(
            {
                "message": (
                    "Password reset link has been sent to your email."
                )
            },
            status=status.HTTP_200_OK,
        )


# Verifies the password reset token and
# updates the user's password.
class PasswordResetConfirmView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        uid = serializer.validated_data["uid"]
        token = serializer.validated_data["token"]
        new_password = serializer.validated_data["new_password"]

        try:
            user_id = force_str(urlsafe_base64_decode(uid))
            user = User.objects.get(pk=user_id)
        except (
            TypeError,
            ValueError,
            OverflowError,
            User.DoesNotExist,
        ):
            return Response(
                {"error": "Invalid reset link."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not default_token_generator.check_token(user, token):
            return Response(
                {
                    "error": (
                        "Reset link is invalid or has expired."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        # NEW (Dec 2026 - guest checkout): a reset link only reaches the
        # owner of the inbox, so using it also proves the email - this lets
        # a guest who clicks "Forgot password" instead of "Set password"
        # end up with a verified account too.
        user.email_verified = True
        user.save()

        return Response(
            {"message": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )


# Returns and updates the authenticated user's profile.
class MeView(generics.RetrieveUpdateAPIView):
    """
    GET /api/v1/auth/me/           -> profile (name, email, phone,
                                       profile_picture, addresses, ...)
    PUT/PATCH /api/v1/auth/me/update/  -> update name/phone/profile_picture

    Works identically for admin and customer accounts — both are just
    User rows with a different `role`, so this single endpoint already
    serves as "the" profile page for both; no separate admin-only
    profile view is needed.

    FIX (Sep 2026 — Profile picture upload): parser_classes previously
    defaulted to DRF's JSON-only parsers, which silently can't read a
    multipart/form-data file upload at all — a profile_picture file sent
    here would have been dropped before serializer validation even ran.
    MultiPartParser/FormParser added so an actual image file can be sent
    alongside the other fields; JSONParser is kept so a plain
    name/phone-only update (no file) still works exactly as before.
    """
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_object(self):
        return self.request.user

    # NEW: a changed name must also show up everywhere the store-scoped
    # Customer row is read (admin customers/orders pages, order details,
    # e-mails, ...). See apps/users/customer_sync.py.
    def perform_update(self, serializer):
        old_name = serializer.instance.name
        user = serializer.save()
        if user.name != old_name:
            from .customer_sync import sync_customer_profiles
            sync_customer_profiles(user, ["name"])


# NOTE (Sep 2026): ChangePasswordView now lives in
# password_change_views.py — password change needs an emailed OTP.


# Soft deletes the user account and revokes
# all active JWT sessions.
class DeleteAccountView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request):
        serializer = DeleteAccountSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        user = request.user
        user.is_active = False
        user.is_delete = True
        user.save(update_fields=["is_active", "is_delete"])

        from rest_framework_simplejwt.token_blacklist.models import (
            OutstandingToken,
            BlacklistedToken,
        )

        tokens = OutstandingToken.objects.filter(user=user)

        for token in tokens:
            BlacklistedToken.objects.get_or_create(token=token)

        return Response(
            {"message": "Your account has been deleted."},
            status=status.HTTP_200_OK,
        )


# Returns all active login sessions
# belonging to the authenticated user.
class SessionListView(generics.ListAPIView):
    serializer_class = UserSessionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return UserSession.objects.filter(user=self.request.user)


# Signs the user out from every device by
# blacklisting all tokens and removing session records.
class RevokeAllSessionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from rest_framework_simplejwt.token_blacklist.models import (
            OutstandingToken,
            BlacklistedToken,
        )

        user = request.user

        tokens = OutstandingToken.objects.filter(user=user)

        for token in tokens:
            BlacklistedToken.objects.get_or_create(token=token)

        UserSession.objects.filter(user=user).delete()

        return Response(
            {"message": "All sessions have been signed out."},
            status=status.HTTP_200_OK,
        )


# Signs the user out from a SINGLE device/session, leaving every
# other active session untouched. Used by the "Active Sessions" list on
# the profile page — customer or admin can pick any one device
# (including one that isn't the device they're currently using) and
# sign just that one out, instead of the all-or-nothing choice
# RevokeAllSessionsView gives.
#
# Works for both roles (admin and customer) since UserSession is on the
# base User model, same as everywhere else session-related.
class RevokeSessionView(APIView):
    """
    POST /api/v1/sessions/{session_id}/revoke/

    Signs out ONE specific session by its UserSession id.

    Ownership is enforced by scoping the lookup to
    UserSession.objects.filter(user=request.user) — same pattern as
    SessionListView.get_queryset() — so a user can never revoke someone
    else's session, even by guessing an id. A session that doesn't
    exist or doesn't belong to the requester returns 404, without
    revealing which of the two is actually true.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, session_id):
        try:
            session = UserSession.objects.get(
                id=session_id,
                user=request.user,
            )
        except UserSession.DoesNotExist:
            return Response(
                {"error": "Session not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        from rest_framework_simplejwt.token_blacklist.models import (
            OutstandingToken,
            BlacklistedToken,
        )

        # Blacklist only THIS session's refresh token (matched by jti),
        # leaving every other session's token untouched.
        token = OutstandingToken.objects.filter(
            user=request.user,
            jti=session.refresh_jti,
        ).first()

        if token is not None:
            BlacklistedToken.objects.get_or_create(token=token)

        session.delete()

        return Response(
            {"message": "Session signed out successfully."},
            status=status.HTTP_200_OK,
        )


# Sends a reactivation link to a deactivated account's email.
class ReactivateRequestView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        print("=== Reactivate Request ===")
        print(request.data)

        email = request.data.get("email")
        print("Email:", email)

        try:
            user = User.objects.get(email=email)

            print("Found user:", user.email)
            print("is_active:", user.is_active)
            print("is_delete:", user.is_delete)

            if not user.is_delete:
                return Response(
                    {"error": "This account is already active."},
                    status=400,
                )

            verification = EmailVerification.create_for_user(user)
            print("Token:", verification.token)

            link = (
                f"{settings.FRONTEND_URL}/reactivate-account/"
                f"{verification.token}/"
            )

            # UPDATED (v4.0): switched from the plain-text send_mail() to
            # send_verification_with_resend() so this email also gets the
            # styled HTML button instead of a bare link — button_text
            # makes it say "Reactivate Account" here.
            send_verification_with_resend(
                user.email,
                link,
                subject="Reactivate your account",
                message=(
                    f"Click the button below to reactivate your account:\n\n"
                    f"{link}"
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=False,
                button_text="Reactivate Account",
                html_intro="Click the button below to reactivate your account.",
            )

            print("Email sent successfully.")

        except User.DoesNotExist:
            print("User not found.")

        return Response(
            {
                "message": "If this account exists and is deactivated, a reactivation link has been sent to your email."
            }
        )


# Confirms a reactivation token and restores the account.
class ReactivateConfirmView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        token = request.data.get("token")

        try:
            verification = EmailVerification.objects.get(
                token=token,
                is_used=False,
            )

        except EmailVerification.DoesNotExist:
            return Response(
                {
                    "error": "This reactivation link is invalid or has expired."
                },
                status=400,
            )

        if not verification.is_valid():
            return Response(
                {
                    "error": "This reactivation link is invalid or has expired."
                },
                status=400,
            )

        user = verification.user

        user.is_delete = False
        user.is_active = True
        user.save(update_fields=["is_delete", "is_active"])

        verification.is_used = True
        verification.save(update_fields=["is_used"])

        return Response(
            {
                "message": "Your account has been reactivated. You can now log in."
            }
        )