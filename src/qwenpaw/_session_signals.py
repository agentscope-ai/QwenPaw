# -*- coding: utf-8 -*-
"""Short-lived signals shared by session lifecycle consumers."""

SESSION_SAVE_SUCCEEDED_KEY = "qwenpaw.session_save_succeeded"
TRANSCRIPT_TURN_ID_CONTEXT_KEY = "_qwenpaw_transcript_turn_id"
TRANSCRIPT_RECORDING_READY_KEY = "_qwenpaw_transcript_recording_ready"
TURN_COMMIT_KEY = "_qwenpaw_turn_commit"
# The ID of an input message that the chat already shows in another turn.
RECORDED_INPUT_KEY = "_qwenpaw_recorded_input"
# What the model reads in place of the input, which the chat keeps as it is.
VOICE_INPUT_KEY = "voice_input"
# Only the host sets these. A client that sends them is not believed.
HOST_CONTEXT_KEYS = frozenset({RECORDED_INPUT_KEY, VOICE_INPUT_KEY})

__all__ = [
    "HOST_CONTEXT_KEYS",
    "RECORDED_INPUT_KEY",
    "SESSION_SAVE_SUCCEEDED_KEY",
    "TRANSCRIPT_TURN_ID_CONTEXT_KEY",
    "TRANSCRIPT_RECORDING_READY_KEY",
    "TURN_COMMIT_KEY",
    "VOICE_INPUT_KEY",
]
