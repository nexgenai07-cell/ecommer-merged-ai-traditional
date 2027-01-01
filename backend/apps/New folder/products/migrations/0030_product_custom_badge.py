from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0029_productvariant_purchase_price"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="custom_badge",
            field=models.CharField(blank=True, default="", max_length=30),
        ),
    ]
