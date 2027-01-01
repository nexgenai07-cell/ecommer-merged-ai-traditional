from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0028_sale_allow_coupons"),
    ]

    operations = [
        migrations.AddField(
            model_name="productvariant",
            name="purchase_price",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text="Admin-only cost price of this variant.",
                max_digits=10,
                null=True,
            ),
        ),
    ]
