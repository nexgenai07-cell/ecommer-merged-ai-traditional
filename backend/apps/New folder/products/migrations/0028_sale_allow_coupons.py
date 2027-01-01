from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0027_sale_saleitem"),
    ]

    operations = [
        migrations.AddField(
            model_name="sale",
            name="allow_coupons",
            field=models.BooleanField(default=False),
        ),
    ]