# PATH: apps/categories/migrations/0008_category_related_categories.py

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('categories', '0007_category_name_reuse_after_soft_delete'),
    ]

    operations = [
        migrations.AddField(
            model_name='category',
            name='related_categories',
            field=models.ManyToManyField(
                blank=True,
                related_name='related_from',
                to='categories.category',
            ),
        ),
    ]