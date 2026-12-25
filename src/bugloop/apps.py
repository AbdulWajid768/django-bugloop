from django.apps import AppConfig
from django.core.signals import got_request_exception
from django.db.models.signals import post_delete
from django.utils.translation import gettext_lazy as _


class BugloopConfig(AppConfig):
    name = "bugloop"
    verbose_name = _("Bug reports")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import checks  # noqa: F401
        from .capture import on_request_exception
        from .services import delete_attachment_file

        got_request_exception.connect(on_request_exception, dispatch_uid="bugloop")
        post_delete.connect(
            delete_attachment_file,
            sender=self.get_model("Attachment"),
            dispatch_uid="bugloop_attachment_file",
        )
