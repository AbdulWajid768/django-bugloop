# Settings

Everything goes in one `BUGLOOP` dict.

| Setting | Default | Meaning |
|---|---|---|
| `BASE_URL` | required | Public address of the Django site, used in emails |
| `NOTIFY_EMAILS` | `[]` | Who hears about new reports |
| `ALLOW_GUESTS` | `True` | Accept reports from people who are not signed in |
| `CAPTURE_ERRORS` | `True` | Store server errors. Without this nothing can be linked |
| `SCREENSHOTS` | `True` | Accept images |
| `REFERENCE_PREFIX` | `"BUG"` | The `BUG` in `BUG-142` |
| `RELEASE` | `""` | Your version or commit, stored with reports and errors |
| `AUTHENTICATE` | session | `request -> user or None`, as a function or dotted path |
| `DISPATCH` | send now | Gets a list of `EmailDelivery` ids to send |
| `STORAGE` | `BASE_DIR/bugloop_private` | An alias from `STORAGES`, or a storage object |
| `TRUSTED_PROXY_COUNT` | `0` | How many proxies you run in front of Django |
| `CLIENT_IP` | built in | `request -> address`, replaces the setting above |
| `SCRUBBER` | none | `text -> text`, runs after the built-in cleaning |
| `MAX_FILES`, `MAX_FILE_MB` | `3`, `5` | Images per report, and megabytes per image |
| `RATE_LIMITS` | see below | Missing keys keep their default |
| `RETENTION_DAYS` | see below | Missing keys keep their default |

```python
BUGLOOP = {
    "RATE_LIMITS": {
        "guest": "5/hour",          # per address
        "user": "20/hour",          # per signed-in user
        "guest_shared": "60/hour",  # all guests, when addresses are unknown
        "tracking": "20/hour",      # replies per report
        "received_email": "5/day",  # confirmations per email address
    },
    "RETENTION_DAYS": {
        "unlinked_errors": 14,      # errors nobody reported
        "attachments": 90,          # images, after closing
        "reports": 180,             # reports and their errors, after closing
        "auto_close": 14,           # fixed reports without an answer
        "reopen": 30,               # how long a reporter can reopen
    },
}
```

Periods are `minute`, `hour` and `day`. `None` turns a limit off.

## Email through Celery

Install `django-bugloop[celery]`:

```python
BUGLOOP = {"DISPATCH": "bugloop.contrib.celery.dispatch", ...}

CELERY_BEAT_SCHEDULE = {
    "bugloop-emails": {"task": "bugloop.send_pending", "schedule": 300},
    "bugloop-maintenance": {"task": "bugloop.maintenance", "schedule": 86400},
}
```

Import `bugloop.contrib.celery` where your Celery app is set up, so that the
worker knows the tasks:

```python
app.autodiscover_tasks(["bugloop.contrib"], related_name="celery")
```

By default emails are sent during the visitor's request, with a limit of five
seconds for each connection.

## Your own admin site

Bugloop registers with Django's default admin site. If your project has its own
`AdminSite`, register the models with that one too, in the `admin.py` where you
register your own. In `urls.py` it is too late:

```python
from bugloop.admin import ErrorEventAdmin, ReportAdmin, SavedReplyAdmin
from bugloop.models import ErrorEvent, Report, SavedReply

my_admin_site.register(Report, ReportAdmin)
my_admin_site.register(ErrorEvent, ErrorEventAdmin)
my_admin_site.register(SavedReply, SavedReplyAdmin)
```

## Signals

`bugloop.signals` has `report_created` (`report`), `report_status_changed`
(`report`, `old`, `new`, `actor`) and `reporter_replied` (`report`, `message`).
All are sent after the change is committed.

## Texts

Override the templates in `bugloop/`, such as `bugloop/email/reporter.txt` or
`bugloop/track.html`. All texts go through Django's translations.
