"""Where screenshots are kept. Never inside MEDIA_ROOT, which is usually public."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.files.storage import FileSystemStorage, Storage, storages
from django.utils.functional import LazyObject

from . import conf


def default_location() -> Path:
    return Path(getattr(settings, "BASE_DIR", None) or Path.cwd()) / "bugloop_private"


class PrivateStorage(LazyObject):
    def _setup(self):
        value = conf.get("STORAGE")
        if isinstance(value, Storage):
            self._wrapped = value
        elif value:
            self._wrapped = storages[value]
        else:
            self._wrapped = FileSystemStorage(
                location=default_location(),
                base_url=None,
                file_permissions_mode=0o600,
                directory_permissions_mode=0o700,
            )


private_storage = PrivateStorage()


def get_storage():
    return private_storage
