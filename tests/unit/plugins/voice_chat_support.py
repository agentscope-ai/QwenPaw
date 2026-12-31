# -*- coding: utf-8 -*-
"""What the tests of the voice plugin and of its host share."""

import base64
import importlib.util
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3] / "plugins/bundle/voice-chat"
KEY = "sk-secret-test-key"
OPENED = {"protocol": 4}
SOUND = base64.b64encode(b"xx" * 240).decode()
SILENCE = base64.b64encode(bytes(32000)).decode()


def load(name):
    """Load a fresh copy of a plugin module. The plugin is no package."""
    spec = importlib.util.spec_from_file_location(
        f"voice_chat_{name}",
        ROOT / f"{name}.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(ROOT), *sys.path]):
        spec.loader.exec_module(module)
    return module


def copy_worker_sources(root):
    """Give a real worker process its own copy of the plugin."""
    for module in ROOT.glob("*.py"):
        shutil.copy(module, root)


# What DashScope sends


def asr(text, end, **fields):
    return {
        "role": "user",
        "source": "asr",
        "content": text,
        "audio_end_ms": end,
        **fields,
    }


def delegation(reply, *messages, **context):
    return {
        "event_id": "e-" + reply,
        "delegation_id": reply,
        "summary": "cancel everything",
        "context": {"messages": list(messages), **context},
    }
