# -*- coding: utf-8 -*-
"""Capping formatters that refuse to inline oversized local media.

agentscope's chat formatters (OpenAI, Anthropic, Gemini, DashScope, …) all
read every local ``file://`` media source off disk and base64-encode the
*entire* file into the request body on every API call.  When a large file
persists in conversation history (e.g. a 42 MB generated video produced by
``send_file_to_user``) the request body balloons and the provider drops the
connection on every subsequent turn.

The model does not need such large media echoed back — it already has the
surrounding text context — so anything above a configurable byte cap is
substituted with a small text placeholder.  Capping operates purely on the
ephemeral formatted output, so persisted conversation history and UI media
rendering are unaffected.  ``max_bytes <= 0`` disables capping (everything
is inlined, matching the base formatter).

The per-file cap alone does not bound a request: every file may be below
it and their sum still exceeds what the provider accepts, so a second,
per-request budget (``max_total_bytes``) drops the oldest media until the
payload of the surviving, deduplicated media fits.  Both budgets count
*raw* (decoded) media bytes, the same unit as the file sizes reported to
the user; the base64 payload the provider actually receives is about 4/3
of that, so the budget bounds the media a request carries rather than the
exact size of the encoded request body.

This module is the single source of truth shared by every provider; each
provider wires the matching ``_Capping<Provider>Formatter`` into its chat
model via the ``formatter=`` constructor kwarg.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, ClassVar, NamedTuple
from urllib.parse import unquote_to_bytes

# The capping formatters below override agentscope's ``_format_*_source``
# methods, which are ``@staticmethod`` on the base classes, with instance
# methods (they need ``self`` for the cap state).  Runtime dispatch goes
# through ``self._format_*_source(...)``, so the instance override is picked
# up and ``super()._format_*_source(...)`` calls the base static method
# correctly — but pylint flags the signature change as ``arguments-differ``.
# It is intentional, so silence it for the whole module.
# pylint: disable=arguments-differ

from agentscope.formatter import (
    AnthropicChatFormatter,
    DashScopeChatFormatter,
    GeminiChatFormatter,
    OpenAIChatFormatter,
)

from agentscope.formatter import OpenAIResponseFormatter
from agentscope.message import Base64Source, URLSource
from pydantic import Field, model_validator

from ..utils.media_paths import local_media_path
from .adapters.cache_policy import mark_stable_prefix

# Maximum size (in bytes) of a local media file we are willing to inline as
# base64 into the model request body.  See the module docstring for the
# rationale.
MAX_INLINE_MEDIA_BYTES = 2 * 1024 * 1024  # 2 MB

# Longest side a request image may have before a local downscale is tried.
# Kept beside the byte cap so both media limits have one home; the resolver
# in ``media_limits`` can override either one per provider or model.
MAX_IMAGE_SIDE = 8192

# Cumulative inline media allowed in a *single* request.  The per-file cap
# alone does not bound the request body: media counts ~0 tokens, so
# token-based context eviction never fires, and a design-review session that
# accumulates ~20 MB of in-spec screenshots still trips a gateway's byte
# limit (HTTP 413) on every later turn until the history is stripped by hand
# (#7671).  Scoped per request so concurrent sessions sharing one formatter
# instance cannot spend each other's budget.
MAX_TOTAL_INLINE_MEDIA_BYTES = 8 * 1024 * 1024  # 8 MB

# How many per-file caps fit into the default per-request budget.  The
# default 8 MiB total is four times the default 2 MiB per-file cap; the
# ratio is kept so a raised per-file cap raises the per-request budget
# with it instead of being undercut by a fixed ceiling.
TOTAL_BUDGET_PER_FILE_RATIO = 4

_DASHSCOPE_AUDIO_FORMAT_BY_MIME = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


class _MediaOccurrence(NamedTuple):
    """One media block the measuring pass saw, in wire order.

    ``folded`` marks an occurrence the formatter replaced with an
    "already shown above" placeholder before the base formatter saw it:
    it occupies a slot in the wire order but sends no payload bytes.

    ``group`` links the tiles cut from one image. The budget may only be
    applied at a group boundary: dropping part of a group sends a page with
    its top missing and no way for the model to tell.
    """

    key: tuple[str, str, str] | None
    size: int
    folded: bool
    group: str | None = None


@dataclass
class _MediaBudget:
    """Per-request inline media accounting.

    The first format pass *measures*: every media block the formatters
    touch reports its ``_MediaOccurrence`` in wire order and nothing is
    capped by the cumulative budget.  When the measured payload overflows,
    the request is formatted a second time with ``dropped_before`` set —
    the number of oldest occurrences to drop so the deduplicated payload
    of the surviving media fits the budget.

    Occurrence positions and payload bytes are accounted separately: a
    folded duplicate occupies a slot in the wire order (both passes must
    walk the same occurrence sequence) but sends no bytes, so it costs
    nothing — unless the budget dropped every earlier copy of its source
    and the surviving copy has to be re-inlined in its place.
    """

    remaining: int
    occurrences: list[_MediaOccurrence] | None = field(default=None)
    # Enforcing pass only: drop every occurrence with an index below it.
    dropped_before: int = 0
    index: int = 0

    @property
    def measuring(self) -> bool:
        """Whether this budget is in the measure-everything first pass."""
        return self.occurrences is not None


# One budget per in-flight format() call.  A ContextVar (rather than
# instance state) keeps concurrent requests on a shared formatter instance
# from observing each other's running total.
_request_media_budget: ContextVar[_MediaBudget | None] = ContextVar(
    "qwenpaw_request_media_budget",
    default=None,
)

# Per-request dedup scope for media sources: the second occurrence of a
# source within one request becomes a short text placeholder instead of
# another base64 copy.  The scope lives here, next to the per-request
# media budget, because both are request-scoped formatter policy and must
# agree on how many formatting passes a request performs.
SEEN_MEDIA_KEYS: ContextVar[set[str] | None] = ContextVar(
    "qwenpaw_formatter_seen_media_keys",
    default=None,
)

# Per-request tile groups: ``id(source)`` of each media block that belongs to
# one image, mapped to the group marker written by the tiling pass. A source
# object is stable across the formatting passes, so the key survives the
# measure/enforce double format.
_MEDIA_GROUPS: ContextVar[dict[int, str] | None] = ContextVar(
    "qwenpaw_formatter_media_groups",
    default=None,
)

# Marker the tiling pass writes on every tile cut from one image. It lives in
# the block name, which the formatters do not put on the wire.
TILE_GROUP_PREFIX = "qwenpaw-tile:"


def _collect_tile_groups(msgs: list | None) -> dict[int, str]:
    """Map ``id(source)`` to the tile group marker for one request."""
    groups: dict[int, str] = {}
    if not msgs:
        return groups

    def visit(blocks: Any) -> None:
        if not isinstance(blocks, list):
            return
        for block in blocks:
            name = (
                block.get("name")
                if isinstance(block, dict)
                else getattr(block, "name", None)
            )
            source = (
                block.get("source")
                if isinstance(block, dict)
                else getattr(block, "source", None)
            )
            if (
                isinstance(name, str)
                and name.startswith(TILE_GROUP_PREFIX)
                and source is not None
            ):
                # The marker carries the tile index so the blocks stay
                # distinguishable; the group is the part before it.
                groups[id(source)] = name.rsplit(":", 1)[0]
            for block_key in ("output", "hint"):
                nested = (
                    block.get(block_key)
                    if isinstance(block, dict)
                    else getattr(block, block_key, None)
                )
                if isinstance(nested, list):
                    visit(nested)

    for msg in msgs:
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            visit(content)
    return groups


def _media_group_of(source: Any) -> str | None:
    """The tile group *source* belongs to, if it is a tile."""
    groups = _MEDIA_GROUPS.get()
    return groups.get(id(source)) if groups else None


def reset_seen_media_scope() -> None:
    """Clear the active media dedup scope, if there is one.

    The per-request media budget formats a request twice (measure, then
    enforce).  Both passes must observe the same dedup scope: without a
    reset the enforcing pass sees every source as "already shown above"
    and drops all media, including the newest one the budget keeps.
    """
    seen = SEEN_MEDIA_KEYS.get()
    if seen is not None:
        seen.clear()


def _base64_payload_size(data: str) -> int:
    """Raw byte size of a base64 payload, excluding its ``=`` padding.

    The base64 encoding of *n* bytes has ``4 * ceil(n / 3)`` characters,
    the last one or two of which are padding rather than payload.
    Counting the padding as payload overstates the size by up to two
    bytes, which is enough to push a file that is exactly at the limit
    over it — so the padding is excluded for every base64 payload, the
    ``Base64Source`` data and the base64 ``data:`` URL alike.
    """
    padding = int(data.endswith("=")) + int(data.endswith("=="))
    return max(0, len(data) * 3 // 4 - padding)


def _data_url_size(url: str) -> int | None:
    """Byte size of the payload carried by a ``data:`` URL.

    A ``data:`` URL is inlined verbatim into the request body, so it counts
    toward the media budget exactly like a ``Base64Source``. Non-``data:``
    URLs (remote http(s), local ``file://``) return ``None``.
    """
    if not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if not separator or not payload:
        # Malformed data URL: leave it for the provider to reject.
        return None
    if ";base64" in header:
        # base64 length -> approximate raw byte count, matching the
        # Base64Source approximation (padding excluded).
        return _base64_payload_size(payload.strip())
    return len(unquote_to_bytes(payload))


def inline_media_size(source: Any) -> int | None:
    """Return the byte size of *source* if it would be inlined locally.

    Returns ``None`` for remote URLs (not read from disk here) and for
    unrecognised source types so the caller leaves them untouched.
    Inline ``data:`` URLs are sized like ``Base64Source``: their payload
    is embedded in the request body as-is.
    """
    if isinstance(source, URLSource):
        return _data_url_size(str(source.url or ""))
    if isinstance(source, Base64Source):
        return _base64_payload_size(source.data or "")
    return None


def media_dedup_key(source: Any) -> tuple[str, str, str] | None:
    """Return a hashable key identifying a media source's content.

    Shared by the per-request media dedup scope (the production formatter
    wrapper folds a repeated source into a short "already shown above"
    placeholder) and the per-request media budget below, so both agree on
    which occurrences carry the same payload.

    A user-uploaded image often re-appears inside ``view_image``'s
    ``ToolResultBlock.output``.  Without dedup both copies get
    base64-encoded into the wire request, doubling payload size and
    occasionally tripping gateway limits (e.g. dash_anthropic's 6 MB
    cap).  This key lets the formatter spot the second occurrence and
    swap it for a short text placeholder.
    """
    media_type = getattr(source, "media_type", "") or ""
    url = getattr(source, "url", None)
    if url is not None:
        return ("url", media_type, str(url))
    data = getattr(source, "data", "") or ""
    if data:
        # Base64 is already a canonical immutable representation here.
        # Using the string itself avoids decoding and hashing every media
        # block again on every accumulated-history request. Python caches
        # string hashes and set equality still compares the full content.
        return ("base64", media_type, data)
    return None


class CappingFormatterMixin:  # pylint: disable=too-few-public-methods
    """Pydantic mixin shared by every capping formatter.

    Holds the configurable ``max_bytes`` cap and the placeholder logic.
    Subclasses override the relevant ``_format_*_source`` methods to call
    :meth:`_maybe_cap` first and defer to ``super()`` otherwise.
    """

    max_bytes: int = Field(default=MAX_INLINE_MEDIA_BYTES, ge=0)
    max_image_side: int = Field(default=MAX_IMAGE_SIDE, ge=0)
    max_total_bytes: int = Field(
        default=MAX_TOTAL_INLINE_MEDIA_BYTES,
        ge=0,
        description=(
            "Cumulative inline media bytes allowed in one request. Media "
            "beyond it is replaced with a text placeholder, oldest first, "
            "so the request body cannot grow without bound. 0 disables the "
            "cumulative budget (only the per-file cap applies). When left "
            "unset the budget is derived from max_bytes: four times the "
            "per-file cap, and never below 8 MiB. The limit counts raw "
            "(decoded) media bytes, like max_bytes; base64 expands the "
            "payload to about 4/3 of that on the wire."
        ),
    )
    resize_images_to_max_bytes: bool = Field(default=False, exclude=True)
    relay_reasoning_content: bool = Field(default=True)
    enable_prompt_cache_breakpoint: bool = Field(default=False)

    _inline_media_size = staticmethod(inline_media_size)

    @model_validator(mode="after")
    def _derive_total_media_budget(self) -> "CappingFormatterMixin":
        """Derive the per-request budget from the per-file cap.

        Without this the per-request budget would be a fixed 8 MiB no
        matter how the per-file cap is configured: raising the per-file
        cap to 16 MiB would then still drop a 10 MiB file that the
        per-file cap accepts.  The derived budget keeps the ratio the
        default constants encode (8 MiB = 4 x 2 MiB) and never drops
        below the default, so lowering the per-file cap does not
        silently tighten the per-request budget.

        An explicitly configured ``max_total_bytes`` always wins.
        """
        if "max_total_bytes" in self.model_fields_set:
            return self
        if self.max_bytes > 0:
            derived = max(
                MAX_TOTAL_INLINE_MEDIA_BYTES,
                TOTAL_BUDGET_PER_FILE_RATIO * self.max_bytes,
            )
            if derived != self.max_total_bytes:
                self.max_total_bytes = derived
        return self

    def _begin_media_budget(self) -> Any:
        """Start a measuring per-request budget; returns its reset token."""
        if self.max_bytes <= 0 or self.max_total_bytes <= 0:
            return None
        return _request_media_budget.set(
            _MediaBudget(remaining=self.max_total_bytes, occurrences=[]),
        )

    def _end_media_budget(self, token: Any) -> None:
        if token is not None:
            _request_media_budget.reset(token)

    async def _format_under_media_budget(
        self,
        format_call: Callable[[], Awaitable[list]],
        msgs: list | None = None,
    ) -> list:
        """Run one format() call under the per-request media budget.

        The first pass measures every media block and does not enforce
        the cumulative budget, so under-budget requests (the common case)
        are returned as formatted.  When the measured payload overflows,
        the request is formatted a second time, dropping the oldest
        occurrences until the deduplicated payload of the surviving media
        fits the budget — formatting walks the conversation oldest-first,
        so this keeps the *newest* media.

        ``msgs`` lets the pass learn which media blocks are tiles cut from
        one image, so the budget can be applied to a whole group instead of
        a single tile.
        """
        if self.max_bytes <= 0 or self.max_total_bytes <= 0:
            return await format_call()

        groups_token = _MEDIA_GROUPS.set(_collect_tile_groups(msgs))
        try:
            token = self._begin_media_budget()
            try:
                result = await format_call()
                budget = _request_media_budget.get()
                occurrences: list[_MediaOccurrence] = []
                if budget is not None and budget.occurrences is not None:
                    occurrences = list(budget.occurrences)
            finally:
                self._end_media_budget(token)

            dropped_before = self._plan_dropped_prefix(occurrences)
            if dropped_before <= 0:
                return result

            token = _request_media_budget.set(
                _MediaBudget(
                    remaining=self.max_total_bytes,
                    dropped_before=dropped_before,
                ),
            )
            try:
                # The measuring pass already consumed the request's media
                # dedup scope; clear it so the enforcing pass formats the same
                # media the measuring pass measured.
                reset_seen_media_scope()
                return await format_call()
            finally:
                self._end_media_budget(token)
        finally:
            _MEDIA_GROUPS.reset(groups_token)

    def _payload_keeping_suffix(
        self,
        occurrences: list[_MediaOccurrence],
        dropped_before: int,
    ) -> int:
        """Wire payload after dropping the ``dropped_before`` oldest
        occurrences.

        Simulates the enforcing pass: occurrences before the cut are
        dropped and never reach the wire, a folded duplicate of a source
        still on the wire stays folded (it sends no bytes), and a folded
        duplicate whose every earlier copy was dropped is re-inlined —
        its occurrence slot becomes the surviving copy of that source.
        """
        seen: set[tuple[str, str, str]] = set()
        total = 0
        for index, occurrence in enumerate(occurrences):
            if index < dropped_before:
                continue
            key = occurrence.key
            if occurrence.folded and key is not None and key in seen:
                continue
            if key is not None:
                seen.add(key)
            total += occurrence.size
        return total

    def _plan_dropped_prefix(
        self,
        occurrences: list[_MediaOccurrence],
    ) -> int:
        """Return how many oldest occurrences the enforcing pass drops.

        The budget is spent on the *deduplicated* payload: a folded
        duplicate costs nothing, so media is only dropped once the
        distinct sources that actually reach the wire exceed the budget.
        The cut is the smallest prefix whose removal lets the surviving
        deduplicated payload fit — as much (newest) media as possible is
        kept.  The payload only shrinks as the cut grows, so the first
        fitting cut is the smallest.

        Every occurrence contributes its bytes to exactly one interval
        of candidate cuts: it is sent for every cut ``c`` in
        ``[lo, index]`` (``index`` is its own position, so it is part of
        the surviving suffix) and for nothing outside.  ``lo`` is 0,
        except for a folded duplicate whose key appears earlier in the
        history — that copy is re-inlined, and only then spends its
        bytes, once every earlier copy of its source was dropped, i.e.
        for cuts above the nearest earlier occurrence of its key.

        A single reverse scan resolves those intervals: when the scan
        reaches an occurrence, every folded copy of its key above it has
        been seen, so the occurrence closes their re-inflation interval
        at itself.  A difference array over the cut positions turns the
        intervals into the payload of every candidate cut, so the scan
        plus one forward prefix-sum pass plan the cut in O(n) where
        re-simulating the surviving suffix per candidate cut cost O(n^2)
        — about 2.1s for 4,000 media blocks (#8034 review).
        """
        count = len(occurrences)
        # ``deltas[cut]`` is the payload change when entering candidate
        # cut ``cut``; its prefix sums are the payloads of the surviving
        # suffixes.  Cuts range over ``0..count``, the empty suffix at
        # ``count`` costs nothing.
        deltas = [0] * (count + 1)
        # Folded duplicates, per key, whose nearest earlier same-key
        # occurrence the reverse scan has not reached yet.
        pending_folds: dict[tuple[str, str, str], list[int]] = {}
        for index in range(count - 1, -1, -1):
            size = occurrences[index].size
            # Default: the occurrence is sent for every cut up to and
            # including its own position.
            deltas[0] += size
            deltas[index + 1] -= size
            key = occurrences[index].key
            if key is None:
                continue
            pending = pending_folds.get(key)
            if pending:
                # *index* is the nearest earlier occurrence of this key:
                # every pending folded copy above it is re-inlined — and
                # charges its bytes — only for cuts beyond *index*, so
                # take it back off the cuts at and below *index*.
                for copy in pending:
                    deltas[0] -= occurrences[copy].size
                    deltas[index + 1] += occurrences[copy].size
                pending_folds.pop(key)
            if occurrences[index].folded:
                pending_folds.setdefault(key, []).append(index)
        # A cut may only fall between groups. Tiles cut from one image are
        # useless in part — dropping the first one sends a page whose top is
        # missing and nothing tells the model that. Only two occurrences that
        # carry the same non-empty group have to stay together; everything
        # else remains an ordinary boundary.
        boundaries = {0, count}
        for index in range(1, count):
            left = occurrences[index - 1].group
            right = occurrences[index].group
            if left is None or right is None or left != right:
                boundaries.add(index)

        payload = 0
        for cut in range(count + 1):
            payload += deltas[cut]
            if cut in boundaries and payload <= self.max_total_bytes:
                return cut
        return count

    def _placeholder_text(self, kind: str, size: int) -> str:
        return (
            f"[{kind} omitted from model context: local file is "
            f"{size} bytes, exceeds inline limit of "
            f"{self.max_bytes} bytes]"
        )

    def _placeholder_total_text(self, kind: str, inlined: int) -> str:
        return (
            f"[{kind} omitted from model context: this request already "
            f"inlines {inlined} bytes of media, exceeds the "
            f"{self.max_total_bytes}-byte per-request limit]"
        )

    def _placeholder(self, kind: str, size: int) -> dict[str, Any]:
        """Provider-shaped text placeholder for an oversized media block.

        Default shape (``{"type": "text", "text": ...}``) matches the
        OpenAI / Anthropic / DashScope wire formats; Gemini overrides this
        to its ``{"text": ...}`` part shape.
        """
        return {"type": "text", "text": self._placeholder_text(kind, size)}

    def _placeholder_total(self, kind: str, inlined: int) -> dict[str, Any]:
        """Placeholder for media dropped by the cumulative budget."""
        return {
            "type": "text",
            "text": self._placeholder_total_text(kind, inlined),
        }

    def _placeholder_dropped_text(self, kind: str) -> str:
        return (
            f"[{kind} omitted from model context: this request exceeds the "
            f"{self.max_total_bytes}-byte per-request limit; the oldest "
            f"media was dropped to keep the newest]"
        )

    def _placeholder_dropped(self, kind: str) -> dict[str, Any]:
        """Placeholder for the oldest media dropped to fit the budget.

        Unlike the running-budget placeholder this one carries no byte
        count: the dropped media was never inlined, so reporting how many
        bytes the request "already inlines" would be misleading.
        """
        return {
            "type": "text",
            "text": self._placeholder_dropped_text(kind),
        }

    def _maybe_cap(self, source: Any, kind: str) -> dict[str, Any] | None:
        """Return a placeholder dict if *source* exceeds the cap, else None.

        ``None`` means "no capping decision — defer to the base formatter".
        """
        if self.max_bytes <= 0:
            return None
        size = self._inline_media_size(source)
        if size is None or size <= self.max_bytes:
            return None
        return self._placeholder(kind, size)

    def _cap_media(self, source: Any, kind: str) -> dict[str, Any] | None:
        """Apply the per-file cap, then spend the per-request budget."""
        capped = self._maybe_cap(source, kind)
        if capped is not None:
            return capped
        return self._maybe_cap_total(source, kind)

    def _maybe_cap_total(
        self,
        source: Any,
        kind: str,
    ) -> dict[str, Any] | None:
        """Measure the media (first pass) or enforce the budget (second).

        The measuring pass records the occurrence — its dedup key, its
        size, and the fact that it *is* sent — without capping.  The
        enforcing pass replaces the planned ``dropped_before`` oldest
        occurrences with placeholders, so the budget is spent on the
        newest media.  The per-request ``remaining`` check stays as a
        backstop in case the two passes ever disagree.
        """
        budget = _request_media_budget.get()
        if budget is None:
            return None
        size = self._inline_media_size(source)
        if size is None:
            return None
        if budget.measuring:
            budget.occurrences.append(
                _MediaOccurrence(
                    key=media_dedup_key(source),
                    size=size,
                    folded=False,
                    group=_media_group_of(source),
                ),
            )
            return None
        index = budget.index
        budget.index += 1
        if index < budget.dropped_before:
            # This occurrence lies inside the dropped oldest prefix.
            return self._placeholder_dropped(kind)
        if size > budget.remaining:
            return self._placeholder_total(
                kind,
                self.max_total_bytes - budget.remaining,
            )
        budget.remaining -= size
        return None

    def _account_media_occurrence(
        self,
        source: Any,
        key: tuple[str, str, str] | None = None,
    ) -> None:
        """Account one media occurrence that is folded, not sent.

        A media block the formatter folds before the base formatter sees
        it — a duplicate of media already inlined into this request —
        becomes a short text placeholder: it takes a slot in the wire
        order but sends no payload bytes.  The measuring pass therefore
        records it with ``folded=True`` — payload nothing — while still
        occupying its occurrence slot, so the enforcing pass walks the
        same sequence.  A folded copy is only re-inlined when the budget
        dropped every earlier copy of its source; until then it costs
        the budget nothing.
        """
        budget = _request_media_budget.get()
        if budget is None:
            return
        size = self._inline_media_size(source)
        if size is None:
            return
        if budget.measuring:
            budget.occurrences.append(
                _MediaOccurrence(
                    key=(key if key is not None else media_dedup_key(source)),
                    size=size,
                    folded=True,
                    group=_media_group_of(source),
                ),
            )
        else:
            budget.index += 1

    def _unprepared_local_placeholder(
        self,
        source: Any,
        kind: str,
    ) -> dict[str, Any] | None:
        """Reject a local URL that bypassed asynchronous preparation."""
        if not isinstance(source, URLSource):
            return None
        if local_media_path(str(source.url)) is None:
            return None
        return self._placeholder_unprepared(kind)

    def _unprepared_remote_placeholder(
        self,
        source: Any,
        kind: str,
    ) -> dict[str, Any] | None:
        """Reject a remote URL that bypassed asynchronous preparation.

        Some base formatters download a remote URL while formatting: the
        OpenAI chat formatter downloads remote *audio* (the Chat
        Completions API has no URL form for audio, unlike images, which
        it passes through unchanged) and inlines it as base64.  The
        download is a synchronous ``requests.get`` inside the async
        ``format()`` call, so it blocks the event loop — and the bytes
        it fetches escape both inline-media budgets, which only measure
        the sources the formatter can size itself.

        A prepared source reaches the formatter as a ``Base64Source``:
        the asynchronous preparation stage downloaded it off the event
        loop and replaced the source in place.  A remote ``URLSource``
        therefore means the preparation stage did not run for this
        block, and the base formatter must not be allowed to download it
        synchronously.  Substitute a placeholder.
        """
        if not isinstance(source, URLSource):
            # A ``Base64Source`` carries its payload in memory: it was
            # prepared asynchronously and needs no I/O here.
            return None
        if local_media_path(str(source.url or "")) is not None:
            # A local file is rejected by ``_unprepared_local_placeholder``.
            return None
        return self._placeholder_unprepared_remote(kind)

    def _unprepared_file_placeholder(
        self,
        source: Any,
        kind: str,
    ) -> dict[str, Any] | None:
        """Reject a file source that bypassed asynchronous preparation.

        The OpenAI chat and Responses base formatters inline a file
        attachment (a PDF) as a base64 data URI: they read a local
        ``file://`` URL from disk and download every other URL with a
        synchronous ``requests.get``.  Both happen inside the async
        ``format()`` call, so they block the event loop — and the bytes
        they fetch escape both inline-media budgets, which only measure
        the sources the formatter can size itself.

        A prepared file reaches the formatter as a ``Base64Source``: the
        asynchronous preparation stage reads local files and downloads
        remote ones off the event loop and replaces the source in place.
        A ``URLSource`` therefore means the preparation stage did not run
        for this block, and the base formatter must not be allowed to
        read or download it synchronously.  Substitute a placeholder.
        """
        if not isinstance(source, URLSource):
            # A ``Base64Source`` carries its payload in memory: it was
            # prepared asynchronously and needs no I/O here.
            return None
        if local_media_path(str(source.url or "")) is not None:
            return self._placeholder_unprepared(kind)
        # A remote URL would be downloaded synchronously by the base
        # formatter, so it is reported as unavailable instead.
        return self._placeholder_unprepared_remote(kind)

    def _placeholder_unprepared(self, kind: str) -> dict[str, Any]:
        """Return a provider-shaped placeholder for unprepared media."""
        return {
            "type": "text",
            "text": (
                f"[{kind} unavailable to model: local media preparation "
                "was bypassed]"
            ),
        }

    def _placeholder_unprepared_remote(self, kind: str) -> dict[str, Any]:
        """Return a provider-shaped placeholder for unprepared remote media.

        The remote twin of :meth:`_placeholder_unprepared`: the base
        formatter would download the URL synchronously, so the media is
        reported as unavailable instead of blocking the event loop.
        """
        return {
            "type": "text",
            "text": (
                f"[{kind} unavailable to model: remote media preparation "
                "was bypassed]"
            ),
        }


class _CappingOpenAIFormatter(OpenAIChatFormatter, CappingFormatterMixin):
    """OpenAI formatter that caps oversized local image/audio media."""

    _qwenpaw_supports_reasoning_content_fallback: ClassVar[bool] = True

    async def format(self, *args: Any, **kwargs: Any) -> list:
        """Scope the media budget, then mark a stable prefix if opted in."""
        parent = super()
        msgs = args[0] if args else kwargs.get("msgs")
        result = await self._format_under_media_budget(
            lambda: parent.format(*args, **kwargs),
            msgs=msgs,
        )
        if self.enable_prompt_cache_breakpoint:
            return mark_stable_prefix(result, responses=False)
        return result

    def _format_file_source(
        self,
        source: URLSource | Base64Source,
        name: str | None,
    ) -> dict[str, Any]:
        """Cap PDF attachments through the same budget as other media.

        A PDF that bypassed the asynchronous preparation is *not* handed
        to the base formatter: the base formatter would read it from
        disk or download it synchronously inside ``format()``, blocking
        the event loop and escaping the inline-media budgets.
        """
        unprepared = self._unprepared_file_placeholder(source, "file")
        if unprepared is not None:
            return unprepared
        capped = self._cap_media(source, "file")
        if capped is not None:
            return capped
        return super()._format_file_source(source, name)

    def _format_image_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "image")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "image")
        if unprepared is not None:
            return unprepared
        return super()._format_image_source(source, extra)

    def _format_audio_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Cap audio media and refuse unprepared sources.

        The base formatter downloads a remote audio URL with a
        synchronous ``requests.get`` inside ``format()`` — the Chat
        Completions API has no URL form for audio, so it must be
        inlined as base64.  An audio source that bypassed the
        asynchronous preparation is therefore *not* handed to the base
        formatter: it would block the event loop and escape both
        inline-media budgets.
        """
        capped = self._cap_media(source, "audio")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "audio")
        if unprepared is not None:
            return unprepared
        unprepared_remote = self._unprepared_remote_placeholder(
            source,
            "audio",
        )
        if unprepared_remote is not None:
            return unprepared_remote
        return super()._format_audio_source(source, extra)


class _CappingAnthropicFormatter(
    AnthropicChatFormatter,
    CappingFormatterMixin,
):
    """Anthropic formatter that caps oversized image and PDF media."""

    async def format(self, msgs: list) -> list:
        """Scope the media budget to this request."""
        parent = super()
        return await self._format_under_media_budget(
            lambda: parent.format(msgs),
            msgs=msgs,
        )

    def _format_source(
        self,
        source: URLSource | Base64Source,
        block_type: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, block_type)
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, block_type)
        if unprepared is not None:
            return unprepared
        return super()._format_source(source, block_type, extra)


class _CappingGeminiFormatter(GeminiChatFormatter, CappingFormatterMixin):
    """Gemini formatter that caps oversized local media.

    Gemini handles every media kind through a single
    :meth:`_format_media_source`, and its text-part shape is ``{"text": ...}``
    (not the ``{"type": "text", ...}`` used by OpenAI/Anthropic/DashScope),
    so :meth:`_placeholder` is overridden accordingly.
    """

    async def format(self, msgs: list) -> list:
        """Scope the media budget to this request."""
        parent = super()
        return await self._format_under_media_budget(
            lambda: parent.format(msgs),
            msgs=msgs,
        )

    def _placeholder(self, kind: str, size: int) -> dict[str, Any]:
        return {"text": self._placeholder_text(kind, size)}

    def _placeholder_total(self, kind: str, inlined: int) -> dict[str, Any]:
        return {"text": self._placeholder_total_text(kind, inlined)}

    def _placeholder_dropped(self, kind: str) -> dict[str, Any]:
        return {"text": self._placeholder_dropped_text(kind)}

    def _placeholder_unprepared(self, kind: str) -> dict[str, Any]:
        return {
            "text": (
                f"[{kind} unavailable to model: local media preparation "
                "was bypassed]"
            ),
        }

    def _format_media_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "media")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "media")
        if unprepared is not None:
            return unprepared
        return super()._format_media_source(source, extra)


class _CappingDashScopeFormatter(
    DashScopeChatFormatter,
    CappingFormatterMixin,
):
    """DashScope formatter capping oversized local image/video/audio media."""

    _qwenpaw_supports_reasoning_content_fallback: ClassVar[bool] = True

    async def format(self, msgs: list) -> list:
        """Scope the media budget to this request."""
        parent = super()
        return await self._format_under_media_budget(
            lambda: parent.format(msgs),
            msgs=msgs,
        )

    def _format_video_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "video")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "video")
        if unprepared is not None:
            return unprepared
        return super()._format_video_source(source, extra)

    def _format_image_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "image")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "image")
        if unprepared is not None:
            return unprepared
        return super()._format_image_source(source, extra)

    def _format_audio_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "audio")
        if capped is not None:
            return capped
        # Local files reach the formatter as Base64Source via the async
        # media preparation; a still-local URLSource means prep did not
        # run, and the sync formatter must not read disk to recover.
        unprepared = self._unprepared_local_placeholder(source, "audio")
        if unprepared is not None:
            return unprepared
        # TODO: Remove this workaround after AgentScope formats DashScope
        # Base64Source audio data with its media type and format aliases.
        if isinstance(source, Base64Source):
            media_type = source.media_type
            provider_format = _DASHSCOPE_AUDIO_FORMAT_BY_MIME.get(media_type)
            if provider_format is None:
                raise ValueError(
                    f"Unsupported DashScope audio MIME type: {media_type}",
                )
            return {
                "type": "input_audio",
                "input_audio": {
                    "data": (f"data:{media_type};base64,{source.data}"),
                    "format": provider_format,
                },
                **(extra or {}),
            }
        return super()._format_audio_source(source, extra)


class _CappingOpenAIResponseFormatter(
    OpenAIResponseFormatter,
    CappingFormatterMixin,
):
    """OpenAI Responses API formatter that caps oversized local media."""

    async def format(self, *args: Any, **kwargs: Any) -> list:
        """Scope the media budget, then apply Responses breakpoints."""
        parent = super()
        msgs = args[0] if args else kwargs.get("msgs")
        result = await self._format_under_media_budget(
            lambda: parent.format(*args, **kwargs),
            msgs=msgs,
        )
        if self.enable_prompt_cache_breakpoint:
            return mark_stable_prefix(result, responses=True)
        return result

    def _placeholder(self, kind: str, size: int) -> dict[str, Any]:
        # Responses API uses ``input_text`` / ``output_text`` — not the
        # generic ``text`` type used by Chat Completions.  Capped media
        # almost always comes from user messages, so ``input_text`` is
        # the correct type here.
        return {
            "type": "input_text",
            "text": self._placeholder_text(kind, size),
        }

    def _placeholder_total(self, kind: str, inlined: int) -> dict[str, Any]:
        return {
            "type": "input_text",
            "text": self._placeholder_total_text(kind, inlined),
        }

    def _placeholder_dropped(self, kind: str) -> dict[str, Any]:
        return {
            "type": "input_text",
            "text": self._placeholder_dropped_text(kind),
        }

    def _placeholder_unprepared(self, kind: str) -> dict[str, Any]:
        return {
            "type": "input_text",
            "text": (
                f"[{kind} unavailable to model: local media preparation "
                "was bypassed]"
            ),
        }

    def _placeholder_unprepared_remote(self, kind: str) -> dict[str, Any]:
        return {
            "type": "input_text",
            "text": (
                f"[{kind} unavailable to model: remote media preparation "
                "was bypassed]"
            ),
        }

    def _format_image_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        capped = self._cap_media(source, "image")
        if capped is not None:
            return capped
        unprepared = self._unprepared_local_placeholder(source, "image")
        if unprepared is not None:
            return unprepared
        return super()._format_image_source(source, extra)

    def _format_audio_source(
        self,
        source: URLSource | Base64Source,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Refuse an unprepared audio source.

        The Responses API does not support audio input, so the base
        formatter skips audio blocks before this hook runs.  The guard is
        here so the inherited base hook — which downloads a remote audio
        URL synchronously — can never run, whichever path reaches it.
        """
        unprepared = self._unprepared_local_placeholder(source, "audio")
        if unprepared is not None:
            return unprepared
        unprepared_remote = self._unprepared_remote_placeholder(
            source,
            "audio",
        )
        if unprepared_remote is not None:
            return unprepared_remote
        return super()._format_audio_source(source, extra)

    def _format_file_source(
        self,
        source: URLSource | Base64Source,
        name: str | None,
    ) -> dict[str, Any]:
        """Cap PDF attachments through the same budget as other media.

        A PDF that bypassed the asynchronous preparation is *not* handed
        to the base formatter: the base formatter would read it from
        disk or download it synchronously inside ``format()``, blocking
        the event loop and escaping the inline-media budgets.
        """
        unprepared = self._unprepared_file_placeholder(source, "file")
        if unprepared is not None:
            return unprepared
        capped = self._cap_media(source, "file")
        if capped is not None:
            return capped
        return super()._format_file_source(source, name)
