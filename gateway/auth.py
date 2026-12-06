"""Pure-ASGI Bearer token authentication middleware for Streamable HTTP."""

from __future__ import annotations

import hmac
import json
from typing import Callable

from starlette.types import ASGIApp, Receive, Scope, Send


class BearerAuthMiddleware:
    """Enforce `Authorization: Bearer <token>` on MCP routes without buffering streams."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        expected_token: str | Callable[[], str],
        exempt_paths: frozenset[str] = frozenset({"/healthz"}),
    ) -> None:
        self.app = app
        self._expected_token = expected_token
        self.exempt_paths = exempt_paths

    def _resolve_token(self) -> str:
        return self._expected_token() if callable(self._expected_token) else self._expected_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        expected = self._resolve_token()
        if not expected:
            # Token intentionally unconfigured (local unauthenticated dev mode)
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        raw_auth = headers.get(b"authorization", b"").decode("latin-1").strip()

        authorized = False
        if raw_auth.lower().startswith("bearer "):
            provided = raw_auth[7:].strip()
            authorized = bool(provided) and hmac.compare_digest(provided, expected)

        if not authorized:
            body = json.dumps({"error": "Unauthorized: valid Bearer token required."}).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)
