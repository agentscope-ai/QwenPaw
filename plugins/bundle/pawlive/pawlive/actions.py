# -*- coding: utf-8 -*-
"""Run the latest accepted local action against its selected window."""

import asyncio
from collections import Counter, deque
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass, replace
from functools import partial
from time import monotonic

from .client import NativeError
from .instructions import Command
from .planner import VisualPlanner, same_controls, stream_text
from .routing import LaunchApp, Local, Plan, PreviousWindow, SwitchWindow
from .scheduler import Frame, Progress, RouteInput
from .tracking import (
    TESSERACT,
    changed_region,
    region_has_color,
    region_has_text,
    region_sequence,
    region_signature,
    relative_region,
)

LOST_CONNECTION = {
    "native_connection_lost",
    "invalid_native_response",
    "pawlive_helper_unavailable",
}


@dataclass(frozen=True)
class Window:
    grant: str
    app: str
    title: str
    scope: str = "local"
    alias: str | None = None
    source: dict | None = None

    def display(self) -> dict:
        return {"app": self.app, "title": self.title}


@dataclass(frozen=True)
class Preview:
    version: int
    grant: str


@dataclass(frozen=True)
class Job:
    version: int
    tick: int
    text_length: int
    decision: Local | Plan
    request: str
    frame: Frame | None = None


@dataclass
class Action:
    id: int
    job: Job
    description: dict
    target: Window | None
    scope: str = "local"
    phase: str = "queued"
    proposed_app: str | None = None
    launch_choice: asyncio.Future | None = None
    launch_receipt: dict | None = None
    write_requested: bool = False
    elapsed_ms: int = 0

    @property
    def version(self):
        return self.job.version

    def display(self) -> dict:
        return {
            "action_id": self.id,
            "version": self.version,
            "source_tick": self.job.tick,
            "action": self.description,
        }


class LocalExecutor:
    def __init__(
        self,
        client_factory,
        changed,
        open_planner=None,
        planner_model_id="",
        *,
        hedge_planner=False,
        recovery=None,
        navigation=None,
        window_rules=None,
        foreground=False,
        refocus_once=False,
        background_fields=False,
        min_window_width=None,
        record_frames=False,
        window_audio=None,
        window_frames=None,
        external_timeout_s=None,
        trace=None,
    ):
        self._factory = client_factory
        self._foreground = foreground
        self._refocus_once = foreground and refocus_once
        self._background_fields = foreground and background_fields
        self._min_width = min_window_width
        self._deferred_focus = None
        self._record_frames = record_frames
        self._changed = changed
        self.version = 0
        self._offered = 0
        self._action_id = 0
        self._open_planner = open_planner
        self._planner_model_id = planner_model_id
        self._hedge_planner = hedge_planner
        self._recovery = recovery
        self._navigation = navigation
        self._planner = None
        self._window_rules = (
            None
            if window_rules is None
            else tuple(
                (app.strip().casefold(), title.strip().casefold())
                for app, title in window_rules
            )
        )
        self._trace = trace
        self.window_audio = window_audio
        self.window_frames = window_frames
        self._external_timeout_s = external_timeout_s
        self.find_app = None
        self.suggest_app = None
        self.latest_view = None
        self.last_write_at = None
        self._plan = None
        self._job = None
        self._stop_version = asyncio.Event()
        self._last_event_time = None
        self._held_grant = None
        self._closed = False
        self._client = None
        self._connected = False
        self._queue: Job | Preview | None = None
        self._preview = None
        self._queued_action: Action | None = None
        self._running: Action | None = None
        self._wake = asyncio.Event()
        self._current: Window | None = None
        self._previous: Window | None = None
        self._armed = False
        self._recent: deque = deque(maxlen=3)

    def prefetch(self):
        """Use the serial native worker while routing the prepared request."""
        if self._armed and self._current and self._current.scope == "visual":
            self._queue = Preview(self.version, self._current.grant)
            self._wake.set()

    def window_source(self):
        return self._current.source if self._armed and self._current else None

    def history_target(self):
        source = (
            self.window_source() if self.window_frames is not None else None
        )
        if source and (
            self._window_rules is None
            or self._matches_rule(self._current.app, self._current.title)
        ):
            return (self.version, self._current.grant), source
        return None

    def _audio_source(self):
        if self.window_audio is None:
            return None
        source = self.window_source()
        if source and self._matches_rule(
            self._current.app,
            self._current.title,
        ):
            return self.version, self._current.grant, source
        return None

    def add_window_audio(self, end_ms, pcm):
        if source := self._audio_source():
            self.window_audio.append(source, end_ms, pcm)

    def offer(
        self,
        packet: RouteInput,
        decision: Local | Plan,
        request: str = "",
    ) -> bool:
        version = packet.progress.task_version
        if self._closed or version != self.version or version <= self._offered:
            return False
        self._offered = version
        if isinstance(decision, Local) and isinstance(
            decision.action,
            (LaunchApp, SwitchWindow, PreviousWindow),
        ):
            self._armed = False
        self._queue = Job(
            version,
            packet.tick,
            len(packet.speech.text),
            decision,
            request,
            packet.current,
        )
        if isinstance(decision, Local):
            self._queued_action = self._action(
                self._queue,
                decision.action.model_dump(exclude_none=True),
                "visual"
                if self._open_planner and packet.speech.pending
                else "local",
            )
        self._wake.set()
        self._changed()
        return True

    def _action(self, job, description, scope="local"):
        self._action_id += 1
        return Action(
            self._action_id,
            job,
            description,
            self._current if self._armed else None,
            scope,
        )

    def report_plan(self, **fields):
        if self._job:
            fields.setdefault("version", self._job.version)
        self._plan = {**(self._plan or {}), **fields}
        self._changed()

    def invalidate(self, *, prepared=False):
        self.version += 1
        self._preview = None
        self._held_grant = None
        if not prepared and self._deferred_focus:
            # A cancelled preview never acquired focus. Require a fresh
            # selection rather than reusing it as an active target.
            self._armed = False
            self._deferred_focus = None
        if self._connected:
            try:
                self._client.advance_local(self.version)
            except NativeError:
                self._connected = False
                self._forget_targets()
        self._stop_version.set()
        if self._planner:
            self._planner.invalidate()
        self._queue = None
        if self._queued_action:
            self._record(self._queued_action, "stale_action")
            self._queued_action = None
        if self._plan and self._plan["phase"] not in {
            "done",
            "model_done",
            "blocked",
            "cancelled",
        }:
            self.report_plan(phase="cancelled", reason="stale_action")
        if (
            self._running
            and (choice := self._running.launch_choice) is not None
        ):
            choice.cancel()
        self._changed()

    def confirm_launch(self, action_id, confirmed) -> bool:
        action = self._running
        if (
            self._closed
            or action is None
            or action.id != action_id
            or action.version != self.version
            or action.launch_choice is None
            or action.launch_choice.done()
        ):
            return False
        action.launch_choice.set_result(confirmed)
        return True

    def snapshot(self) -> dict:
        action = self._queued_action or self._running
        pending = None
        if action and action.version == self.version:
            pending = {
                **action.display(),
                "phase": action.phase,
                "text_length": action.job.text_length,
            }
            if action.proposed_app:
                pending["proposed_app"] = action.proposed_app
        return {
            "version": self.version,
            "target": (
                self._current.display()
                if self._current and self._armed
                else None
            ),
            "pending": pending,
            "planner": self._plan,
            "recent": sorted(
                self._recent,
                key=lambda result: result["action_id"],
                reverse=True,
            ),
        }

    def progress(self) -> Progress:
        def summary(result):
            action = result["action"]
            return {
                "action": action["type"],
                "direction": action.get("direction"),
                **{
                    key: result[key] for key in ("dispatch", "effect", "error")
                },
            }

        snap = self.snapshot()
        pending = snap["pending"]
        current = self._current if self._armed else None
        return Progress(
            task_version=self.version,
            active_app=current.app if current else None,
            active_alias=current.alias if current else None,
            executed=tuple(
                summary(r) for r in snap["recent"] if r["effect"] == "verified"
            ),
            in_flight=(
                ((pending["action"]["type"], pending["phase"]),)
                if pending
                else (
                    (("plan", self._plan["phase"]),)
                    if self._plan
                    and self._job
                    and self._job.version == self.version
                    and isinstance(self._job.decision, Plan)
                    else ()
                )
            ),
            last_result=summary(snap["recent"][0]) if snap["recent"] else None,
        )

    def _record(self, action: Action, error=None, receipt=None):
        if any(item["action_id"] == action.id for item in self._recent):
            return
        if (
            self._trace
            and receipt
            and receipt.get("dispatch") in {"sent", "unknown"}
        ):
            self.last_write_at = monotonic()
        self._recent.append(
            {
                **action.display(),
                "target": action.target.display() if action.target else None,
                "elapsed_ms": action.elapsed_ms,
                **(
                    receipt
                    or {
                        "dispatch": "none",
                        "effect": "not_applicable",
                        "error": error,
                    }
                ),
            },
        )

    def check_job(self, item: Action | Job | Preview):
        if self._closed or item.version != self.version:
            raise NativeError("stale_action")

    def _forget_targets(self):
        self._current = self._previous = None
        self._armed = False

    async def _close_client(self):
        self._connected = False
        client, self._client = self._client, None
        if client:
            await client.close()

    async def _request(
        self,
        item: Action | Job | Preview,
        method: str,
        *,
        write=False,
        **params,
    ) -> dict:
        self.check_job(item)
        if not self._connected:
            await self._close_client()
            self.check_job(item)
            self._client = self._factory()
            await self._client.start()
            self.check_job(item)
            modes = await self._client.request(
                "begin_local",
                foreground=self._foreground,
            )
            if self._foreground and not modes.get("foreground"):
                raise NativeError("foreground_unavailable")
            if self._background_fields and not modes.get("background_fields"):
                raise NativeError("background_fields_unavailable")
            if self._min_width and not modes.get("fit_width"):
                raise NativeError("resize_unsupported")
            self._connected = True
            self._client.advance_local(self.version)
            self.check_job(item)
        if write:
            await self._activate_prepared(item, params.get("grant"))
            item.write_requested = True
        try:
            return await self._client.request(
                method,
                version=item.version,
                **params,
            )
        except NativeError as exc:
            if str(exc) in LOST_CONNECTION:
                self._forget_targets()
                await self._close_client()
            raise

    def _matches_rule(self, app, title=None):
        return any(
            app.casefold() == name
            and (title is None or not expected or title.casefold() == expected)
            for name, expected in self._window_rules
        )

    def _target_candidate(self, items):
        if self._window_rules is not None:
            matches = [
                item
                for item in items
                if self._matches_rule(item["app"], item["title"])
            ]
            if len(matches) != 1:
                raise NativeError("window_not_uniquely_allowed")
            return matches[0]
        if len({item.get("bundle") for item in items}) > 1:
            raise NativeError("ambiguous_app")
        return items[0]

    async def _confirm_inferred_app(self, action, app):
        self.check_job(action)
        action.phase, action.proposed_app = "confirm_launch", app
        choice = (
            action.launch_choice
        ) = asyncio.get_running_loop().create_future()
        self._changed()
        try:
            async with asyncio.timeout(30):
                await asyncio.wait((choice,))
            self.check_job(action)
            if not choice.result():
                raise NativeError("app_launch_declined")
        except TimeoutError as exc:
            raise NativeError("app_launch_timeout") from exc
        finally:
            choice.cancel()
            action.phase, action.proposed_app, action.launch_choice = (
                "running",
                None,
                None,
            )
            self._changed()

    async def _infer_app(self, action, app):
        if self._window_rules:
            names = {
                name
                for name, _ in self._window_rules
                if name.endswith(" " + app.casefold())
            }
            if len(names) == 1:
                return names.pop(), "allowed_window"
        if self.suggest_app:
            catalog = (await self._request(action, "list_local_apps"))["apps"]
            self.check_job(action)
            try:
                candidate = await self.suggest_app(app, catalog)
            except Exception as exc:
                raise NativeError("app_inference_failed") from exc
            self.check_job(action)
            if candidate:
                return candidate["id"], "catalog"
        frame = action.job.frame
        if self.find_app and frame:
            if self._trace:
                self._trace(
                    "app_lookup",
                    {"app": app, "source": "screenshot", "frame": frame.seq},
                )
            alias = await self.find_app(app, frame)
            self.check_job(action)
            if alias and alias.casefold() != app.casefold():
                return alias, "screenshot"
        return None, None

    async def _launch(self, action, app, scope):
        source = "system"
        try:
            found = await self._request(action, "find_local_app", app=app)
        except NativeError as exc:
            if str(exc) != "app_not_found":
                raise
            self.check_job(action)
            alias, source = await self._infer_app(action, app)
            if not alias:
                raise
            found = await self._request(action, "find_local_app", app=alias)
        self.check_job(action)
        if self._trace:
            self._trace(
                "app_lookup",
                {"app": app, "matched_app": found["app"], "source": source},
            )
        if self._window_rules is not None and not self._matches_rule(
            found["app"],
        ):
            raise NativeError("app_not_allowed")
        if source != "system":
            await self._confirm_inferred_app(action, found["app"])
        result = await self._request(
            action,
            "launch_local",
            write=True,
            **scope,
        )
        action.launch_receipt = receipt = result["receipt"]
        self.check_job(action)
        if receipt["error"]:
            raise NativeError(receipt["error"])
        items = result["candidates"]
        if receipt["dispatch"] != "sent" or len(items) > 1:
            return items
        # Cold starts may show a splash window, no window, then the document.
        # Re-list the same bundle without ever repeating the launch.
        if items:
            bundle = items[0].get("bundle")
        elif action.scope == "visual":
            catalog = await self._request(action, "list_local_apps")
            bundles = {
                entry["bundle"]
                for entry in catalog["apps"]
                if entry["app"] == found["app"]
            }
            bundle = bundles.pop() if len(bundles) == 1 else None
        else:
            return items
        for delay in (100, 200, 400, 800, 1000):
            if not bundle or len(items) > 1:
                break
            if items and (
                self._window_rules is None
                or self._matches_rule(items[0]["app"], items[0]["title"])
            ):
                break
            await self.wait(action, delay)
            result = await self._request(
                action,
                "resolve_local",
                app=bundle,
                **scope,
            )
            items = result["candidates"]
            if any(w["bundle"] != bundle for w in items):
                raise NativeError("target_changed")
        return items

    async def _select(
        self,
        action: Action,
        request: LaunchApp | SwitchWindow | PreviousWindow | None,
    ) -> dict:
        if isinstance(request, PreviousWindow):
            if self._previous is None:
                raise NativeError("no_previous_window")
            action.target = self._previous
            grant = self._previous.grant
        else:
            if request is None:
                raise NativeError("target_required")
            query = request.model_dump(exclude={"type"}, exclude_none=True)
            if action.scope == "visual":
                query["scope"] = action.scope
            # Never leave an earlier window armed after a failed switch.
            self._armed = False
            action.target = None
            result = await self._request(action, "resolve_local", **query)
            self.check_job(action)
            items = result["candidates"]
            scope = {"scope": action.scope} if action.scope == "visual" else {}
            can_launch = isinstance(request, LaunchApp) or (
                action.scope == "visual"
                and isinstance(request, SwitchWindow)
                and not request.title
            )
            if not items and can_launch:
                items = await self._launch(action, request.app, scope)
                if not items and isinstance(request, LaunchApp) and not scope:
                    return action.launch_receipt
            if not items:
                raise NativeError("window_not_found")
            grant = await self._bind(
                action,
                self._target_candidate(items),
                **scope,
            )
        defer = (
            self._foreground
            and action.scope == "visual"
            and isinstance(
                action.job.decision,
                Local,
            )
        )
        result = await self._request(
            action,
            "use_local",
            grant=grant,
            action={
                "type": "check",
                **({"defer_focus": True} if defer else {}),
            },
        )
        self.check_job(action)
        if self._window_rules is not None and not self._matches_rule(
            result["app"],
            result["title"],
        ):
            raise NativeError("window_not_uniquely_allowed")
        self._deferred_focus = grant if defer else None
        known = next(
            (
                w
                for w in (self._current, self._previous)
                if w and w.grant == grant
            ),
            None,
        )
        scope = (
            "visual"
            if action.scope == "visual" or known and known.scope == "visual"
            else "local"
        )
        alias = (
            request.app
            if isinstance(request, (LaunchApp, SwitchWindow))
            else known.alias
            if known
            else None
        )
        target = action.target = Window(
            grant,
            result["app"],
            result["title"],
            scope,
            alias,
            result.get("source"),
        )
        if self._current is None or self._current.grant != grant:
            self._previous = self._current
        self._current = target
        self._armed = True
        if (
            action.launch_receipt
            and action.launch_receipt["dispatch"] == "sent"
        ):
            return {**action.launch_receipt, "window_selected": True}
        return result["receipt"]

    async def _bind(self, action, chosen, **scope):
        if chosen.get("grant"):
            return chosen["grant"]
        result = await self._request(
            action,
            "bind_local",
            candidate=chosen["candidate"],
            **scope,
        )
        self.check_job(action)
        return result["grant"]

    async def _windows(self, item, target):
        result = await self._request(
            item,
            "resolve_local",
            app=target.app,
            scope="visual",
        )
        self.check_job(item)
        return result["candidates"]

    async def _follow_new_window(self, job, origin, before):
        """Follow a single newly created sibling without taking foreground focus."""

        # Candidate tokens expire on every resolve. Grants are stable, but
        # unbound siblings can only be distinguished by their exact titles.
        def identity(window):
            return window["bundle"], window.get("grant"), window["title"]

        old = Counter(map(identity, before))
        bundle = next(
            w["bundle"] for w in before if w.get("grant") == origin.grant
        )
        for delay in (80, 180, 400, 600):
            await self.wait(job, delay)
            windows = await self._windows(job, origin)
            current = Counter(map(identity, windows))
            if current == old:
                continue
            self._armed = False
            siblings = [w for w in windows if identity(w) not in old]
            if (
                not old <= current
                or len(siblings) != 1
                or len(windows) != len(before) + 1
            ):
                raise NativeError("window_not_uniquely_allowed")
            child = self._target_candidate(siblings)
            if (
                child.get("grant")
                or child["bundle"] != bundle
                or child["app"] != origin.app
            ):
                raise NativeError("target_changed")
            grant = await self._bind(job, child, scope="visual")
            self._previous = origin
            self._current = replace(origin, grant=grant, title=child["title"])
            self._armed = True
            self._changed()
            return

    async def _execute(self, action: Action, request) -> dict:
        if (
            isinstance(request, LaunchApp)
            and request.app.casefold() not in action.job.request.casefold()
        ):
            raise NativeError("target_not_requested")
        if isinstance(request, (LaunchApp, SwitchWindow, PreviousWindow)):
            return await self._select(action, request)
        if (
            not self._armed
            or action.target is None
            or action.target != self._current
        ):
            raise NativeError("target_required")
        result = await self._request(
            action,
            "use_local",
            grant=action.target.grant,
            write=True,
            action=request.model_dump(),
        )
        action.target = replace(
            action.target,
            app=result["app"],
            title=result["title"],
        )
        if (
            action.version == self.version
            and self._current
            and self._current.grant == action.target.grant
        ):
            self._current = action.target
        return result["receipt"]

    async def _perform(self, action, perform) -> dict:
        clock = asyncio.get_running_loop().time
        start = clock()
        action.phase = "running"
        self._running = action
        self._changed()
        receipt = None
        try:
            receipt = await perform(action)
        except (NativeError, KeyError, TypeError, ValueError, OSError) as exc:
            error = (
                str(exc)
                if isinstance(exc, NativeError)
                else "invalid_native_response"
            )
            if error in LOST_CONNECTION:
                self._forget_targets()
                await self._close_client()
            if (
                error in {"target_changed", "window_not_found"}
                and action.target
            ):
                if action.target == self._previous:
                    self._previous = None
                if action.target == self._current:
                    self._current, self._armed = None, False
            unknown = action.write_requested and error in LOST_CONNECTION
            receipt = {
                "dispatch": "unknown" if unknown else "none",
                "effect": "unverified" if unknown else "not_applicable",
                "error": error,
            }
            if (
                action.launch_receipt
                and action.launch_receipt["dispatch"] != "none"
            ):
                receipt = {
                    **action.launch_receipt,
                    "effect": "unverified",
                    "error": error,
                }
        finally:
            # finish() classifies a write cancelled before the helper replies.
            if receipt is not None:
                action.elapsed_ms = round(1000 * (clock() - start))
                self._record(action, receipt=receipt)
                self._running = None
                self._changed()
        return receipt

    async def _activate_prepared(self, item, grant):
        """Activate only on a committed plan or local action, never a preview."""
        if grant and grant == self._deferred_focus:
            await self._focus(item, grant)

    async def _focus(self, item, grant):
        await self._request(
            item,
            "use_local",
            grant=grant,
            action={"type": "check"},
        )
        self.check_job(item)
        # Activation can change the focused editor and the active panel.
        # Discard the entire preview, including its AX references.
        self._deferred_focus = self._preview = None

    async def _read_view(self, item: Preview, pixels_only=False):
        return await self._request(
            item,
            "observe_local",
            grant=item.grant,
            pixels_only=pixels_only,
        )

    async def observe(self, job, *, pixels_only=False):
        self.check_job(job)
        if not self._armed or self._current is None:
            raise NativeError("target_required")
        item = Preview(job.version, self._current.grant)
        await self._activate_prepared(item, item.grant)
        cached, self._preview = self._preview, None
        # A live resize can invalidate several captures in a row. Extend
        # retries only for an unstable frame on the same grant, never a write.
        delays = (0, 60, 160, 320, 420, 600)
        for delay in delays:
            if delay:
                await self.wait(job, delay)
            try:
                if (
                    not delay
                    and not pixels_only
                    and cached
                    and cached[0] == item
                    and monotonic() - cached[1] < 1
                ):
                    view = cached[2]
                    observed_at = cached[1]
                else:
                    view = await self._read_view(item, pixels_only)
                    observed_at = monotonic()
                self.check_job(job)
            except NativeError as exc:
                if self._trace:
                    self._trace(
                        "observation_error",
                        {"reason": str(exc), "after_wait_ms": delay},
                    )
                if delay == delays[-1] or not (
                    str(exc) == "stale_frame"
                    or delay < 320
                    and str(exc)
                    in {"capture_failed", "target_changed", "window_not_found"}
                ):
                    raise
            else:
                if view["captured_us"] >= (self._last_event_time or 0):
                    # Navigation can change the title without changing the grant.
                    if (
                        "title" in view
                        and view["title"] != self._current.title
                    ):
                        self._current = replace(
                            self._current,
                            title=view["title"],
                        )
                    if self._trace and view.get("jpeg"):
                        evidence = {
                            key: view[key]
                            for key in (
                                "jpeg",
                                "frame",
                                "width",
                                "height",
                                "captured_us",
                                "app",
                                "title",
                            )
                            if key in view
                        }
                        evidence.update(source="window", version=job.version)
                        self.latest_view = monotonic(), evidence
                        self._trace(
                            "observation",
                            {
                                **{
                                    key: value
                                    for key, value in evidence.items()
                                    if key != "jpeg" or self._record_frames
                                },
                                "controls": [
                                    {
                                        key: control[key]
                                        for key in (
                                            "ref",
                                            "role",
                                            "actions",
                                            "min",
                                            "max",
                                        )
                                        if key in control
                                    }
                                    for control in view.get("controls", ())
                                ],
                                "surface": view.get("surface"),
                                "change": view.get("change"),
                                "focus_ref": view.get("focus_ref"),
                                "prefetched": bool(
                                    cached and view is cached[2],
                                ),
                                "truncated": view.get("truncated"),
                                "focus_role": view.get("focus_role"),
                            },
                        )
                    view = {
                        **view,
                        "app_alias": self._current.alias,
                        "background": not self._foreground,
                    }
                    if not pixels_only and (source := self._audio_source()):
                        view["sound_revision"] = self.window_audio.revision
                        view["window_audio"] = self.window_audio.snapshot(
                            source,
                        )
                    if (
                        not pixels_only
                        and not view.get("surface")
                        and (target := self.history_target())
                    ):
                        scope, _ = target
                        view["history_cursor"] = scope, observed_at
                        view["cue_keys"] = (
                            view.get("coordinate_available", True)
                            and not view.get("pointer_held")
                            and not view.get("truncated")
                            and view.get("focus_role")
                            not in {
                                "AXTextField",
                                "AXTextArea",
                                "AXComboBox",
                                "AXSpinButton",
                            }
                        )
                        if TESSERACT and view["cue_keys"]:
                            view["text_cues"] = True
                        if view.get("window_audio"):
                            view["sound_frames"] = self.window_frames.around(
                                scope,
                                self.window_audio.onset_at,
                            )
                    return view
        raise NativeError("capture_failed")

    async def wait(self, job, ms):
        try:
            await asyncio.wait_for(self._stop_version.wait(), ms / 1000)
        except TimeoutError:
            pass
        self.check_job(job)

    async def listen(self, job, ms, revision):
        self.check_job(job)
        if self.window_audio.revision > revision:
            return True
        self.window_audio.onset.clear()
        return await self._wait_for_read(job, self.window_audio.onset, ms)

    async def _wait_for_read(self, job, signal, ms):
        tasks = (
            asyncio.create_task(signal.wait()),
            asyncio.create_task(self.wait(job, ms)),
        )
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.check_job(job)
        return signal.is_set()

    async def watch_frames(self, job, view, bounds, until):
        region = relative_region(view, bounds)
        baseline = await asyncio.to_thread(
            region_signature,
            view["jpeg"],
            region,
        )

        def first_change(frames):
            for index, (_, jpeg) in enumerate(frames):
                if changed_region(baseline, region_signature(jpeg, region)):
                    sequence = region_sequence(frames[index:], region)
                    return sequence or jpeg, sequence is not None

        return await self._pick_window_frame(job, view, until, first_change)

    async def wait_for_activity(self, job, view, ms):
        """Wait locally when the planner keeps polling an unchanged view."""
        until = monotonic() + ms / 1000
        bounds = (0, 0, view["width"], view["height"])
        watchers = [self.watch_frames(job, view, bounds, until)]
        if "sound_revision" in view:
            watchers.append(self.listen(job, ms, view["sound_revision"]))
        tasks = tuple(map(asyncio.create_task, watchers))
        try:
            for event in asyncio.as_completed(tasks):
                if signal := await event:
                    return signal if isinstance(signal, tuple) else None
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.wait(job, max(0, 1000 * (until - monotonic())))
        return None

    async def _pick_window_frame(self, job, view, until, pick):
        history = self.window_frames
        scope, after = view["history_cursor"]
        while True:
            self.check_job(job)
            history.changed.clear()
            if samples := history.after(scope, after):
                after = samples[-1][0]
                hit = await asyncio.to_thread(pick, samples)
                self.check_job(job)
                if hit:
                    return hit
            remaining = until - monotonic()
            if remaining <= 0 or not history.fresh(scope):
                return None
            await self._wait_for_read(
                job,
                history.changed,
                min(400, remaining * 1000),
            )

    async def wait_for_cue(self, job, view, args, until):
        condition = args["signal"]
        if condition == "sound":
            audio = self.window_audio
            if not self._audio_source() or not await self.listen(
                job,
                max(0, (until - monotonic()) * 1000),
                audio.revision,
            ):
                return None
            if audio.onset_at is None:
                return None
            return await self._confirm_cue(
                job,
                view,
                min(until, audio.onset_at + 0.3),
            )

        bounds = tuple(args[key] for key in ("x", "y", "x2", "y2"))
        region = relative_region(view, bounds)
        if condition == "change":
            baseline = await asyncio.to_thread(
                region_signature,
                view["jpeg"],
                region,
            )

            def matches(image):
                return changed_region(
                    baseline,
                    region_signature(image, region),
                    min_pixels=120,
                )

            scope, observed_at = view["history_cursor"]
            before = [
                image
                for at, image in self.window_frames.after(
                    scope,
                    observed_at - 0.5,
                )
                if at < observed_at
            ]
            if before and await asyncio.to_thread(
                lambda: any(map(matches, before)),
            ):
                if self._trace:
                    self._trace("cue_region_moving", {"region": bounds})
                return None

        else:
            matches = (
                partial(region_has_text, bounds=region, label=args["text"])
                if condition == "text"
                else partial(
                    region_has_color,
                    bounds=region,
                    color=bytes.fromhex(condition),
                )
            )
            if await asyncio.to_thread(matches, view["jpeg"]):
                return None

        def newest(frames):
            _, jpeg = frames[-1]
            return matches(jpeg)

        if not await self._pick_window_frame(job, view, until, newest):
            return None
        fresh = await self._confirm_cue(job, view, until)
        if (
            fresh
            and await asyncio.to_thread(matches, fresh["jpeg"])
            and monotonic() < until
        ):
            return {**fresh, "cue_region": bounds}
        return None

    async def _confirm_cue(self, job, view, until):
        if monotonic() >= until:
            return None
        fresh = await self.observe(job)
        if (
            fresh.get("cue_keys")
            and fresh["history_cursor"][0] == view["history_cursor"][0]
            and (fresh["width"], fresh["height"])
            == (view["width"], view["height"])
            and fresh.get("focus_ref") == view.get("focus_ref")
            and fresh.get("focus_role") == view.get("focus_role")
            and monotonic() < until
        ):
            return fresh
        return None

    def _named_target(self, job, app, title, *, initial=False):
        text = job.request.casefold()
        if app and app.casefold() not in text:
            if initial:
                return None
            raise NativeError("target_not_requested")
        if title and title.casefold() not in text:
            if not initial:
                raise NativeError("target_not_requested")
            title = None
        return (
            SwitchWindow(type="switch_window", app=app, title=title)
            if app
            else None
        )

    async def _choose_visual(self, job, request):
        action = self._action(job, {"type": "switch_window"}, "visual")
        receipt = await self._perform(
            action,
            lambda item: self._select(item, request),
        )
        if receipt["error"]:
            raise NativeError(receipt["error"])
        return receipt

    def _rechecked(self, event, action, view, fresh):
        stable = not fresh.get("truncated") and same_controls(view, fresh)
        if self._trace:
            self._trace(event, {"action_id": action.id, "stable": stable})
        return stable

    async def execute_step(self, job, view, step):
        self.check_job(job)
        if step.verb == "window":
            return await self._choose_visual(
                job,
                self._named_target(
                    job,
                    step.args["app"],
                    step.args.get("title"),
                ),
            )
        args = step.args
        label = {
            "type": step.native,
            **({"length": len(args["text"])} if "text" in args else {}),
        }
        action = self._action(job, label, "visual")
        origin = action.target
        windows = None
        if args.get("key") == "cmd+n" and not view.get("surface") and origin:
            windows = await self._windows(job, origin)
            if not any(w.get("grant") == origin.grant for w in windows):
                raise NativeError("target_changed")

        async def dispatch(item):
            method = "use_local" if step.verb == "tab" else "act_local"
            kind = (
                f"ax_{step.native}"
                if "ref" in args and step.native in {"click", "scroll"}
                else step.native
            )
            data = await self._request(
                item,
                method,
                write=True,
                action_id=item.id,
                grant=item.target.grant,
                frame=view["frame"],
                action={"type": kind, **args},
                **(
                    {"background_fields": True}
                    if method == "act_local" and self._background_fields
                    else {}
                ),
            )
            self._last_event_time = (
                data.get("event_time") or self._last_event_time
            )
            if "pointer_held" in data and self.version == item.version:
                self._held_grant = (
                    item.target.grant if data["pointer_held"] else None
                )
            return {**data["receipt"], "refresh": data.get("refresh", False)}

        receipt = await self._perform(action, dispatch)
        if (
            receipt["error"] == "window_not_found"
            and receipt["dispatch"] == "none"
            and (
                step.navigation
                and (self._plan or {}).get("activity_seconds")
                or args.get("key") == "return"
                and view.get("pending_address")
            )
            and origin
            and not view.get("truncated")
        ):
            # WindowServer may briefly omit a live window. Probe only the
            # original grant. Leave any decision to retry to the planner.
            await self.wait(job, 60)
            item = Preview(job.version, origin.grant)
            fresh = await self._read_view(item)
            self.check_job(job)
            if self._rechecked("window_recovery", action, view, fresh):
                self._current, self._armed = origin, True
                self._preview = item, monotonic(), fresh
                return {**receipt, "reobserved": True}
        if (
            self._refocus_once
            and receipt["error"] == "focus_lost"
            and receipt["dispatch"] == "none"
            and origin
            and origin == self._current
            and (
                view.get("surface") in {"sheet", "popover", "dialog"}
                or not view.get("surface")
                and step.native == "click"
            )
            and not view.get("truncated")
            and "ref" in args
        ):
            # Only the explicitly opted-in session may reacquire this grant.
            # Never replay a dispatched action or reuse the old frame.
            self._refocus_once = False
            await self._focus(job, origin.grant)
            fresh = await self.observe(job)
            if self._rechecked("refocus", action, view, fresh):
                return await self.execute_step(job, fresh, step)
        if windows and receipt["dispatch"] == "sent" and not receipt["error"]:
            await self._follow_new_window(job, origin, windows)
        if (
            "x" in args
            and step.barrier
            and step.native not in {"hold", "drag_to"}
            and receipt["dispatch"] == "sent"
        ):
            # Allow event-driven views to render before taking the next frame.
            await self.wait(job, 50)
        return {**receipt, "elapsed_ms": action.elapsed_ms}

    async def _run_plan(self, job, models):
        self._plan = None
        self._last_event_time = None
        self.report_plan(
            phase="authorizing",
            turn=0,
            step=0,
            reused=0,
            discarded=0,
        )
        app, title = job.decision.app, job.decision.title
        request = self._named_target(job, app, title, initial=True)
        # Keep the exact window grant acquired while the user was speaking.
        # Re-resolving by name can switch windows or steal focus back.
        current = self._current if self._armed else None
        if (
            not (app or title or current)
            and self._window_rules
            and len(self._window_rules) == 1
        ):
            allowed_app, allowed_title = self._window_rules[0]
            if allowed_title:
                request = SwitchWindow(
                    type="switch_window",
                    app=allowed_app,
                    title=allowed_title,
                )
        same = current and (
            not app
            or (
                request
                and request.app.casefold()
                in {
                    current.app.casefold(),
                    (current.alias or "").casefold(),
                }
                and (not request.title or request.title == current.title)
            )
        )
        if same and current.scope == "local":
            request = SwitchWindow(
                type="switch_window",
                app=current.app,
                title=current.title or None,
            )
        if not same or current.scope != "visual":
            await self._choose_visual(job, request)
        self.check_job(job)
        if self._min_width:
            fit = {"type": "fit_width", "width": self._min_width}
            action = self._action(job, fit, "visual")

            async def resize(item):
                result = await self._request(
                    item,
                    "use_local",
                    grant=item.target.grant,
                    write=True,
                    action=fit,
                )
                return result["receipt"]

            self._preview = self._min_width = None
            receipt = await self._perform(action, resize)
            self.check_job(job)
            if receipt["error"] or receipt["effect"] != "verified":
                raise NativeError(receipt["error"] or "resize_unconfirmed")
        if self._planner is None:

            def build(open_model, model_id, **roles):
                model = None
                opening = asyncio.Lock()

                async def stream(messages):
                    nonlocal model
                    async with opening:
                        if model is None:
                            model = await models.enter_async_context(
                                open_model(),
                            )
                    async with aclosing(
                        stream_text(model, messages),
                    ) as chunks:
                        async for chunk in chunks:
                            yield chunk

                return VisualPlanner(
                    stream,
                    model_id,
                    trace=self._trace,
                    external_timeout_s=self._external_timeout_s,
                    **roles,
                )

            self._planner = build(
                self._open_planner,
                self._planner_model_id,
                hedge=self._hedge_planner,
                recovery=build(*self._recovery) if self._recovery else None,
                navigation=build(*self._navigation)
                if self._navigation
                else None,
            )
        try:
            await self._planner.run(job, self)
        finally:
            if (
                job.version == self.version
                and self._armed
                and self._current
                and self._held_grant == self._current.grant
            ):
                await self.execute_step(
                    job,
                    {"frame": ""},
                    Command("release", "release", {}, 1, True),
                )

    async def run(self):
        async with AsyncExitStack() as models:
            while not self._closed:
                await self._wake.wait()
                self._wake.clear()
                job, self._queue = self._queue, None
                action, self._queued_action = self._queued_action, None
                if job is None:
                    continue
                if isinstance(job, Preview):
                    start = monotonic()
                    try:
                        view = await self._read_view(job)
                        self.check_job(job)
                        self._preview = job, start, view
                    except NativeError:
                        pass  # The committed plan can take a fresh observation.
                    continue
                self._job = job
                self._stop_version = asyncio.Event()
                try:
                    if isinstance(job.decision, Local):
                        request = job.decision.action
                        receipt = await self._perform(
                            action,
                            lambda item: self._execute(item, request),
                        )
                        if (
                            self._record_frames
                            and receipt["dispatch"] == "sent"
                            and self._armed
                            and self._current.scope == "visual"
                            and not isinstance(request, LaunchApp)
                        ):
                            await self.observe(job, pixels_only=True)
                    elif self._open_planner:
                        await self._run_plan(job, models)
                except NativeError as exc:
                    if job.version == self.version:
                        self.report_plan(phase="blocked", reason=str(exc))
                except Exception:
                    if job.version == self.version and isinstance(
                        job.decision,
                        Plan,
                    ):
                        self.report_plan(
                            phase="blocked",
                            reason="planner_model_failed",
                        )
                    else:
                        raise
                finally:
                    self._job = None

    def stop(self):
        if not self._closed:
            self._closed = True
            self.invalidate()
            self._wake.set()

    def finish(self):
        if self._running:
            action, self._running = self._running, None
            if action.launch_receipt:
                self._record(
                    action,
                    receipt={
                        **action.launch_receipt,
                        "effect": "unverified",
                        "error": "stale_action",
                    },
                )
            elif action.write_requested:
                self._record(
                    action,
                    receipt={
                        "dispatch": "unknown",
                        "effect": "unverified",
                        "error": "effect_unknown",
                    },
                )
            else:
                self._record(action, "stale_action")
        self._forget_targets()

    async def close(self):
        await self._close_client()
