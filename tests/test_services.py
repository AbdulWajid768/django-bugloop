from datetime import timedelta
from itertools import product

import pytest
from django.utils import timezone

from bugloop import services, signals
from bugloop.models import Message, Report

Status, Resolution = Report.Status, Report.Resolution
pytestmark = pytest.mark.django_db

# The table in the specification, written out by hand rather than imported.
ALLOWED = {
    ("new", "in_progress"): "staff",
    ("new", "needs_info"): "staff",
    ("new", "resolved"): "staff",
    ("new", "closed"): "staff",
    ("in_progress", "needs_info"): "staff",
    ("in_progress", "resolved"): "staff",
    ("in_progress", "closed"): "staff",
    ("needs_info", "in_progress"): "staff reporter",
    ("needs_info", "resolved"): "staff",
    ("needs_info", "closed"): "staff",
    ("resolved", "in_progress"): "staff reporter",
    ("resolved", "closed"): "staff reporter system",
    ("closed", "in_progress"): "staff reporter",
}


@pytest.mark.parametrize(
    ("old", "new", "by"),
    list(product(Status.values, Status.values, ["staff", "reporter", "system"])),
)
def test_every_move(report, old, new, by):
    closed = {"closed_at": timezone.now(), "resolution": "fixed"} if old == "closed" else {}
    Report.objects.filter(pk=report.pk).update(status=old, **closed)
    report.refresh_from_db()
    resolution = "duplicate" if new == "closed" and by == "staff" else ""

    def move():
        return services.change_status(report, new, by=by, resolution=resolution, message="Hello")

    if by not in ALLOWED.get((old, new), "").split():
        with pytest.raises(services.InvalidChange):
            move()
        report.refresh_from_db()
        assert report.status == old and not report.activity.exists()
        return
    changed = move()
    entry = changed.activity.get()
    assert (entry.field, entry.old, entry.new) == ("status", old, new)
    assert (changed.closed_at is not None) == (new == "closed")
    expected = {"resolved": "fixed", "closed": resolution or "fixed"}.get(new, "")
    assert changed.resolution == expected
    assert changed.reopen_count == (old in ("resolved", "closed") and new == "in_progress")


def test_rules_about_reasons(report):
    with pytest.raises(services.InvalidChange, match="message"):
        services.change_status(report, Status.NEEDS_INFO)
    for resolution in ("", "fixed", "nonsense"):
        with pytest.raises(services.InvalidChange, match="reason"):
            services.change_status(report, Status.CLOSED, resolution=resolution)


@pytest.mark.parametrize(
    ("resolution", "days", "allowed"),
    [("fixed", 29, True), ("fixed", 31, False), ("wont_fix", 1, False), ("spam", 1, False)],
)
def test_who_can_reopen_a_closed_report(report, resolution, days, allowed):
    report.status, report.resolution = Status.CLOSED, resolution
    report.closed_at = timezone.now() - timedelta(days=days)
    assert services.can_change(report, Status.IN_PROGRESS, "reporter") is allowed
    assert services.can_change(report, Status.IN_PROGRESS, "staff")


def test_reporter_reply_keeps_other_statuses(report):
    services.reporter_reply(report, "One more thing")
    report.refresh_from_db()
    assert report.status == Status.NEW
    assert report.messages.get().kind == Message.Kind.REPORTER


def test_fields_are_logged_once(report, staff):
    services.set_fields(report, actor=staff, priority=4, assignee=staff)
    services.set_fields(report, actor=staff, priority=4, assignee=staff)
    assert [(a.field, a.old, a.new) for a in report.activity.all()] == [
        ("priority", "normal", "urgent"),
        ("assignee", "", "staff"),
    ]
    with pytest.raises(ValueError):
        services.set_fields(report, status="closed")


def test_signals_after_commit(report, django_capture_on_commit_callbacks):
    seen = []

    def changed(sender, old, new, **kwargs):
        seen.append((old, new))

    def broken(sender, **kwargs):
        raise RuntimeError

    signals.report_status_changed.connect(broken)
    signals.report_status_changed.connect(changed)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            services.change_status(report, Status.IN_PROGRESS)
            assert not seen
    finally:
        signals.report_status_changed.disconnect(broken)
        signals.report_status_changed.disconnect(changed)
    assert seen == [("new", "in_progress")]
