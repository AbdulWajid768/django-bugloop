from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext

from ..views import TRAP_FIELD

register = template.Library()


def _nonce(context) -> str:
    # Django's own CSP support, then django-csp.
    nonce = context.get("csp_nonce") or context.get("CSP_NONCE")
    return str(nonce or getattr(context.get("request"), "csp_nonce", None) or "")


@register.simple_tag(takes_context=True)
def bugloop_widget(context, button=True):
    """Load the widget. ``{% bugloop_widget button=False %}`` hides its button."""
    nonce = _nonce(context)
    return format_html(
        '<script src="{}" data-bugloop-endpoint="{}" data-bugloop-label="{}"{}{} defer></script>',
        static("bugloop/widget.js"),
        # .../api/config/ without its end is where the URLs are mounted
        reverse("bugloop:config").removesuffix("api/config/"),
        gettext("Report a problem"),
        "" if button else format_html(' data-bugloop-button="{}"', "off"),
        format_html(' nonce="{}"', nonce) if nonce else "",
    )


@register.inclusion_tag("bugloop/crash_form.html", takes_context=True)
def bugloop_crash_form(context):
    """The form for a 500 page. Shows nothing unless Bugloop's handler500 is used."""
    return {
        "error_id": context.get("bugloop_id"),
        "csrf_token_value": context.get("bugloop_csrf_token"),
        "page_url": context.get("bugloop_page_url"),
        "trap_field": TRAP_FIELD,
    }
