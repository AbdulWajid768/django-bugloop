import json

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils.functional import empty

from bugloop.models import Report
from bugloop.storage import private_storage

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.fixture(autouse=True)
def clean_state(settings, tmp_path):
    cache.clear()
    settings.BASE_DIR = tmp_path
    private_storage._wrapped = empty
    yield
    private_storage._wrapped = empty


@pytest.fixture
def bugloop(settings):
    """Change single BUGLOOP settings: ``bugloop(ALLOW_GUESTS=False)``."""

    def change(**values):
        settings.BUGLOOP = {**settings.BUGLOOP, **values}

    return change


@pytest.fixture
def visitor():
    """A browser that sees error pages instead of raised exceptions."""
    return Client(raise_request_exception=False, enforce_csrf_checks=True, REMOTE_ADDR="8.8.8.8")


@pytest.fixture
def send(visitor):
    def post(client=None, *, headers=None, context=None, **data):
        data.setdefault("description", "The page is broken")
        if context is not None:
            data["context"] = json.dumps(context)
        return (client or visitor).post(
            "/bugs/api/reports/", data, headers={"Accept": "application/json", **(headers or {})}
        )

    return post


@pytest.fixture
def staff(django_user_model):
    return django_user_model.objects.create_superuser("staff", "staff@example.com", "pw")


@pytest.fixture
def report(db):
    return Report.objects.create(description="The page is broken", email="guest@example.org")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Let browser fixtures show what was on screen when a test failed."""
    report = yield
    if report.when == "call" and item.get_closest_marker("browser"):
        from tests.test_browser import FAILED

        item.stash[FAILED] = report.failed
    return report
