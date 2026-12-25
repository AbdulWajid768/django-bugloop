"""Emails and the tracking page: the way back to the reporter."""

import re
import smtplib
import socket
import time
from datetime import timedelta

import django
import pytest
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from bugloop import services, tokens
from bugloop.models import EmailDelivery, Message, Report

pytestmark = pytest.mark.django_db(transaction=True)
Status = Report.Status


def path(report, name="track"):
    return tokens.tracking_url(report, name).removeprefix("https://example.com")


def post(client, url, **data):
    """Submit the form the way a browser would, with the page's CSRF token."""
    page = client.get(re.sub(r"(reply|answer)/$", "", url))
    token = re.search(r'csrfmiddlewaretoken" value="([^"]+)', page.content.decode()).group(1)
    return client.post(url, {"csrfmiddlewaretoken": token, **data})


def to(address):
    return [m for m in mail.outbox if m.to == [address]]


def test_the_whole_loop_as_a_guest(send, visitor, staff):
    send(email="guest@example.org", description="The basket is empty")
    report = Report.objects.get()
    assert len(to("guest@example.org")) == len(to("team@example.com")) == 1

    services.change_status(report, Status.NEEDS_INFO, actor=staff, message="Which browser?")
    assert "Which browser?" in to("guest@example.org")[-1].body
    link = re.search(r"https://example.com(/bugs/t/\S+)", mail.outbox[-1].body).group(1)
    page = visitor.get(link)
    assert b"Which browser?" in page.content and b"staff" not in page.content

    assert post(visitor, link + "reply/", body="Firefox").status_code == 302
    report.refresh_from_db()
    assert report.status == Status.IN_PROGRESS
    assert "Firefox" in to("team@example.com")[-1].body

    services.change_status(report, Status.RESOLVED, actor=staff)
    assert "Does it work for you now?" in to("guest@example.org")[-1].body
    assert post(visitor, link + "answer/", fixed="no", body="Still empty").status_code == 302
    report.refresh_from_db()
    assert (report.status, report.reopen_count) == (Status.IN_PROGRESS, 1)
    assert "not fixed" in to("team@example.com")[-1].body

    services.change_status(report, Status.RESOLVED, actor=staff)
    assert post(visitor, link + "answer/", fixed="yes").status_code == 302
    report.refresh_from_db()
    assert (report.status, report.resolution) == (Status.CLOSED, "fixed")
    assert b"Reopen this report" in visitor.get(link).content


def test_reporter_emails_never_repeat_the_report(send):
    send(email="victim@example.org", description="BUY PILLS", expected="PILLS", steps="PILLS")
    message = to("victim@example.org")[0]
    assert "PILLS" not in message.subject + message.body
    assert "/stop/" in message.body


def test_receipts_per_address_are_limited(send, bugloop):
    bugloop(RATE_LIMITS={"guest": None})
    for _ in range(7):
        send(email="victim@example.org")
    assert len(to("victim@example.org")) == 5


def test_which_changes_send_what(report, staff):
    services.change_status(report, Status.IN_PROGRESS, actor=staff)
    services.add_note(report, "secret note", actor=staff)
    assert not mail.outbox
    services.reply_to_reporter(report, "Looking into it", actor=staff)
    assert "Looking into it" in mail.outbox[-1].body
    services.change_status(report, Status.CLOSED, resolution="spam")
    assert len(mail.outbox) == 1
    services.set_fields(report, assignee=staff)
    services.change_status(report, Status.IN_PROGRESS)
    services.reporter_reply(report, "Hi")
    assert mail.outbox[-1].to == ["staff@example.com"]
    assert not any("secret note" in m.body for m in mail.outbox)


def test_opening_links_changes_nothing(report, visitor):
    Report.objects.filter(pk=report.pk).update(status=Status.RESOLVED)
    before = Report.objects.values().get()
    for name in ("track", "stop"):
        assert visitor.get(path(report, name)).status_code == 200
    for name in ("reply", "answer"):
        assert visitor.get(path(report, name)).status_code == 405
    assert Report.objects.values().get() == before


def test_page_headers_and_forgery(report, visitor):
    page = visitor.get(path(report))
    assert page["Referrer-Policy"] == "same-origin"
    assert "noindex" in page["X-Robots-Tag"] and "no-store" in page["Cache-Control"]
    assert visitor.post(path(report, "reply"), {"body": "x"}).status_code == 403
    for bad in ("BUG-1", str(report.pk), "WzEsMV0:forged"):
        assert visitor.get(f"/bugs/t/{bad}/").status_code == 404


def test_page_hides_internal_things(report, visitor, staff):
    services.add_note(report, "Internal words", actor=staff)
    Message.objects.create(report=report, kind="public", body="<script>x</script>", author=staff)
    html = visitor.get(path(report)).content.decode()
    assert "Internal words" not in html and "<script>x" not in html
    assert "guest@example.org" not in html and "attachments" not in html


def test_revoked_link(report, visitor, staff):
    old = path(report)
    services.revoke_links(report, actor=staff)
    assert visitor.get(old).status_code == 404
    report.refresh_from_db()
    assert visitor.get(path(report)).status_code == 200


def test_stop_emails(report, visitor, staff):
    assert post(visitor, path(report, "stop")).status_code == 200
    report.refresh_from_db()
    services.reply_to_reporter(report, "Hello", actor=staff)
    assert not mail.outbox


def test_answers_that_no_longer_fit(report, visitor):
    assert post(visitor, path(report, "answer"), fixed="yes").status_code == 409
    assert post(visitor, path(report, "answer"), fixed="maybe").status_code == 400
    assert post(visitor, path(report, "reply"), body=" ").status_code == 400
    Report.objects.filter(pk=report.pk).update(status=Status.NEEDS_INFO)
    assert post(visitor, path(report, "answer"), fixed="no").status_code == 409


def test_replies_are_limited_and_scrubbed(report, visitor, bugloop):
    bugloop(RATE_LIMITS={"tracking": "1/hour"})
    assert post(visitor, path(report, "reply"), body="password=hunter2").status_code == 302
    limited = post(visitor, path(report, "reply"), body="My second message")
    assert limited.status_code == 429 and b"My second message" in limited.content
    assert Message.objects.get().body == "password=[removed]"


# Delivery


class Down:
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def send_messages(self, messages):
        Down.calls += 1
        raise smtplib.SMTPServerDisconnected("down")


def test_failures_are_retried_then_given_up(send, settings):
    working = settings.EMAIL_BACKEND
    settings.EMAIL_BACKEND = "tests.test_loop.Down"
    assert send(email="guest@example.org").status_code == 201
    assert Down.calls == 1  # the visitor does not wait for every address

    def later():
        EmailDelivery.objects.update(updated_at=timezone.now() - timedelta(minutes=11))
        call_command("bugloop_send_pending", verbosity=0)

    later()
    assert set(EmailDelivery.objects.values_list("state", flat=True)) == {"pending"}
    settings.EMAIL_BACKEND = working
    later()
    assert len(mail.outbox) == 2
    later()
    assert len(mail.outbox) == 2

    settings.EMAIL_BACKEND = "tests.test_loop.Down"
    send(Client(REMOTE_ADDR="8.8.4.4"))
    for _ in range(6):
        later()
    last = EmailDelivery.objects.latest("pk")
    assert (last.state, last.attempts) == ("failed", 5)
    assert "down" in last.last_error


def test_a_delivery_is_claimed_once(report):
    from bugloop.emails import _claim

    row = EmailDelivery.objects.create(report=report, kind="received", recipient="a@example.org")
    assert _claim(row.pk) and _claim(row.pk) is None


def test_broken_dispatcher_does_not_fail_the_report(send, bugloop):
    bugloop(DISPATCH=lambda ids: 1 / 0)
    assert send(email="guest@example.org").status_code == 201
    assert EmailDelivery.objects.filter(state="pending").count() == 2


def test_celery(send, bugloop):
    from celery import current_app

    current_app.conf.task_always_eager = True
    bugloop(DISPATCH="bugloop.contrib.celery.dispatch")
    send(email="guest@example.org")
    assert len(mail.outbox) == 2


@pytest.fixture
def silent_server():
    """Accepts connections and then says nothing."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@pytest.mark.parametrize("style", ["settings", "mailers"])
def test_a_silent_mail_server_does_not_hold_up_the_visitor(
    style, send, silent_server, settings, monkeypatch
):
    smtp = "django.core.mail.backends.smtp.EmailBackend"
    if style == "mailers":
        if django.VERSION < (6, 1):
            pytest.skip("MAILERS is new in Django 6.1")
        options = {"host": "127.0.0.1", "port": silent_server}
        settings.MAILERS = {"default": {"BACKEND": smtp, "OPTIONS": options}}
    else:
        settings.EMAIL_BACKEND = smtp
        settings.EMAIL_HOST, settings.EMAIL_PORT = "127.0.0.1", silent_server
    monkeypatch.setattr("bugloop.emails.TIMEOUT", 0.3)
    started = time.monotonic()
    assert send(email="guest@example.org").status_code == 201
    assert 0.3 <= time.monotonic() - started < 2
    assert "timed out" in EmailDelivery.objects.order_by("pk").first().last_error


@pytest.mark.skipif(django.VERSION < (6, 1), reason="MAILERS is new in Django 6.1")
def test_sends_through_the_default_mailer(send, settings, tmp_path):
    backend = "django.core.mail.backends.filebased.EmailBackend"
    options = {"file_path": str(tmp_path)}
    settings.MAILERS = {"default": {"BACKEND": backend, "OPTIONS": options}}
    send(email="guest@example.org")
    assert set(EmailDelivery.objects.values_list("state", flat=True)) == {"sent"}
    assert len(list(tmp_path.iterdir())) == 2
