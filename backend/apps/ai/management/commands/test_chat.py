# PATH: apps/ai/management/commands/test_chat.py
"""
Naye guest agent ko websocket ke baghair test karein (server chal raha ho):

    python manage.py test_chat "shirts dikhao"
"""
import os

from django.core.management.base import BaseCommand

from apps.ai.multi_agent.ai_client import api_keys
from apps.ai.multi_agent.catalog import try_catalog


class Command(BaseCommand):
    help = "Guest catalog agent ko ek message bhej kar jawab dikhata hai."

    def add_arguments(self, parser):
        parser.add_argument("message")

    def handle(self, *args, **options):
        self.stdout.write(f"MULTI_AGENT_ENABLED = {os.getenv('MULTI_AGENT_ENABLED', '(set nahi)')}")
        self.stdout.write(f"Gemini key: {'hai' if api_keys('gemini') else 'NAHI'} | "
                          f"Groq key: {'hai' if api_keys('groq') else 'NAHI'}")

        reply = try_catalog(options["message"], session_key="test-cli")
        if reply is None:
            self.stdout.write("Naye agent ne jawab nahi diya (website par ye purane agent ko jata).")
            return
        text, products, _ = reply
        self.stdout.write("\nJAWAB:\n" + text)
        self.stdout.write("\nPRODUCT CARDS: " + (", ".join(str(p["name"]) for p in products) or "koi nahi"))