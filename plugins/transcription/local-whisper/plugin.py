# -*- coding: utf-8 -*-
"""Optional local recognizer. Importing/registering never imports Whisper."""

import shutil
import subprocess
import sys
import threading

from qwenpaw.plugins.transcription import (
    TranscriptionSpec,
    TranscriptionStatus,
    TranscriptionResult,
)

# The macOS desktop app starts without the login shell PATH. Keep this choice
# in step with the voice settings check in qwenpaw.utils.platform.
_MACOS_HOMEBREW_FFMPEG = "/opt/homebrew/bin/ffmpeg"


def _find_ffmpeg():
    found = shutil.which("ffmpeg")
    if found is None and sys.platform == "darwin":
        found = shutil.which(_MACOS_HOMEBREW_FFMPEG)
    return found


def _load_audio(ffmpeg, file_path, sample_rate):
    """Decode like whisper.audio.load_audio, but with the given ffmpeg."""
    import numpy as np

    command = [
        ffmpeg,
        "-nostdin",
        "-threads",
        "0",
        "-i",
        file_path,
        "-f",
        "s16le",
        "-ac",
        "1",
        "-acodec",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-",
    ]
    try:
        out = subprocess.run(command, capture_output=True, check=True).stdout
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"Failed to load audio: {exc.stderr.decode(errors='replace')}",
        ) from exc
    return np.frombuffer(out, np.int16).flatten().astype(np.float32) / 32768.0


class Plugin:
    def __init__(self):
        self._model = None
        self._lock = threading.Lock()
        self._import_status = TranscriptionStatus(True)

    def register(self, context):
        context.on_activate(self.activate)
        context.register_transcription(
            TranscriptionSpec(
                "local_whisper",
                "Local Whisper",
                self.transcribe,
                self.status,
            ),
        )

    def activate(self, context):
        context.resources.connection(self, "local-whisper-model")

    def close(self):
        self._model = None

    def status(self, _context):
        if _find_ffmpeg() is None:
            return TranscriptionStatus(False, "ffmpeg is not installed")
        # Read the last import result; status queries never load dependencies.
        return self._import_status

    def transcribe(self, context, file_path):
        # The SDK runs synchronous callbacks in a tracked worker thread.
        # Serialise inference as well as model creation: Whisper mutates hooks.
        with self._lock:
            context.check_cancelled()
            ffmpeg = _find_ffmpeg()
            if ffmpeg is None:
                return TranscriptionResult(
                    error="unavailable",
                    message="ffmpeg is not installed",
                )
            try:
                import whisper
            except Exception as exc:
                self._import_status = TranscriptionStatus(
                    False,
                    str(exc) or type(exc).__name__,
                )
                return TranscriptionResult(
                    error="unavailable",
                    message=self._import_status.reason,
                )
            self._import_status = TranscriptionStatus(True)
            try:
                audio = file_path
                if shutil.which("ffmpeg") is None:
                    # Whisper decodes paths with a bare "ffmpeg" command, so
                    # give it samples decoded by the fallback instead.
                    audio = _load_audio(
                        ffmpeg,
                        file_path,
                        whisper.audio.SAMPLE_RATE,
                    )
                if self._model is None:
                    self._model = whisper.load_model("base")
                text = (
                    self._model.transcribe(audio).get("text") or ""
                ).strip()
                return TranscriptionResult(
                    text=text,
                    error="" if text else "empty",
                )
            except Exception as exc:
                context.logger.exception("Local Whisper transcription failed")
                return TranscriptionResult(error="failed", message=str(exc))


plugin = Plugin()
