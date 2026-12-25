"""Every change to a report goes through here.

Each function checks the change, writes the history and queues the emails in one
transaction. Signals and sending happen after it commits.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import conf, emails, signals
from .models import Activity, Attachment, EmailDelivery, ErrorEvent, Message, Report, ReportError
from .scrub import newlines

logger = logging.getLogger("bugloop")

Status = Report.Status
Resolution = Report.Resolution

STAFF, REPORTER, SYSTEM = "staff", "reporter", "system"
LINK_WINDOW = timedelta(minutes=60)

# (from, to): who may do it
TRANSITIONS: dict[tuple[str, str], set[str]] = {
    (Status.NEW, Status.IN_PROGRESS): {STAFF},
    (Status.NEW, Status.NEEDS_INFO): {STAFF},
    (Status.IN_PROGRESS, Status.NEEDS_INFO): {STAFF},
    (Status.NEEDS_INFO, Status.IN_PROGRESS): {STAFF, REPORTER},
    (Status.NEW, Status.RESOLVED): {STAFF},
    (Status.IN_PROGRESS, Status.RESOLVED): {STAFF},
    (Status.NEEDS_INFO, Status.RESOLVED): {STAFF},
    (Status.RESOLVED, Status.IN_PROGRESS): {STAFF, REPORTER},
    (Status.CLOSED, Status.IN_PROGRESS): {STAFF, REPORTER},
    (Status.NEW, Status.CLOSED): {STAFF},
    (Status.IN_PROGRESS, Status.CLOSED): {STAFF},
    (Status.NEEDS_INFO, Status.CLOSED): {STAFF},
    (Status.RESOLVED, Status.CLOSED): {STAFF, REPORTER, SYSTEM},
}


class InvalidChange(Exception):
    """The change is not allowed from the report's current state."""


def _after_commit(function):
    def run():
        try:
            function()
        except Exception:
            logger.exception("Bugloop could not finish the work after a change")

    transaction.on_commit(run)


def _send(signal, **kwargs):
    _after_commit(lambda: signal.send_robust(sender=Report, **kwargs))


def _lock(report: Report) -> Report:
    return Report.objects.select_for_update().get(pk=report.pk)


def _log(report, actor, field, old, new):
    Activity.objects.create(
        report=report, actor=actor, field=field, old=str(old)[:200], new=str(new)[:200]
    )


def create_report(*, values: dict, error_ids=(), files=(), user=None) -> Report:
    """``values`` must already be validated and cleaned."""
    stored = []
    try:
        with transaction.atomic():
            return _create_report(values, error_ids, files, user, stored)
    except Exception:
        for file in stored:  # a rollback does not remove files
            _delete_file(file.storage, file.name)
        raise


def _create_report(values, error_ids, files, user, stored) -> Report:
    report = Report.objects.create(
        reporter=user, release=str(conf.get("RELEASE") or "")[:100], **values
    )
    if error_ids:
        events = ErrorEvent.objects.filter(
            request_id__in=error_ids, created_at__gte=timezone.now() - LINK_WINDOW
        )
        ReportError.objects.bulk_create(ReportError(report=report, event=e) for e in events)
    for upload, content_type in files:
        attachment = Attachment(report=report, content_type=content_type, size=upload.size)
        attachment.file.save("upload", upload, save=False)
        stored.append(attachment.file)
        attachment.save(force_insert=True)
    emails.queue(report, EmailDelivery.Kind.RECEIVED, EmailDelivery.Kind.TEAM_NEW)
    _send(signals.report_created, report=report)
    return report


def can_change(report: Report, to: str, by: str) -> bool:
    if by not in TRANSITIONS.get((report.status, to), ()):
        return False
    if by == REPORTER and report.status == Status.CLOSED:
        window = timedelta(days=conf.get("RETENTION_DAYS")["reopen"])
        return (
            report.resolution == Resolution.FIXED
            and report.closed_at is not None
            and timezone.now() - report.closed_at <= window
        )
    return True


@transaction.atomic
def change_status(
    report: Report, to: str, *, by: str = STAFF, actor=None, resolution: str = "", message: str = ""
) -> Report:
    """Move a report to ``to``. ``message`` is public and part of the same email."""
    report = _lock(report)
    old = report.status
    message = newlines(message).strip()
    if not can_change(report, to, by):
        raise InvalidChange(f"A report cannot go from {old} to {to} here.")
    if to == Status.NEEDS_INFO and not message:
        raise InvalidChange("Asking for information needs a message to the reporter.")
    if to == Status.CLOSED and by == STAFF:
        if resolution not in set(Resolution.values) - {Resolution.FIXED}:
            raise InvalidChange("Closing a report needs a reason other than fixed.")
    elif to == Status.CLOSED:
        resolution = Resolution.FIXED

    now = timezone.now()
    report.status = to
    if to == Status.RESOLVED:
        report.resolution, report.resolved_at = Resolution.FIXED, now
    elif to == Status.CLOSED:
        report.resolution, report.closed_at = resolution, now
    else:
        if old in (Status.RESOLVED, Status.CLOSED):
            report.reopen_count += 1
        report.resolution, report.resolved_at, report.closed_at = "", None, None
    report.save(update_fields=["status", "resolution", "resolved_at", "closed_at", "reopen_count"])
    _log(report, actor, "status", old, to)

    saved = None
    if message:
        kind = Message.Kind.REPORTER if by == REPORTER else Message.Kind.PUBLIC
        saved = Message.objects.create(report=report, author=actor, kind=kind, body=message)

    kinds = EmailDelivery.Kind
    if by == STAFF:
        if to == Status.CLOSED:
            if resolution != Resolution.SPAM:
                emails.queue(report, kinds.CLOSED, message=saved)
        elif to in (Status.NEEDS_INFO, Status.RESOLVED):
            emails.queue(report, kinds(to), message=saved)
        elif saved:
            emails.queue(report, kinds.REPLY, message=saved)
    elif by == REPORTER and to == Status.IN_PROGRESS:
        reopened = old in (Status.RESOLVED, Status.CLOSED)
        kind = kinds.TEAM_REOPENED if reopened else kinds.TEAM_REPLY
        emails.queue(report, kind, message=saved)

    _send(signals.report_status_changed, report=report, old=old, new=to, actor=actor)
    if by == REPORTER and saved:
        _send(signals.reporter_replied, report=report, message=saved)
    return report


@transaction.atomic
def reply_to_reporter(report: Report, body: str, *, actor=None) -> Message:
    message = Message.objects.create(
        report=report, author=actor, kind=Message.Kind.PUBLIC, body=newlines(body).strip()
    )
    emails.queue(report, EmailDelivery.Kind.REPLY, message=message)
    return message


def add_note(report: Report, body: str, *, actor=None) -> Message:
    return Message.objects.create(
        report=report, author=actor, kind=Message.Kind.INTERNAL, body=newlines(body).strip()
    )


@transaction.atomic
def reporter_reply(report: Report, body: str) -> Report:
    """Add the reporter's message, and put a waiting report back in progress."""
    report = _lock(report)
    if report.status == Status.CLOSED:
        raise InvalidChange("This report is closed.")
    if report.status == Status.NEEDS_INFO:
        return change_status(report, Status.IN_PROGRESS, by=REPORTER, message=body)
    message = Message.objects.create(
        report=report, kind=Message.Kind.REPORTER, body=newlines(body).strip()
    )
    emails.queue(report, EmailDelivery.Kind.TEAM_REPLY, message=message)
    _send(signals.reporter_replied, report=report, message=message)
    return report


@transaction.atomic
def set_fields(report: Report, *, actor=None, **values) -> Report:
    """Change ``priority`` or ``assignee`` and record it."""
    report = _lock(report)
    changed = []
    for field, new in values.items():
        if field not in ("priority", "assignee"):
            raise ValueError(f"{field} cannot be set here")
        old = getattr(report, field)
        if old == new:
            continue
        setattr(report, field, new)
        changed.append(field)
        if field == "priority":
            old, new = Report.Priority(old).name.lower(), Report.Priority(new).name.lower()
        _log(report, actor, field, old or "", new or "")
    if changed:
        report.save(update_fields=changed)
    return report


@transaction.atomic
def revoke_links(report: Report, *, actor=None) -> Report:
    report = _lock(report)
    report.token_version += 1
    report.save(update_fields=["token_version"])
    _log(report, actor, "tracking_link", "", "revoked")
    return report


def _delete_file(storage, name):
    try:
        storage.delete(name)
    except Exception:
        logger.exception("Bugloop could not delete the file %s", name)


def delete_attachment_file(sender, instance, using=None, **kwargs):
    """Remove the file once its row is really gone, including cascades."""
    storage, name = instance.file.storage, instance.file.name
    if name:
        transaction.on_commit(lambda: _delete_file(storage, name), using=using)
