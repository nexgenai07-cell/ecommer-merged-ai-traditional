# Dec 2026 - notification sections, part 1/3: add the column.
# (Split in 3 files on purpose: PostgreSQL cannot CREATE INDEX in the same
# transaction that already updated rows with foreign keys - "pending
# trigger events".)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0007_alter_notification_sent_via"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="section",
            field=models.CharField(
                blank=True,
                choices=[
                    ("orders", "Orders"),
                    ("returns", "Returns"),
                    ("complaints", "Complaints"),
                    ("qr_payments", "QR Payments"),
                    ("other", "Other"),
                ],
                default="",
                max_length=20,
            ),
        ),
    ]