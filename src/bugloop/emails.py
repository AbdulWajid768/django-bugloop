"""Queue emails with the change that causes them, and send them afterwards."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core import mail
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import F, Q
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from . import conf, ratelimit
from .models import EmailDelivery, Report
from .tokens import tracking_url

logger = logging.getLogger("bugloop")

MAX_ATTEMPTS = 5
TIMEOUT = 5
STUCK_AFTER = timedelta(minutes=10)

Kind = EmailDelivery.Kind
State = EmailDelivery.State


def _recipients(report: Report, kind: str) -> list[str]:
    if not kind.startswith("team_"):
        if not report.email or not report.wants_updates:
            return []
        if kind == Kind.RECEIVED:
            # Anyone can type anyone's address into the form.
            allowed, _wait = ratelimit.allow("received_email", report.email.lower())
            if not allowed:
                return []
        return [report.email]
    if kind != Kind.TEAM_NEW and report.assignee_id:
        address = getattr(report.assignee, report.assignee.get_email_field_name(), "")
        if address:
            return [address]
    return list(dict.fromkeys(conf.get("NOTIFY_EMAILS")))


def queue(report: Report, *kinds: str, message=None) -> None:
    """Call once inside the transaction that makes the change.

    Everything queued together is dispatched together, so that a mail server
    that is down costs the visitor one timeout, not several.
    """
    ids = [
        EmailDelivery.objects.create(
            report=report, kind=kind, message=message, recipient=recipient
        ).pk
        for kind in kinds
        for recipient in _recipients(report, kind)
    ]
    if ids:
        transaction.on_commit(lambda: dispatch(ids))


def dispatch(ids: list[int]) -> None:
    """Hand over to ``DISPATCH``. Whatever fails here is retried by the command."""
    try:
        (conf.get_callable("DISPATCH") or send_now)(ids)
    except Exception:
        logger.exception("Bugloop could not dispatch emails; bugloop_send_pending retries them")


def _subject(delivery: EmailDelivery) -> str:
    reference = delivery.report.reference
    subjects = {
        Kind.RECEIVED: _("We received your report"),
        Kind.REPLY: _("New reply to your report"),
        Kind.NEEDS_INFO: _("We need more information about your report"),
        Kind.RESOLVED: _("We fixed the problem you reported"),
        Kind.CLOSED: _("Your report was closed"),
        Kind.TEAM_NEW: _("New bug report"),
        Kind.TEAM_REPLY: _("The reporter replied"),
        Kind.TEAM_REOPENED: _("The reporter says it is not fixed"),
    }
    return f"[{reference}] {subjects[delivery.kind]}"


def admin_url(report: Report) -> str:
    try:
        return conf.base_url() + reverse("admin:bugloop_report_change", args=[report.pk])
    except NoReverseMatch:
        return ""


def build(delivery: EmailDelivery) -> EmailMessage:
    report = delivery.report
    context = {
        "report": report,
        "kind": delivery.kind,
        "message": delivery.message.body if delivery.message else "",
    }
    if delivery.for_team:
        context["admin_url"] = admin_url(report)
        template = "bugloop/email/team.txt"
    else:
        # Never the report's own text: the form must not be a way to send
        # someone else a message.
        context["tracking_url"] = tracking_url(report)
        context["stop_url"] = tracking_url(report, "stop")
        template = "bugloop/email/reporter.txt"
    return EmailMessage(
        subject=_subject(delivery),
        body=render_to_string(template, context).strip() + "\n",
        to=[delivery.recipient],
        headers={"Auto-Submitted": "auto-generated"},
    )


def _claim(pk: int) -> EmailDelivery | None:
    """Take a delivery so that two workers never send it twice."""
    now = timezone.now()
    free = Q(state=State.PENDING) | Q(state=State.SENDING, updated_at__lt=now - STUCK_AFTER)
    taken = (
        EmailDelivery.objects.filter(free, pk=pk)
        .filter(attempts__lt=MAX_ATTEMPTS)
        .update(state=State.SENDING, attempts=F("attempts") + 1, updated_at=now)
    )
    if not taken:
        return None
    return EmailDelivery.objects.select_related("report", "message").get(pk=pk)


def _finish(delivery: EmailDelivery, state: str, error: str = "") -> None:
    delivery.state, delivery.last_error = state, error[:300]
    delivery.save(update_fields=["state", "last_error", "updated_at"])


def _connection():
    """The site's default mailer, with a short timeout."""
    if hasattr(settings, "MAILERS"):  # Django 6.1 and newer
        connection = mail.mailers.default
        if hasattr(connection, "timeout"):
            connection.timeout = TIMEOUT
        return connection
    return mail.get_connection(timeout=TIMEOUT)


def send_now(ids: list[int]) -> int:
    """Send these deliveries and return how many went out. Failures stay queued."""
    sent = 0
    for pk in ids:
        delivery = _claim(pk)
        if delivery is None:
            continue
        if not delivery.for_team and not delivery.report.wants_updates:
            _finish(delivery, State.SKIPPED)
            continue
        try:
            _connection().send_messages([build(delivery)])
        except Exception as error:
            logger.warning("Bugloop could not send email %s", pk, exc_info=True)
            given_up = delivery.attempts >= MAX_ATTEMPTS
            _finish(delivery, State.FAILED if given_up else State.PENDING, repr(error))
            break  # the server is probably down: do not keep the visitor waiting
        _finish(delivery, State.SENT)
        sent += 1
    return sent


def pending_ids() -> list[int]:
    now = timezone.now()
    return list(
        EmailDelivery.objects.filter(attempts__lt=MAX_ATTEMPTS)
        .filter(
            # A minute's grace for the normal dispatch to do its job.
            Q(state=State.PENDING, updated_at__lt=now - timedelta(minutes=1))
            | Q(state=State.SENDING, updated_at__lt=now - STUCK_AFTER)
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
