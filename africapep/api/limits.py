"""Shared rate limiter and the client address it keys on.

One ``Limiter`` for the whole application. The API used to create one in
``main`` and another in the screening router; they did not share counters.
"""
import ipaddress

from slowapi import Limiter
from starlette.requests import Request


def _is_proxy_address(host: str) -> bool:
    """True for loopback and private addresses (the reverse proxy's side)."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def client_ip(request: Request) -> str:
    """The address rate limits are counted against.

    In production the API listens on localhost behind nginx, inside Docker,
    so the socket peer is always the Docker gateway. Keying on the peer put
    every caller in one shared bucket: one busy client could exhaust the
    limit for everyone.

    When the peer is a private or loopback address, the request came through
    the proxy, so the right-most ``X-Forwarded-For`` entry is used. nginx
    appends the address it actually saw (``$proxy_add_x_forwarded_for``), so
    the right-most entry cannot be forged by the caller; entries to its left
    can, and are ignored. A direct public peer never has its header trusted.
    """
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded and _is_proxy_address(peer):
        candidate = forwarded.split(",")[-1].strip()
        if candidate:
            return candidate
    return peer or "unknown"


limiter = Limiter(key_func=client_ip)
