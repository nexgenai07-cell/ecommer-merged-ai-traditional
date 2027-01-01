# Sale campaigns (Dec 2026)

import cloudinary.models
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("categories", "0008_category_related_categories"),
        ("products", "0026_product_specifications_features"),
        ("stores", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Sale",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("subtitle", models.CharField(blank=True, default="", max_length=200)),
                ("banner", cloudinary.models.CloudinaryField(blank=True, max_length=255, null=True, verbose_name="image")),
                ("discount_type", models.CharField(choices=[("percent", "Percentage"), ("fixed", "Fixed Amount")], max_length=10)),
                ("discount_value", models.DecimalField(decimal_places=2, max_digits=10)),
                ("scope", models.CharField(choices=[("all", "Whole store"), ("categories", "Selected categories"), ("products", "Selected products")], max_length=12)),
                ("starts_at", models.DateTimeField()),
                ("ends_at", models.DateTimeField()),
                ("is_active", models.BooleanField(default=True)),
                ("is_delete", models.BooleanField(default=False)),
                ("priority", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("categories", models.ManyToManyField(blank=True, related_name="sales", to="categories.category")),
                ("store", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="sales", to="stores.store")),
            ],
            options={"db_table": "sales", "ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="SaleItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("discount_value", models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="sale_items", to="products.product")),
                ("sale", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="items", to="products.sale")),
            ],
            options={"db_table": "sale_items", "ordering": ["id"]},
        ),
        migrations.AddIndex(
            model_name="sale",
            index=models.Index(fields=["is_delete", "is_active", "starts_at", "ends_at"], name="sales_live_idx"),
        ),
        migrations.AddConstraint(
            model_name="saleitem",
            constraint=models.UniqueConstraint(fields=("sale", "product"), name="unique_product_per_sale"),
        ),
    ]