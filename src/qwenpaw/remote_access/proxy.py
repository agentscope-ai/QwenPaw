# -*- coding: utf-8 -*-
"""Proxy routing for fixed Platform and Relay origins."""

from __future__ import annotations

from ipaddress import IPv6Address
from urllib.parse import SplitResult, urlsplit
from urllib.request import getproxies

from ..utils.http import is_loopback_url


def _bypasses(origin: SplitResult, rules: str) -> bool:
    host = origin.hostname or ""
    port = origin.port
    if port is None:
        port = 443 if origin.scheme in {"https", "wss"} else 80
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


def http_proxy(url: str) -> str | None:
    """Select the proxy for this origin, keeping the process env intact."""
    origin = urlsplit(url)
    proxies = getproxies()
    if _bypasses(origin, proxies.get("no", "")):
        return None
    proxy = proxies.get(origin.scheme) or proxies.get("all")
    return f"http://{proxy}" if proxy and "://" not in proxy else proxy


def websocket_proxy(url: str) -> bool | None:
    """Keep local and bypassed targets direct, then use WS proxy discovery."""
    rules = getproxies().get("no", "")
    return (
        None
        if is_loopback_url(url) or _bypasses(urlsplit(url), rules)
        else True
    )
