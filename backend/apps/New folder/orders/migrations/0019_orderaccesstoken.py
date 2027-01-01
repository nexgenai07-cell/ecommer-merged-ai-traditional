from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0018_orderitem_sale_snapshot"),
    ]

    operations = [
        migrations.CreateModel(
            name="OrderAccessToken",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField()),
                ("last_used_at", models.DateTimeField(blank=True, null=True)),
                ("revoked", models.BooleanField(default=False)),
                (
                    "order",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="access_tokens",
                        to="orders.order",
                    ),
                ),
            ],
            options={
                "db_table": "order_access_tokens",
                "indexes": [models.Index(fields=["order", "revoked"], name="order_acces_order_i_5c0b0e_idx")],
            },
        ),
    ]
