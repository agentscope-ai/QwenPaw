# -*- coding: utf-8 -*-
"""Local QA only. Save what the user's microphone sent, and event times.

The WAV holds the user's speech. The timeline beside it holds no text and no
original IDs. Nothing the assistant says is saved.
"""

import json
import os
import re
import time
import uuid
import wave
from datetime import datetime
from pathlib import Path
from typing import Any


def _private(name: str, flags: int) -> int:
    return os.open(name, flags, 0o600)


class MicRecording:
    """One call: a WAV of what was sent, and a timeline beside it."""

    def __init__(self, directory: str, rate: int, chat: str) -> None:
        root = Path(directory)
        if rate not in (16000, 24000) or root.is_symlink():
            raise ValueError("invalid recording configuration")
        root.chmod(0o700)
        self.rate = rate
        self.started = time.monotonic()
        self.events: Any = None
        self.refs: dict[str, int] = {}
        self.paused: float | None = None
        self.pending = bytearray()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        tag = re.sub("[^a-zA-Z0-9]", "", chat[:8]) or "chat"
        path = root / f"{stamp}-{tag}-{uuid.uuid4().hex[:10]}-mic.wav"
        # "x" neither overwrites a file nor follows a link.
        # pylint: disable-next=consider-using-with
        self.file = open(path, "xb", opener=_private)
        try:
            self.wav = wave.open(self.file, "wb")
            self.wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            self._flush()
        except Exception:
            self.file.close()
            raise

    def _flush(self) -> None:
        # Checkpoint the WAV length in case the worker exits abruptly.
        self.wav.writeframes(self.pending)
        self.file.flush()
        self.pending.clear()

    def trace(
        self,
        kind: str,
        *,
        ref: Any = None,
        source: Any = None,
        receipt: Any = None,
        **fields: Any,
    ) -> None:
        """Add an event. IDs become numbers that only this file relates."""
        if self.events is None:
            # pylint: disable-next=consider-using-with
            self.events = open(
                Path(self.file.name).with_suffix(".jsonl"),
                "x",
                encoding="utf-8",
                opener=_private,
            )
        elapsed = round((time.monotonic() - self.started) * 1000)
        row = {"ms": elapsed, "event": kind, **fields}
        ids = {"ref": ref, "source": source, "receipt": receipt}
        for key, value in ids.items():
            if value and isinstance(value, str):
                row[key] = self.refs.setdefault(value, len(self.refs) + 1)
        self.events.write(json.dumps(row) + "\n")
        self.events.flush()

    def pause(self) -> None:
        if self.paused is None:
            self.paused = time.monotonic()
            self._flush()

    def append(self, raw: bytes) -> None:
        if self.paused is not None:
            # The browser sends nothing while muted. Keep the gap as silence.
            gap = round((time.monotonic() - self.paused) * self.rate)
            self.paused = None
            while gap > 0:
                size = min(gap, self.rate)
                self.wav.writeframesraw(bytes(2 * size))
                gap -= size
        self.pending.extend(raw)
        if len(self.pending) >= self.rate:  # half a second of PCM16
            self._flush()

    def close(self) -> None:
        try:
            with self.file, self.wav:
                self._flush()
        finally:
            if self.events:
                self.events.close()
