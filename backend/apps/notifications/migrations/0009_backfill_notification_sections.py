# Dec 2026 - notification sections, part 2/3: fill section on old rows.

from django.db import migrations


def backfill_sections(apps, schema_editor):
    Notification = apps.get_model("notifications", "Notification")

    # Same rule as Notification.compute_section().
    for reference_type, section in (
        ("order", "orders"),
        ("return", "returns"),
        ("complaint", "complaints"),
    ):
        Notification.objects.filter(
            section="", reference_type=reference_type
        ).update(section=section)

    # QR payment proof notification sent to ADMINS (payments/views.py).
    # Created as a normal order notification, so the title is the only
    # thing that identifies it. Customers never receive this title.
    Notification.objects.filter(
        section="orders",
        title="New QR payment proof submitted",
        user__isnull=False,
    ).exclude(user__role="customer").update(section="qr_payments")

    # Everything left (no reference, or reference_type="product").
    Notification.objects.filter(section="").update(section="other")


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0008_notification_section"),
    ]

    operations = [
        migrations.RunPython(backfill_sections, migrations.RunPython.noop),
    ]