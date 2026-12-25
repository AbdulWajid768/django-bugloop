from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from ...models import ErrorEvent, Report
from .bugloop_maintenance import delete_reports


class Command(BaseCommand):
    help = "Delete everything Bugloop stores about one person."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--dry-run", action="store_true", help="Only show what would go.")

    def handle(self, *args, email, dry_run, **options):
        email = email.strip()
        if not email:  # would match every report without an address
            raise CommandError("--email must not be empty.")
        field = get_user_model().get_email_field_name()
        users = get_user_model()._default_manager.filter(**{f"{field}__iexact": email})
        user_ids = list(users.values_list("pk", flat=True))
        reports = Report.objects.filter(Q(email__iexact=email) | Q(reporter__in=user_ids))
        errors = ErrorEvent.objects.filter(user__in=user_ids)
        counts = f"{reports.count()} reports and {errors.count()} errors"
        if dry_run:
            self.stdout.write(f"Would delete {counts}.")
            return
        delete_reports(list(reports.values_list("pk", flat=True)))
        errors.delete()
        self.stdout.write(f"Deleted {counts}.")
