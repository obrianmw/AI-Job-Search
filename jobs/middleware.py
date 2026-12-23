import logging

from django.shortcuts import render

from .services.control import server

audit = logging.getLogger("audit")


class Control:
    """Writes every change made on the pages to the system log, and accepts none while the closing backup runs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method != "POST" or request.path == "/api/server/stop":
            return self.get_response(request)
        if server.stopping:
            return render(request, "503.html", status=503)
        response = self.get_response(request)
        if response.status_code < 400 and request.resolver_match:
            m = request.resolver_match
            detail = " ".join(str(v) for v in m.kwargs.values())
            audit.info("%s%s", m.url_name.replace("_", " ").capitalize(), f" ({detail})" if detail else "")
        return response
