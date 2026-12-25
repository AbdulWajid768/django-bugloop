"""Tracking links: they open one report and need no account."""

from __future__ import annotations

from django.core import signing
from django.urls import reverse

from . import conf
from .models import Report

SALT = "bugloop.tracking"


def make_token(report: Report) -> str:
    # Built from the report, so later emails can repeat it and nothing is stored.
    return signing.Signer(salt=SALT).sign_object([report.pk, report.token_version])


def read_token(token: str) -> Report | None:
    try:
        pk, version = signing.Signer(salt=SALT).unsign_object(token)
    except (signing.BadSignature, ValueError, TypeError):
        return None
    return Report.objects.filter(pk=pk, token_version=version).first()


def tracking_url(report: Report, name: str = "track") -> str:
    return conf.base_url() + reverse(f"bugloop:{name}", args=[make_token(report)])
