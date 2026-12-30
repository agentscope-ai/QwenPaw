# -*- coding: utf-8 -*-
"""Proxy routing for fixed Platform and Relay origins."""

from __future__ import annotations

from ipaddress import IPv6Address
from urllib.parse import SplitResult, urlsplit
from urllib.request import getproxies, proxy_bypass

from ..utils.http import is_loopback_host

# Preserve websockets' discovery order before falling back to ALL_PROXY.
_WS_PROXY_PRIORITY: dict[str, tuple[str, ...]] = {
    "wss": ("wss", "socks", "https", "all"),
    "ws": ("ws", "socks", "https", "http", "all"),
}


def _bypasses(origin: SplitResult, rules: str) -> bool:
    host = origin.hostname or ""
    port = origin.port
    if port is None:
        port = 443 if origin.scheme in {"https", "wss"} else 80
    if origin.scheme in _WS_PROXY_PRIORITY and (
        is_loopback_host(host) or proxy_bypass(f"{host}:{port}")
    ):
        return True
    for entry in rules.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if entry == "*":
            return True
        scheme, _, authority = entry.rpartition("://")
        if scheme and scheme not in {origin.scheme, "all"}:
            continue
        # An unbracketed IPv6 literal has no port. A bracketed one may.
        if authority.count(":") > 1 and not authority.startswith("["):
            authority = f"[{authority}]"
        try:
            rule = urlsplit(f"//{authority}")
            if rule.port is not None and rule.port != port:
                continue
            name = rule.hostname or ""
            if ":" in name:
                if ":" in host and IPv6Address(name) == IPv6Address(host):
                    return True
            else:
                wildcard = name.startswith("*")
                suffix = name.removeprefix("*")
                if name == "*" or host == suffix:
                    return True
                if (wildcard or not scheme) and host.endswith(
                    f".{suffix.lstrip('.')}",
                ):
                    return True
        except ValueError:
            continue
    return False


def proxy_for_url(url: str) -> str | None:
    """Resolve a Platform or Relay proxy without changing the environment."""
    origin = urlsplit(url)
    proxies = getproxies()
    if _bypasses(origin, proxies.get("no", "")):
        return None

    schemes = _WS_PROXY_PRIORITY.get(origin.scheme, (origin.scheme, "all"))
    for scheme in schemes:
        proxy = proxies.get(scheme)
        if not proxy:
            continue
        # urllib may report a system SOCKS proxy as an HTTP URL.
        if scheme == "socks":
            proxy = proxy.removeprefix("http://")
        if "://" in proxy:
            return proxy
        protocol = "socks5h" if scheme == "socks" else "http"
        return f"{protocol}://{proxy}"
    return None
