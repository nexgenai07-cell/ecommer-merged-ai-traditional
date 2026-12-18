# PATH: apps/products/management/commands/broadcast_sale_changes.py
#
# Cron job (every minute): tells open storefronts when a sale has just
# STARTED or just ENDED.
#
# WHY: a sale applies by itself between starts_at and ends_at, so nothing
# an admin does happens at that moment - and customers kept seeing the old
# prices until they refreshed. This sends the same "sale_update" live event
# the admin actions send (see broadcast_sale in sale_views.py), with
# action = "started" or "ended".
#
# The job runs every minute and looks back 2 minutes, so a missed tick does
# not skip a sale. A sale may therefore be announced twice; that is harmless
# (the frontend just reloads its prices).
#
# Manual test:  python manage.py broadcast_sale_changes
#               python manage.py broadcast_sale_changes --window 3600   (last hour)

import logging
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Sends a live update for sales that started or ended in the last couple of minutes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--window",
            type=int,
            default=120,
            help="How many seconds back to look (default 120).",
        )

    def handle(self, *args, **options):
        from apps.products.models import Sale
        from apps.products.sale_views import broadcast_sale

        now = timezone.now()
        since = now - timedelta(seconds=options["window"])

        live_sales = Sale.objects.filter(is_delete=False, is_active=True)

        started = live_sales.filter(starts_at__gt=since, starts_at__lte=now)
        ended = live_sales.filter(ends_at__gt=since, ends_at__lte=now)

        count = 0
        for sale in started:
            broadcast_sale(sale, "started")
            count += 1
        for sale in ended:
            broadcast_sale(sale, "ended")
            count += 1

        if count:
            logger.info("broadcast_sale_changes: announced %s sale change(s)", count)
        self.stdout.write(f"broadcast_sale_changes: {count} sale change(s) announced.")
