# -*- coding: utf-8 -*-
"""Registration contract for realtime voice workers and their call state.

The host owns filtering, storage and I/O. The plugin tracks playback from
captions and receipts and builds context from filtered history and speech.
All state methods are synchronous. ``VoiceReplies`` routes each agent answer
using only its message ID.
"""

from dataclasses import dataclass, field
from typing import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    NamedTuple,
    Protocol,
)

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

    def typed(self) -> None:
        """A typed follow-up was applied during the call."""

    def complete(self, message: str) -> str | None:
        """Return the delegation ID, "" for standalone, or None to skip."""

    def settle(self, event: str) -> None:
        """This run took or refused the delegation. No later one gets it."""

    def finish(self) -> None:
        """The run is over. This can be reported late."""


class VoiceTranscript(Protocol):
    def render(self, delta: str, body: str, *, tail: bool = False) -> str:
        ...

    def handoff(
        self, delta: str, body: str, earlier: Iterable[tuple[str, str]]
    ) -> str:
        ...


class VoiceStartup(Protocol):
    max_items: int

    def __call__(
        self, recent: Iterable[dict], speech: list[dict], summary: str
    ) -> list[dict]:
        """Choose what the voice model gets, as ``role`` and ``content``.

        ``recent`` is the task, newest first. An assistant row there has a
        list of texts, one for each message that Console shows, so that each
        can be public or private. All other content is one text. ``speech``
        is in speaking order. ``summary`` can repeat private or unfinished
        text, and cannot be checked for it.
        """


class VoiceState(Protocol):
    """The playback of one call, and the replies of each run it follows."""

    startup: VoiceStartup
    transcript: VoiceTranscript

    @property
    def playing(self) -> Collection[str]:
        """The audio segments that the browser has not finished."""

    def following(self, phrases: Iterable[str]) -> Iterable[str]:
        """Display entries that follow a late user transcript."""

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

    def handoff(self, event: str, reply: str) -> None:
        """The voice model delegated. Whether any run takes it is open.

        ``event`` is unique, while ``reply`` can come back in a later one.
        """

    def settle(self, event: str) -> None:
        """No run will get this delegation."""


@dataclass(frozen=True)
class LiveEndpoint:
    url: str
    worker: str
    input_rate: int
    # A gateway may rename a model. Keep unverified aliases out of suggestions.
    gateway_alias: bool = False


@dataclass(frozen=True)
class VoiceSpec:
    """Voice integration for a configured provider. No credentials."""

    id: str
    provider_id: str
    model: str
    state: Callable[[], VoiceState]
    endpoint: Callable[[str, str, str, bool], LiveEndpoint | None]
    # Voice-only suggestions by provider. Selection still requires a save.
    suggested_models: Mapping[str, str] = field(default_factory=dict)


VOICE = ExtensionPoint("qwenpaw.voice", VoiceSpec)
