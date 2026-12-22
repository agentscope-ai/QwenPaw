# -*- coding: utf-8 -*-
"""A session-local transcript fed by the PawLive editor."""

from .scheduler import Speech


class ManualTranscript:
    def __init__(self):
        self._snapshot = Speech()

    def update(self, text: str) -> None:
        if not text.startswith(self._snapshot.text):
            raise ValueError("transcript_is_append_only")
        self._snapshot = Speech(text=text, stable_end=len(text))

    def snapshot(self) -> Speech:
        return self._snapshot

    def clear(self) -> None:
        self._snapshot = Speech()
