# PATH: apps/users/email_service.py

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from apps.notifications import email_templates as tpl

logger = logging.getLogger(__name__)


def send_verification_with_resend(
    email,
    verify_link,
    subject="Verify your email address",
    message=None,
    from_email=None,
    recipient_list=None,
    fail_silently=False,
    button_text="Verify My Account",
    html_intro=None,
):
    """
    Sends verification / password-reset / reactivation emails via Gmail SMTP.

    NOTE: function name kept as-is (send_verification_with_resend) so that
    email_verification_views.py and views.py don't need any changes to
    their imports — only the internal sending mechanism changed from
    Resend's HTTP API to Django's SMTP email backend (Gmail).

    UPDATED (v4.1): the raw verification link is no longer shown as a
    visible blue link above the button in the HTML email — only a short
    instruction line (html_intro, e.g. "Click the button below...")
    appears there now, per supervisor's request. The plain-text email
    body (message) still includes the actual link, since plain-text-only
    email clients have no button to click. The full link is still shown
    at the very bottom as a fallback ("If the button above doesn't
    work...") in case the button itself fails to render.
    """

    recipients = recipient_list or [email]
    sender = from_email or settings.DEFAULT_FROM_EMAIL

    if message is None:
        message = (
            "Please verify your email address by clicking "
            "the link below:\n\n"
            f"{verify_link}\n\n"
            "This verification link is valid for 24 hours."
        )

    if html_intro is None:
        html_intro = "Click the button below to verify your email address."

    # FIX: the HTML body used to be built INSIDE the `if html_intro is None`
    # block above, so whenever a caller passed its own html_intro (password
    # reset, phone verification, account reactivation - all three do) the
    # variable was never created and the send crashed with
    # UnboundLocalError. It is now always built, using the shared template
    # (see apps/notifications/email_templates.py).
    html_message = tpl.verification_html(
        subject, html_intro, verify_link, button_text, message
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=sender,
            to=recipients,
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)

        logger.info("Verification email sent to %s", recipients)
        return True

    except Exception:
        logger.exception("send_verification_with_resend: failed to send email to %s", recipients)
        if fail_silently:
            return None
        raise


def send_2fa_code_email(user, code):
    """
    Sends the 6-digit 2FA verification code to the user's email.
    Used both during 2FA setup (API 16) and during login when 2FA is
    enabled (API 2 -> API 10).
    """
    subject = "Your verification code"
    message = (
        f"Your two-factor authentication code is: {code}\n\n"
        "This code is valid for 10 minutes. If you did not request this, "
        "please ignore this email."
    )
    html_message = tpl.otp_html(
        title="Your verification code",
        intro="Use this code to complete sign-in.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note="If you did not request this, please ignore this email.",
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_2fa_code_email: failed to send code to %s", user.email)
        return False


def send_email_change_code(new_email, code):
    """
    NEW (Sep 2026 — Profile: editable email with OTP verification).
    Sent to the NEW address the user wants to switch to — receiving and
    re-entering this code is what proves they actually control that
    inbox, before user.email is allowed to change (see
    email_change_views.RequestEmailChangeView / ConfirmEmailChangeView).
    Same 6-digit / 10-minute pattern as send_2fa_code_email.
    """
    subject = "Confirm your new email address"
    message = (
        f"Your email change verification code is: {code}\n\n"
        "Enter this code to confirm this is your new email address. "
        "This code is valid for 10 minutes. If you did not request this, "
        "please ignore this email and your account email will stay "
        "unchanged."
    )
    html_message = tpl.otp_html(
        title="Confirm your new email address",
        intro="Use this code to confirm this is your new email address.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note="If you did not request this, you can safely ignore this email. Your account email will not change.",
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[new_email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_email_change_code: failed to send code to %s", new_email)
        return False


def send_email_change_notice(old_email, new_email):
    """
    NEW (Sep 2026 — Profile: editable email with OTP verification).
    Best-effort heads-up sent to the OLD address the moment a change is
    REQUESTED (not once it's confirmed) — so if someone else with
    momentary access to the account starts this flow, the real owner
    finds out immediately at the address they can still check, even
    before any code is entered. Never raises — a failure here must not
    block the actual OTP email/flow.
    """
    subject = "Email change requested on your account"
    message = (
        f"A request was made to change your account email to {new_email}.\n\n"
        "If this was you, no action is needed — enter the code sent to "
        f"{new_email} to confirm it.\n\n"
        "If this was NOT you, please change your password immediately."
    )
    html_message = tpl.notice_html(
        "Email change requested",
        [
            "A request was made to change your account email to "
            f"<strong>{tpl.esc(new_email)}</strong>.",
            "If this was you, no action is needed here. Enter the code sent to "
            f"{tpl.esc(new_email)} to confirm it.",
            "If this was <strong>not</strong> you, please change your password immediately.",
        ],
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[old_email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=True)
        return True
    except Exception:
        logger.exception("send_email_change_notice: failed to notify %s", old_email)
        return False


def send_phone_change_code(user, new_phone, code):
    """
    NEW (Sep 2026 — Profile: editable phone with OTP verification,
    code-entry flow).

    Unlike send_email_change_code (which emails the code to the NEW
    address being verified), this is sent to the account's EXISTING,
    already-verified email — because there is no SMS gateway to text the
    new phone number, and this step is really about confirming the
    person changing the number is the real account owner, not about
    confirming they own that new number. Same 6-digit / 10-minute
    pattern as every other OTP flow in this file.
    """
    subject = "Confirm your new phone number"
    message = (
        f"Your phone number change verification code is: {code}\n\n"
        f"You requested to change your phone number to {new_phone}. "
        "Enter this code in the app to confirm the change. "
        "This code is valid for 10 minutes. If you did not request this, "
        "please ignore this email and your phone number will stay "
        "unchanged."
    )
    html_message = tpl.otp_html(
        title="Confirm your new phone number",
        intro="Use this code to confirm the change.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note="If you did not request this, you can safely ignore this email. Your phone number will not change.",
        extra_rows=[("New phone number", f"<strong>{tpl.esc(new_phone)}</strong>")],
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_phone_change_code: failed to send code to %s", user.email)
        return False


def send_password_change_code(user, code):
    """
    NEW (Sep 2026 — Profile: password change needs email OTP).

    Emails the 6-digit code to the account's registered email. The
    password is NOT changed until this code is entered back in the app
    (ConfirmPasswordChangeView). Same 6-digit / 10-minute pattern as every
    other OTP email in this file.
    """
    subject = "Confirm your password change"
    message = (
        f"Your password change verification code is: {code}\n\n"
        "Enter this code in the app to confirm changing your password. "
        "This code is valid for 10 minutes. If you did not request this, "
        "please ignore this email — your password will stay unchanged — "
        "and consider changing your password, since someone may have "
        "access to your account."
    )
    html_message = tpl.otp_html(
        title="Confirm your password change",
        intro="We received a request to change the password of your account. Use this code to confirm the change.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note=(
            "If you did not request this, you can safely ignore this email. "
            "Your password will not change. Someone may have access to your "
            "account, so we recommend resetting your password."
        ),
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_password_change_code: failed to send code to %s", user.email)
        return False


def send_password_set_code(user, code):
    """
    NEW (Oct 2026 - Google sign-in users can add a password).

    Emails the 6-digit code that confirms setting a FIRST password on an
    account created with Google. The password is not set until the code is
    entered back in the app (ConfirmSetPasswordView). Same 6-digit /
    10-minute pattern as send_password_change_code.
    """
    subject = "Confirm setting your password"
    message = (
        f"Your verification code is: {code}\n\n"
        "Enter this code in the app to set a password for your account, so "
        "you can also sign in with your email and password. This code is "
        "valid for 10 minutes. If you did not request this, please ignore "
        "this email - no password will be set."
    )
    html_message = tpl.otp_html(
        title="Confirm setting your password",
        intro="We received a request to add a password to your account. Use this code to confirm.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note=(
            "If you did not request this, you can safely ignore this email. "
            "No password will be set."
        ),
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_password_set_code: failed to send code to %s", user.email)
        return False


def send_chatbot_link_code(user, code):
    """
    NEW (Oct 2026 - Chatbot WhatsApp link).

    Emails the 6-digit code that links a WhatsApp number to this account.
    Nothing is linked until the code is sent back to the chatbot. Same
    6-digit / 10-minute pattern as every other OTP email in this file.
    """
    subject = "Confirm linking your WhatsApp to your store account"
    message = (
        f"Your WhatsApp link verification code is: {code}\n\n"
        "Send this code to the store chatbot on WhatsApp to confirm. "
        "This code is valid for 10 minutes. If you did not request this, "
        "please ignore this email - nothing will be linked."
    )
    html_message = tpl.otp_html(
        title="Link your WhatsApp to your account",
        intro="Someone asked to link a WhatsApp number to your store account so the chatbot can show your orders. Use this code to confirm it is you.",
        code=code,
        validity_text="This code is valid for 10 minutes.",
        note=(
            "If you did not request this, you can safely ignore this email. "
            "Nothing will be linked unless the code is entered."
        ),
        plain_text=message,
    )

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("send_chatbot_link_code: failed to send code to %s", user.email)
        return False
