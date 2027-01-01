from django.db import models
from django.utils import timezone


class QRPaymentProof(models.Model):
    """
    Stores the state of a QR payment proof for an order.
    The upload endpoint should change status to "submitted".
    """

    STATUS_CHOICES = [
        ("awaiting_proof", "Awaiting proof"),
        ("submitted", "Submitted"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("expired", "Expired"),
    ]

    order = models.OneToOneField(
        "orders.Order",
        on_delete=models.CASCADE,
        related_name="qr_payment_proof",
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="awaiting_proof",
    )

    rejection_reason = models.TextField(
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    uploaded_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "qr_payment_proofs"


class PaymentAccount(models.Model):
    """
    NEW (Dec 2026): one place a customer can send a QR payment to - an
    Easypaisa / JazzCash wallet or a bank account. The payment page lists
    all ACTIVE accounts of the store, each with its own QR image (optional),
    the account holder's name and the number, so the customer can check the
    name / number their payment app shows before confirming the transfer.
    """

    METHOD_CHOICES = [
        ("easypaisa", "Easypaisa"),
        ("jazzcash", "JazzCash"),
        ("bank", "Bank Account"),
    ]

    store = models.ForeignKey(
        "stores.Store",
        on_delete=models.CASCADE,
        related_name="payment_accounts",
    )
    method = models.CharField(max_length=20, choices=METHOD_CHOICES)
    # Label shown on the card, e.g. "Easypaisa" or "Meezan Bank".
    title = models.CharField(max_length=100, blank=True)
    account_holder_name = models.CharField(max_length=150)
    # Mobile number for wallets, account number for banks.
    account_number = models.CharField(max_length=40)
    bank_name = models.CharField(max_length=100, blank=True)
    iban = models.CharField(max_length=34, blank=True)
    qr_image = models.ImageField(upload_to="payment_accounts/", null=True, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payment_accounts"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.get_method_display()} - {self.account_holder_name} ({self.account_number})"


class PaymentProof(models.Model):
    """One uploaded QR screenshot. Rows are never overwritten or deleted by
    the app; only "state" changes."""

    STATE_CHOICES = [
        ("current", "Current"),
        ("replaced", "Replaced"),
        ("rejected", "Rejected"),
    ]

    payment = models.ForeignKey(
        "orders.Payment", on_delete=models.CASCADE, related_name="proofs",
    )
    screenshot_url = models.TextField()
    transaction_id = models.CharField(max_length=255, blank=True, default="")
    image_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    duplicate_warning = models.BooleanField(default=False)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, default="current")
    # 0 = first upload of a review cycle, 1 / 2 = replacements.
    replacement_number = models.PositiveSmallIntegerField(default=0)
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "payment_proofs"
        ordering = ["-uploaded_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["payment"],
                condition=models.Q(state="current"),
                name="one_current_proof_per_payment",
            ),
        ]
