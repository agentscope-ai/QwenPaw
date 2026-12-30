# -*- coding: utf-8 -*-
"""Shared fixtures for automatic recall on current and older QwenPaw hosts."""

import sys
from importlib.util import module_from_spec

import pytest

from qwenpaw.memory import BaseMemoryManager

_BUDGET_METHOD = "_auto_search_result_budget"
_HAS_SHARED_BUDGET = hasattr(BaseMemoryManager, _BUDGET_METHOD)


def _fresh_manager_class(manager_cls):
    # The fallback is defined at import time. Execute a fresh copy without
    # replacing the module used by other tests.
    spec = sys.modules[manager_cls.__module__].__spec__
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, manager_cls.__name__)


@pytest.fixture(
    params=["shared", "fallback"] if _HAS_SHARED_BUDGET else ["fallback"],
)
def budget_host(request, monkeypatch):
    """Exercise both paths on current hosts and the native path on b3."""

    def select(manager_cls):
        if request.param == "shared":
            assert _BUDGET_METHOD not in vars(manager_cls)
        else:
            if _HAS_SHARED_BUDGET:
                monkeypatch.delattr(BaseMemoryManager, _BUDGET_METHOD)
                manager_cls = _fresh_manager_class(manager_cls)
            assert _BUDGET_METHOD in vars(manager_cls)
        return manager_cls

    return select


@pytest.fixture
def with_host_budget(monkeypatch):
    """Install a test host method before defining the plugin class."""

    def load(manager_cls, method):
        monkeypatch.setattr(
            BaseMemoryManager,
            _BUDGET_METHOD,
            method,
            raising=False,
        )
        return _fresh_manager_class(manager_cls)

    return load
