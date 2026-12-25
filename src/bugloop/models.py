from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _

from . import conf
from .storage import get_storage


class ErrorEvent(models.Model):
    """One server error. ``frames`` is empty for repeats during an error storm."""

    # Shared by every error of one request, so not unique.
    request_id = models.UUIDField(_("request ID"), default=uuid.uuid4, db_index=True)
    fingerprint = models.CharField(_("fingerprint"), max_length=64, db_index=True)
    exception_type = models.CharField(_("exception"), max_length=200)
    message = models.TextField(_("message"), blank=True)
    frames = models.JSONField(_("traceback"), default=list, blank=True)
    method = models.CharField(_("method"), max_length=10, blank=True)
    route = models.CharField(_("route"), max_length=500, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    release = models.CharField(_("release"), max_length=100, blank=True)
    created_at = models.DateTimeField(_("created"), default=timezone.now, db_index=True)

    class Meta:
        verbose_name = _("server error")
        verbose_name_plural = _("server errors")
        ordering = ["-created_at"]
        permissions = [("view_traceback", _("Can see server errors and tracebacks"))]

    def __str__(self):
        return Truncator(f"{self.exception_type}: {self.message}").chars(100)

    def traceback(self) -> list:
        """The traceback, borrowed from an identical error if this one is light."""
        if self.frames:
            return self.frames
        twin = (
            ErrorEvent.objects.filter(fingerprint=self.fingerprint)
            .exclude(frames=[])
            .order_by("-created_at")
            .first()
        )
        return twin.frames if twin else []


class Report(models.Model):
    class Status(models.TextChoices):
        NEW = "new", _("New")
        IN_PROGRESS = "in_progress", _("In progress")
        NEEDS_INFO = "needs_info", _("Needs information")
        RESOLVED = "resolved", _("Fixed, waiting for confirmation")
        CLOSED = "closed", _("Closed")

    class Resolution(models.TextChoices):
        FIXED = "fixed", _("Fixed")
        DUPLICATE = "duplicate", _("Duplicate")
        WONT_FIX = "wont_fix", _("Won't fix")
        NOT_A_BUG = "not_a_bug", _("Not a bug")
        SPAM = "spam", _("Spam")

    class Priority(models.IntegerChoices):
        LOW = 1, _("Low")
        NORMAL = 2, _("Normal")
        HIGH = 3, _("High")
        URGENT = 4, _("Urgent")

    status = models.CharField(
        _("status"), max_length=20, choices=Status, default=Status.NEW, db_index=True
    )
    resolution = models.CharField(_("resolution"), max_length=20, choices=Resolution, blank=True)
    priority = models.PositiveSmallIntegerField(
        _("priority"), choices=Priority, default=Priority.NORMAL
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("assignee"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("reporter"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="bugloop_reports",
    )
    email = models.EmailField(_("email"), blank=True, db_index=True)
    wants_updates = models.BooleanField(_("wants email updates"), default=True)
    description = models.TextField(_("what went wrong"))
    expected = models.TextField(_("what they expected"), blank=True)
    steps = models.TextField(_("steps"), blank=True)
    page_url = models.CharField(_("page"), max_length=500, blank=True)
    release = models.CharField(_("release"), max_length=100, blank=True, db_index=True)
    context = models.JSONField(_("browser details"), default=dict, blank=True)
    # Part of the tracking link; raising it cancels links already sent.
    token_version = models.PositiveIntegerField(default=1, editable=False)
    reopen_count = models.PositiveIntegerField(_("times reopened"), default=0, editable=False)
    created_at = models.DateTimeField(_("created"), default=timezone.now, db_index=True)
    resolved_at = models.DateTimeField(_("resolved"), null=True, blank=True)
    closed_at = models.DateTimeField(_("closed"), null=True, blank=True, db_index=True)
    errors = models.ManyToManyField(ErrorEvent, through="ReportError", related_name="reports")

    class Meta:
        verbose_name = _("bug report")
        verbose_name_plural = _("bug reports")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.reference}: {self.summary}"

    @property
    def reference(self) -> str:
        """A label for people. It never grants access to anything."""
        return f"{conf.get('REFERENCE_PREFIX')}-{self.pk}"

    @property
    def summary(self) -> str:
        return Truncator(" ".join(self.description.split())).chars(80)


class ReportError(models.Model):
    report = models.ForeignKey(Report, on_delete=models.CASCADE)
    event = models.ForeignKey(ErrorEvent, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["report", "event"], name="bugloop_report_event_once")
        ]

    def __str__(self):
        return f"{self.report_id} - {self.event_id}"


class Message(models.Model):
    class Kind(models.TextChoices):
        PUBLIC = "public", _("Reply to the reporter")
        INTERNAL = "internal", _("Internal note")
        REPORTER = "reporter", _("From the reporter")

    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    kind = models.CharField(max_length=10, choices=Kind)
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return Truncator(self.body).chars(80)


def attachment_path(instance, filename):
    # The uploaded name is never used: it can be misleading or personal.
    extension = Attachment.TYPES[instance.content_type]
    return f"{timezone.now():%Y/%m}/{instance.pk}.{extension}"


class Attachment(models.Model):
    TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(storage=get_storage, upload_to=attachment_path, max_length=200)
    content_type = models.CharField(max_length=20)
    size = models.PositiveIntegerField()

    def __str__(self):
        return str(self.pk)


class Activity(models.Model):
    """One change to a report: who changed what, and when."""

    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="activity")
    # Empty for guests and for automatic changes.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    field = models.CharField(max_length=20)
    old = models.CharField(max_length=200, blank=True)
    new = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name_plural = "activity"
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"{self.field}: {self.old} -> {self.new}"


class SavedReply(models.Model):
    title = models.CharField(_("title"), max_length=100, unique=True)
    body = models.TextField(_("text"))

    class Meta:
        verbose_name = _("saved reply")
        verbose_name_plural = _("saved replies")
        ordering = ["title"]

    def __str__(self):
        return self.title


class EmailDelivery(models.Model):
    """An email to send. Rows are saved with the change that caused them."""

    class Kind(models.TextChoices):
        RECEIVED = "received"
        REPLY = "reply"
        NEEDS_INFO = "needs_info"
        RESOLVED = "resolved"
        CLOSED = "closed"
        TEAM_NEW = "team_new"
        TEAM_REPLY = "team_reply"
        TEAM_REOPENED = "team_reopened"

    class State(models.TextChoices):
        PENDING = "pending"
        SENDING = "sending"
        SENT = "sent"
        SKIPPED = "skipped"
        FAILED = "failed"

    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="emails")
    message = models.ForeignKey(Message, null=True, blank=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=20, choices=Kind)
    recipient = models.EmailField()
    state = models.CharField(max_length=10, choices=State, default=State.PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "email deliveries"

    def __str__(self):
        return f"{self.kind} ({self.state})"

    @property
    def for_team(self) -> bool:
        return self.kind.startswith("team_")
