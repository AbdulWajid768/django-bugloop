/*! django-bugloop widget. No dependencies, no build step. */
(() => {
  "use strict";
  const script = document.currentScript;
  if (window.Bugloop) {
    // Loaded again, by a framework that replaced the body: put the button back.
    if (script?.dataset.bugloopEndpoint) window.Bugloop.init();
    return;
  }

  const HEADER = "x-bugloop-id";
  const MAX_ENTRIES = 20;
  const MAX_IDS = 10;
  const ID_LIFETIME = 60 * 60 * 1000;
  const MAX_SIDE = 2400;

  // Recording. This part runs on every page, so it must never throw and never
  // change what the page's own code sees.

  const failed = [];
  const logged = [];
  const nativeFetch = window.fetch;
  let endpoint = null;

  const quietly = (action) => {
    try {
      action();
    } catch {
      /* the page matters more than the recording */
    }
  };

  const keep = (list, entry) => {
    list.push({ ...entry, at: Date.now() });
    if (list.length > MAX_ENTRIES) list.shift();
  };

  const cut = (text) => String(text).slice(0, 500);

  // Query strings often hold search terms and tokens.
  const bare = (address) => {
    const url = new URL(address, document.baseURI);
    return (url.origin === location.origin ? "" : url.origin) + url.pathname;
  };

  const note = (method, address, status, id) =>
    quietly(() => {
      const url = new URL(address, document.baseURI);
      if (endpoint && url.href.startsWith(endpoint)) return;
      keep(failed, { method: String(method || "GET").toUpperCase(), url: cut(bare(url)), status, id });
    });

  if (nativeFetch) {
    window.fetch = function fetch(input, options) {
      const answer = nativeFetch.apply(this, arguments);
      quietly(() => {
        const isRequest = typeof Request === "function" && input instanceof Request;
        const method = options?.method || (isRequest ? input.method : "GET");
        const address = isRequest ? input.url : input;
        answer.then(
          (response) => {
            if (response.status >= 400) {
              note(method, address, response.status, response.headers.get(HEADER));
            }
          },
          (error) => {
            if (error?.name !== "AbortError") note(method, address, 0, null);
          },
        );
      });
      return answer;
    };
  }

  quietly(() => {
    const { open, send } = XMLHttpRequest.prototype;
    const calls = new WeakMap();
    XMLHttpRequest.prototype.open = function (method, address) {
      quietly(() => calls.set(this, { method, address }));
      return open.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      quietly(() => {
        const call = calls.get(this);
        if (!call || call.watched) return;
        call.watched = true;
        let aborted = false;
        this.addEventListener("abort", () => (aborted = true));
        this.addEventListener("loadend", () => {
          if (aborted || (this.status > 0 && this.status < 400)) return;
          // getResponseHeader() logs an error for headers it may not read.
          const id = /^x-bugloop-id:\s*(\S+)/im.exec(this.getAllResponseHeaders() || "");
          note(call.method, call.address, this.status, id && id[1]);
        });
      });
      return send.apply(this, arguments);
    };
  });

  const describe = (value) => {
    if (typeof value === "string") return value;
    if (value instanceof Error) return `${value.name}: ${value.message}`;
    try {
      return JSON.stringify(value) ?? String(value);
    } catch {
      return String(value);
    }
  };

  quietly(() => {
    const nativeError = console.error;
    console.error = function (...values) {
      quietly(() => keep(logged, { level: "error", text: cut(values.map(describe).join(" ")) }));
      return nativeError.apply(this, values);
    };
  });
  addEventListener("error", (event) =>
    quietly(() => {
      if (event.message) keep(logged, { level: "uncaught", text: cut(event.message) });
    }),
  );
  addEventListener("unhandledrejection", (event) =>
    quietly(() => keep(logged, { level: "rejection", text: cut(describe(event.reason)) })),
  );

  // Interface

  let text = {
    button: "Report a problem",
    title: "Report a problem",
    description: "What went wrong?",
    more: "Add more detail",
    expected: "What did you expect to happen?",
    steps: "What did you do before it happened?",
    email: "Email, if you want updates (optional)",
    website: "Leave this field empty",
    capture: "Capture this page",
    capturing: "Capturing…",
    capture_failed: "This page could not be captured. You can add an image instead.",
    choose: "Add an image",
    paste_hint: "You can also paste an image.",
    included: "What's included",
    included_hint: "This helps us find the cause. Passwords and keys are removed where we recognise them.",
    include: "Include technical details",
    send: "Send report",
    sending: "Sending…",
    retry: "Try again",
    cancel: "Cancel",
    close: "Close",
    done_title: "Thank you, we got it",
    done: "Your reference is",
    track: "Follow this report",
    failed: "The report could not be sent. Your text is still here.",
    required: "Please describe what went wrong.",
    too_large: "This image is too large.",
    too_many: "You cannot add more images.",
    bad_image: "This file is not an image we can read.",
    guest: "You have been signed out. You can still send this as a guest.",
    send_guest: "Send as guest",
    not_allowed: "Please sign in to send a report.",
    edit_title: "Mark up the image",
    box: "Box",
    arrow: "Arrow",
    blackout: "Black out",
    undo: "Undo",
    attach: "Use this image",
    canvas: "Image to mark up. Drag to draw, or use the arrow keys to place a shape.",
    remove: "Remove image",
    image: "Image",
    edit: "Mark up image",
    page: "Page",
    browser: "Browser",
    requests: "Failed requests",
    console: "Errors on the page",
    none: "None",
  };

  const CSS = `
:host { all: initial; --accent: var(--bugloop-accent, #0b57d0); --on-accent: var(--bugloop-on-accent, #fff);
  --back: #fff; --text: #1d2327; --quiet: #59636e; --soft: #f3f5f7; --bad: #b3261e;
  color-scheme: light; }
:host([dark]) { --accent: var(--bugloop-accent, #8ab4f8);
  --on-accent: var(--bugloop-on-accent, #10233f); --back: #1a1f25; --text: #e6e9ec;
  --quiet: #a3adb8; --soft: #262d35; --bad: #ffb4ab;
  color-scheme: dark; }
* { box-sizing: border-box; }
.open, dialog { font: 16px/1.5 var(--bugloop-font, system-ui, sans-serif); }
button, .file { min-height: 44px; padding: 8px 16px; border: 1px solid var(--quiet); border-radius: 6px;
  background: transparent; color: var(--text); font: inherit; cursor: pointer; }
button:disabled { opacity: .6; cursor: default; }
.main, .open, [aria-pressed=true] { border-color: var(--accent); background: var(--accent);
  color: var(--on-accent); font-weight: 600; }
:focus-visible, .file:focus-within { outline: 3px solid var(--accent); outline-offset: 2px; }
.open { position: fixed; inset-block-end: 16px; inset-inline-end: 16px; z-index: var(--bugloop-z-index, 2147483000);
  box-shadow: 0 2px 8px rgb(0 0 0 / .25); }
dialog { width: min(560px, calc(100vw - 24px)); max-height: calc(100dvh - 24px); padding: 20px; overflow: auto;
  border: 1px solid var(--quiet); border-radius: 10px; background: var(--back); color: var(--text); }
dialog.wide { width: min(1100px, calc(100vw - 24px)); }
dialog::backdrop { background: rgb(0 0 0 / .5); }
header, .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
header { justify-content: space-between; margin-bottom: 12px; }
h2 { margin: 0; font-size: 20px; line-height: 1.3; }
p { margin: 8px 0; overflow-wrap: anywhere; }
.field { display: block; margin: 0 0 14px; }
.field span { display: block; margin-bottom: 4px; font-weight: 600; }
textarea, input[type=email] { display: block; width: 100%; padding: 9px; border: 1px solid var(--quiet);
  border-radius: 6px; background: var(--back); color: inherit; font: inherit; }
textarea { resize: vertical; }
details { margin: 0 0 14px; }
summary { padding: 6px 0; cursor: pointer; }
.file { display: inline-flex; align-items: center; position: relative; }
.file input { position: absolute; inset: 0; opacity: 0; cursor: pointer; width: 100%; font-size: 0; }
.quiet { color: var(--quiet); font-size: 14px; }
.bad { color: var(--bad); }
.bad:empty { display: none; }
.trap { display: none; }
.thumb { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
.thumb canvas { max-width: 120px; max-height: 80px; border: 1px solid var(--quiet); }
.facts { padding: 8px 12px; border-radius: 6px; background: var(--soft); font-size: 14px; }
.facts dt { font-weight: 600; }
.facts dd { margin: 0 0 8px; overflow-wrap: anywhere; }
.stage { display: block; max-width: 100%; max-height: 60dvh; margin: 12px auto; border: 1px solid var(--quiet);
  cursor: crosshair; touch-action: none; }
footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; margin-top: 12px; }
a { color: var(--accent); }
`;

  const options = { button: true, getToken: null, nonce: script?.nonce || "" };
  const defaults = {
    signed_in: false,
    allowed: true,
    screenshots: true,
    max_files: 3,
    max_file_mb: 5,
    max_text: 5000,
    capture_url: null,
  };
  let config = defaults;
  let host, root, dialog, openButton;
  let draft = null; // survives closing the dialog
  let opening = false;

  /** Build an element. Text is always text, never markup. */
  const h = (tag, props = {}, ...children) => {
    const element = document.createElement(tag);
    for (const [name, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
      else element.setAttribute(name, value === true ? "" : value);
    }
    element.append(...children.filter((child) => child !== null && child !== undefined));
    return element;
  };

  const button = (label, onclick, props = {}) => h("button", { type: "button", onclick, ...props }, label);

  const attach = () => {
    if (!host) {
      host = document.createElement("bugloop-widget");
      root = host.attachShadow({ mode: "open" });
      try {
        const sheet = new CSSStyleSheet(); // needs no exception in the site's CSP
        sheet.replaceSync(CSS);
        root.adoptedStyleSheets = [sheet];
      } catch {
        root.append(h("style", { nonce: options.nonce || null }, CSS));
      }
      openButton = button(options.label || text.button, open, { class: "open" });
      dialog = h("dialog", { "aria-labelledby": "title" });
      darkSystem.addEventListener("change", applyTheme);
      new MutationObserver(applyTheme).observe(document.documentElement, { attributes: true });
      applyTheme();
      dialog.addEventListener("paste", onPaste);
      root.append(openButton, dialog);
    }
    openButton.hidden = !options.button;
    openButton.style.display = options.button ? "" : "none";
    if (options.label) openButton.textContent = options.label;
    // Some frameworks replace the whole body on navigation.
    if (!host.isConnected) document.body.append(host);
  };

  /** Follow the page's own theme (its CSS color-scheme), or else the system's. */
  const darkSystem = matchMedia("(prefers-color-scheme: dark)");
  const applyTheme = () => {
    const scheme = getComputedStyle(document.documentElement).colorScheme || "";
    const [light, dark] = [/light/.test(scheme), /dark/.test(scheme)];
    host.toggleAttribute("dark", light === dark ? darkSystem.matches : dark);
  };

  const show = (wide, title, onclose, ...content) => {
    dialog.classList.toggle("wide", wide);
    dialog.replaceChildren(
      h("header", {}, h("h2", { id: "title", tabindex: "-1" }, title), button(text.close, onclose)),
      ...content,
    );
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  };

  const close = () => dialog.close();

  // Talking to the server

  const request = async (path, init = {}, guest = false) => {
    const headers = { Accept: "application/json", ...init.headers };
    const token = !guest && options.getToken ? await options.getToken() : null;
    if (token) headers.Authorization = `Bearer ${token}`;
    const control = new AbortController();
    const timer = setTimeout(() => control.abort(), init.timeout);
    try {
      return await nativeFetch.call(window, new URL(path, endpoint), {
        ...init,
        headers,
        credentials: guest ? "omit" : "same-origin",
        signal: control.signal,
      });
    } finally {
      clearTimeout(timer);
    }
  };

  const loadConfig = async () => {
    try {
      const response = await request("api/config/", { timeout: 3000 });
      if (!response.ok) return;
      config = { ...defaults, ...(await response.json()) };
      text = { ...text, ...config.text };
    } catch {
      /* the server may be the very thing that is broken: carry on with defaults */
    }
  };

  /**
   * Everything that failed, oldest first. A page's own API client can note its
   * failures in `window.bugloopFailed`, because requests made before this script
   * arrived went unseen. Those seen by both are counted once.
   */
  const failures = () => {
    const early = [];
    quietly(() => {
      for (const { method, url, status, id, at } of [...(window.bugloopFailed || [])].slice(-MAX_ENTRIES)) {
        const entry = { method: cut(method || "GET").toUpperCase(), url: cut(bare(url)), status: Number(status) || 0,
          id: id || null, at: Number(at) || Date.now() };
        const same = (f) => (f.id || entry.id ? f.id === entry.id
          : f.url === entry.url && f.method === entry.method && Math.abs(f.at - entry.at) < 1000);
        if (![...failed, ...early].some(same)) early.push(entry);
      }
    });
    return [...early, ...failed].sort((a, b) => a.at - b.at).slice(-MAX_ENTRIES);
  };

  const errorIds = () => {
    const recent = failures().filter((f) => f.id && f.status >= 500 && Date.now() - f.at < ID_LIFETIME);
    return [...new Set(recent.map((f) => f.id))].slice(-MAX_IDS);
  };

  const browserFacts = () => ({
    user_agent: navigator.userAgent,
    language: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    viewport: `${innerWidth}x${innerHeight}`,
    screen: `${screen.width}x${screen.height}`,
    pixel_ratio: String(devicePixelRatio),
  });

  const send = async (guest = false) => {
    const post = () => {
      const body = new FormData();
      for (const name of ["description", "expected", "steps", "email", "website"]) {
        body.append(name, draft[name]);
      }
      body.append("elapsed_ms", String(Date.now() - draft.started));
      body.append("page_url", location.origin + location.pathname);
      if (draft.include) {
        body.append(
          "context",
          JSON.stringify({
            browser: browserFacts(),
            console: logged,
            requests: failures().map(({ method, url, status, at }) => ({ method, url, status, at })),
          }),
        );
        body.append("error_ids", errorIds().join(","));
      }
      draft.images.forEach((image, n) => body.append("files", image.blob, `image-${n + 1}`));
      const headers = config.csrf_token && !guest ? { "X-CSRFToken": config.csrf_token } : {};
      return request("api/reports/", { method: "POST", body, headers, timeout: 60000 }, guest);
    };
    let response = await post();
    if (response.status === 401 || response.status === 403) {
      // The token or the CSRF cookie may have been replaced since we opened.
      await loadConfig();
      response = await post();
    }
    const data = await response.json().catch(() => ({}));
    return { ok: response.status === 201, status: response.status, data };
  };

  // The form

  const newDraft = () => ({
    description: "",
    expected: "",
    steps: "",
    email: "",
    website: "",
    include: true,
    images: [],
    started: Date.now(),
  });

  const field = (name, props = {}) => {
    const input = h(props.type ? "input" : "textarea", {
      name,
      maxlength: props.type ? 254 : config.max_text,
      ...props,
      oninput: () => (draft[name] = input.value),
    });
    input.value = draft[name];
    return h("label", { class: "field" }, h("span", {}, text[name]), input);
  };

  const facts = () => {
    const list = (items) => (items.length ? items : [text.none]).map((item) => h("dd", {}, item));
    return h(
      "dl",
      { class: "facts" },
      h("dt", {}, text.page),
      h("dd", {}, location.origin + location.pathname),
      h("dt", {}, text.browser),
      ...list(Object.values(browserFacts())),
      h("dt", {}, text.requests),
      ...list(failures().map((f) => `${f.method} ${f.url} ${f.status || ""}`)),
      h("dt", {}, text.console),
      ...list(logged.map((l) => l.text)),
    );
  };

  const showForm = (problem = "", focus = "textarea") => {
    if (!config.allowed) {
      show(false, text.title, close, h("p", {}, text.not_allowed));
      return;
    }
    const message = h("p", { class: "bad", role: "alert" }, problem);
    const submit = h("button", { type: "submit", class: "main" }, text.send);
    const guestButton = button(text.send_guest, () => deliver(true), { hidden: true });
    guestButton.style.display = "none";

    const deliver = async (guest) => {
      if (submit.disabled) return;
      if (!draft.description.trim()) {
        message.textContent = text.required;
        form.querySelector("textarea").focus();
        return;
      }
      submit.disabled = guestButton.disabled = true;
      submit.textContent = text.sending;
      message.textContent = "";
      let result = null;
      try {
        result = await send(guest);
      } catch {
        /* offline, blocked or timed out */
      }
      submit.disabled = guestButton.disabled = false;
      if (result?.ok) {
        draft = null;
        showDone(result.data);
        return;
      }
      submit.textContent = text.retry;
      if (result?.status === 401) {
        message.textContent = text.guest;
        guestButton.hidden = false;
        guestButton.style.display = "";
      } else {
        message.textContent = result?.data?.error?.message || text.failed;
      }
    };

    const chooser = h("input", {
      type: "file",
      accept: "image/png,image/jpeg,image/webp",
      onchange: () => addFile(chooser.files[0]),
    });
    const include = h("input", {
      type: "checkbox",
      checked: draft.include,
      onchange: () => (draft.include = include.checked),
    });
    const captureButton = button(text.capture, async () => {
      captureButton.disabled = true;
      captureButton.textContent = text.capturing;
      try {
        showEditor(await capture());
      } catch {
        captureButton.textContent = text.capture;
        captureButton.disabled = false;
        message.textContent = text.capture_failed;
      }
    });
    const room = draft.images.length < config.max_files;
    const more = h("details", {}, h("summary", {}, text.more), field("expected", { rows: 2 }), field("steps", { rows: 2 }));
    more.open = Boolean(draft.expected || draft.steps);

    const form = h(
      "form",
      {
        novalidate: true,
        onsubmit: (event) => {
          event.preventDefault();
          deliver(false);
        },
      },
      field("description", { rows: 4, required: true }),
      more,
      config.signed_in ? null : field("email", { type: "email", autocomplete: "email" }),
      h("div", { class: "trap", "aria-hidden": "true" }, field("website", { type: "text", tabindex: "-1", autocomplete: "off" })),
      ...draft.images.map(thumbnail),
      config.screenshots && room
        ? h(
            "div",
            {},
            h("div", { class: "row" }, captureButton, h("label", { class: "file" }, text.choose, chooser)),
            h("p", { class: "quiet" }, text.paste_hint),
          )
        : null,
      h(
        "details",
        {},
        h("summary", {}, text.included),
        h("p", { class: "quiet" }, text.included_hint),
        h("p", {}, h("label", {}, include, " ", text.include)),
        facts(),
      ),
      message,
      h("footer", {}, button(text.cancel, close), guestButton, submit),
    );
    show(false, text.title, close, form);
    form.querySelector(focus)?.focus();
  };

  const showDone = ({ reference, tracking_url: url }) => {
    const link = /^https?:/i.test(url || "") ? h("a", { href: url, target: "_blank", rel: "noopener" }, text.track) : null;
    show(
      false,
      text.done_title,
      close,
      h("p", { role: "status" }, `${text.done} `, h("strong", {}, reference || "")),
      h("p", {}, link || ""),
    );
    dialog.querySelector("h2").focus();
  };

  // Images

  const thumbnail = (image, n) => {
    const preview = h("canvas", { role: "img", "aria-label": `${text.image} ${n + 1}` });
    const scale = Math.min(1, 240 / image.canvas.width, 160 / image.canvas.height);
    preview.width = Math.max(1, image.canvas.width * scale);
    preview.height = Math.max(1, image.canvas.height * scale);
    preview.getContext("2d").drawImage(image.canvas, 0, 0, preview.width, preview.height);
    return h(
      "div",
      { class: "thumb" },
      preview,
      button(text.edit, () => showEditor(image.canvas, n), { "aria-label": `${text.edit} ${n + 1}` }),
      button(
        text.remove,
        () => {
          draft.images.splice(n, 1);
          showForm();
        },
        { "aria-label": `${text.remove} ${n + 1}` },
      ),
    );
  };

  const copy = (source, width, height, side = MAX_SIDE) => {
    const scale = Math.min(1, side / Math.max(width, height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    canvas.getContext("2d").drawImage(source, 0, 0, canvas.width, canvas.height);
    return canvas;
  };

  const addFile = async (file) => {
    if (!file) return;
    if (draft.images.length >= config.max_files) return showForm(text.too_many);
    let bitmap;
    try {
      bitmap = await createImageBitmap(file);
    } catch {
      return showForm(text.bad_image);
    }
    // Redrawing also leaves out location and camera data.
    showEditor(copy(bitmap, bitmap.width, bitmap.height));
  };

  function onPaste(event) {
    const file = [...(event.clipboardData?.files || [])].find((f) => f.type.startsWith("image/"));
    if (!file || !config.screenshots || !draft) return;
    event.preventDefault();
    addFile(file);
  }

  const toBlob = (canvas, type, quality) => new Promise((resolve) => canvas.toBlob(resolve, type, quality));

  /** PNG keeps text sharp; fall back to JPEG, then to fewer pixels. */
  const encode = async (canvas) => {
    const limit = config.max_file_mb * 1024 * 1024;
    let blob = await toBlob(canvas, "image/png");
    for (let side = MAX_SIDE; blob && blob.size > limit && side > 500; side *= 0.7) {
      blob = await toBlob(copy(canvas, canvas.width, canvas.height, side), "image/jpeg", 0.85);
    }
    return blob && blob.size <= limit ? blob : null;
  };

  // Page capture

  const loadCapture = () =>
    window.modernScreenshot
      ? Promise.resolve()
      : new Promise((resolve, reject) => {
          const tag = h("script", { src: new URL(config.capture_url, endpoint).href, onload: resolve, onerror: reject });
          if (options.nonce) tag.nonce = options.nonce;
          document.head.append(tag);
        });

  const FIELDS = new Set(["INPUT", "TEXTAREA", "SELECT"]);
  const BUTTONS = new Set(["submit", "button", "reset"]); // inputs that hold a label, not an answer
  const isField = (element) => FIELDS.has(element.tagName) && !(element.tagName === "INPUT" && BUTTONS.has(element.type));
  const isPrivate = (element) =>
    isField(element) || element.hasAttribute("data-bugloop-mask") || element.isContentEditable || element.hasAttribute("contenteditable");

  /** The capture library copies styles into style attributes, which a CSP may forbid. */
  const stylesAllowed = () => {
    const probe = document.createElement("i");
    probe.setAttribute("style", "color: red");
    return probe.style.color === "red";
  };

  /** It also needs a style element to embed fonts. Without one, skip the fonts. */
  const styleElementsAllowed = () => {
    const probe = h("style");
    document.head.append(probe);
    const allowed = Boolean(probe.sheet);
    probe.remove();
    return allowed;
  };

  const capture = async () => {
    if (!config.capture_url || !stylesAllowed()) throw new Error("Capture is not possible here");
    await loadCapture();
    const [left, top] = [scrollX, scrollY];
    // The library swaps some elements (canvas, video, iframe) for another one
    // without their attributes, so privacy is decided on the original. It asks
    // the filter about an element, then its children, then hands over the clone;
    // children of a private element are all refused, so the next clone is its own.
    let hideNext = false;
    const hidden = new WeakSet();
    const inPrivateFrame = (node) => {
      const frame = node.ownerDocument?.defaultView?.frameElement;
      return Boolean(frame) && (isPrivate(frame) || inPrivateFrame(frame));
    };
    const image = window.modernScreenshot.domToCanvas(document.documentElement, {
      width: innerWidth,
      height: innerHeight,
      scale: Math.min(devicePixelRatio || 1, 2),
      backgroundColor: getComputedStyle(document.body).backgroundColor.replace(/^rgba\(0, 0, 0, 0\)$|^transparent$/, "#fff"),
      style: { transform: `translate(${-left}px, ${-top}px)`, transformOrigin: "0 0" },
      timeout: 8000,
      ...(styleElementsAllowed() ? {} : { font: false }),
      // Leave out the widget, and everything inside a private element.
      filter: (node) => {
        const parent = node.parentElement || node.getRootNode().host;
        if (node === host || (parent && isPrivate(parent)) || inPrivateFrame(node)) return false;
        hideNext = node.nodeType === 1 && isPrivate(node);
        return true;
      },
      onCloneEachNode: (clone) => {
        if (clone.nodeType !== 1 || !clone.style) return;
        // The page is moved up by the scroll distance; fixed things must not be.
        if (clone.style.position === "fixed") clone.style.translate = `${left}px ${top}px`;
        if (hideNext || isPrivate(clone)) hidden.add(clone);
        hideNext = false;
        if (!hidden.has(clone)) return;
        for (const name of ["value", "placeholder", "src", "srcset", "poster"]) clone.removeAttribute(name);
        clone.replaceChildren();
        clone.style.background = "#9aa3ad";
        clone.style.color = "transparent";
      },
    });
    const late = new Promise((_, reject) => setTimeout(() => reject(new Error("Too slow")), 15000));
    const canvas = await Promise.race([image, late]);
    if (!canvas.width || !canvas.height) throw new Error("Nothing was drawn");
    canvas.getContext("2d").getImageData(0, 0, 1, 1); // throws if it cannot be read back
    return copy(canvas, canvas.width, canvas.height);
  };

  // Editor

  const showEditor = (base, index = null) => {
    const shapes = [];
    let tool = "box";
    let current = null;
    const stage = h("canvas", { class: "stage", tabindex: "0", role: "application", "aria-label": text.canvas });
    stage.width = base.width;
    stage.height = base.height;
    const pen = stage.getContext("2d");
    const line = Math.max(3, Math.round(Math.max(base.width, base.height) / 300));

    const stroke = (path) => {
      pen.lineCap = pen.lineJoin = "round";
      for (const [color, width] of [["#fff", line * 2], ["#d00000", line]]) {
        pen.strokeStyle = color;
        pen.lineWidth = width;
        pen.stroke(path);
      }
    };

    const draw = () => {
      pen.drawImage(base, 0, 0);
      for (const shape of current ? [...shapes, current] : shapes) {
        // Whole pixels, so that a black edge never mixes with what is under it.
        const x1 = Math.floor(Math.min(shape.x1, shape.x2));
        const y1 = Math.floor(Math.min(shape.y1, shape.y2));
        const x2 = Math.ceil(Math.max(shape.x1, shape.x2));
        const y2 = Math.ceil(Math.max(shape.y1, shape.y2));
        if (shape.tool === "blackout") {
          pen.fillStyle = "#000";
          pen.fillRect(x1, y1, x2 - x1, y2 - y1);
        } else if (shape.tool === "box") {
          const path = new Path2D();
          path.rect(x1, y1, x2 - x1, y2 - y1);
          stroke(path);
        } else {
          const angle = Math.atan2(shape.y2 - shape.y1, shape.x2 - shape.x1);
          const path = new Path2D();
          path.moveTo(shape.x1, shape.y1);
          path.lineTo(shape.x2, shape.y2);
          for (const turn of [-0.5, 0.5]) {
            path.moveTo(shape.x2, shape.y2);
            path.lineTo(shape.x2 - line * 6 * Math.cos(angle + turn), shape.y2 - line * 6 * Math.sin(angle + turn));
          }
          stroke(path);
        }
      }
    };

    const place = () => {
      const { x1, y1, x2, y2 } = current;
      if (Math.abs(x2 - x1) + Math.abs(y2 - y1) > 4) shapes.push(current);
      current = null;
      undo.disabled = !shapes.length;
      draw();
    };

    const point = (event) => {
      const box = stage.getBoundingClientRect();
      const inside = (value, max) => Math.min(max, Math.max(0, value));
      // The border is part of the box but not of the image.
      return [
        inside(((event.clientX - box.left - stage.clientLeft) / stage.clientWidth) * stage.width, stage.width),
        inside(((event.clientY - box.top - stage.clientTop) / stage.clientHeight) * stage.height, stage.height),
      ];
    };

    stage.addEventListener("pointerdown", (event) => {
      if (event.button) return;
      quietly(() => stage.setPointerCapture(event.pointerId));
      const [x, y] = point(event);
      current = { tool, x1: x, y1: y, x2: x, y2: y };
    });
    stage.addEventListener("pointermove", (event) => {
      if (!current || !event.buttons) return;
      [current.x2, current.y2] = point(event);
      draw();
    });
    stage.addEventListener("pointerup", () => current && place());
    stage.addEventListener("pointercancel", () => {
      current = null;
      draw();
    });
    // Arrows move a shape, Shift+arrows resize it, Enter places it, Escape drops it.
    stage.addEventListener("keydown", (event) => {
      const moves = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
      const move = moves[event.key];
      if (move) {
        event.preventDefault();
        const { width, height } = stage;
        current ??= { tool, x1: width * 0.4, y1: height * 0.4, x2: width * 0.6, y2: height * 0.6 };
        const [dx, dy] = [move[0] * width * 0.02, move[1] * height * 0.02];
        if (!event.shiftKey) {
          current.x1 += dx;
          current.y1 += dy;
        }
        current.x2 += dx;
        current.y2 += dy;
        draw();
      } else if (current && event.key === "Enter") {
        event.preventDefault();
        place();
      } else if (current && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        current = null;
        draw();
      }
    });

    const tools = ["box", "arrow", "blackout"].map((name) =>
      button(
        text[name],
        () => {
          tool = name;
          if (current) current.tool = name;
          tools.forEach((t, n) => t.setAttribute("aria-pressed", String(["box", "arrow", "blackout"][n] === name)));
          draw();
        },
        { "aria-pressed": String(name === tool) },
      ),
    );
    const undo = button(
      text.undo,
      () => {
        shapes.pop();
        undo.disabled = !shapes.length;
        draw();
      },
      { disabled: true },
    );
    const message = h("p", { class: "bad", role: "alert" });
    const use = button(
      text.attach,
      async () => {
        if (current) place(); // a shape still being placed by keyboard counts
        use.disabled = true;
        // Only the marked-up pixels are kept; the original is dropped here.
        const canvas = copy(stage, stage.width, stage.height);
        const blob = await encode(canvas);
        if (!blob) {
          use.disabled = false;
          message.textContent = text.too_large;
          return;
        }
        if (index === null) draft.images.push({ canvas, blob });
        else draft.images[index] = { canvas, blob };
        showForm();
      },
      { class: "main" },
    );
    const back = () => showForm();
    draw();
    show(true, text.edit_title, back, h("div", { class: "row" }, ...tools, undo), stage, message, h("footer", {}, button(text.cancel, back), use));
    tools[0].focus();
  };

  // Public interface

  const open = async () => {
    if (!endpoint || opening) return;
    attach();
    if (dialog.open) return;
    opening = true;
    openButton.setAttribute("aria-busy", "true");
    try {
      await loadConfig();
      if (!options.label) openButton.textContent = text.button;
      draft ??= newDraft();
      showForm();
    } finally {
      opening = false;
      openButton.removeAttribute("aria-busy");
    }
  };

  const init = (given = {}) => {
    Object.assign(options, given);
    if (given.endpoint) endpoint = new URL(given.endpoint.replace(/\/?$/, "/"), document.baseURI).href;
    if (!endpoint) return;
    if (document.body) attach();
    else addEventListener("DOMContentLoaded", attach, { once: true });
  };

  window.Bugloop = { init, open };

  if (script?.dataset.bugloopEndpoint) {
    init({
      endpoint: script.dataset.bugloopEndpoint,
      button: script.dataset.bugloopButton !== "off",
      label: script.dataset.bugloopLabel,
    });
  }
})();
