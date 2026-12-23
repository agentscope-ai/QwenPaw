# -*- coding: utf-8 -*-
"""Select a configured Provider model, and keep the state of its calls.

The host owns the credentials, the chat and the connections. Nothing here
does I/O; the provider sessions run in the worker process.
"""

from dataclasses import dataclass, field
from typing import Collection, Iterable

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.voice import VOICE, VoiceLine, VoiceSpec, VoiceUpdate


@dataclass(eq=False)
class Line:
    """One entry of the voice model in the transcript."""

    id: str
    playing: set[str]
    # Words by the audio segment they were captioned in.
    words: dict[str, str] = field(default_factory=dict)
    interrupted: bool = False

    def view(self) -> VoiceLine:
        text = "".join(self.words.values())
        return VoiceLine(self.id, text, bool(self.playing), self.interrupted)


@dataclass(eq=False)
class Clip:
    """One audio segment sent to the browser and not finished there yet.

    It only tells how much was heard of the entries captioned in it.
    """

    lines: list[Line]
    text: str = ""
    sources: list[str] = field(default_factory=list)
    interrupted: bool = False
    ended: bool = False


class Replies:
    """The delegations of one run.

    An answer belongs to the delegation that was active when the message
    started. A follow-up takes over only once the run has applied it.
    ``taken`` has each ID once, for a provider that is answered through the
    first of them.

    The answers of a ``typed`` run from before any delegation are forwarded
    as well, without one, like the standalone handoffs of Codex.
    """

    def __init__(self, typed: bool) -> None:
        self.taken: list[str] = []
        self._typed = typed
        self._owner: str | None = None
        self._owners: dict[str, str | None] = {}
        self._completed: set[str] = set()

    @property
    def first(self) -> str:
        return self.taken[0] if self.taken else ""

    def join(self, reply: str, applied: bool = False) -> bool:
        if applied:
            self._owner = reply
        if reply in self.taken:
            return False
        self.taken.append(reply)
        return len(self.taken) > 1

    def start(self, message: str) -> None:
        self._owners.setdefault(message, self._owner)

    def complete(self, message: str) -> tuple[str, str] | None:
        if message in self._completed:
            return None  # never forward a message twice
        self._completed.add(message)
        owner = self._owners.get(message, self._owner)
        if owner:
            return owner, self.first
        if self._typed and self._owner is None:
            return "", ""
        # Once a delegation took over, only its own answer is spoken.
        return None


class CallState:
    """What Live said in one call, and how much of it was heard."""

    def __init__(self) -> None:
        self._clips: dict[str, Clip] = {}
        # Entries by the phrase IDs of the worker, and how much of each audio
        # segment was heard. That is "" while it plays.
        self._phrases: dict[str, Line] = {}
        self._segments: dict[str, str] = {}
        # The entry that each segment opened, until its first words claim it.
        # It outlives the clip, as words can arrive after the audio.
        self._places: dict[str, Line] = {}
        self._count = 0

    @property
    def playing(self) -> Collection[str]:
        return self._clips.keys()

    def replies(self, typed: bool) -> Replies:
        return Replies(typed)

    def _line(self, *playing: str) -> Line:
        self._count += 1
        return Line(str(self._count), set(playing))

    def start(self, segment: str) -> VoiceUpdate:
        if segment in self._segments:
            return VoiceUpdate()
        self._segments[segment] = ""
        line = self._places[segment] = self._line(segment)
        self._clips[segment] = Clip([line])
        return VoiceUpdate([line.view()], forward=True)

    def caption(
        self,
        segment: str,
        text: str,
        sources: list[str],
        parts: Iterable[tuple[str, str]],
    ) -> VoiceUpdate:
        clip = self._clips.get(segment)
        if clip:
            clip.text, clip.sources = text, sources
        elif self._segments.get(segment) != "all":
            # Unknown, or stopped before these words were heard.
            return VoiceUpdate()
        lines = []
        for phrase, words in parts:
            line = self._phrases.get(phrase)
            if line is None:
                line = self._places.pop(segment, None) or self._line()
                self._phrases[phrase] = line
                if clip is None:
                    line.playing.discard(segment)  # it was heard already
            line.words[segment] = words
            if clip:
                line.playing.add(segment)
                if line not in clip.lines:
                    clip.lines.append(line)
            lines.append(line.view())
        # Words after the end are for the chat only.
        return VoiceUpdate(lines, forward=bool(clip and not clip.ended))

    def end(self, segment: str, interrupted: bool) -> VoiceUpdate:
        clip = self._clips.get(segment)
        if clip is None or clip.ended:
            return VoiceUpdate()
        clip.ended, clip.interrupted = True, interrupted
        return VoiceUpdate(forward=True)

    def finish(self, segment: str, played: str) -> VoiceUpdate:
        """Keep only speech that the user could hear."""
        clip = self._clips.pop(segment, None)
        if clip is None:
            return VoiceUpdate()
        self._segments[segment] = played
        interrupted = clip.interrupted or played != "all"
        if played != "all":
            self._places.pop(segment, None)  # late words were not heard
        lines = []
        for line in clip.lines:
            if line is self._places.get(segment):
                continue  # still pending, so that it keeps its place
            line.playing.discard(segment)
            if played == "none":
                line.words.pop(segment, None)
            elif segment in line.words:
                line.interrupted |= interrupted
            lines.append(line.view())
        heard = [] if played == "none" else [(clip.sources, clip.text)]
        return VoiceUpdate(lines, heard=heard)

    def close(self) -> VoiceUpdate:
        updates = [self.finish(segment, "part") for segment in [*self._clips]]
        lines = [line for update in updates for line in update.lines]
        for line in self._places.values():
            line.playing.clear()
            lines.append(line.view())
        self._places.clear()
        heard = [speech for update in updates for speech in update.heard]
        return VoiceUpdate(lines, heard=heard)


class Plugin:
    def register(self, ctx: PluginContext) -> None:
        provider_id = ctx.config.get("provider_id", "")
        model = ctx.config.get("model", "")
        if not isinstance(provider_id, str) or not isinstance(model, str):
            raise ValueError("Expected provider and model identifiers")
        ctx.register_extension(
            VOICE,
            VoiceSpec(
                id="live",
                provider_id=provider_id,
                model=model,
                state=CallState,
            ),
        )


plugin = Plugin()
