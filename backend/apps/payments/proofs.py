# PATH: apps/payments/proofs.py
# QR payment proof history - shared by upload, approve / reject and the
# serializers.
from .models import PaymentProof

MAX_PROOF_REPLACEMENTS = 2


def current_proof(payment):
    """The current proof, or None. Also adopts a screenshot that has no
    history row yet (e.g. uploaded while the deploy was running)."""
    proof = payment.proofs.filter(state="current").first()
    if proof or payment.status != "under_review" or not payment.qr_screenshot_url:
        return proof
    return PaymentProof.objects.create(
        payment=payment,
        screenshot_url=payment.qr_screenshot_url,
        transaction_id=payment.qr_transaction_id or "",
        image_hash=payment.qr_image_hash or "",
        duplicate_warning=payment.qr_duplicate_warning,
        uploaded_at=payment.qr_submitted_at or payment.updated_at,
    )


def replacements_left(payment):
    if payment.status != "under_review" or payment.order.status == "cancelled":
        return 0
    used = next(
        (p.replacement_number for p in payment.proofs.all() if p.state == "current"), 0
    )
    return max(MAX_PROOF_REPLACEMENTS - used, 0)


def serialize_proofs(payment):
    """Newest first (model ordering). Works with prefetch_related("proofs")."""
    return [
        {
            "id": p.id,
            "screenshot_url": p.screenshot_url,
            "transaction_id": p.transaction_id,
            "uploaded_at": p.uploaded_at.isoformat(),
            "state": p.state,
            "duplicate_warning": p.duplicate_warning,
        }
        for p in payment.proofs.all()
    ]
