# PATH: apps/orders/tests.py
#
# NEW (Dec 2026 - cross-account order-link bug): proves the rule
#     "LINK MODE and ACCOUNT MODE never mix"
# for every view that accepts an order link (X-Order-Token).
#
# Run:   python manage.py test apps.orders.tests -v 2
#
# People in the tests
#   owner  = the account that was auto-created for the guest (owns ORDER A)
#   other  = a different, normal logged-in customer (owns ORDER B)
#   admin  = staff user
#
# What each test proves (the 8 required cases + extras)
#   1. token only                         -> 200, own order
#   2. token + owner's login              -> 200
#   3. token + OTHER account's login      -> 403 order_link_account_mismatch  (THE BUG)
#   4. token + expired / broken login     -> 200 (guest is never blocked)
#   5. token of order A used on order B   -> 403 (scope)
#   6. other's login alone on order A     -> 404 (ownership filter)
#   7. token on non-whitelisted endpoints -> rejected
#   8. revoked / expired token            -> 401 with the right code
#   +  admin + token                      -> 200 (admin is not blocked)
#   +  mismatch is enforced on ALL 7 link-enabled views, not just one
#
# Phase 2 (exposure hardening)
#   9. link response has NO staff-only fields and a MASKED phone / e-mail
#  10. owner login and admin still get the FULL response (nothing changed)
#  11. new links live ORDER_LINK_VALID_DAYS (14) days
#  12. mask_phone / mask_email behave
#  13. cancelling WITH the link returns the same masked response

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.db import models as dj_models
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.orders.guest_access import (
    ORDER_LINK_VALID_DAYS,
    hash_token,
    issue_order_access_token,
    mask_email,
    mask_phone,
)
from apps.orders.models import Customer, Order, OrderAccessToken, Payment
from apps.users.models import User


MISMATCH = "order_link_account_mismatch"


def _make_store():
    """Single-store project: reuse the first Store, else create one.
    If your Store model has a required field this helper cannot guess,
    set it here (this is the only place that touches Store)."""
    from apps.stores.models import Store

    store = Store.objects.first()
    if store:
        return store
    kwargs = {}
    for f in Store._meta.concrete_fields:
        if f.primary_key or f.has_default() or f.null or f.blank:
            continue
        if isinstance(f, dj_models.ForeignKey):
            continue
        if isinstance(f, dj_models.EmailField):
            kwargs[f.name] = "store@test.com"
        elif isinstance(f, (dj_models.CharField, dj_models.TextField)):
            kwargs[f.name] = "Test Store"
        elif isinstance(f, dj_models.BooleanField):
            kwargs[f.name] = False
        elif isinstance(f, dj_models.DecimalField):
            kwargs[f.name] = Decimal("0")
        elif isinstance(f, dj_models.IntegerField):
            kwargs[f.name] = 1
    return Store.objects.create(**kwargs)


def _bearer(user):
    return "Bearer " + str(RefreshToken.for_user(user).access_token)


class OrderLinkVsLoginTests(APITestCase):
    def setUp(self):
        # The post_save signals push live (WebSocket) events - not needed here.
        patcher = mock.patch("apps.orders.signals.push")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.store = _make_store()

        self.owner = User.objects.create_user(
            email="guest-owner@test.com", password=None, name="Guest Owner"
        )
        self.other = User.objects.create_user(
            email="other@test.com", password="Pass12345!", name="Other Customer"
        )
        self.admin = User.objects.create_superuser(
            email="admin@test.com", password="Pass12345!", name="Admin"
        )

        self.order_a = self._make_order(self.owner, "03001110001", "TST-A-0001")
        self.order_b = self._make_order(self.other, "03001110002", "TST-B-0001")

        # RAW token for ORDER A (what the guest gets in the email link)
        self.raw = issue_order_access_token(self.order_a)

        self.url_a = reverse("order-detail", kwargs={"order_number": self.order_a.order_number})
        self.url_b = reverse("order-detail", kwargs={"order_number": self.order_b.order_number})

    # ------------------------------------------------------------ helpers
    def _make_order(self, user, phone, number):
        customer = Customer.objects.create(
            user=user, store=self.store, name=user.name, phone=phone, email=user.email
        )
        order = Order.objects.create(
            store=self.store,
            customer=customer,
            order_number=number,
            total_amount=Decimal("1500.00"),
            shipping_address="House 1, Test Street",
            city="Gujranwala",
            contact_phone=phone,
        )
        Payment.objects.create(order=order, amount=order.total_amount, payment_method="qr")
        return order

    def _get(self, url, token=None, auth=None):
        headers = {}
        if token:
            headers["HTTP_X_ORDER_TOKEN"] = token
        if auth:
            headers["HTTP_AUTHORIZATION"] = auth
        return self.client.get(url, **headers)

    def _expired_jwt(self, user):
        t = AccessToken.for_user(user)
        t.set_exp(from_time=timezone.now() - timedelta(hours=3), lifetime=timedelta(minutes=1))
        return "Bearer " + str(t)

    # ---------------------------------------------------------------- 1-2
    def test_1_token_only_opens_its_own_order(self):
        r = self._get(self.url_a, token=self.raw)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["order_number"], self.order_a.order_number)

    def test_2_token_plus_owner_login_is_fine(self):
        r = self._get(self.url_a, token=self.raw, auth=_bearer(self.owner))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["order_number"], self.order_a.order_number)

    # ---------------------------------------------------------------- 3
    def test_3_token_plus_other_account_login_is_blocked(self):
        """THE BUG: account B logged in, guest's token still in the browser."""
        r = self._get(self.url_a, token=self.raw, auth=_bearer(self.other))
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(r.data["code"], MISMATCH)
        # nothing about the order may leak in the error body
        self.assertNotIn("order_number", r.data)
        self.assertNotIn(self.order_a.order_number, str(r.content))

    def test_3b_mismatch_also_blocks_the_track_view(self):
        url = reverse("order-track", kwargs={"order_number": self.order_a.order_number})
        r = self._get(url, token=self.raw, auth=_bearer(self.other))
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(r.data["code"], MISMATCH)

    # ---------------------------------------------------------------- 4
    def test_4_expired_or_broken_login_does_not_block_the_guest(self):
        for bad in (self._expired_jwt(self.other), "Bearer not-a-real-token"):
            r = self._get(self.url_a, token=self.raw, auth=bad)
            self.assertEqual(r.status_code, 200, (bad, r.content))
            self.assertEqual(r.data["order_number"], self.order_a.order_number)

    # ---------------------------------------------------------------- 5
    def test_5_token_of_order_a_cannot_open_order_b(self):
        r = self._get(self.url_b, token=self.raw)
        self.assertEqual(r.status_code, 403, r.content)

    # ---------------------------------------------------------------- 6
    def test_6_other_login_alone_cannot_see_order_a(self):
        r = self._get(self.url_a, auth=_bearer(self.other))
        self.assertEqual(r.status_code, 404, r.content)

    def test_6b_other_login_still_sees_own_order_b(self):
        r = self._get(self.url_b, auth=_bearer(self.other))
        self.assertEqual(r.status_code, 200, r.content)

    # ---------------------------------------------------------------- 7
    def test_7_token_does_not_work_on_other_endpoints(self):
        for url in (reverse("order-list"), reverse("address-list-create")):
            r = self._get(url, token=self.raw)
            self.assertIn(r.status_code, (401, 403), (url, r.status_code, r.content))
        r = self.client.post(reverse("checkout"), {}, format="json", HTTP_X_ORDER_TOKEN=self.raw)
        self.assertIn(r.status_code, (401, 403), r.content)

    # ---------------------------------------------------------------- 8
    def test_8a_revoked_token_is_rejected(self):
        OrderAccessToken.objects.filter(token_hash=hash_token(self.raw)).update(revoked=True)
        r = self._get(self.url_a, token=self.raw)
        self.assertEqual(r.status_code, 401, r.content)
        self.assertEqual(r.data["code"], "order_link_invalid")

    def test_8b_expired_token_is_rejected(self):
        OrderAccessToken.objects.filter(token_hash=hash_token(self.raw)).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        r = self._get(self.url_a, token=self.raw)
        self.assertEqual(r.status_code, 401, r.content)
        self.assertEqual(r.data["code"], "order_link_expired")

    def test_8c_unknown_token_is_rejected(self):
        r = self._get(self.url_a, token="this-token-does-not-exist")
        self.assertEqual(r.status_code, 401, r.content)
        self.assertEqual(r.data["code"], "order_link_invalid")

    def test_8d_bad_token_with_other_login_falls_back_to_ownership(self):
        """A logged-in user holding a dead link is just a normal user:
        the ownership filter answers (404 for someone else's order)."""
        OrderAccessToken.objects.filter(token_hash=hash_token(self.raw)).update(revoked=True)
        r = self._get(self.url_a, token=self.raw, auth=_bearer(self.other))
        self.assertEqual(r.status_code, 404, r.content)

    # ---------------------------------------------------------------- admin
    def test_admin_login_with_token_is_not_blocked(self):
        r = self._get(self.url_a, token=self.raw, auth=_bearer(self.admin))
        self.assertEqual(r.status_code, 200, r.content)

    # ------------------------------------------- all link-enabled views
    def test_mismatch_is_enforced_on_every_link_enabled_view(self):
        """The shared ORDER_LINK_AUTHENTICATION list must be on all of them.
        The check happens during authentication, so no view logic is needed."""
        auth = _bearer(self.other)
        meta = {"HTTP_X_ORDER_TOKEN": self.raw, "HTTP_AUTHORIZATION": auth}
        number = self.order_a.order_number

        calls = [
            ("GET", reverse("order-detail", kwargs={"order_number": number}), None),
            ("GET", reverse("order-track", kwargs={"order_number": number}), None),
            ("PUT", reverse("order-cancel", kwargs={"order_number": number}), {}),
            ("POST", reverse("qr-proof-upload"), {"order_number": number}),
            ("POST", reverse("qr-extend-upload-time"), {"order_number": number}),
            ("GET", reverse("store-payment-accounts"), None),
            ("GET", reverse("store-payment-qr-image"), None),
        ]
        for method, url, body in calls:
            if method == "GET":
                r = self.client.get(url, **meta)
            elif method == "PUT":
                r = self.client.put(url, body, format="json", **meta)
            else:
                r = self.client.post(url, body, format="json", **meta)
            self.assertEqual(r.status_code, 403, (method, url, r.status_code, r.content))
            self.assertEqual(r.data["code"], MISMATCH, (method, url))

    def test_payment_accounts_still_work_for_a_plain_guest(self):
        """Guest with token only must still be able to load the payment accounts."""
        r = self._get(reverse("store-payment-accounts"), token=self.raw)
        self.assertNotIn(r.status_code, (401, 403), r.content)

    # =====================================================================
    # PHASE 2 - exposure hardening
    # =====================================================================
    FULL_PHONE = "03001110001"
    FULL_EMAIL = "guest-owner@test.com"

    def test_9_link_response_is_minimal_and_masked(self):
        r = self._get(self.url_a, token=self.raw)
        self.assertEqual(r.status_code, 200, r.content)

        # staff-only fields are gone
        self.assertNotIn("allowed_next_statuses", r.data)
        self.assertNotIn("can_admin_cancel", r.data)

        # phone / e-mail are masked
        self.assertEqual(r.data["contact_phone"], mask_phone(self.FULL_PHONE))
        self.assertEqual(r.data["customer"]["email"], mask_email(self.FULL_EMAIL))
        self.assertTrue(r.data["contact_phone"].endswith("0001"))
        self.assertNotIn(self.FULL_PHONE, str(r.content))
        self.assertNotIn(self.FULL_EMAIL, str(r.content))

        # the page still has what a guest needs
        for key in ("order_number", "status", "items", "payment", "can_cancel",
                    "can_track", "shipping_address", "status_history"):
            self.assertIn(key, r.data)

    def test_10a_owner_login_still_gets_the_full_order(self):
        r = self._get(self.url_a, auth=_bearer(self.owner))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["contact_phone"], self.FULL_PHONE)
        self.assertEqual(r.data["customer"]["email"], self.FULL_EMAIL)
        self.assertIn("allowed_next_statuses", r.data)

    def test_10b_owner_login_plus_token_gets_the_full_order(self):
        r = self._get(self.url_a, token=self.raw, auth=_bearer(self.owner))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["contact_phone"], self.FULL_PHONE)

    def test_10c_admin_still_gets_the_full_order(self):
        r = self._get(self.url_a, auth=_bearer(self.admin))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["contact_phone"], self.FULL_PHONE)
        self.assertIn("allowed_next_statuses", r.data)
        self.assertIn("can_admin_cancel", r.data)

    def test_11_new_links_live_14_days(self):
        self.assertEqual(ORDER_LINK_VALID_DAYS, 14)
        raw = issue_order_access_token(self.order_a)
        token = OrderAccessToken.objects.get(token_hash=hash_token(raw))
        delta = token.expires_at - timezone.now()
        self.assertLess(abs(delta - timedelta(days=ORDER_LINK_VALID_DAYS)), timedelta(minutes=1))

    def test_12_masking_helpers(self):
        self.assertEqual(mask_phone("03001234567"), "*******4567")
        self.assertEqual(mask_phone("+923001234567"), "*********4567")
        self.assertEqual(mask_phone("123"), "***")
        self.assertEqual(mask_phone(""), "")
        self.assertEqual(mask_phone(None), "")
        self.assertEqual(mask_email("guest@example.com"), "g***@example.com")
        self.assertEqual(mask_email("a@b.com"), "a***@b.com")
        self.assertEqual(mask_email("not-an-email"), "***")
        self.assertEqual(mask_email(None), "")

    def test_13_cancel_via_link_returns_the_masked_response(self):
        """API 58 builds the same order object as API 57, so it must be masked too."""
        url = reverse("order-cancel", kwargs={"order_number": self.order_a.order_number})
        with mock.patch("apps.orders.views.create_notification"), \
             mock.patch("apps.orders.views.notify_store_admins"), \
             mock.patch("apps.orders.views.notify_refund_started"), \
             mock.patch("apps.orders.views.threading.Thread"):
            r = self.client.put(url, {}, format="json", HTTP_X_ORDER_TOKEN=self.raw)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["status"], "cancelled")
        self.assertNotIn("allowed_next_statuses", r.data)
        self.assertNotIn("can_admin_cancel", r.data)
        self.assertEqual(r.data["contact_phone"], mask_phone(self.FULL_PHONE))
        self.assertNotIn(self.FULL_PHONE, str(r.content))
        self.assertNotIn(self.FULL_EMAIL, str(r.content))