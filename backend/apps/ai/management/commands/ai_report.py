# PATH: apps/ai/management/commands/ai_report.py
"""python manage.py ai_report            # khulasa
python manage.py ai_report --errors    # sirf errors
python manage.py ai_report --missed    # jo naye agents se reh gaya
python manage.py ai_report --id 1a2b3c4d  # aik message ki poori detail"""
import json
from collections import Counter

from django.core.management.base import BaseCommand

from apps.ai.multi_agent.observe import path


class Command(BaseCommand):
    help = "AI chat traces ka khulasa."

    def add_arguments(self, parser):
        parser.add_argument("--id")
        parser.add_argument("--errors", action="store_true")
        parser.add_argument("--missed", action="store_true")
        parser.add_argument("--last", type=int, default=500)

    def handle(self, *args, **options):
        if not path().exists():
            self.stdout.write("Abhi koi trace nahi.")
            return
        rows = []
        for line in path().read_text(encoding="utf-8").splitlines()[-options["last"]:]:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        if options["id"]:
            for row in rows:
                if row["id"] == options["id"]:
                    self.stdout.write(json.dumps(row, indent=2, ensure_ascii=False))
            return
        if options["missed"]:
            for row in rows:
                if row["route"] in ("help", "old_agent"):
                    self.stdout.write(f"{row['id']} {row['route']:<9} {row['message'][:70]!r}")
            return
        if options["errors"]:
            for row in rows:
                bad = [s["name"] for s in row["steps"] if not s["ok"]]
                if row["error"] or bad:
                    self.stdout.write(f"{row['id']} {row['time']} {row['message'][:50]!r} {row['error']} {bad}")
            return
        self.stdout.write(f"Messages: {len(rows)}")
        for route, count in Counter(r["route"] for r in rows).most_common():
            times = [r["ms"] for r in rows if r["route"] == route]
            self.stdout.write(f"  {route:<22} {count:>4}   avg {sum(times) // len(times)} ms")
        models = Counter(s["name"] for r in rows for s in r["steps"] if s["kind"] == "model" and s["ok"])
        self.stdout.write(f"Model calls (naye agents): {dict(models)}")
