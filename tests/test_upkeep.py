"""Commands, system checks and the template tag."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.checks import run_checks
from django.core.management import CommandError, call_command
from django.template import Context, Template
from django.utils import timezone
from django.utils.functional import empty

from bugloop import checks
from bugloop.models import Attachment, ErrorEvent, Report, ReportError

pytestmark = pytest.mark.django_db


def ago(days):
    return timezone.now() - timedelta(days=days)


def make(**values):
    return Report.objects.create(description="x", **values)


def test_maintenance():
    def event(days, *reports):
        row = ErrorEvent.objects.create(fingerprint="f", exception_type="E", created_at=ago(days))
        for report in reports:
            ReportError.objects.create(report=report, event=row)
        return row

    waiting = make(status="resolved", resolution="fixed", resolved_at=ago(15))
    recent = make(status="resolved", resolution="fixed", resolved_at=ago(13))
    aging = make(status="closed", closed_at=ago(91))
    ancient = make(status="closed", closed_at=ago(181))
    open_old = make(created_at=ago(400))
    for report in (aging, open_old):
        Attachment.objects.create(report=report, content_type="image/png", size=1, file="gone.png")
    shared, only_ancient = event(181, ancient, open_old), event(181, ancient)
    stale, fresh = event(15), event(13)

    call_command("bugloop_maintenance", verbosity=0)

    waiting.refresh_from_db()
    recent.refresh_from_db()
    assert (waiting.status, waiting.resolution, recent.status) == ("closed", "fixed", "resolved")
    assert not Report.objects.filter(pk=ancient.pk).exists()
    assert Report.objects.filter(pk__in=[aging.pk, open_old.pk]).count() == 2
    assert Attachment.objects.get().report == open_old
    assert set(ErrorEvent.objects.all()) == {shared, fresh}
    assert only_ancient.pk and stale.pk


def test_erase(staff):
    make(email="STAFF@example.com")
    make(reporter=staff)
    other = make(email="else@example.org")
    ErrorEvent.objects.create(fingerprint="f", exception_type="E", user=staff)
    out = StringIO()
    call_command("bugloop_erase", email="staff@example.com", dry_run=True, stdout=out)
    assert "2 reports and 1 errors" in out.getvalue() and Report.objects.count() == 3
    call_command("bugloop_erase", email="staff@example.com", stdout=out)
    assert list(Report.objects.all()) == [other] and not ErrorEvent.objects.exists()


def ids():
    return {m.id for m in run_checks(include_deployment_checks=True) if "bugloop" in m.id}


def test_checks_pass_in_a_correct_project(settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache"}}
    assert ids() == set()


def test_checks_find_mistakes(settings, bugloop):
    assert ids() == {"bugloop.W004"}
    settings.MIDDLEWARE = settings.MIDDLEWARE[1:] + settings.MIDDLEWARE[:1]
    assert "bugloop.W001" in ids()
    settings.MIDDLEWARE = settings.MIDDLEWARE[:-1]
    settings.MEDIA_ROOT = settings.BASE_DIR
    bugloop(
        BASE_URL="",
        NOTIFY_EMAILS=[],
        TYPO=1,
        RATE_LIMITS={"guest": "5 per hour", "gest": "5/hour"},
        DISPATCH="nowhere.at.all",
    )
    assert ids() >= {
        f"bugloop.{n}" for n in ("E001", "E003", "E004", "E005", "E007", "W002", "W003")
    }
    checks.private_storage._wrapped = empty
    bugloop(STORAGE="missing-alias", RATE_LIMITS={}, DISPATCH=None)
    assert "bugloop.E006" in {m.id for m in checks.check_storage()}


def test_missing_urls(settings):
    settings.ROOT_URLCONF = "tests.empty_urls"
    assert [m.id for m in checks.check_urls()] == ["bugloop.E002"]


def test_reports_missing_from_the_admin(settings):
    # A project with its own AdminSite: Bugloop registers with the default one.
    settings.ROOT_URLCONF = "tests.no_admin_urls"
    assert [m.id for m in checks.check_urls()] == ["bugloop.W005"]


def render(source, **context):
    return Template("{% load bugloop %}" + source).render(Context(context))


def test_widget_tag():
    html = render("{% bugloop_widget %}")
    assert 'src="/static/bugloop/widget.js"' in html
    assert 'data-bugloop-endpoint="/bugs/"' in html
    assert "nonce" not in html and "button" not in html
    assert 'data-bugloop-button="off"' in render("{% bugloop_widget button=False %}")
    assert 'nonce="abc"' in render("{% bugloop_widget %}", csp_nonce="abc")


def test_crash_form_is_silent_without_an_error():
    assert render("{% bugloop_crash_form %}").strip() == ""


def test_no_missing_migrations():
    call_command("makemigrations", "bugloop", check=True, dry_run=True, verbosity=0)


@pytest.mark.parametrize("email", ["", "  "])
def test_erase_needs_an_address(email):
    make()  # a guest who left no address
    with pytest.raises(CommandError):
        call_command("bugloop_erase", email=email)
    assert Report.objects.count() == 1


def test_a_single_address_must_be_in_a_list(bugloop):
    bugloop(NOTIFY_EMAILS="team@example.com")
    assert "bugloop.E008" in ids()
