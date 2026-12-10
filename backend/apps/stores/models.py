# PATH: ecommerce/apps/stores/models.py

from django.db import models
from django.conf import settings


class Store(models.Model):
    PLAN_CHOICES = [
        ('basic',      'Basic'),
        ('pro',        'Pro'),
        ('enterprise', 'Enterprise'),
    ]

    # UPDATED (v4.0): owner (single ForeignKey) removed — a store can now
    # have multiple, equal admins instead of one primary owner. Any user
    # with role='admin' already has full dashboard access (IsAdmin
    # permission is role-based, not tied to this field) — this field is
    # used purely to decide who receives store-level notifications (new
    # orders, payments, complaints, low stock, etc.).
    admins     = models.ManyToManyField(
                    settings.AUTH_USER_MODEL,
                    related_name='administered_stores',
                    blank=True,
                 )
    name       = models.CharField(max_length=255)
    logo = models.ImageField(
    upload_to='store_logos/',
    blank=True,
    null=True
                 )
    subdomain  = models.CharField(max_length=100, unique=True)
    # NEW: admin-uploaded payment QR (customers scan this and then upload
    # payment proof). Per-store, so it carries over to multi-store later.
    payment_qr_image = models.ImageField(
                    upload_to='payment_qr/',
                    blank=True,
                    null=True,
                 )
    phone      = models.CharField(max_length=20, blank=True, null=True)
    address    = models.TextField(blank=True, null=True)
    plan       = models.CharField(max_length=20, choices=PLAN_CHOICES, default='basic')
    is_active  = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'stores'

    def __str__(self):
        return self.name


class AdminOnboardingState(models.Model):
    """
    NEW (Dec 2026 - admin setup guide): har admin ka apna "Get your store
    ready" card dismiss karne ka record. Steps ka done/pending status yahan
    store nahi hota - wo har baar live DB se nikalta hai
    (apps/stores/onboarding.py). Per-user hai kyunke store ke multiple
    admins hain aur ek ke dismiss karne se doosre ka card nahi chhupna chahiye.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='onboarding_state',
    )
    dismissed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'admin_onboarding_states'

    def __str__(self):
        return f'onboarding state for user {self.user_id}'