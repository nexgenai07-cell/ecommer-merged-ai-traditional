from django.db import migrations, models


def fill_existing(apps, schema_editor):
    """Old orders never stored their cost: use today's purchase price."""
    OrderItem = apps.get_model("orders", "OrderItem")
    items = OrderItem.objects.filter(unit_cost__isnull=True).select_related("variant", "product")
    changed = []
    for item in items.iterator(chunk_size=500):
        cost = item.variant.purchase_price if item.variant else None
        if cost is None and item.product:
            cost = item.product.purchase_price
        if cost is not None:
            item.unit_cost = cost
            changed.append(item)
    OrderItem.objects.bulk_update(changed, ["unit_cost"], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0022_idempotencykey"),
    ]

    operations = [
        migrations.AddField(
            model_name="orderitem",
            name="unit_cost",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.RunPython(fill_existing, migrations.RunPython.noop),
    ]