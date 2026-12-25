import re

import pytest
from django.contrib.auth.models import Permission
from django.core import mail

from bugloop import services
from bugloop.models import Attachment, ErrorEvent, Report, ReportError, SavedReply

pytestmark = pytest.mark.django_db(transaction=True)
LIST = "/admin/bugloop/report/"


@pytest.fixture
def linked(report, visitor):
    visitor.get("/chained/")
    ReportError.objects.create(report=report, event=ErrorEvent.objects.get())
    return report


@pytest.fixture
def support(django_user_model):
    """Can work on reports, but may not see code."""
    user = django_user_model.objects.create_user("support", "s@example.com", is_staff=True)
    user.user_permissions.set(
        Permission.objects.filter(codename__in=["view_report", "change_report"])
    )
    return user


def url(report):
    return f"{LIST}{report.pk}/change/"


def save(client, report, **data):
    state = f"{report.status}/{report.priority}/{report.assignee_id or ''}"
    base = {"priority": report.priority, "assignee": report.assignee_id or "", "seen_state": state}
    return client.post(url(report), {**base, **data})


def problems(response):
    return response.context["adminform"].form.errors


def test_report_page(admin_client, linked):
    linked.description = "<script>alert(1)</script>"
    linked.context = {
        "browser": {"user_agent": "UA"},
        "requests": [{"method": "GET", "url": "/x", "status": 0, "at": 1}],
        "console": [{"level": "error", "text": "<b>oops</b>", "at": 1}],
    }
    linked.save()
    Attachment.objects.create(report=linked, content_type="image/png", size=1, file="x.png")
    html = admin_client.get(url(linked)).content.decode()
    for text in (
        "RuntimeError",
        "KeyError",
        "Caused directly by",
        "/bugs/attachments/",
        "User agent",
    ):
        assert text in html
    assert "&lt;script&gt;alert(1)" in html and "<script>alert(1)" not in html
    assert "<b>oops" not in html


def test_support_staff_do_not_see_tracebacks(client, support, linked):
    client.force_login(support)
    html = client.get(url(linked)).content.decode()
    assert "RuntimeError" not in html and "Reply to the reporter" in html
    assert client.get("/admin/bugloop/errorevent/").status_code == 403


def test_view_only_staff_cannot_respond(client, support, linked):
    support.user_permissions.set(Permission.objects.filter(codename="view_report"))
    client.force_login(support)
    page = client.get(url(linked))
    assert page.status_code == 200 and b"public_reply" not in page.content
    assert save(client, linked, public_reply="Hi").status_code == 403


def test_from_new_to_closed(admin_client, admin_user, report):
    assert save(admin_client, report, priority="4", assignee=admin_user.pk).status_code == 302
    report.refresh_from_db()
    save(admin_client, report, move_to="in_progress", internal_note="Found it")
    report.refresh_from_db()
    save(admin_client, report, move_to="needs_info", public_reply="Which page?")
    report.refresh_from_db()
    save(admin_client, report, move_to="resolved", public_reply="Fixed in 1.2")
    report.refresh_from_db()
    assert (report.status, report.priority, report.assignee) == ("resolved", 4, admin_user)
    save(admin_client, report, move_to="closed", close_as="duplicate")
    report.refresh_from_db()
    assert (report.status, report.resolution) == ("closed", "duplicate")
    assert [a.new for a in report.activity.filter(field="status")] == [
        "in_progress",
        "needs_info",
        "resolved",
        "closed",
    ]
    assert len(mail.outbox) == 3  # question, fixed, closed: one email per change


def test_mistakes_are_explained(admin_client, report):
    assert "public_reply" in problems(save(admin_client, report, move_to="needs_info"))
    assert "close_as" in problems(save(admin_client, report, move_to="closed"))
    assert "move_to" in problems(save(admin_client, report, close_as="spam"))


@pytest.mark.parametrize("change", ["status", "priority"])
def test_two_people_at_once(admin_client, report, change):
    if change == "status":
        services.change_status(report, "in_progress")
    else:
        services.set_fields(report, priority=4)
    response = save(admin_client, report, move_to="resolved")
    assert "changed while you had it open" in str(problems(response))
    report.refresh_from_db()
    assert report.status == ("in_progress" if change == "status" else "new")


def test_no_account_management_from_a_report(admin_client, report):
    page = admin_client.get(f"/admin/bugloop/report/{report.pk}/change/").content.decode()
    assert "id_assignee" in page and "related-widget-wrapper-link" not in page


def test_plain_reply(admin_client, report):
    save(admin_client, report, public_reply="Looking into it")
    assert "Looking into it" in mail.outbox[0].body
    report.refresh_from_db()
    assert report.status == "new"


def test_saved_replies_reach_the_page(admin_client, report):
    SavedReply.objects.create(title="Cache", body='Please "reload"')
    assert b'data-body="Please &quot;reload&quot;"' in admin_client.get(url(report)).content


def test_list_search_and_filters(admin_client, linked):
    other = Report.objects.create(description="Something else", status="closed")

    def found(query):
        page = admin_client.get(f"{LIST}?{query}")
        assert page.status_code == 200
        return [r.pk for r in page.context["cl"].result_list]

    assert found("") == [linked.pk, other.pk]  # new first, although it is older
    assert found(f"q=bug-{other.pk}") == [other.pk]
    assert found("q=RuntimeError") == [linked.pk]
    assert found("q=guest@example.org") == [linked.pk]
    assert found("has_error=yes") == [linked.pk]
    assert found("has_error=no") == [other.pk]
    assert found("status__exact=closed") == [other.pk]


def test_bulk_actions(admin_client, admin_user, report):
    def run(action):
        admin_client.post(LIST, {"action": action, "_selected_action": [report.pk]})
        report.refresh_from_db()

    for name, value in (("urgent", 4), ("high", 3), ("low", 1), ("normal", 2)):
        run(f"priority_{name}")
        assert report.priority == value
    run("assign_to_me")
    assert report.assignee == admin_user
    run("revoke_links")
    assert report.token_version == 2
    run("close_as_spam")
    assert report.resolution == "spam" and not mail.outbox
    run("close_as_spam")  # already closed: a warning, not a crash


def test_other_pages(admin_client, linked):
    event = ErrorEvent.objects.get()
    assert admin_client.get("/admin/").status_code == 200
    assert admin_client.get("/admin/bugloop/errorevent/").status_code == 200
    page = admin_client.get(f"/admin/bugloop/errorevent/{event.pk}/change/")
    assert "RuntimeError" in page.content.decode()
    assert admin_client.get(f"{LIST}add/").status_code == 403
    assert re.search("saved repl", admin_client.get("/admin/").content.decode(), re.I)


def test_reports_can_be_deleted(admin_client, linked):
    response = admin_client.post(f"{LIST}{linked.pk}/delete/", {"post": "yes"})
    assert response.status_code == 302 and not Report.objects.exists()
