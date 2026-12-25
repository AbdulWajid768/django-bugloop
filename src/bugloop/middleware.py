from __future__ import annotations

import uuid

from asgiref.sync import iscoroutinefunction, markcoroutinefunction, sync_to_async

from .capture import save_pending

HEADER = "X-Bugloop-ID"
_EXPOSE = "Access-Control-Expose-Headers"


class BugloopMiddleware:
    """Give each request an ID that a bug report can point back to.

    Put it first in ``MIDDLEWARE`` so that errors in other middleware count too.
    """

    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        self.is_async = iscoroutinefunction(get_response)
        if self.is_async:
            markcoroutinefunction(self)

    def __call__(self, request):
        if self.is_async:
            return self.__acall__(request)
        self.start(request)
        response = self.get_response(request)
        if request._bugloop_pending:
            save_pending(request)
        return self.finish(request, response)

    async def __acall__(self, request):
        self.start(request)
        response = await self.get_response(request)
        if request._bugloop_pending:
            await sync_to_async(save_pending)(request)
        return self.finish(request, response)

    @staticmethod
    def start(request):
        # Always our own: an ID sent by the caller could point at someone
        # else's error.
        request.bugloop_id = uuid.uuid4()
        request._bugloop_pending = []

    @staticmethod
    def finish(request, response):
        # A streamed body is produced later: errors caught there are saved at once.
        request._bugloop_pending = None
        response[HEADER] = str(request.bugloop_id)
        # Scripts on another origin can only read headers that are listed here.
        # The site has already decided to answer that origin.
        if response.has_header("Access-Control-Allow-Origin"):
            exposed = response.get(_EXPOSE, "")
            if HEADER.lower() not in [name.strip().lower() for name in exposed.split(",")]:
                response[_EXPOSE] = f"{exposed}, {HEADER}" if exposed else HEADER
        return response
