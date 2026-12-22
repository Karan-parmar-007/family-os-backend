# app/auth/csrf.py
"""CSRF check for Family OS: the shared SSO middleware, plus personal access tokens.

The shared `karan_sso` middleware guards cookie-authenticated mutations. A
request that carries a `fos_pat_` bearer is authenticated by that token alone
(cookies are ignored, see `app/core/pat_guard.py`), and a browser cannot attach
an Authorization header to a cross-site request, so there is nothing to forge.
Such requests skip the cookie check here, in app code, so the vendored SDK
stays untouched.
"""
from __future__ import annotations

from starlette.types import Receive, Scope, Send

from karan_sso.fastapi import CSRFMiddleware

_PAT_PREFIX = b"bearer fos_pat_"


class FamilyOsCSRFMiddleware(CSRFMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            for name, value in scope.get("headers") or ():
                if name == b"authorization" and value.lower().startswith(_PAT_PREFIX):
                    await self.app(scope, receive, send)
                    return
        await super().__call__(scope, receive, send)
