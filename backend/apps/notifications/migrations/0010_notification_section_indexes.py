# Dec 2026 - notification sections, part 3/3: indexes.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0009_backfill_notification_sections"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(
                fields=["user", "is_read", "section"],
                name="notif_user_read_section_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(
                fields=["user", "is_read", "reference_type"],
                name="notif_user_read_reftype_idx",
            ),
        ),
    ]