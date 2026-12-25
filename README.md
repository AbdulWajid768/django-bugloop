# django-bugloop

Bug reports from inside your Django site that arrive **with the server traceback
attached**, and tell the reporter when the problem is fixed.

1. A visitor hits a problem and sends a short report from the page.
2. Bugloop attaches the matching server error, failed requests and browser details.
3. Your team triages and replies in the Django admin.
4. The reporter gets an email, confirms the fix, or reopens the report. No account needed.

Everything stays in your own database. The only dependency is Django.

> **Status:** alpha. The interface may still change.

## Install

Requires Django 5.2 or newer and Python 3.10 or newer.

```bash
pip install django-bugloop
```

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "bugloop",
]

MIDDLEWARE = [
    "bugloop.middleware.BugloopMiddleware",  # first
    # ...
]

BUGLOOP = {
    "BASE_URL": "https://example.com",       # this site's public address
    "NOTIFY_EMAILS": ["team@example.com"],
}
```

```python
# urls.py
from django.urls import include, path

urlpatterns = [
    # ...
    path("bugs/", include("bugloop.urls")),
]

handler500 = "bugloop.views.server_error"  # optional: a report form on the 500 page
```

```django
{# your base template, before </body> #}
{% load bugloop %}
{% bugloop_widget %}
```

```bash
python manage.py migrate
python manage.py check
```

`check` points out anything that is missing. Bugloop uses the sessions, auth,
messages and static files apps that a new Django project already has.

### Before you go live

- **Behind a proxy** (nginx, a load balancer, most hosting platforms) set
  `"TRUSTED_PROXY_COUNT": 1`, or the number of proxies you run. Otherwise all
  guests share one rate limit.
- **Schedule two commands** with cron or Celery Beat:

  | Command | How often | What it does |
  |---|---|---|
  | `bugloop_send_pending` | every 5 minutes | retries emails that failed |
  | `bugloop_maintenance` | daily | closes unanswered reports, deletes old data |

- **Keep `bugloop_private/` out of version control.** Screenshots are stored there,
  next to `manage.py`, unless you set [`STORAGE`](https://github.com/AbdulWajid768/django-bugloop/blob/main/docs/settings.md).
- **Use a shared cache** such as Redis. With Django's default cache, rate limits
  apply to each process separately.

## Separate frontend (Next.js, React, Vue)

Load the script from your Django site, then start it from your own code:

```js
const script = document.createElement("script");
script.src = "https://api.example.com/static/bugloop/widget.js";
script.onload = () =>
  window.Bugloop.init({
    endpoint: "https://api.example.com/bugs/",
    getToken: async () => null, // return the user's JWT when signed in
  });
document.head.append(script);
```

Allow the frontend's address with
[django-cors-headers](https://pypi.org/project/django-cors-headers/), as you do
for the rest of your API. Bugloop makes its own header readable. To recognise
signed-in users by your REST framework authentication, install
`django-bugloop[drf]` and set:

```python
BUGLOOP = {"AUTHENTICATE": "bugloop.contrib.drf.authenticate", ...}
```

Requests that fail before the script has loaded go unseen, and those are often
the ones that matter: a page that cannot load its data. Have your API client note
its failures too. Bugloop counts each one once:

```js
api.interceptors.response.use(undefined, (error) => {
  if (typeof window !== "undefined" && error.config && !axios.isCancel(error)) {
    window.bugloopFailed = [
      ...(window.bugloopFailed ?? []).slice(-19),
      {
        method: error.config.method,
        url: api.getUri(error.config),
        status: error.response?.status ?? 0,
        id: error.response?.headers["x-bugloop-id"],
        at: Date.now(),
      },
    ];
  }
  return Promise.reject(error);
});
```

## The widget

- `{% bugloop_widget button=False %}` hides the button. Open the form from your
  own menu with `Bugloop.open()`.
- Mark private parts of a page with `data-bugloop-mask`. They are blanked in page
  captures, and so is every form field.
- Match your colours with CSS variables on `:root`: `--bugloop-accent`,
  `--bugloop-on-accent`, `--bugloop-font` and `--bugloop-z-index`.
- It follows your page's theme if you set the CSS `color-scheme` property on the
  `html` element, and the visitor's system setting if you don't.
- It works under a strict Content Security Policy and uses Django's CSP nonce.
  Page capture needs more: `style-src 'unsafe-inline'` and `img-src data:`. Without
  them the visitor can still add an image.

## Errors you catch yourself

Django only reports errors that nobody handled. Record the others yourself,
including in a REST framework exception handler that answers with its own 500:

```python
import bugloop

try:
    charge(order)
except PaymentError as error:
    bugloop.capture_exception(error, request)
```

## Your own 500 page

If you have a `500.html`, put the form in it:

```django
{% load bugloop %}
{% bugloop_crash_form %}
```

With `DEBUG = True` Django shows its own error page instead.

## Who can see what

| Permission | Allows |
|---|---|
| `bugloop.view_report` | reading reports and screenshots |
| `bugloop.change_report` | replying, assigning, changing status |
| `bugloop.view_traceback` | seeing server errors and source code |

Support staff can work without the last one.

## More

- [Settings](https://github.com/AbdulWajid768/django-bugloop/blob/main/docs/settings.md)
- [Privacy and limits](https://github.com/AbdulWajid768/django-bugloop/blob/main/docs/privacy.md): what is stored, for how long, and what is not caught
- [Changelog](https://github.com/AbdulWajid768/django-bugloop/blob/main/CHANGELOG.md)

## Development

```bash
pip install -e ".[test,browser]" ruff
pytest                                    # fast tests
playwright install && pytest -m browser   # real browsers
python example/manage.py migrate && python example/manage.py runserver --insecure
```

MIT licensed. Page capture uses
[modern-screenshot](https://github.com/qq15725/modern-screenshot), also MIT.
