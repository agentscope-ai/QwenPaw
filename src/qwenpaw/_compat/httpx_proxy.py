# -*- coding: utf-8 -*-
"""Handle HTTPX's wildcard prefix on bracketed IPv6 NO_PROXY literals."""

from __future__ import annotations

from httpx import URL
from httpx._utils import URLPattern


class IPv6ProxyPattern(URLPattern):
    """Match an IPv6 bypass entry as a literal host and optional port."""

    def __init__(self, pattern: str) -> None:
        self._ipv6_bypass = pattern.startswith("all://*[")
        if self._ipv6_bypass:
            # HTTPX treats [::1] and [::1]:port as DNS suffixes.
            pattern = pattern.replace("all://*[", "all://[", 1)
        super().__init__(pattern)

    def matches(self, other: URL) -> bool:
        if self._ipv6_bypass and self.port is not None and other.port is None:
            # HTTPX removes the default port from the destination URL.
            port = {"http": 80, "https": 443}.get(other.scheme)
            return self.host == other.host and self.port == port
        return super().matches(other)
