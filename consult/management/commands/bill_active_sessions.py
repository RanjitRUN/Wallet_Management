import time

from django.core.management.base import BaseCommand

from consult.services import bill_due_sessions


class Command(BaseCommand):
    help = "Bill all in-progress sessions that have a due minute. Run via cron or --loop."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=int, default=0, help="Repeat every N seconds.")

    def handle(self, *args, **opts):
        while True:
            n = bill_due_sessions()
            self.stdout.write(f"billed {n} session(s)")
            if not opts["loop"]:
                break
            time.sleep(opts["loop"])
