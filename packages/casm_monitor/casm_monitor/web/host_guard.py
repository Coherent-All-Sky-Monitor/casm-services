"""Refuse requests addressed to an unknown host or written from another origin.

The web process listens on loopback and is reached through an SSH forward, so
the browser names it ``localhost`` or ``127.0.0.1``. Any other Host header
means a page on another site has pointed its own name at the forward (DNS
rebinding); such a page must neither read nor write. ``web.allowed_hosts`` adds
the names of a deployment reached another way. A write that carries an
``Origin`` header, and every WebSocket, must come from the address the request
was sent to.
"""
from __future__ import annotations

from typing import Any, Iterable

from starlette.datastructures import URL, Headers
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketClose

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def refusal(scope: dict[str, Any], allowed_hosts: frozenset[str]) -> str | None:
    """Why the HTTP or WebSocket request in ``scope`` is refused, or None."""
    url = URL(scope=scope)
    if url.hostname not in LOOPBACK_HOSTS and url.hostname not in allowed_hosts:
        return (f"Host {url.hostname!r} is not served. List it under web.allowed_hosts "
                "in the monitor config (or CASM_MONITOR_WEB_ALLOWED_HOSTS) to allow it.")
    if scope["type"] == "websocket":
        # Browsers apply no same-origin rule to WebSockets: without this check a
        # page on another site could read the status stream through the forward.
        page_scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
        own_origin = f"{page_scheme}://{url.netloc}"
        what = "WebSocket"
    elif scope.get("method", "GET") in READ_METHODS:
        return None
    else:
        own_origin = f"{url.scheme}://{url.netloc}"
        what = "write"
    if any(origin != own_origin for origin in Headers(scope=scope).getlist("origin")):
        return f"Cross-origin {what} refused: the Origin header must be {own_origin}."
    return None


class HostOriginGuard:
    """ASGI middleware: 403 (or a closed WebSocket) for a refused request."""

    def __init__(self, app: Any, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.allowed_hosts = frozenset(allowed_hosts)

    async def __call__(self, scope, receive, send):
        reason = refusal(scope, self.allowed_hosts) if scope["type"] in ("http", "websocket") else None
        if reason is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await WebSocketClose(code=1008, reason=reason)(scope, receive, send)
        return await JSONResponse({"detail": reason}, status_code=403)(scope, receive, send)
