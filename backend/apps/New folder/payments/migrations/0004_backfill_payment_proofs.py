from django.db import migrations


def backfill(apps, schema_editor):
    Payment = apps.get_model("orders", "Payment")
    PaymentProof = apps.get_model("payments", "PaymentProof")
    payments = Payment.objects.filter(
        payment_method="qr", qr_screenshot_url__isnull=False, proofs__isnull=True,
    ).exclude(qr_screenshot_url="")
    for p in payments.iterator():
        PaymentProof.objects.create(
            payment=p,
            screenshot_url=p.qr_screenshot_url,
            transaction_id=p.qr_transaction_id or "",
            image_hash=p.qr_image_hash or "",
            duplicate_warning=p.qr_duplicate_warning,
            state="rejected" if p.status == "rejected" else "current",
            uploaded_at=p.qr_submitted_at or p.updated_at,
        )


class Migration(migrations.Migration):

    dependencies = [("payments", "0003_paymentproof")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
