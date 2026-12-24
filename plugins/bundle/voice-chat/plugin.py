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


@dataclass(eq=False)
class Delegation:
    """One that a run can still answer."""

    reply: str
    run: object  # it arrived during this one, and later the one that took it
    settled: bool = False  # it ends with ``run``, as no other run gets it


@dataclass(eq=False)
class Stream:
    """A public message being written. Its text stays in the host."""

    reply: str
    run: object
    begun: bool = False  # it has text


class Active:
    """The active delegation of one call, as in Codex V3.

    A new delegation is active at once and drops the open streams. What the
    chat does with it changes nothing here. As TurnComplete in Codex, the end
    of a run clears it, but not one that a later run can still get. Without
    a run to end with, one that is dropped is gone at once.
    """

    def __init__(self) -> None:
        self.announced = False  # hosts before this contract never do
        self.streams: dict[str, Stream] = {}
        self.runs: list[object] = []  # those that go on, the latest is last
        self._open: dict[str, Delegation] = {}  # by event, the active is last
        self._events: set[str] = set()

    @property
    def reply(self) -> str:
        last = next(reversed(self._open.values()), None)
        return last.reply if last else ""

    def open(self, event: str, reply: str) -> None:
        if event in self._events:
            return
        self._events.add(event)
        self.announced = True
        self.streams.clear()
        run = self.runs[-1] if self.runs else None
        self._open[event] = Delegation(reply, run)

    def settle(self, event: str, run: object = None) -> None:
        item = self._open.get(event)
        if item is None or item.settled:
            return
        item.run, item.settled = run or item.run, True
        if run is not None:
            # A run took it, so it replaces the earlier ones for good. One
            # that is dropped does not, as they can still wait for a run.
            for earlier in list(self._open):
                if earlier == event:
                    break
                self._remove(earlier)
        if item.run not in self.runs:
            self._remove(event)

    def finish(self, run: object) -> None:
        if run in self.runs:
            self.runs.remove(run)
        for message, stream in list(self.streams.items()):
            if stream.run is run:
                del self.streams[message]
        for event, item in list(self._open.items()):
            if item.settled and item.run is run:
                self._remove(event)

    def _remove(self, event: str) -> None:
        if event == next(reversed(self._open)):
            self.streams.clear()
        del self._open[event]

    def clear(self) -> None:
        self.runs.clear()
        self.streams.clear()
        self._open.clear()


class Replies:
    """Which delegation the public messages of one run go to.

    That is the active one of the call when the message is complete. Without
    any, the message is forwarded without one, like the standalone handoffs
    of Codex, unless the run is from before the call.

    A host that does not announce delegations only reports what the run took.
    Then the latest one that this run accepted is the active one. Each input
    is reported as accepted and as applied, and only the one that started the
    run just as applied. Inputs are applied in the order in which they were
    accepted. The two reports of one input can be swapped, but no other input
    is accepted between them. Only reports that still miss their other half
    are kept, as an ID can come back for a new input.
    """

    def __init__(self, typed: bool, call: Active | None = None) -> None:
        self._typed = typed
        self._call = call or Active()
        self._call.runs.append(self)
        self._first = ""
        self._active = ""
        self._unapplied: list[str] = []  # accepted, the active one is last
        self._early = ""  # applied, but not reported as accepted yet
        self._completed: set[str] = set()

    @property
    def first(self) -> str:
        """Only for the host's contract. It decides nothing here."""
        return self._first

    def join(self, reply: str, applied: bool = False) -> bool:
        self._first = self._first or reply
        if not applied:
            if reply != self._early:
                self._unapplied.append(reply)
            self._early = ""
            self._active = reply
        elif reply in self._unapplied:
            del self._unapplied[: self._unapplied.index(reply) + 1]
        else:
            self._unapplied.clear()  # all of these came before it
            self._early = reply if self._active else ""
            self._active = reply
        return False  # V3 acknowledges no delegation

    def settle(self, event: str) -> None:
        self._call.settle(event, self)

    def finish(self) -> None:
        self._call.finish(self)

    def start(self, message: str) -> None:
        reply = self._call.reply
        if reply and message not in self._completed:
            self._call.streams[message] = Stream(reply, self)

    def delta(self, message: str) -> None:
        stream = self._call.streams.get(message)
        if stream:
            stream.begun = True

    def complete(self, message: str) -> tuple[str, str] | None:
        if message in self._completed:
            return None  # never forward a message twice
        self._completed.add(message)
        active = self._active
        if self._call.announced:
            # As in Codex, a message that was streamed stays with its stream.
            # One without any delta, or cut off by a switch, does not.
            stream = self._call.streams.pop(message, None)
            active = self._call.reply
            if stream is not None and stream.begun:
                active = stream.reply
        if active:
            return active, self._first or active
        return ("", "") if self._typed or self._first else None


class CallState:
    """What Live said in one call, how much was heard, and its delegation."""

    def __init__(self) -> None:
        self._active = Active()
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
        return Replies(typed, self._active)

    def handoff(self, event: str, reply: str) -> None:
        self._active.open(event, reply)

    def settle(self, event: str) -> None:
        self._active.settle(event)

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
        self._active.clear()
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
