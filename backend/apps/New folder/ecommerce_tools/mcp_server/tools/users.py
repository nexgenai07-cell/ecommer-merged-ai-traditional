"""Direct MCP tools for the existing Users/Auth DRF endpoints (apps/users/urls.py,
mounted at /api/v1/auth/).

Every tool calls the existing API through the shared client; no business logic
lives here. Permissions stay enforced by DRF:

* Public (AllowAny): register, login, google_login, token refresh, password
  reset, reactivation, verify_email, verify_phone, send_verification_email,
  two_factor_login_verify.
* Everything else needs a logged-in user, so those tools use require_auth=True
  and need ECOMMERCE_API_TOKEN (the ACCESS token) to be set.

IMPORTANT: the shared client reads its token from the environment only. Login /
refresh / 2FA tools RETURN access + refresh tokens, but they are NOT stored
automatically; put the access token in ECOMMERCE_API_TOKEN to act as that user.

Many account changes are two-step with an emailed 6-digit OTP: first call the
"request" tool (nothing changes yet), then the matching "confirm" tool with
the OTP.
"""
from typing import Any


def register_user_tools(mcp, client) -> None:
    # ------------------------------------------------------------------
    # Core authentication
    # ------------------------------------------------------------------
    @mcp.tool()
    def register_user(
        name: str,
        email: str,
        phone: str,
        password: str,
        confirm_password: str,
        address: str | None = None,
        city: str | None = None,
        postal_code: str | None = None,
    ) -> Any:
        """Public: register a new CUSTOMER account (role is always customer). phone must be a Pakistani mobile: 03XXXXXXXXX or +923XXXXXXXXX. password must pass Django's password rules and equal confirm_password. address (max 500 chars), city and postal_code are optional and are saved as the default address-book entry (city is guessed from the address if omitted). A verification email is sent; login stays blocked until the email is verified."""
        body: dict[str, Any] = {
            "name": name, "email": email, "phone": phone,
            "password": password, "confirm_password": confirm_password,
        }
        for key, value in (("address", address), ("city", city), ("postal_code", postal_code)):
            if value:
                body[key] = value
        return client.request("POST", "auth/register/", json=body)

    @mcp.tool()
    def login_user(email: str, password: str, remember_me: bool = False) -> Any:
        """Public: log in with email + password. Possible outcomes (check the response): success -> {message, user, tokens:{access, refresh}, remember_me}; 403 {email_not_verified:true} if the email is not verified; 200 {account_deactivated:true} if the account was deleted (use request_account_reactivation); {require_2fa:true, user_id...} if 2FA is on (a code is emailed; finish with two_factor_login_verify). remember_me=true gives a longer-lived refresh token. Tokens are returned only, not stored."""
        return client.request("POST", "auth/login/", json={"email": email, "password": password, "remember_me": remember_me})

    @mcp.tool()
    def google_login(id_token: str) -> Any:
        """Public: log in or sign up with a Google ID token (the id_token string from Google Sign-In). Returns the user and JWT tokens like login_user."""
        return client.request("POST", "auth/google/", json={"id_token": id_token})

    @mcp.tool()
    def logout_user(refresh_token: str) -> Any:
        """Log out: blacklists the given REFRESH token and removes its session from the sessions list. Requires a logged-in user (access token in ECOMMERCE_API_TOKEN). 400 if the refresh token is invalid or expired."""
        return client.request("POST", "auth/logout/", json={"refresh": refresh_token}, require_auth=True)

    @mcp.tool()
    def refresh_access_token(refresh_token: str) -> Any:
        """Public: exchange a valid REFRESH token for a new access token (SimpleJWT token refresh)."""
        return client.request("POST", "auth/token/refresh/", json={"refresh": refresh_token})

    # ------------------------------------------------------------------
    # Password reset (forgot password, public)
    # ------------------------------------------------------------------
    @mcp.tool()
    def request_password_reset(email: str) -> Any:
        """Public: email a password-reset link to this address (forgot password). The link contains the uid and token that confirm_password_reset needs."""
        return client.request("POST", "auth/password-reset/", json={"email": email})

    @mcp.tool()
    def confirm_password_reset(uid: str, token: str, new_password: str, confirm_password: str) -> Any:
        """Public: finish a forgot-password reset using the uid and token from the emailed link. new_password must pass Django's password rules and equal confirm_password."""
        return client.request(
            "POST", "auth/password-reset/confirm/",
            json={"uid": uid, "token": token, "new_password": new_password, "confirm_password": confirm_password},
        )

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------
    @mcp.tool()
    def get_my_profile() -> Any:
        """Get the logged-in user's profile (admin or customer): id, name, email, phone, profile_picture, role, email_verified, phone_verified, has_password (false = Google account with no password yet), two_factor_enabled, saved addresses, created_at."""
        return client.request("GET", "auth/me/", require_auth=True)

    @mcp.tool()
    def update_my_profile(name: str) -> Any:
        """Update the logged-in user's NAME (PATCH). Email and phone are read-only here: use request_email_change / request_phone_change. To change the picture use upload_profile_picture."""
        return client.request("PATCH", "auth/me/update/", json={"name": name}, require_auth=True)

    @mcp.tool()
    def upload_profile_picture(file_path: str) -> Any:
        """Upload a new profile picture for the logged-in user. file_path is a local image file path on the machine running this MCP server (multipart upload to the same PATCH me/update/ endpoint)."""
        return client.upload_file("PATCH", "auth/me/update/", file_path, field_name="profile_picture")

    @mcp.tool()
    def delete_my_account(password: str) -> Any:
        """DELETE the logged-in user's account (soft delete; all sessions are revoked). Requires the current password as confirmation (400 if wrong). The account can later be restored with request_account_reactivation. Destructive: only call when the user clearly asked for it."""
        return client.request("DELETE", "auth/me/delete/", json={"password": password}, require_auth=True)

    # ------------------------------------------------------------------
    # Change / set password (2 steps, emailed OTP)
    # ------------------------------------------------------------------
    @mcp.tool()
    def request_password_change(current_password: str, new_password: str) -> Any:
        """Step 1 of 2: validate current_password and new_password (must differ and pass Django's rules) and email a 6-digit OTP. The password is NOT changed yet; call confirm_password_change with the OTP. For Google accounts with no password use request_set_password instead."""
        return client.request(
            "POST", "auth/change-password/",
            json={"current_password": current_password, "new_password": new_password},
            require_auth=True,
        )

    @mcp.tool()
    def confirm_password_change(otp: str) -> Any:
        """Step 2 of 2: confirm the password change with the 6-digit OTP emailed by request_password_change. The OTP expires and allows limited attempts (5)."""
        return client.request("POST", "auth/change-password/confirm/", json={"otp": otp}, require_auth=True)

    @mcp.tool()
    def request_set_password(new_password: str, confirm_password: str | None = None) -> Any:
        """Step 1 of 2, ONLY for an account with no password yet (e.g. created via Google sign-in; get_my_profile shows has_password=false). Validates the new password and emails a 6-digit OTP. Returns 400 with use_change_password=true if the account already has a password. Finish with confirm_set_password."""
        body: dict[str, Any] = {"new_password": new_password}
        if confirm_password is not None:
            body["confirm_password"] = confirm_password
        return client.request("POST", "auth/set-password/", json=body, require_auth=True)

    @mcp.tool()
    def confirm_set_password(otp: str) -> Any:
        """Step 2 of 2 for setting a first password: confirm with the 6-digit OTP emailed by request_set_password."""
        return client.request("POST", "auth/set-password/confirm/", json={"otp": otp}, require_auth=True)

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    @mcp.tool()
    def list_my_sessions() -> Any:
        """List the logged-in user's active login sessions (id, device, browser, location, ip_address, is_current, last_active, created_at). Use the id with revoke_session."""
        return client.request("GET", "auth/sessions/", require_auth=True)

    @mcp.tool()
    def revoke_session(session_id: int) -> Any:
        """Sign out ONE device: revoke the session with this id (from list_my_sessions). 404 if it does not exist or is not the caller's."""
        return client.request("POST", f"auth/sessions/{session_id}/revoke/", require_auth=True)

    @mcp.tool()
    def revoke_all_sessions() -> Any:
        """Sign out of ALL devices: revoke every active session of the logged-in user."""
        return client.request("POST", "auth/sessions/revoke-all/", require_auth=True)

    # ------------------------------------------------------------------
    # Account reactivation (public)
    # ------------------------------------------------------------------
    @mcp.tool()
    def request_account_reactivation(email: str) -> Any:
        """Public: email a reactivation link to a deactivated (deleted) account. The link contains the token that confirm_account_reactivation needs."""
        return client.request("POST", "auth/reactivate/request/", json={"email": email})

    @mcp.tool()
    def confirm_account_reactivation(token: str) -> Any:
        """Public: reactivate a deleted account using the token from the emailed reactivation link."""
        return client.request("POST", "auth/reactivate/confirm/", json={"token": token})

    # ------------------------------------------------------------------
    # Two-factor authentication (email based)
    # ------------------------------------------------------------------
    @mcp.tool()
    def enable_two_factor() -> Any:
        """Step 1 of enabling 2FA: email a 6-digit code to the logged-in user. 2FA stays OFF until verify_two_factor_setup confirms the code."""
        return client.request("POST", "auth/2fa/enable/", require_auth=True)

    @mcp.tool()
    def verify_two_factor_setup(otp: str) -> Any:
        """Step 2 of enabling 2FA: confirm the emailed 6-digit code; 2FA becomes active on success."""
        return client.request("POST", "auth/2fa/verify/", json={"otp": otp}, require_auth=True)

    @mcp.tool()
    def disable_two_factor(password: str) -> Any:
        """Turn 2FA off. Requires the account password."""
        return client.request("POST", "auth/2fa/disable/", json={"password": password}, require_auth=True)

    @mcp.tool()
    def two_factor_login_verify(user_id: int, otp: str, remember_me: bool = False) -> Any:
        """Public: finish a login that returned require_2fa. user_id comes from that login response, otp is the 6-digit code emailed at login. On success returns the user and JWT tokens like login_user."""
        return client.request("POST", "auth/2fa/login-verify/", json={"user_id": user_id, "otp": otp, "remember_me": remember_me})

    # ------------------------------------------------------------------
    # Email / phone verification (link based)
    # ------------------------------------------------------------------
    @mcp.tool()
    def send_verification_email(email: str) -> Any:
        """Public: (re)send the email-verification link to this address. 404 if no account has this email; says so if it is already verified."""
        return client.request("POST", "auth/send-verification-email/", json={"email": email})

    @mcp.tool()
    def verify_email(token: str) -> Any:
        """Public: verify an email address using the token from the emailed verification link (GET)."""
        return client.request("GET", "auth/verify-email/", params={"token": token})

    @mcp.tool()
    def send_phone_verification(phone: str) -> Any:
        """Logged-in customer: send a verification link for a changed phone (used at checkout re-verification). phone must be 03XXXXXXXXX or +923XXXXXXXXX. This is the LINK flow; the Profile page uses the code flow request_phone_change / confirm_phone_change."""
        return client.request("POST", "auth/send-phone-verification/", json={"phone": phone}, require_auth=True)

    @mcp.tool()
    def verify_phone(token: str) -> Any:
        """Public: verify a phone number using the token from the emailed phone-verification link (GET)."""
        return client.request("GET", "auth/verify-phone/", params={"token": token})

    # ------------------------------------------------------------------
    # Profile: change email / phone (2 steps, OTP)
    # ------------------------------------------------------------------
    @mcp.tool()
    def request_email_change(password: str, new_email: str) -> Any:
        """Step 1 of 2: start changing the account email. Needs the current password. Emails a 6-digit OTP; the email is NOT changed yet. Only the latest request's code is valid. Finish with confirm_email_change."""
        return client.request("POST", "auth/me/email/change/", json={"password": password, "new_email": new_email}, require_auth=True)

    @mcp.tool()
    def confirm_email_change(otp: str) -> Any:
        """Step 2 of 2: confirm the email change with the 6-digit OTP from request_email_change."""
        return client.request("POST", "auth/me/email/confirm/", json={"otp": otp}, require_auth=True)

    @mcp.tool()
    def request_phone_change(phone: str) -> Any:
        """Step 1 of 2: start changing the account phone (Pakistani mobile: 03XXXXXXXXX or +923XXXXXXXXX). A 6-digit code is emailed to the CURRENT account email; the phone is NOT changed yet. Only the latest request's code is valid. Finish with confirm_phone_change."""
        return client.request("POST", "auth/me/phone/change/", json={"phone": phone}, require_auth=True)

    @mcp.tool()
    def confirm_phone_change(otp: str) -> Any:
        """Step 2 of 2: confirm the phone change with the 6-digit code from request_phone_change."""
        return client.request("POST", "auth/me/phone/confirm/", json={"otp": otp}, require_auth=True)
