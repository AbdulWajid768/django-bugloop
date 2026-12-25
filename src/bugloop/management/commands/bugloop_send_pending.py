from django.core.management.base import BaseCommand

from ...emails import pending_ids, send_now


class Command(BaseCommand):
    help = "Send Bugloop emails that could not be sent earlier. Run it every few minutes."

    def handle(self, *args, **options):
        ids = pending_ids()
        # One at a time: a single bad address must not hold up the others.
        sent = sum(send_now([pk]) for pk in ids)
        if options["verbosity"]:
            self.stdout.write(f"Sent {sent} of {len(ids)} waiting emails.")
