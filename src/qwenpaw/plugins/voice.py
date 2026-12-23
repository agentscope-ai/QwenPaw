# -*- coding: utf-8 -*-
"""Registration contract for realtime voice workers and their call state.

The state only computes: every method is synchronous and has no effects. The
host filters, stores and sends, and passes nothing but IDs, captions and
playback receipts.
"""

from dataclasses import dataclass
from typing import Callable, Collection, Iterable, NamedTuple, Protocol

from .extensions import ExtensionPoint


class VoiceLine(NamedTuple):
    """What a transcript entry of the voice model looks like now."""

    id: str  # stable within the call; the host maps it to a chat row
    text: str
    playing: bool  # not shown yet, but it keeps its place
    interrupted: bool


class VoiceUpdate(NamedTuple):
    """What the host has to do after an event. Later lines win."""

    lines: Iterable[VoiceLine] = ()
    forward: bool = False  # the browser needs the event as well
    # Speech that the user could hear: the IDs of its sources, and its text.
    heard: Iterable[tuple[Iterable[str], str]] = ()


class VoiceReplies(Protocol):
    """Which delegation the answers of one run belong to."""

    @property
    def first(self) -> str:
        """The first delegation that the run took, or ""."""

    def join(self, reply: str, applied: bool = False) -> bool:
        """The run took a delegation. Return whether to acknowledge it.

        Messages that start once it is ``applied`` are its answers.
        """

    def start(self, message: str) -> None:
        """A public message started."""

    def complete(self, message: str) -> tuple[str, str] | None:
        """Return the delegation to answer and the first one of the run.

        Both are empty for a typed run. None means not to forward it.
        """


class VoiceState(Protocol):
    """The playback of one call, and the replies of each run it follows."""

    @property
    def playing(self) -> Collection[str]:
        """The audio segments that the browser has not finished."""

    def start(self, segment: str) -> VoiceUpdate:
        """A segment started. It takes its place before it has words."""

    def caption(
        self,
        segment: str,
        text: str,
        sources: list[str],
        parts: Iterable[tuple[str, str]],
    ) -> VoiceUpdate:
        """Set the words of a segment, by the phrase they belong to."""

    def end(self, segment: str, interrupted: bool) -> VoiceUpdate:
        """The worker sent all audio of a segment."""

    def finish(self, segment: str, played: str) -> VoiceUpdate:
        """The browser played "all", "part" or "none" of a segment."""

    def close(self) -> VoiceUpdate:
        """The call is over, and no words can come any more."""

    def replies(self, typed: bool) -> VoiceReplies:
        """Return the state of a new run, ``typed`` or delegated."""


@dataclass(frozen=True)
class VoiceSpec:
    """The Provider model that a voice plugin was configured to use."""

    id: str
    provider_id: str = ""
    model: str = ""
    # Makes the state of one call. Plugins before 0.16.4 do not have it.
    state: Callable[[], VoiceState] | None = None


VOICE = ExtensionPoint("qwenpaw.voice", VoiceSpec)
