# -*- coding: utf-8 -*-
"""Immutable agent revisions with shared fields and replayable deltas."""

import json
from copy import deepcopy

from .revision_objects import _canonical, _read_object, _write_object

CODEC = "agent-delta-v1"
_MEMORY = ("state", "middle_context", "qwenpaw_auto_memory_turn_state")
_PATHS = {
    "scroll": ("scroll",),
    "seen": (*_MEMORY, "seen"),
    "turn_marker": (*_MEMORY, "search", "turn_marker"),
    "reply_id": ("state", "reply_context", "reply_id"),
}


def _partition(agent):
    shared = deepcopy(agent)
    fields = {}
    for name, path in _PATHS.items():
        node = shared
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        fields[name] = (
            {"value": node.pop(path[-1])}
            if isinstance(node, dict) and path[-1] in node
            else {}
        )
    return shared, fields


def _string_set(value):
    return (
        isinstance(value, list)
        and all(isinstance(item, str) for item in value)
        and value == sorted(set(value))
    )


def _diff(before, after, path=()):
    if _canonical(before) == _canonical(after):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        result = [
            ["delete", [*path, key]] for key in sorted(before.keys() - after)
        ]
        for key in sorted(after):
            if key not in before:
                result.append(["set", [*path, key], after[key]])
            else:
                result.extend(_diff(before[key], after[key], (*path, key)))
        return result
    if _string_set(before) and _string_set(after):
        return [
            [
                "members",
                list(path),
                sorted(set(after) - set(before)),
                sorted(set(before) - set(after)),
            ],
        ]
    return [["set", list(path), after]]


def _apply(value, operations):
    for operation in operations:
        kind, path, *args = operation
        if not path:
            if kind != "set" or len(args) != 1:
                raise ValueError("invalid agent root patch")
            value = deepcopy(args[0])
            continue
        node = value
        for key in path[:-1]:
            node = node[key]
        key = path[-1]
        if kind == "delete" and not args:
            del node[key]
        elif kind == "set" and len(args) == 1:
            node[key] = deepcopy(args[0])
        elif kind == "members" and len(args) == 2:
            node[key] = sorted((set(node[key]) - set(args[1])) | set(args[0]))
        else:
            raise ValueError("invalid agent patch operation")
    return value


def _read_checked(connection, content_hash, codecs):
    actual, value = _read_object(connection, content_hash, verify_hash=True)
    if actual not in codecs:
        raise ValueError("invalid agent object codec")
    return actual, value


def _load(connection, content_hash, codec):
    return _read_checked(connection, content_hash, (codec,))[1]


def write_agent(connection, agent, *, parent=None, previous=None):
    """Diff against the prior runtime, without replaying historical states."""
    # Compare keys in their persisted JSON form, including numeric keys.
    agent = json.loads(_canonical(agent))
    if parent is not None:
        codec, value = _read_checked(connection, parent, ("json-v1", CODEC))
        if codec == "json-v1":
            if _canonical(previous) != _canonical(value):
                raise ValueError(
                    "agent parent does not match previous runtime",
                )
            previous = value
        if _canonical(agent) == _canonical(previous):
            return parent
    shared, fields = _partition(agent)
    _, old = _partition(previous if parent is not None else None)
    descriptor = {
        "parent": parent,
        "shared": _write_object(
            connection,
            value=shared,
            codec="agent-shared-v1",
        ),
        "pointers": {key: fields[key] for key in ("turn_marker", "reply_id")},
    }
    for key in ("scroll", "seen"):
        descriptor[key] = _write_object(
            connection,
            value=_diff(old[key], fields[key]),
            codec="agent-patch-v1",
        )
    return _write_object(connection, value=descriptor, codec=CODEC)


def read_agent(connection, content_hash):
    """Reconstruct exactly one boundary; never consult mutable history."""
    chain = []
    visited = set()
    fields = {"scroll": {}, "seen": {}}
    while content_hash is not None:
        if content_hash in visited:
            raise ValueError("agent revision cycle")
        visited.add(content_hash)
        codec, descriptor = _read_checked(
            connection,
            content_hash,
            ("json-v1", CODEC),
        )
        if codec == "json-v1":
            if not chain:
                return descriptor
            _, base = _partition(descriptor)
            fields = {key: base[key] for key in ("scroll", "seen")}
            break
        chain.append(descriptor)
        content_hash = descriptor["parent"]
    if not chain:
        raise ValueError("agent revision is missing")
    for descriptor in reversed(chain):
        for key in fields:
            operations = _load(connection, descriptor[key], "agent-patch-v1")
            fields[key] = _apply(fields[key], operations)
    target = chain[0]
    shared = _load(connection, target["shared"], "agent-shared-v1")
    fields.update(target["pointers"])
    for name, field in fields.items():
        if "value" not in field:
            continue
        node = shared
        path = _PATHS[name]
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = field["value"]
    return shared


def agent_dependencies(connection, roots):
    """Return the complete immutable object closure of agent roots."""
    pending = list(roots)
    found = set()
    while pending:
        content_hash = pending.pop()
        if content_hash in found:
            continue
        found.add(content_hash)
        codec, _ = _read_object(connection, content_hash)
        if codec != CODEC:
            continue
        descriptor = _load(connection, content_hash, CODEC)
        pending.extend(descriptor[key] for key in ("shared", "scroll", "seen"))
        if descriptor["parent"] is not None:
            pending.append(descriptor["parent"])
    return found
