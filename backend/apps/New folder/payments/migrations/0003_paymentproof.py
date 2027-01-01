import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0002_paymentaccount"),
        ("orders", "0024_order_refund_statuses"),
    ]

    operations = [
        migrations.CreateModel(
            name="PaymentProof",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("screenshot_url", models.TextField()),
                ("transaction_id", models.CharField(blank=True, default="", max_length=255)),
                ("image_hash", models.CharField(blank=True, db_index=True, default="", max_length=64)),
                ("duplicate_warning", models.BooleanField(default=False)),
                ("state", models.CharField(choices=[("current", "Current"), ("replaced", "Replaced"), ("rejected", "Rejected")], default="current", max_length=10)),
                ("replacement_number", models.PositiveSmallIntegerField(default=0)),
                ("uploaded_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("payment", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="proofs", to="orders.payment")),
            ],
            options={"db_table": "payment_proofs", "ordering": ["-uploaded_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="paymentproof",
            constraint=models.UniqueConstraint(condition=models.Q(("state", "current")), fields=("payment",), name="one_current_proof_per_payment"),
        ),
    ]
