# -*- coding: utf-8 -*-
"""Capacity reclamation for response routes.

Active routes are only released by an explicit finish. A reply that fails
before finishing leaves the route active forever, so a long-lived channel
worker eventually fills the table and rejects every new inbound message. The
aggregate must reclaim the oldest active routes before reporting backpressure.
"""

from __future__ import annotations

from qwenpaw.channel_protocol.response_lifecycle import (
    ResponseRouteAggregate,
    ResponseRouteKind,
)


def _handle(index: int) -> str:
    return f"wechat:reply:{index:064x}"


def test_open_evicts_oldest_active_route_when_table_is_full() -> None:
    aggregate = ResponseRouteAggregate(max_entries=4)
    for index in range(4):
        aggregate.open(_handle(index))

    snapshot, created = aggregate.open(_handle(99))

    assert created is True
    assert snapshot.kind is ResponseRouteKind.ACTIVE
    assert snapshot.response_handle == _handle(99)
    # 最早的 active 路由被回收，容量保持在上限内
    assert len(aggregate._entries) == 4
    assert _handle(0) not in aggregate._entries
    assert _handle(99) in aggregate._entries


def test_open_returns_existing_route_without_evicting() -> None:
    aggregate = ResponseRouteAggregate(max_entries=2)
    aggregate.open(_handle(1))
    aggregate.open(_handle(2))

    snapshot, created = aggregate.open(_handle(1))

    assert created is False
    assert snapshot.response_handle == _handle(1)
    assert len(aggregate._entries) == 2
