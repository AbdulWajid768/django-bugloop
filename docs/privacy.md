# Privacy and limits

## What is stored

| Data | Contains | Never contains |
|---|---|---|
| Report | What the person wrote, their email, page address, browser details, failed requests, console errors | Query values, fragments |
| Server error | Exception, message, file names, a few source lines, URL pattern, user | Local variables, request body, headers, cookies, real path |
| Image | What the person attached | The original of a blacked-out image; photo location data |

IP addresses are used for rate limits, as a keyed hash in the cache for at most a
day. They are not stored in the database.

Before saving, Bugloop removes passwords, tokens, keys, cookies, credentials in
URLs, query values and long identifiers in paths. **Pattern matching cannot catch
everything.** A name or an unusual secret in an exception message is stored as it
is. Add your own rules with `SCRUBBER`, and give `bugloop.view_traceback` only to
people who may see such data.

Screenshots are private files that only staff with `bugloop.view_report` can
open. Set `"SCREENSHOTS": False` if your pages show sensitive data that you
cannot mark with `data-bugloop-mask`.

## Deleting

`bugloop_maintenance` deletes old data on the schedule in
[Settings](settings.md). To delete everything about one person:

```bash
python manage.py bugloop_erase --email someone@example.com --dry-run
```

Run it again without `--dry-run` to delete.

## What cannot be linked

- Errors outside a request, such as in Celery tasks.
- Errors that your code catches, unless it calls `bugloop.capture_exception`.
- Requests made by your frontend's own server, such as Next.js server rendering.
- Errors when the database itself is down: there is nowhere to store them.
- Errors older than an hour when the report is sent.

During an error storm Bugloop stores 20 full tracebacks per error and hour, and
at most 300 errors a minute in total. Repeats show the traceback of an identical
error.

## Tracking links

A tracking link opens one report without an account, so treat it like a password.
It shows the conversation, never images, internal notes, staff names or
tracebacks. The admin action "Cancel tracking links already sent" makes old links
stop working.
