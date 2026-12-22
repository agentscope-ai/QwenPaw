# -*- coding: utf-8 -*-
"""Run the latest accepted local action against its selected window."""

import asyncio
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from time import monotonic

from .client import NativeError
from .planner import VisualPlanner, stream_text
from .routing import LaunchApp, Local, Plan, PreviousWindow, SwitchWindow
from .scheduler import Frame, Progress, RouteInput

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

    def display(self) -> dict:
        return {"app": self.app, "title": self.title}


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
        window_rules=None,
        trace=None,
    ):
        self._factory = client_factory
        self._changed = changed
        self.version = 0
        self._offered = 0
        self._action_id = 0
        self._open_planner = open_planner
        self._planner_model_id = planner_model_id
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
        self.find_app = None
        self.suggest_app = None
        self.latest_view = None
        self.last_write_at = None
        self._plan = None
        self._job = None
        self._stop_version = asyncio.Event()
        self._last_event_time = None
        self._closed = False
        self._client = None
        self._connected = False
        self._queue: Job | None = None
        self._queued_action: Action | None = None
        self._running: Action | None = None
        self._wake = asyncio.Event()
        self._current: Window | None = None
        self._previous: Window | None = None
        self._armed = False
        self._recent: deque = deque(maxlen=3)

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

    def invalidate(self):
        self.version += 1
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
            "target": self._current.display()
            if self._current and self._armed
            else None,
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
        return Progress(
            task_version=self.version,
            active_app=(
                self._current.app if self._armed and self._current else None
            ),
            executed=tuple(
                summary(r) for r in snap["recent"] if r["effect"] == "verified"
            ),
            in_flight=((pending["action"]["type"], pending["phase"]),)
            if pending
            else (
                (("plan", self._plan["phase"]),)
                if self._plan
                and self._job
                and self._job.version == self.version
                and isinstance(self._job.decision, Plan)
                else ()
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

    def check_job(self, item: Action | Job):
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
        item: Action | Job,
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
            await self._client.request("begin_local")
            self._connected = True
            self._client.advance_local(self.version)
            self.check_job(item)
        if write:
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
        return result["candidates"]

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
                if not items and isinstance(request, LaunchApp):
                    return action.launch_receipt
            if not items:
                raise NativeError("window_not_found")
            chosen = self._target_candidate(items)
            grant = chosen.get("grant")
            if not grant:
                result = await self._request(
                    action,
                    "bind_local",
                    candidate=chosen["candidate"],
                    **scope,
                )
                self.check_job(action)
                grant = result["grant"]
        result = await self._request(
            action,
            "use_local",
            grant=grant,
            action={"type": "check"},
        )
        self.check_job(action)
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

    async def observe(self, job):
        self.check_job(job)
        if not self._armed or self._current is None:
            raise NativeError("target_required")
        for _ in range(2):
            try:
                view = await self._request(
                    job,
                    "observe_local",
                    grant=self._current.grant,
                )
            except NativeError as exc:
                if str(exc) not in {"capture_failed", "stale_frame"}:
                    raise
            else:
                if view["captured_us"] >= (self._last_event_time or 0):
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
                                    if key != "jpeg"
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
                                "truncated": view.get("truncated"),
                            },
                        )
                    return {**view, "app_alias": self._current.alias}
        raise NativeError("capture_failed")

    async def wait(self, job, ms):
        try:
            await asyncio.wait_for(self._stop_version.wait(), ms / 1000)
        except TimeoutError:
            pass
        self.check_job(job)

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
            )
            self._last_event_time = (
                data.get("event_time") or self._last_event_time
            )
            return {**data["receipt"], "refresh": data.get("refresh", False)}

        return await self._perform(action, dispatch)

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
        if not app and self._armed and self._current:
            if self._current.scope == "local":
                request = SwitchWindow(
                    type="switch_window",
                    app=self._current.app,
                    title=self._current.title or None,
                )
        if app or request or not self._armed or not self._current:
            await self._choose_visual(job, request)
        self.check_job(job)
        if self._planner is None:
            model = await models.enter_async_context(self._open_planner())
            self._planner = VisualPlanner(
                lambda messages: stream_text(model, messages),
                self._planner_model_id,
                trace=self._trace,
            )
        await self._planner.run(job, self)

    async def run(self):
        async with AsyncExitStack() as models:
            while not self._closed:
                await self._wake.wait()
                self._wake.clear()
                job, self._queue = self._queue, None
                action, self._queued_action = self._queued_action, None
                if job is None:
                    continue
                self._job = job
                self._stop_version = asyncio.Event()
                try:
                    if isinstance(job.decision, Local):
                        request = job.decision.action
                        await self._perform(
                            action,
                            lambda item: self._execute(item, request),
                        )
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
