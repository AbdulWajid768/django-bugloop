import asyncio
import json
import sys
import threading

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.signals import got_request_exception
from django.db import connection, connections
from django.http import StreamingHttpResponse
from django.test import AsyncClient, Client

from bugloop import capture, capture_exception
from bugloop.middleware import BugloopMiddleware
from bugloop.models import ErrorEvent, Report

HEADER = "X-Bugloop-ID"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["/boom/", "/api/boom/", "/api/handled/"])
def test_report_is_linked_to_its_error(visitor, send, path):
    failed = visitor.get(path)
    assert failed.status_code == 500
    assert send(error_ids=failed[HEADER]).status_code == 201

    event = Report.objects.get().errors.get()
    assert str(event.request_id) == failed[HEADER]
    assert event.exception_type == "ValueError"
    assert event.message == "Something broke"
    last = event.frames[0]["frames"][-1]
    assert last["file"].endswith("tests/urls.py") and last["in_app"]
    assert any("raise ValueError" in text for _, text in last["source"])
    # ATOMIC_REQUESTS rolled the view back, but not the event
    assert not Group.objects.filter(name="rolled back").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["/boom/", "/async-boom/", "/api/boom/", "/api/handled/"])
def test_asgi_links_and_closes_its_connection(path):
    opened = []
    real = capture._save

    def spy(values):
        real(values)
        opened.append((threading.current_thread(), connections["default"]))

    capture._save = spy
    try:
        response = asyncio.run(AsyncClient(raise_request_exception=False).get(path))
    finally:
        capture._save = real
    assert response.status_code == 500
    assert ErrorEvent.objects.get().request_id.hex == response[HEADER].replace("-", "")
    thread, used = opened[0]
    # In the other case the connection is the view's, and Django closes it.
    ours = thread is not threading.main_thread() and path != "/api/handled/"
    if ours and connection.vendor != "sqlite":
        assert used.connection is None


@pytest.mark.django_db(transaction=True)
def test_success_adds_no_queries(settings, django_assert_max_num_queries):
    def queries():
        with django_assert_max_num_queries(10) as captured:
            response = Client().get("/ok/")
        return len(captured), HEADER in response

    with_bugloop, linked = queries()
    settings.MIDDLEWARE = settings.MIDDLEWARE[1:]
    without, unlinked = queries()
    assert (linked, unlinked) == (True, False)
    assert with_bugloop == without


@pytest.mark.django_db
def test_incoming_id_is_ignored(client):
    sent = "11111111-1111-4111-8111-111111111111"
    assert client.get("/ok/", headers={HEADER: sent})[HEADER] != sent


@pytest.mark.django_db
def test_header_is_readable_for_allowed_origins_only(client, settings):
    allowed = client.get("/ok/", headers={"Origin": "https://app.example.org"})
    assert allowed["Access-Control-Expose-Headers"] == HEADER
    other = client.get("/ok/", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Expose-Headers" not in other
    settings.CORS_EXPOSE_HEADERS = ["X-Total"]
    both = client.get("/ok/", headers={"Origin": "https://app.example.org"})
    assert both["Access-Control-Expose-Headers"] == f"X-Total, {HEADER}"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("broken", ["_describe", "_save", "fingerprint"])
def test_a_failing_listener_never_changes_the_response(visitor, monkeypatch, broken):
    def fail(*args):
        raise RuntimeError("listener broke")

    monkeypatch.setattr(capture, broken, fail)
    response = visitor.get("/boom/")
    assert response.status_code == 500 and HEADER in response


@pytest.mark.django_db(transaction=True)
def test_unreachable_cache_does_not_stop_capture(visitor, monkeypatch):
    def fail(*args, **kwargs):
        raise ConnectionError

    monkeypatch.setattr(type(cache._connections[cache._alias]), "add", fail)
    assert visitor.get("/boom/").status_code == 500
    assert ErrorEvent.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_user_created_by_the_failed_request(visitor):
    assert visitor.get("/new-user-boom/").status_code == 500
    assert not get_user_model().objects.exists()  # rolled back, unlike the event
    assert ErrorEvent.objects.get().user is None


@pytest.mark.django_db(transaction=True)
def test_user_is_recorded(staff):
    client = Client(raise_request_exception=False)
    client.force_login(staff)
    client.get("/boom/")
    assert ErrorEvent.objects.get().user == staff


@pytest.mark.django_db(transaction=True)
def test_chained_errors(visitor):
    visitor.get("/chained/")
    first, cause = ErrorEvent.objects.get().frames
    assert (first["type"], first["relation"]) == ("RuntimeError", "")
    assert (cause["type"], cause["relation"]) == ("KeyError", "cause")


@pytest.mark.django_db(transaction=True)
def test_no_planted_secret_is_stored(visitor):
    visitor.cookies["sessionid"] = "hunter2-in-cookie"
    visitor.get("/secrets/hunter2-in-path/?q=hunter2-in-get", headers={"X-Key": "hunter2-header"})
    event = ErrorEvent.objects.get()
    stored = json.dumps([event.message, event.frames, event.route, event.method])
    assert "hunter2" not in stored
    assert "abcdef123456" not in stored
    assert event.route == "secrets/<str:token>/"


@pytest.mark.django_db(transaction=True)
def test_storm_keeps_ids_then_drops(visitor, monkeypatch, caplog):
    monkeypatch.setattr(capture, "FULL_EVENTS_PER_HOUR", 2)
    monkeypatch.setattr(capture, "EVENTS_PER_MINUTE", 4)
    for _ in range(8):
        last = visitor.get("/boom/")
    assert last.status_code == 500
    events = list(ErrorEvent.objects.order_by("pk"))
    assert [bool(e.frames) for e in events] == [True, True, False, False]
    assert events[3].traceback() == events[1].frames
    assert sum("ignoring further errors" in r.message for r in caplog.records) == 1


@pytest.mark.django_db(transaction=True)
def test_capture_can_be_turned_off(visitor, bugloop):
    bugloop(CAPTURE_ERRORS=False)
    visitor.get("/boom/")
    visitor.get("/api/handled/")
    assert not ErrorEvent.objects.exists()


@pytest.mark.django_db
def test_capture_without_a_request():
    try:
        raise LookupError("in a script")
    except LookupError as error:
        capture_exception(error)
    assert ErrorEvent.objects.get().exception_type == "LookupError"


def _raise(depth):
    if depth:
        return _raise(depth - 1)
    raise ValueError(depth)


def test_fingerprint_ignores_message_and_recursion_depth():
    prints = []
    for depth in (1, 5):
        try:
            _raise(depth)
        except ValueError as error:
            prints.append(capture.fingerprint(error))
    assert prints[0] == prints[1]


def test_unreadable_message():
    class Odd(Exception):
        def __str__(self):
            raise RuntimeError

    assert "could not be read" in capture._message(Odd())


def test_listener_is_connected():
    assert any(r[0][0] == "bugloop" for r in got_request_exception.receivers)


@pytest.mark.skipif(sys.version_info < (3, 11), reason="needs qualified function names")
@pytest.mark.django_db(transaction=True)
def test_views_with_the_same_method_name_are_told_apart(visitor):
    visitor.get("/api/boom/")
    visitor.get("/api/handled/")
    assert ErrorEvent.objects.values("fingerprint").distinct().count() == 2


@pytest.mark.django_db
def test_errors_caught_while_streaming(rf):
    def answer(request):
        def body():
            try:
                raise ValueError("late")
            except ValueError as error:
                capture_exception(error, request)
            yield b"x"

        return StreamingHttpResponse(body())

    response = BugloopMiddleware(answer)(rf.get("/"))
    assert b"".join(response) == b"x"
    assert str(ErrorEvent.objects.get().request_id) == response["X-Bugloop-ID"]
