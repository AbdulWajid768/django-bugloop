from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from ... import conf, services
from ...models import Attachment, ErrorEvent, Report

BATCH = 500


def delete_in_batches(queryset) -> int:
    """Delete without loading a large table, or locking it, in one go."""
    total = 0
    while ids := list(queryset.order_by("pk").values_list("pk", flat=True)[:BATCH]):
        queryset.model.objects.filter(pk__in=ids).delete()
        total += len(ids)
    return total


@transaction.atomic
def delete_reports(ids) -> None:
    """Delete reports, and the errors that no other report is linked to."""
    errors = list(ErrorEvent.objects.filter(reports__in=ids).values_list("pk", flat=True))
    Report.objects.filter(pk__in=ids).delete()
    ErrorEvent.objects.filter(pk__in=errors, reports=None).delete()


class Command(BaseCommand):
    help = "Close unanswered Bugloop reports and delete old data. Run it once a day."

    def handle(self, *args, **options):
        days = conf.get("RETENTION_DAYS")
        now = timezone.now()

        def before(name):
            return now - timedelta(days=days[name])

        closed = 0
        waiting = Report.objects.filter(
            status=Report.Status.RESOLVED, resolved_at__lt=before("auto_close")
        )
        for report in list(waiting):
            try:
                services.change_status(report, Report.Status.CLOSED, by=services.SYSTEM)
                closed += 1
            except services.InvalidChange:
                pass  # the reporter answered just now

        images = delete_in_batches(
            Attachment.objects.filter(report__closed_at__lt=before("attachments"))
        )
        reports = 0
        old = Report.objects.filter(
            status=Report.Status.CLOSED, closed_at__lt=before("reports")
        ).order_by("pk")
        while ids := list(old.values_list("pk", flat=True)[:BATCH]):
            delete_reports(ids)
            reports += len(ids)
        errors = delete_in_batches(
            ErrorEvent.objects.filter(created_at__lt=before("unlinked_errors"), reports=None)
        )
        if options["verbosity"]:
            self.stdout.write(
                f"Closed {closed} reports. Deleted {reports} reports, {images} images "
                f"and {errors} errors."
            )
