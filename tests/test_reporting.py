import json
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from bugloop import services
from bugloop.models import Attachment, ErrorEvent, Report
from bugloop.storage import private_storage
from bugloop.tokens import tracking_url
from tests.conftest import PNG

pytestmark = pytest.mark.django_db(transaction=True)


def image(name="x.png", data=PNG):
    return SimpleUploadedFile(name, data)


def error(response):
    return response.status_code, response.json()["error"]["code"]


def test_guest_report(send):
    response = send(
        email="guest@example.org",
        expected="It saves",
        page_url="https://example.com/a/?token=abc#x",
        context={
            "browser": {"user_agent": "UA", "evil": "x"},
            "console": [{"level": "error", "text": "password=hunter2", "at": 5, "extra": 1}],
            "requests": [{"method": "GET", "url": "/x?key=hunter2", "status": 500, "at": 5}],
            "unknown": 1,
        },
    )
    assert response.status_code == 201
    report = Report.objects.get()
    body = response.json()
    assert body["reference"] == f"BUG-{report.pk}"
    assert body["tracking_url"].startswith("https://example.com/bugs/t/")
    assert report.page_url == "https://example.com/a/?token="
    assert report.context == {
        "browser": {"user_agent": "UA"},
        "console": [{"level": "error", "text": "password=[removed]", "at": 5}],
        "requests": [{"method": "GET", "url": "/x?key=", "status": 500, "at": 5}],
    }


@pytest.mark.parametrize(
    "context", ["[]", "{", "null", "x" * 70_000, '{"console": 5, "browser": []}', "[" * 60_000]
)
def test_a_bad_context_never_loses_the_report(send, context):
    assert send(context=None, **{"description": "Broken"}).status_code == 201
    assert (
        Client(REMOTE_ADDR="8.8.4.4")
        .post("/bugs/api/reports/", {"description": "Broken", "context": context})
        .status_code
        == 201
    )
    assert Report.objects.first().context == {}


@pytest.mark.parametrize(
    "data",
    [{"description": " "}, {"description": "x" * 5001}, {"email": "nope"}, {"steps": "x" * 5001}],
)
def test_invalid_data(send, data):
    response = send(**data)
    assert error(response) == (400, "invalid")
    assert list(response.json()["error"]["fields"]) == list(data)
    assert not Report.objects.exists()


def test_error_ids_unknown_old_and_malformed(send):
    old = ErrorEvent.objects.create(
        fingerprint="a", exception_type="E", created_at=timezone.now() - timedelta(minutes=61)
    )
    new = ErrorEvent.objects.create(fingerprint="b", exception_type="E")
    ids = f"{old.request_id},nonsense,{'1' * 32},{new.request_id}"
    response = send(error_ids=ids)
    assert response.status_code == 201 and set(response.json()) == {"reference", "tracking_url"}
    assert list(Report.objects.get().errors.all()) == [new]


# Who is reporting


def test_session_user_needs_a_csrf_token(visitor, send, staff):
    visitor.force_login(staff)
    assert error(send()) == (403, "csrf")
    token = visitor.get("/bugs/api/config/").json()["csrf_token"]
    assert send(headers={"X-CSRFToken": token}, email="other@example.org").status_code == 201
    report = Report.objects.get()
    assert (report.reporter, report.email) == (staff, "staff@example.com")


def test_jwt_user(send, staff, bugloop):
    bugloop(AUTHENTICATE="bugloop.contrib.drf.authenticate")
    good = {"Authorization": f"Bearer {AccessToken.for_user(staff)}"}
    assert send(headers=good).status_code == 201
    assert Report.objects.get().reporter == staff
    assert error(send(headers={"Authorization": "Bearer bad"})) == (401, "invalid_credentials")
    assert send().status_code == 201


def test_drf_session_user_needs_a_csrf_token(visitor, send, staff, bugloop):
    bugloop(AUTHENTICATE="bugloop.contrib.drf.authenticate")
    visitor.force_login(staff)
    assert error(send()) == (403, "csrf")


def test_guests_can_be_refused(send, bugloop, visitor):
    bugloop(ALLOW_GUESTS=False)
    assert error(send()) == (403, "guests_not_allowed")
    assert visitor.get("/bugs/api/config/").json()["allowed"] is False


def test_csrf_token_is_for_the_same_origin_only(visitor):
    def has_token(**headers):
        return "csrf_token" in visitor.get("/bugs/api/config/", headers=headers).json()

    assert has_token()
    assert has_token(**{"Sec-Fetch-Site": "same-origin"})
    assert not has_token(**{"Sec-Fetch-Site": "same-site"})
    assert not has_token(**{"Sec-Fetch-Site": "cross-site"})
    assert not has_token(Origin="https://app.example.org")


# Abuse


def test_trap_and_timing(send):
    assert error(send(website="https://spam.example")) == (400, "rejected")
    assert error(send(elapsed_ms="200")) == (400, "rejected")
    assert send(elapsed_ms="9000").status_code == 201


def test_guest_limit(send):
    codes = [send().status_code for _ in range(6)]
    assert codes == [201] * 5 + [429]
    assert int(send()["Retry-After"]) > 0
    assert send(Client(REMOTE_ADDR="8.8.4.4")).status_code == 201


def test_a_configured_proxy_separates_guests(send, bugloop):
    bugloop(TRUSTED_PROXY_COUNT=1)
    proxy = Client(REMOTE_ADDR="127.0.0.1")
    for n in range(5):  # a different forged address each time does not help
        forged = {"X-Forwarded-For": f"9.9.9.{n}, 8.8.8.8"}
        assert send(proxy, headers=forged).status_code == 201
    assert send(proxy, headers={"X-Forwarded-For": "1.1.1.1, 8.8.8.8"}).status_code == 429
    assert send(proxy, headers={"X-Forwarded-For": "8.8.4.4"}).status_code == 201


def test_an_unknown_proxy_does_not_block_everyone(send, caplog):
    proxy = Client(REMOTE_ADDR="127.0.0.1")
    assert [send(proxy).status_code for _ in range(8)] == [201] * 8
    assert "TRUSTED_PROXY_COUNT" in caplog.text


# Images


def test_image_is_private(send, client, staff, django_user_model):
    assert send(files=image("../../evil.html")).status_code == 201
    item = Attachment.objects.get()
    assert item.file.name.endswith(f"{item.pk}.png")
    assert Path(private_storage.path(item.file.name)).read_bytes() == PNG

    url = f"/bugs/attachments/{item.pk}/"
    assert client.get(url).status_code == 404
    client.force_login(django_user_model.objects.create_user("plain", is_staff=True))
    assert client.get(url).status_code == 404
    client.force_login(staff)
    response = client.get(url)
    assert b"".join(response.streaming_content) == PNG
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    "data", [b"<html><script>1</script>", b"<svg xmlns='x'/>", b"GIF89a", b"", b"RIFF0000WAVE"]
)
def test_other_files_are_refused(send, data):
    assert send(files=image("x.png", data or b" ")).status_code == 400
    assert not Report.objects.exists()


def test_image_limits(send, bugloop):
    bugloop(MAX_FILE_MB=1)
    assert error(send(files=image(data=PNG + b"0" * 1024 * 1024))) == (413, "too_large")
    assert error(send(files=[image() for _ in range(4)])) == (400, "invalid")
    bugloop(SCREENSHOTS=False)
    assert error(send(files=image())) == (400, "invalid")


def test_oversized_body_is_refused_unread(visitor):
    response = visitor.generic(
        "POST", "/bugs/api/reports/", b"x", content_type="multipart/form-data; boundary=x",
        CONTENT_LENGTH=str(10**9), headers={"Accept": "application/json"},
    )  # fmt: skip
    assert response.status_code == 413


def test_broken_storage_keeps_the_report(send, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    assert private_storage.location  # sets the lazy object up
    monkeypatch.setattr(private_storage._wrapped, "save", fail)
    assert send(files=image()).status_code == 201
    assert not Attachment.objects.exists()


def test_files_go_with_their_report(send):
    send(files=image())
    path = Path(private_storage.path(Attachment.objects.get().file.name))
    Report.objects.all().delete()
    assert not path.exists()


# The 500 page


def fields(html):
    import re

    return dict(re.findall(r'name="(\w+)" value="([^"]*)"', html))


def test_error_page_form_works_for_signed_in_users(visitor, staff):
    visitor.force_login(staff)
    page = visitor.get("/boom/", headers={"Accept": "text/html"})
    assert page.status_code == 500
    data = fields(page.content.decode())
    assert data["error_ids"] == page["X-Bugloop-ID"]
    response = visitor.post(
        "/bugs/api/reports/", {**data, "description": "I saved"}, headers={"Accept": "text/html"}
    )
    assert response.status_code == 302 and "/bugs/t/" in response["Location"]
    report = Report.objects.get()
    assert report.reporter == staff and report.errors.count() == 1


def test_error_page_form_keeps_the_text_after_a_mistake(visitor):
    response = visitor.post(
        "/bugs/api/reports/",
        {"description": "My <b>words</b>", "email": "nope", "error_ids": "abc"},
        headers={"Accept": "text/html"},
    )
    html = response.content.decode()
    assert response.status_code == 400
    assert "My &lt;b&gt;words&lt;/b&gt;" in html and 'value="abc"' in html


def test_error_page_uses_the_projects_template(visitor, settings, tmp_path):
    (tmp_path / "500.html").write_text("{% load bugloop %}OURS {% bugloop_crash_form %}")
    settings.TEMPLATES = [{**settings.TEMPLATES[0], "DIRS": [tmp_path]}]
    html = visitor.get("/boom/", headers={"Accept": "text/html"}).content.decode()
    assert "OURS" in html and "error_ids" in html


def test_error_page_falls_back(visitor, monkeypatch):
    assert b"error_ids" not in visitor.get("/api/boom/").content
    monkeypatch.setattr("bugloop.views.select_template", lambda names: 1 / 0)
    response = visitor.get("/boom/", headers={"Accept": "text/html"})
    assert response.status_code == 500 and b"Server Error (500)" in response.content


def test_a_broken_error_page_is_recorded_once(visitor, settings, tmp_path):
    (tmp_path / "500.html").write_text("{% url 'missing' %}")
    settings.TEMPLATES = [{**settings.TEMPLATES[0], "DIRS": [tmp_path]}]
    for accept in ("text/html", "*/*"):
        ErrorEvent.objects.all().delete()
        response = visitor.get("/boom/", headers={"Accept": accept})
        assert response.status_code == 500 and b"Server Error (500)" in response.content
        assert ErrorEvent.objects.get().exception_type == "ValueError"


def test_context_is_json_serialisable_garbage(send):
    context = {"requests": [{"url": 5, "status": "x", "at": -1}], "console": [{"text": ["a"]}]}
    assert send(context=context).status_code == 201
    assert json.dumps(Report.objects.get().context)


def test_half_an_emoji_does_not_lose_the_report(send):
    # The widget cuts long console lines, which can split an emoji in two.
    console = [{"level": "error", "text": "boom \ud83d"}]
    assert send(context={"console": console}).status_code == 201
    assert Report.objects.get().context["console"][0]["text"] == "boom "


def test_line_breaks_count_once(send):
    # Browsers count a line break as one character but send two.
    text = ("x" * 48 + "\r\n") * 102
    assert len(text) > 5000 and send(description=text).status_code == 201


def test_ipv4_guests_on_an_ipv6_server_are_told_apart(send):
    for _ in range(5):
        assert send(Client(REMOTE_ADDR="::ffff:8.8.8.8")).status_code == 201
    assert send(Client(REMOTE_ADDR="::ffff:8.8.8.8")).status_code == 429
    assert send(Client(REMOTE_ADDR="::ffff:1.1.1.1")).status_code == 201


def test_guests_get_through_a_login_wall(send, visitor, report, staff, settings):
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE,
        "django.contrib.auth.middleware.LoginRequiredMiddleware",
    ]
    assert send().status_code == 201
    assert visitor.get("/bugs/api/config/").status_code == 200
    link = tracking_url(report).removeprefix("https://example.com")
    assert visitor.get(link).status_code == 200
    assert visitor.get(link + "stop/").status_code == 200
    guest = Client()  # without the CSRF check, which is not the point here
    services.change_status(report, Report.Status.RESOLVED, actor=staff)
    assert guest.post(link + "answer/", {"fixed": "no"}).headers["Location"] == link
    assert guest.post(link + "reply/", {"body": "Hi"}).headers["Location"] == link
