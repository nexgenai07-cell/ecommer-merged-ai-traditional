# PATH: apps/notifications/models.py

from django.db import models
from django.conf import settings


class Notification(models.Model):

    TYPE_CHOICES = [
        ("order", "Order"),
        ("promotion", "Promotion"),
        ("system", "System"),
    ]

    # FIX (Sep 2026 — Send Notification "Channel" bug): "in_app" was
    # missing here even though the frontend's Channel dropdown sends it
    # and utils.create_notification()'s own default sent_via value is
    # "in_app" — the model just never had a matching choice. This was
    # harmless before only because Notification.objects.create()/.save()
    # don't enforce `choices` at the DB layer, so "in_app" silently saved
    # anyway. It stops being harmless now that SendNotificationView
    # validates sent_via against this exact list (see views.py) — without
    # this, every "In-App" channel request would get wrongly rejected.
    SENT_VIA_CHOICES = [
        ("whatsapp", "WhatsApp"),
        ("email", "Email"),
        ("web", "Web"),
        ("in_app", "In-App"),
    ]

    # NEW (Dec 2026): sections shown in the frontend sidebar.
    # Customers only ever get orders/returns/complaints/other.
    SECTION_CHOICES = [
        ("orders", "Orders"),
        ("returns", "Returns"),
        ("complaints", "Complaints"),
        ("qr_payments", "QR Payments"),
        ("other", "Other"),
    ]
    SECTION_KEYS = [value for value, _label in SECTION_CHOICES]

    # reference_type -> section. Anything not listed (None, "product") is
    # "other". qr_payments is never derived here - see the section field.
    _REFERENCE_TO_SECTION = {
        "order": "orders",
        "return": "returns",
        "complaint": "complaints",
    }

    store = models.ForeignKey(
        "stores.Store",
        on_delete=models.CASCADE,
        related_name="notifications",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )

    title = models.CharField(max_length=255)
    message = models.TextField()

    type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default="system",
    )
    reference_type = models.CharField(
        max_length=20,
        choices=[
            ("order", "Order"),
            ("return", "Return"),
            ("complaint", "Complaint"),
            ("product", "Product"),
        ],
        null=True,
        blank=True,
    )

    reference_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
    )

    # NEW (Dec 2026 - sidebar unread counts): which sidebar page this
    # notification belongs to. Stored (not computed per request) so counts
    # are ONE grouped query: COUNT(*) ... GROUP BY section.
    # Never set by hand in normal code: save() fills it from reference_type
    # via compute_section(). Only the QR payment notification that goes to
    # ADMINS passes section="qr_payments" explicitly (payments/views.py),
    # because it looks exactly like an order notification otherwise.
    section = models.CharField(
        max_length=20,
        choices=SECTION_CHOICES,
        blank=True,
        default="",
    )

    is_read = models.BooleanField(default=False)

    sent_via = models.CharField(
        max_length=20,
        choices=SENT_VIA_CHOICES,
        default="web",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "notifications"
        ordering = ["-created_at"]
        # NEW (Dec 2026): counts / unread-references / mark-read-by-reference
        # all filter by user + is_read first.
        indexes = [
            models.Index(
                fields=["user", "is_read", "section"],
                name="notif_user_read_section_idx",
            ),
            models.Index(
                fields=["user", "is_read", "reference_type"],
                name="notif_user_read_reftype_idx",
            ),
        ]

    # THE one place the section rule lives (besides the QR flag above).
    @classmethod
    def compute_section(cls, reference_type):
        return cls._REFERENCE_TO_SECTION.get(reference_type, "other")

    def save(self, *args, **kwargs):
        # Fill section automatically so EVERY creation path gets it, even
        # the ones that call Notification.objects.create() directly
        # (apps/returns/views.py complaint replies, etc.).
        if not self.section:
            self.section = self.compute_section(self.reference_type)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "section" not in update_fields:
                kwargs["update_fields"] = list(update_fields) + ["section"]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} → {self.user.email if self.user else 'broadcast'}"