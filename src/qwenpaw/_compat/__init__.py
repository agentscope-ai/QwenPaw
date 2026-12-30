# -*- coding: utf-8 -*-
"""Compatibility for AgentScope message APIs and HTTPX proxy discovery.

- HTTPX IPv6 proxy matching for SDK-created clients.
- ``Msg.to_dict`` / ``Msg.from_dict`` / ``Msg.timestamp`` monkey-patches
  (session files on disk still use the 1.x shape, and a couple of call
  sites — e.g. ``/load_history`` — read them via ``Msg.from_dict``).
- ``message.py``: legacy block coercion driven by ``msg_from_dict`` for
  1.x session restore.  No live code constructs the legacy block names
  directly anymore.
"""
from __future__ import annotations


def _install_msg_dict_shim() -> None:
    try:
        from agentscope.message import Msg
    except Exception:
        return

    if not hasattr(Msg, "to_dict"):

        def _to_dict(self):
            return self.model_dump()

        Msg.to_dict = _to_dict

    if not hasattr(Msg, "from_dict"):

        def _from_dict(cls, data):  # pylint: disable=unused-argument
            from .message import msg_from_dict

            return msg_from_dict(data)

        Msg.from_dict = classmethod(_from_dict)

    # ``Msg.timestamp`` (1.x format ``"YYYY-mm-dd HH:MM:SS.fff"``) was
    # renamed to ``Msg.created_at`` (ISO-8601 ``"YYYY-mm-ddTHH:MM:SS.fff"``)
    # in 2.0.  Keep a read-only alias so legacy call sites (notably the
    # context store which does ``msg.timestamp.split()[0]``) keep working.
    if not hasattr(Msg, "timestamp"):

        def _timestamp(self):
            value = getattr(self, "created_at", None)
            if not value:
                return ""
            return str(value).replace("T", " ")

        Msg.timestamp = property(_timestamp)


_install_msg_dict_shim()


def _install_httpx_proxy_pattern() -> None:
    # Both HTTPX client types construct environment mounts with this class.
    # SDK-owned clients must see the same rules as clients QwenPaw creates.
    try:
        from httpx import _client
        from .httpx_proxy import IPv6ProxyPattern
    except ImportError:
        return
    _client.URLPattern = IPv6ProxyPattern


_install_httpx_proxy_pattern()
