# PATH: apps/ai/management/commands/test_tool.py
"""
Step 1 test (server pehle se chal raha ho):

    python manage.py test_tool search_products --args "query=shirt"
    python manage.py test_tool list_categories
    python manage.py test_tool list_my_orders --email customer@example.com
"""
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ai.multi_agent.tool_runner import ToolError, run_tool


class Command(BaseCommand):
    help = "Ek ecommerce tool chala kar natija dikhata hai."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("--args", dest="tool_args", nargs="*", default=[], help="key=value key=value")
        parser.add_argument("--email", help="is user ki taraf se chalao")

    def handle(self, *args, **options):
        arguments = dict(item.split("=", 1) for item in options["tool_args"])
        user = None
        if options["email"]:
            user = get_user_model().objects.filter(email__iexact=options["email"]).first()
            if not user:
                raise CommandError("Is email ka user nahi mila.")

        self.stdout.write(f"API: {settings.INTERNAL_API_URL} | user: {user or 'guest'}")
        try:
            result = run_tool(options["name"], arguments, user=user)
        except ToolError as exc:
            raise CommandError(str(exc))
        self.stdout.write(json.dumps(result, indent=2, default=str)[:3000])