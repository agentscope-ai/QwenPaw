# -*- coding: utf-8 -*-
"""PowerContext checks the original QwenPaw version before registration."""

from unittest.mock import Mock

import pytest

from plugins.memory.powercontext import plugin as plugin_module
from plugins.memory.powercontext.backend.manager import (
    PowerContextMemoryManager,
)
from plugins.memory.powercontext.plugin import PowerContextMemoryPlugin


def test_plugin_rejects_b2_before_registering_backend(monkeypatch):
    monkeypatch.setattr(plugin_module, "host_version", "2.3.0b2")
    api = Mock()

    with pytest.raises(
        RuntimeError,
        match=r"requires QwenPaw >= 2\.3\.0b3",
    ) as exc_info:
        PowerContextMemoryPlugin().register(api)

    assert "current version is 2.3.0b2" in str(exc_info.value)
    assert "Please upgrade QwenPaw" in str(exc_info.value)
    api.register_memory_backend.assert_not_called()


def test_plugin_registers_backend_on_b3(monkeypatch):
    monkeypatch.setattr(plugin_module, "host_version", "2.3.0b3")
    api = Mock()

    PowerContextMemoryPlugin().register(api)

    api.register_memory_backend.assert_called_once()
    kwargs = api.register_memory_backend.call_args.kwargs
    assert kwargs["backend_id"] == "powercontext"
    assert kwargs["factory"] is PowerContextMemoryManager
