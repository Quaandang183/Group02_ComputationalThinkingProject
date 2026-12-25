"""One TLS context shared by outgoing HTTP clients."""
from __future__ import annotations

import ssl
from functools import lru_cache

import httpx


@lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    """Load the CA bundle once, with httpx's normal certificate verification.

    A new ``httpx.AsyncClient`` otherwise reloads it every time. That can block the event loop for about
    two seconds per call on some Windows machines and use up the time allowed for checking routes.
    """
    return httpx.create_ssl_context()
