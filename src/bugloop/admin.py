from __future__ import annotations

from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Case, Exists, OuterRef, Value, When
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from . import services
from .models import ErrorEvent, Report, ReportError, SavedReply
from .validation import MAX_TEXT

Status = Report.Status
Resolution = Report.Resolution


def staff_users():
    users = get_user_model()._default_manager.all()
    for flag in ("is_active", "is_staff"):
        try:
            get_user_model()._meta.get_field(flag)
        except FieldDoesNotExist:
            continue  # a custom user may compute it instead
        users = users.filter(**{flag: True})
    return users


class SavedReplySelect(forms.Select):
    """Carries each reply's text so that admin.js can insert it."""

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        if value:
            option["attrs"]["data-body"] = value.instance.body
        return option


class ReportForm(forms.ModelForm):
    move_to = forms.ChoiceField(label=_("Change status to"), required=False)
    close_as = forms.ChoiceField(
        label=_("Reason for closing"),
        required=False,
        choices=[("", "---------")] + [c for c in Resolution.choices if c[0] != Resolution.FIXED],
        help_text=_("Only when the status changes to closed."),
    )
    saved_reply = forms.ModelChoiceField(
        SavedReply.objects.all(),
        label=_("Insert a saved reply"),
        required=False,
        widget=SavedReplySelect,
    )
    public_reply = forms.CharField(
        label=_("Reply to the reporter"),
        required=False,
        max_length=MAX_TEXT,
        widget=forms.Textarea(attrs={"rows": 5, "class": "vLargeTextField"}),
        help_text=_("The reporter sees this and gets it by email if they left an address."),
    )
    internal_note = forms.CharField(
        label=_("Internal note"),
        required=False,
        max_length=MAX_TEXT,
        widget=forms.Textarea(attrs={"rows": 3, "class": "vLargeTextField"}),
        help_text=_("Only the team sees this."),
    )
    seen_state = forms.CharField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = Report
        fields = ["priority", "assignee"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "move_to" not in self.fields:
            return  # read-only page
        labels = dict(Status.choices)
        moves = [to for to in Status.values if services.can_change(self.instance, to, "staff")]
        self.fields["move_to"].choices = [("", gettext("Keep: %s") % labels[self.instance.status])]
        self.fields["move_to"].choices += [(to, labels[to]) for to in moves]
        self.fields["seen_state"].initial = self._state()
        if "assignee" in self.fields:
            # No links to add, edit or delete user accounts from a bug report.
            for link in ("add", "change", "delete", "view"):
                setattr(self.fields["assignee"].widget, f"can_{link}_related", False)
            current = self.instance.assignee_id
            self.fields["assignee"].queryset = (
                staff_users() | get_user_model()._default_manager.filter(pk=current)
            )

    def _state(self):
        """What the page showed, so that nobody overwrites a colleague unknowingly."""
        saved = Report.objects.get(pk=self.instance.pk)
        return f"{saved.status}/{saved.priority}/{saved.assignee_id or ''}"

    def clean(self):
        data = super().clean()
        if self.data.get(self.add_prefix("seen_state")) not in (None, self._state()):
            raise forms.ValidationError(
                _("This report changed while you had it open. Reload the page and try again.")
            )
        to = data.get("move_to")
        if to == Status.NEEDS_INFO and not (data.get("public_reply") or "").strip():
            self.add_error("public_reply", _("Tell the reporter what you need to know."))
        if to == Status.CLOSED and not data.get("close_as"):
            self.add_error("close_as", _("Choose why the report is closed."))
        if data.get("close_as") and to != Status.CLOSED:
            self.add_error("move_to", _("Choose “Closed” to close the report."))
        return data


class HasErrorFilter(admin.SimpleListFilter):
    title = _("server error")
    parameter_name = "has_error"

    def lookups(self, request, model_admin):
        return [("yes", _("Linked")), ("no", _("Not linked"))]

    def queryset(self, request, queryset):
        if self.value() in ("yes", "no"):
            return queryset.filter(_has_error=self.value() == "yes")
        return queryset


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    form = ReportForm
    list_display = [
        "reference_label",
        "summary_label",
        "status",
        "priority",
        "assignee",
        "reporter_label",
        "has_error",
        "age",
    ]
    list_display_links = ["reference_label", "summary_label"]
    list_filter = [
        "status",
        "priority",
        HasErrorFilter,
        ("assignee", admin.RelatedOnlyFieldListFilter),
        "release",
        "created_at",
    ]
    list_select_related = ["assignee", "reporter"]
    search_fields = ["=id", "description", "email", "page_url", "errors__exception_type"]
    search_help_text = _("Reference, description, email, page or exception")
    ordering = [Case(When(status=Status.NEW, then=Value(0)), default=Value(1)).asc(), "-created_at"]
    actions = [
        "assign_to_me",
        "priority_urgent",
        "priority_high",
        "priority_normal",
        "priority_low",
        "close_as_spam",
        "revoke_links",
    ]
    readonly_fields = [
        "description",
        "expected",
        "steps",
        "page_url",
        "status_label",
        "reporter_label",
        "release",
        "created_at",
        "reopen_count",
        "attachments_panel",
        "errors_panel",
        "context_panel",
        "conversation_panel",
        "history_panel",
    ]

    class Media:
        css = {"all": ["bugloop/admin.css"]}
        js = ["bugloop/admin.js"]

    def get_fieldsets(self, request, obj=None):
        respond = (
            _("Respond"),
            {
                "fields": [
                    "seen_state",
                    ("move_to", "close_as"),
                    "saved_reply",
                    "public_reply",
                    "internal_note",
                ]
            },
        )
        fieldsets = [
            (
                None,
                {
                    "fields": [
                        "status_label",
                        ("priority", "assignee"),
                        "reporter_label",
                        "description",
                        "expected",
                        "steps",
                        "page_url",
                        "attachments_panel",
                    ]
                },
            ),
            (_("Conversation"), {"fields": ["conversation_panel"]}),
            (_("Browser details"), {"fields": ["context_panel"]}),
            (
                _("History"),
                {"fields": ["created_at", "release", "reopen_count", "history_panel"]},
            ),
        ]
        if self.has_change_permission(request, obj):
            fieldsets.insert(2, respond)
        if request.user.has_perm("bugloop.view_traceback"):
            fieldsets.insert(1, (_("Server errors"), {"fields": ["errors_panel"]}))
        return fieldsets

    def has_add_permission(self, request):
        return False  # reports come from the people who found the problem

    def get_queryset(self, request):
        linked = ReportError.objects.filter(report=OuterRef("pk"))
        return super().get_queryset(request).annotate(_has_error=Exists(linked))

    def get_search_results(self, request, queryset, search_term):
        prefix = Report(pk=0).reference.removesuffix("0").lower()
        term = search_term.strip()
        if term.lower().startswith(prefix) and term[len(prefix) :].isdecimal():
            return queryset.filter(pk=int(term[len(prefix) :][:18])), False
        return super().get_search_results(request, queryset, search_term)

    def save_model(self, request, obj, form, change):
        """Send every change through the services instead of saving the row."""
        data, actor = form.cleaned_data, request.user
        fields = {name: data[name] for name in ("priority", "assignee") if name in data}
        services.set_fields(obj, actor=actor, **fields)
        if note := data.get("internal_note"):
            services.add_note(obj, note, actor=actor)
        reply, to = data.get("public_reply") or "", data.get("move_to")
        if to:
            services.change_status(
                obj, to, actor=actor, resolution=data.get("close_as") or "", message=reply
            )
        elif reply.strip():
            services.reply_to_reporter(obj, reply, actor=actor)

    # Columns

    @admin.display(description=_("reference"), ordering="pk")
    def reference_label(self, obj):
        return obj.reference

    @admin.display(description=_("summary"))
    def summary_label(self, obj):
        return obj.summary

    @admin.display(description=_("server error"), boolean=True)
    def has_error(self, obj):
        return obj._has_error

    @admin.display(description=_("age"), ordering="-created_at")
    def age(self, obj):
        if timezone.now() - obj.created_at < timedelta(minutes=1):
            return gettext("just now")
        return timesince(obj.created_at, depth=1)

    @admin.display(description=_("reporter"))
    def reporter_label(self, obj):
        who = str(obj.reporter) if obj.reporter else gettext("Guest")
        return f"{who} ({obj.email})" if obj.email and obj.email != who else who

    # Panels

    @admin.display(description=_("status"))
    def status_label(self, obj):
        label = obj.get_status_display()
        if obj.status == Status.CLOSED and obj.resolution:
            label = f"{label}: {obj.get_resolution_display()}"
        return label

    @admin.display(description=_("images"))
    def attachments_panel(self, obj):
        return render_to_string(
            "bugloop/admin/attachments.html", {"attachments": obj.attachments.all()}
        )

    @admin.display(description=_("linked errors"))
    def errors_panel(self, obj):
        errors = [
            {
                "event": event,
                "traceback": event.traceback(),
                "borrowed": not event.frames,
                "other_user": event.user_id != obj.reporter_id,
            }
            for event in obj.errors.select_related("user")
        ]
        return render_to_string("bugloop/admin/errors.html", {"errors": errors})

    @admin.display(description=_("browser details"))
    def context_panel(self, obj):
        browser = obj.context.get("browser") or {}
        return render_to_string(
            "bugloop/admin/context.html",
            {
                "browser": [(k.replace("_", " ").capitalize(), v) for k, v in browser.items()],
                "requests": obj.context.get("requests"),
                "console": obj.context.get("console"),
            },
        )

    @admin.display(description=_("messages"))
    def conversation_panel(self, obj):
        return render_to_string(
            "bugloop/admin/conversation.html",
            {"messages": obj.messages.select_related("author")},
        )

    @admin.display(description=_("changes"))
    def history_panel(self, obj):
        return render_to_string(
            "bugloop/admin/history.html", {"activity": obj.activity.select_related("actor")}
        )

    # Actions

    def _apply(self, request, queryset, change):
        done = 0
        for report in queryset:
            try:
                change(report)
            except services.InvalidChange as error:
                self.message_user(request, f"{report.reference}: {error}", messages.WARNING)
            else:
                done += 1
        self.message_user(request, gettext("Reports updated: %s") % done)

    @admin.action(description=_("Assign to me"), permissions=["change"])
    def assign_to_me(self, request, queryset):
        actor = request.user
        self._apply(
            request, queryset, lambda r: services.set_fields(r, actor=actor, assignee=actor)
        )

    def _priority(self, request, queryset, value):
        self._apply(
            request,
            queryset,
            lambda r: services.set_fields(r, actor=request.user, priority=value),
        )

    @admin.action(description=_("Set priority: urgent"), permissions=["change"])
    def priority_urgent(self, request, queryset):
        self._priority(request, queryset, Report.Priority.URGENT)

    @admin.action(description=_("Set priority: high"), permissions=["change"])
    def priority_high(self, request, queryset):
        self._priority(request, queryset, Report.Priority.HIGH)

    @admin.action(description=_("Set priority: normal"), permissions=["change"])
    def priority_normal(self, request, queryset):
        self._priority(request, queryset, Report.Priority.NORMAL)

    @admin.action(description=_("Set priority: low"), permissions=["change"])
    def priority_low(self, request, queryset):
        self._priority(request, queryset, Report.Priority.LOW)

    @admin.action(description=_("Close as spam"), permissions=["change"])
    def close_as_spam(self, request, queryset):
        self._apply(
            request,
            queryset,
            lambda r: services.change_status(
                r, Status.CLOSED, actor=request.user, resolution=Resolution.SPAM
            ),
        )

    @admin.action(description=_("Cancel tracking links already sent"), permissions=["change"])
    def revoke_links(self, request, queryset):
        self._apply(request, queryset, lambda r: services.revoke_links(r, actor=request.user))


@admin.register(ErrorEvent)
class ErrorEventAdmin(admin.ModelAdmin):
    """Errors nobody reported yet are worth a look too."""

    list_display = ["exception_type", "message", "route", "release", "created_at"]
    list_filter = ["created_at", "release"]
    search_fields = ["exception_type", "message", "route"]
    fields = ["created_at", "release", "traceback_panel"]
    readonly_fields = fields

    class Media:
        css = {"all": ["bugloop/admin.css"]}

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("bugloop.view_traceback")

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    @admin.display(description=_("traceback"))
    def traceback_panel(self, obj):
        error = {"event": obj, "traceback": obj.traceback(), "borrowed": not obj.frames}
        return render_to_string("bugloop/admin/errors.html", {"errors": [error]})


@admin.register(SavedReply)
class SavedReplyAdmin(admin.ModelAdmin):
    search_fields = ["title", "body"]
