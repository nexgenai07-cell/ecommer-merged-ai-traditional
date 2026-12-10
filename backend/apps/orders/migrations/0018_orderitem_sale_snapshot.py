from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0017_order_alternative_phone"),
    ]

    operations = [
        migrations.AddField(
            model_name="orderitem",
            name="original_unit_price",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name="orderitem",
            name="sale_name",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
    ]