from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0024_order_refund_statuses"),
        ("payments", "0004_backfill_payment_proofs"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="paid_to_account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="received_payments",
                to="payments.paymentaccount",
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="paid_to_method",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="payment",
            name="paid_to_label",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]
