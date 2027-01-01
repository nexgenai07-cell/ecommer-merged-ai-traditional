# PATH: apps/orders/migrations/0017_order_alternative_phone.py

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0016_orderitem_variant'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='alternative_phone',
            field=models.CharField(blank=True, default='', max_length=20),
        ),
    ]