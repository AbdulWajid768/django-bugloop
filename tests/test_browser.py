"""The widget in real browsers. Run with ``pytest -m browser``.

BUGLOOP_TEST_BROWSERS picks the engines, for example "chromium,firefox".
"""

import io
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bugloop.models import Attachment, Report

playwright = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")  # Playwright runs an event loop

FAILED = pytest.StashKey()
ENGINES = os.environ.get("BUGLOOP_TEST_BROWSERS", "chromium,firefox,webkit").split(",")


@pytest.fixture(scope="session", params=ENGINES)
def browser(request):
    with playwright.sync_playwright() as p:
        browser = getattr(p, request.param).launch()
        yield browser
        browser.close()


@pytest.fixture
def page(browser, request):
    context = browser.new_context(viewport={"width": 1000, "height": 700})
    page = context.new_page()
    page.set_default_timeout(10_000)
    page.problems = []
    page.on("pageerror", lambda error: page.problems.append(str(error)))
    page.on(
        "console",
        lambda m: (
            page.problems.append(m.text)
            if m.type == "error" and "Content Security Policy" in m.text
            else None
        ),
    )
    answers = []
    page.on("response", lambda r: answers.append(f"{r.status} {r.url}"))
    yield page
    if request.node.stash.get(FAILED, False):
        shown = page.evaluate("document.querySelector('bugloop-widget')?.shadowRoot.textContent")
        print("The widget showed:", shown, "\nAnswers:", answers, "\nProblems:", page.problems)
    context.close()
    assert page.problems == []


@pytest.fixture(autouse=True)
def no_waiting(request, monkeypatch):
    """Scripts are faster than people. One test keeps the real minimum."""
    if "keyboard" not in request.node.name:
        monkeypatch.setattr("bugloop.views.MIN_FILL_MS", 0)


@pytest.fixture
def shop(page, live_server):
    page.goto(f"{live_server.url}/page/")
    return page


def open_widget(page):
    page.get_by_role("button", name="Report a problem").click()
    page.get_by_role("heading", name="Report a problem").wait_for()


def submit(page, words="The basket is empty"):
    page.get_by_label("What went wrong?").fill(words)
    page.get_by_role("button", name="Send report").click()
    page.get_by_role("heading", name="Thank you").wait_for()


def stored_image():
    return Image.open(io.BytesIO(Attachment.objects.get().file.read())).convert("RGB")


def test_failed_fetch_and_xhr_are_linked(shop):
    kinds = shop.evaluate(
        """async () => {
          const answer = await fetch('/boom/?secret=1');
          const xhr = new XMLHttpRequest();
          await new Promise((done) => {
            xhr.open('GET', '/api/boom/'); xhr.onloadend = done; xhr.send(); });
          await fetch('/ok/');
          console.error('basket failed', {id: 7});
          return [answer.status, xhr.status];
        }"""
    )
    assert kinds == [500, 500]
    open_widget(shop)
    submit(shop)
    report = Report.objects.get()
    assert sorted(e.route for e in report.errors.all()) == ["api/boom/", "boom/"]
    assert [(r["url"], r["status"]) for r in report.context["requests"]] == [
        ("/boom/", 500),
        ("/api/boom/", 500),
    ]
    assert 'basket failed {"id":7}' in [c["text"] for c in report.context["console"]]
    assert re.match(r"\d+x\d+", report.context["browser"]["viewport"])


def test_the_page_sees_unchanged_failures(shop, live_server):
    result = shop.evaluate(
        """async () => {
          const out = [];
          await fetch('http://127.0.0.1:1/').catch((e) => out.push(e.name));
          const control = new AbortController(); control.abort();
          await fetch('/ok/', {signal: control.signal}).catch((e) => out.push(e.name));
          out.push(await (await fetch(new Request('/ok/'))).text());
          return out;
        }"""
    )
    shop.problems.clear()  # the first address is not allowed by the page's policy
    assert result == ["TypeError", "AbortError", "ok"]


def test_technical_details_can_be_left_out(shop):
    shop.evaluate("fetch('/boom/')")
    open_widget(shop)
    shop.get_by_text("What's included").click()
    shop.get_by_label("Include technical details").uncheck()
    submit(shop)
    report = Report.objects.get()
    assert report.context == {} and not report.errors.exists()


def test_keyboard_only(shop):
    shop.get_by_role("button", name="Report a problem").focus()
    shop.keyboard.press("Enter")
    shop.get_by_role("heading", name="Report a problem").wait_for()
    shop.keyboard.type("Typed without a mouse")
    shop.keyboard.press("Escape")
    assert not shop.get_by_role("dialog").is_visible()
    shop.keyboard.press("Enter")  # focus went back to the button
    box = shop.get_by_label("What went wrong?")
    box.wait_for()
    assert box.input_value() == "Typed without a mouse"  # the draft survived
    shop.wait_for_timeout(1600)
    send = shop.get_by_role("button", name="Send report")
    for _ in range(15):
        if send.evaluate("(e) => e.matches(':focus')"):
            break
        shop.keyboard.press("Tab")
    shop.keyboard.press("Enter")
    shop.get_by_role("heading", name="Thank you").wait_for()
    assert Report.objects.get().description == "Typed without a mouse"


def test_capture_under_a_strict_policy_offers_upload(shop):
    open_widget(shop)
    shop.get_by_role("button", name="Capture this page").click()
    shop.get_by_text("could not be captured").wait_for(timeout=2000)
    assert shop.get_by_role("button", name="Capture this page").is_enabled()
    shop.problems.clear()  # trying it out is what the policy reports


def test_capture_hides_private_things(shop, live_server):
    shop.goto(f"{live_server.url}/page/?capture=1")
    shop.evaluate("scrollTo(0, 10)")
    open_widget(shop)
    shop.get_by_role("button", name="Capture this page").click()
    shop.get_by_role("heading", name="Mark up the image").wait_for()
    shop.get_by_role("button", name="Use this image").click()
    submit(shop)
    shop.problems.clear()  # finding out what the policy allows is reported too
    image = stored_image()
    scale = image.width / 1000

    def color(x, y):
        return image.getpixel((round(x * scale), round(y * scale)))

    assert color(180, 30) == (154, 163, 173), "masked element"
    assert color(180, 90) == (154, 163, 173), "form field"
    assert color(180, 150) == (0, 0, 255), "ordinary element"
    assert color(180, 220) == (0, 255, 255), "fixed element stays in place"


def add_image(page, size=(400, 300)):
    data = io.BytesIO()
    picture = Image.effect_noise(size, 200).convert("RGB")
    exif = Image.Exif()
    exif[0x010E] = "hunter2 was here"
    picture.save(data, "JPEG", exif=exif)
    page.locator("input[type=file]").set_input_files(
        {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": data.getvalue()}
    )
    page.get_by_role("heading", name="Mark up the image").wait_for()


def test_blackout_leaves_only_black(shop):
    open_widget(shop)
    add_image(shop)
    shop.get_by_role("button", name="Black out").click()
    stage = shop.locator("canvas.stage")
    box = stage.bounding_box()
    shop.mouse.move(box["x"] + 101, box["y"] + 101)
    shop.mouse.down()
    shop.mouse.move(box["x"] + 301, box["y"] + 201, steps=4)
    shop.mouse.up()
    shop.get_by_role("button", name="Box").click()
    stage.focus()
    shop.keyboard.press("ArrowLeft")
    shop.keyboard.press("Enter")
    shop.get_by_role("button", name="Undo").click()
    shop.get_by_role("button", name="Use this image").click()
    submit(shop)
    image = stored_image()
    assert image.size == (400, 300)
    inside = image.crop((102, 102, 299, 199))
    assert set(inside.get_flattened_data()) == {(0, 0, 0)}
    assert (0, 0, 0) != image.getpixel((50, 50)) or image.getpixel((51, 50)) != (0, 0, 0)
    raw = Attachment.objects.get().file.read()
    assert b"hunter2" not in raw


def test_not_an_image(shop):
    open_widget(shop)
    shop.locator("input[type=file]").set_input_files(
        {"name": "x.png", "mimeType": "image/png", "buffer": b"<svg/>"}
    )
    shop.get_by_text("not an image we can read").wait_for()


def test_text_survives_an_outage(shop):
    open_widget(shop)
    shop.route("**/bugs/api/reports/", lambda route: route.abort())
    shop.get_by_label("What went wrong?").fill("Precious words")
    shop.get_by_role("button", name="Send report").click()
    shop.get_by_text("Your text is still here").wait_for()
    assert shop.get_by_label("What went wrong?").input_value() == "Precious words"
    shop.unroute("**/bugs/api/reports/")
    shop.get_by_role("button", name="Try again").click()
    shop.get_by_role("heading", name="Thank you").wait_for()
    assert Report.objects.count() == 1


def test_signed_in_user(shop, live_server, client, staff):
    client.force_login(staff)
    shop.context.add_cookies(
        [{"name": "sessionid", "value": client.cookies["sessionid"].value, "url": live_server.url}]
    )
    open_widget(shop)
    assert not shop.get_by_label("Email").is_visible()
    submit(shop)
    assert Report.objects.get().reporter == staff


def test_from_error_page_to_confirmed_fix(page, live_server, staff):
    from bugloop import services

    page.goto(f"{live_server.url}/boom/")
    page.get_by_label("What were you doing").fill("I opened my basket")
    page.get_by_role("button", name="Send report").click()
    page.wait_for_url("**/bugs/t/**")
    report = Report.objects.get()
    assert report.errors.get().route == "boom/"
    services.change_status(report, "resolved", actor=staff)
    page.goto(page.url)
    page.get_by_role("button", name="Yes, it works").click()
    page.get_by_text("Closed").wait_for()
    report.refresh_from_db()
    assert report.status == "closed"


@pytest.fixture
def other_origin(live_server, settings):
    """A separate frontend, like a Next.js app, that knows only the API's address."""
    html = f"""<!doctype html><title>App</title><body>
    <script>window.token = "bad";
    addEventListener("load", () => setTimeout(() => {{
      const s = document.createElement("script");
      s.src = "{live_server.url}/static/bugloop/widget.js";
      s.onload = () => {{
        const options = {{endpoint: "{live_server.url}/bugs", getToken: async () => window.token}};
        Bugloop.init(options); Bugloop.init(options); window.ready = true; }};
      document.head.append(s);
    }}, 50));</script>""".encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    settings.CORS_ALLOWED_ORIGINS = [address]
    settings.BUGLOOP = {**settings.BUGLOOP, "AUTHENTICATE": "bugloop.contrib.drf.authenticate"}
    yield address
    server.shutdown()


def test_separate_frontend(page, live_server, other_origin, staff):
    from rest_framework_simplejwt.tokens import AccessToken

    page.goto(other_origin)
    page.wait_for_function("window.ready")
    assert page.locator("bugloop-widget").count() == 1
    for call in ("fetch(url)", "new Promise((r) => { const x = new XMLHttpRequest();"
                 "x.open('GET', url); x.onloadend = r; x.send(); })"):  # fmt: skip
        page.evaluate(f"async (url) => {{ await {call} }}", f"{live_server.url}/api/boom/")
    open_widget(page)
    page.get_by_label("What went wrong?").fill("Sent from elsewhere")
    page.get_by_role("button", name="Send report").click()
    page.get_by_text("You have been signed out").wait_for()  # the token is not valid
    page.evaluate("(t) => { window.token = t }", str(AccessToken.for_user(staff)))
    page.get_by_role("button", name="Try again").click()
    page.get_by_role("heading", name="Thank you").wait_for()
    report = Report.objects.get()
    assert report.reporter == staff
    assert report.errors.count() == 2


def test_separate_frontend_guest_fallback(page, other_origin):
    page.goto(other_origin)
    page.wait_for_function("window.ready")
    open_widget(page)
    page.get_by_label("What went wrong?").fill("Sent as a guest")
    page.get_by_role("button", name="Send report").click()
    page.get_by_role("button", name="Send as guest").click()
    page.get_by_role("heading", name="Thank you").wait_for()
    assert Report.objects.get().reporter is None


def test_saved_reply_in_the_admin(page, live_server, client, admin_user, report):
    from bugloop.models import SavedReply

    SavedReply.objects.create(title="Ask browser", body="Which browser\ndo you use?")
    client.force_login(admin_user)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    page.goto(f"{live_server.url}/admin/bugloop/report/{report.pk}/change/")
    page.get_by_label("Insert a saved reply").select_option(label="Ask browser")
    assert "Which browser\ndo you use?" in page.get_by_label("Reply to the reporter").input_value()
    page.get_by_role("button", name="Save and continue editing").click()
    page.locator(".messagelist, .success").first.wait_for()
    assert report.messages.get().body == "Which browser\ndo you use?"


NESTED = """() => {
  const place = (element, top) => {
    element.style.cssText = `position:absolute;left:300px;top:${top}px;width:200px;height:60px;` +
      'border:0;margin:0;display:block';
    document.body.append(element);
    return element;
  };
  const inside = (field, mask, plain) =>
    `<style>*{box-sizing:border-box;margin:0;border:0;height:20px;width:200px;display:block}
     style{display:none}</style>
     <input value="hunter2" style="background:${field};color:${field}">
     <p data-bugloop-mask style="background:${mask}"></p><p style="background:${plain}"></p>`;
  place(document.createElement('div'), 20).attachShadow({mode: 'open'}).innerHTML =
    inside('#ff00ff', '#ff8000', '#008080');
  const hidden = document.createElement('div');
  hidden.setAttribute('data-bugloop-mask', '');
  place(hidden, 100).attachShadow({mode: 'open'}).innerHTML =
    '<p style="margin:0;height:60px;background:#ffff00"></p>';
  const frame = document.createElement('iframe');
  const ready = new Promise((done) => { frame.onload = done; });
  frame.srcdoc = `<body style="margin:0">${inside('#800080', '#808000', '#004000')}</body>`;
  place(frame, 180);
  return ready;
}"""


def test_capture_hides_private_things_in_frames_and_shadow_roots(page, live_server):
    page.goto(f"{live_server.url}/plain/")
    page.evaluate(NESTED)
    open_widget(page)
    page.get_by_role("button", name="Capture this page").click()
    page.get_by_role("heading", name="Mark up the image").wait_for()
    page.get_by_role("button", name="Use this image").click()
    submit(page)
    image = stored_image()
    found = {color for count, color in image.getcolors(1 << 24) if count > 100}
    private = {
        "shadow field": (255, 0, 255),
        "shadow mask": (255, 128, 0),
        "masked element with a shadow root": (255, 255, 0),
        "frame field": (128, 0, 128),
        "frame mask": (128, 128, 0),
    }
    assert [name for name, color in private.items() if color in found] == []
    assert (0, 128, 128) in found, "ordinary shadow content is still captured"


def test_paste_an_image(shop):
    data = io.BytesIO()
    Image.new("RGB", (50, 40), (10, 200, 30)).save(data, "PNG")
    open_widget(shop)
    shop.get_by_label("What went wrong?").evaluate(
        """(box, bytes) => {
          const data = new DataTransfer();
          data.items.add(new File([new Uint8Array(bytes)], 'x.png', {type: 'image/png'}));
          const event = new Event('paste', {bubbles: true, composed: true, cancelable: true});
          // Firefox empties the data of a scripted ClipboardEvent.
          Object.defineProperty(event, 'clipboardData', {value: data});
          box.dispatchEvent(event);
        }""",
        list(data.getvalue()),
    )
    shop.get_by_role("heading", name="Mark up the image").wait_for()
    shop.get_by_role("button", name="Use this image").click()
    submit(shop)
    assert stored_image().size == (50, 40)


def test_follows_the_theme_of_the_page(shop):
    host = shop.locator("bugloop-widget")

    def dark():
        shop.wait_for_timeout(50)
        return host.evaluate("(e) => e.hasAttribute('dark')")

    shop.emulate_media(color_scheme="dark")
    assert dark()
    shop.evaluate("document.documentElement.style.colorScheme = 'light'")
    assert not dark()  # a light site on a dark system
    shop.emulate_media(color_scheme="light")
    shop.evaluate("document.documentElement.style.colorScheme = 'dark'")
    assert dark()
    open_widget(shop)
    background = shop.locator("dialog").evaluate("(e) => getComputedStyle(e).backgroundColor")
    assert background == "rgb(26, 31, 37)"


def test_failures_noted_by_the_page_itself(shop, live_server):
    """Requests that failed before the script loaded, and one that both saw."""
    early = shop.request.get(f"{live_server.url}/boom/").headers["x-bugloop-id"]
    shop.evaluate(
        """async (early) => {
          const both = (await fetch('/api/boom/')).headers.get('x-bugloop-id');
          const at = Date.now();
          window.bugloopFailed = [
            {method: 'get', url: location.origin + '/boom/?token=1', status: 500, id: early, at: at - 5000},
            {method: 'get', url: '/boom/?token=1', status: 500, id: early, at},
            {method: 'get', url: '/api/boom/', status: 500, id: both, at},
            {url: 'http://[bad'}, null,
          ];
        }""",
        early,
    )
    open_widget(shop)
    submit(shop)
    report = Report.objects.get()
    urls = [r["url"] for r in report.context["requests"]]
    assert sorted(urls) == ["/api/boom/", "/boom/"]
    assert sorted(e.route for e in report.errors.all()) == ["api/boom/", "boom/"]


def test_capture_hides_masked_canvas_video_and_frame(page, live_server):
    page.goto(f"{live_server.url}/plain/")
    page.evaluate(
        """() => {
          const paint = (canvas) => {
            canvas.width = canvas.height = 60;
            const pen = canvas.getContext('2d');
            pen.fillStyle = '#ff00ff'; pen.fillRect(0, 0, 60, 60);
            return canvas;
          };
          const place = (element, top) => {
            element.setAttribute('data-bugloop-mask', '');
            element.style.cssText =
              `position:absolute;left:300px;top:${top}px;width:60px;height:60px;border:0`;
            document.body.append(element);
          };
          place(paint(document.createElement('canvas')), 20);
          const video = document.createElement('video');
          video.poster = paint(document.createElement('canvas')).toDataURL();
          place(video, 100);
          const frame = document.createElement('iframe');
          const ready = new Promise((done) => { frame.onload = done; });
          frame.srcdoc = '<body style="margin:0"><p style="margin:0;height:60px;background:#ff00ff">';
          place(frame, 180);
          const button = document.createElement('input');
          button.type = 'submit';
          button.value = 'Pay';
          button.style.cssText =
            'position:absolute;left:300px;top:260px;width:60px;height:60px;background:#00ff80;border:0';
          document.body.append(button);
          return ready;
        }"""
    )
    open_widget(page)
    page.get_by_role("button", name="Capture this page").click()
    page.get_by_role("heading", name="Mark up the image").wait_for()
    page.get_by_role("button", name="Use this image").click()
    submit(page)
    found = {color for _, color in stored_image().getcolors(1 << 24)}
    assert (255, 0, 255) not in found
    assert (0, 255, 128) in found, "buttons are not private"


def test_button_returns_after_the_body_is_replaced(page, live_server):
    page.goto(f"{live_server.url}/plain/")
    page.evaluate(
        """() => {  // what Turbo does on navigation
          const old = document.querySelector('script[data-bugloop-endpoint]');
          const script = document.createElement('script');
          for (const { name, value } of old.attributes) script.setAttribute(name, value);
          const body = document.createElement('body');
          body.append(script);
          document.body.replaceWith(body);
        }"""
    )
    open_widget(page)
    submit(page)
