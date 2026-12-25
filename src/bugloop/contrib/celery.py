"""Send emails from a Celery worker.

BUGLOOP = {"DISPATCH": "bugloop.contrib.celery.dispatch"}
"""

from celery import shared_task
from django.core.management import call_command

from ..emails import send_now


@shared_task(name="bugloop.send_emails", ignore_result=True)
def send_emails(ids):
    send_now(ids)


@shared_task(name="bugloop.send_pending", ignore_result=True)
def send_pending():
    call_command("bugloop_send_pending", verbosity=0)


@shared_task(name="bugloop.maintenance", ignore_result=True)
def maintenance():
    call_command("bugloop_maintenance", verbosity=0)


def dispatch(ids):
    send_emails.delay(ids)
