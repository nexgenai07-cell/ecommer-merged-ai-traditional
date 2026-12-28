# PATH: apps/ai/management/commands/test_chat.py
"""
Naye agents ko websocket ke baghair test karein (server chal raha ho):

    python manage.py test_chat "shirts dikhao"
    python manage.py test_chat "mere orders dikhao" --email customer@example.com
"""
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ai.multi_agent import old_agent
from apps.ai.multi_agent.ai_client import api_keys
from apps.ai.multi_agent.admin_reader import try_admin
from apps.ai.multi_agent.catalog import try_catalog


class Command(BaseCommand):
    help = "Naye agents ko ek message bhej kar jawab dikhata hai."

    def add_arguments(self, parser):
        parser.add_argument("message")
        parser.add_argument("--email", help="is user (customer ya admin) ki taraf se")

    def handle(self, *args, **options):
        user = None
        if options["email"]:
            user = get_user_model().objects.filter(email__iexact=options["email"]).first()
            if not user:
                raise CommandError("Is email ka user nahi mila.")

        self.stdout.write(f"MULTI_AGENT_ENABLED = {os.getenv('MULTI_AGENT_ENABLED', '(set nahi)')} | "
                          f"user: {user or 'guest'}")
        self.stdout.write(f"Gemini key: {'hai' if api_keys('gemini') else 'NAHI'} | "
                          f"Groq key: {'hai' if api_keys('groq') else 'NAHI'}")

        if user is not None and getattr(user, "role", None) == "admin":
            # command line khud server par chalti hai, is liye token check yahan nahi
            reply = try_admin(options["message"], user=user, session_key="test-cli", verified=True)
            if reply is None and old_agent.admin_off():
                reply = old_agent.admin_help(options["message"])
        else:
            reply = try_catalog(options["message"], user=user, session_key="test-cli")
        if reply is None:
            self.stdout.write("Naye agents ne jawab nahi diya (website par ye purane agent ko jata).")
            return
        text, products, _ = reply
        self.stdout.write("\nJAWAB:\n" + text)
        self.stdout.write("\nPRODUCT CARDS: " + (", ".join(str(p["name"]) for p in (products or [])) or "koi nahi"))
