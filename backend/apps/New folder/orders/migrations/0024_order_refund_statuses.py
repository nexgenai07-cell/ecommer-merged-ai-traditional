from django.db import migrations, models

STATUS_CHOICES = [
    ("order_placed", "Order Placed"),
    ("pending_payment", "Pending Payment"),
    ("on_hold", "On Hold"),
    ("confirmed", "Confirmed"),
    ("shipped", "Shipped"),
    ("out_for_delivery", "Out for Delivery"),
    ("delivered", "Delivered"),
    ("cancelled", "Cancelled"),
    ("refund_pending", "Refund Pending"),
    ("refunded", "Refunded"),
]


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0023_orderitem_unit_cost"),
    ]

    operations = [
        migrations.AlterField(
            model_name="order",
            name="status",
            field=models.CharField(choices=STATUS_CHOICES, default="pending_payment", max_length=20),
        ),
        migrations.AlterField(
            model_name="orderstatushistory",
            name="status",
            field=models.CharField(choices=STATUS_CHOICES, max_length=20),
        ),
    ]
