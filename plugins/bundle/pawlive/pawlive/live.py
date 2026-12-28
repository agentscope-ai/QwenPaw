# -*- coding: utf-8 -*-
"""Run a local PawLive session independently of Chat requests."""

import asyncio
import base64
import json
import logging
from functools import partial
from time import monotonic
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from qwenpaw.app.auth import is_loopback_ip, resolve_client_ip
from qwenpaw.pawapp import get_scoped_ctx

from .actions import LocalExecutor
from .client import Client, NativeError
from .router_model import (
    RouterSlot,
    list_router_models,
    open_decision_router,
    open_model as open_planner_model,
    open_router_model,
)
from .routing import FastRouter, RoutingMode, identify_app, propose_app
from .scheduler import Frame, LatestInput, Scheduler
from .transcript import ManualTranscript

logger = logging.getLogger(__name__)
RETRYABLE_FRAME_ERRORS = {"capture_timeout", "capture_failed"}


class LiveSession:
    def __init__(
        self,
        client: Client,
        open_model,
        period_s: float = 1.0,
        *,
        client_factory=Client,
        open_planner=None,
        planner_model_id="",
        hedge_planner=False,
        recovery=None,
        navigation=None,
        record=False,
        foreground=False,
        refocus_once=False,
        background_fields=False,
        min_window_width=None,
        record_frames=False,
        routing_mode: RoutingMode = "three_routes",
        window_rules=(),
        decision_model=False,
    ):
        self.id = uuid4().hex
        self.transcript = ManualTranscript()
        self.ready = False
        self._client = client
        self._period = period_s
        # Include native JPEG encoding and socket delivery in the frame budget.
        self._budget = min(0.400, period_s * 0.4)
        self.routing_mode = routing_mode
        self._planning = routing_mode == "full" and open_planner is not None
        self._open_model = open_model
        self._decision_model = decision_model
        self._inbox = LatestInput()
        self._scheduler = Scheduler(self.id, period_s, self._inbox)
        self._tick = {}
        self._routing = {"phase": "idle", "calls": 0}
        self._router = None
        self._boundary = None
        self._prepared = False
        self._waiting = False
        self.record = record
        self._started_at = monotonic()
        self._latest_display = None
        self._events: asyncio.Queue = asyncio.Queue(
            maxsize=256 if record else 1,
        )
        self._task = None
        self._closing = False
        self._executor = LocalExecutor(
            client_factory,
            self._execution_update,
            open_planner if self._planning else None,
            planner_model_id,
            hedge_planner=hedge_planner,
            recovery=recovery,
            navigation=navigation,
            window_rules=window_rules if record else None,
            foreground=foreground,
            refocus_once=refocus_once,
            background_fields=background_fields,
            min_window_width=min_window_width,
            record_frames=record and record_frames,
            trace=self._emit if record else None,
        )
        self._execution_task = None
        self._cleanup = None
        self._terminal = asyncio.Event()

    async def _read(self, seq: int):
        data = await self._client.request("read_input", seq=seq)
        captured_at = asyncio.get_running_loop().time() - data["age_ms"] / 1000
        return data, captured_at

    def _accept(self, data: dict, origin: float, captured_at: float):
        if self.record:
            keys = ("seq", "width", "height", "display_id", "jpeg")
            self._latest_display = captured_at, {
                "source": "display",
                **{key: data[key] for key in keys},
            }
        self._scheduler.accept_frame(
            Frame(
                seq=data["seq"],
                captured_ms=round(1000 * (captured_at - origin)),
                display_id=data["display_id"],
                bounds=tuple(data["bounds"]),
                width=data["width"],
                height=data["height"],
                jpeg=base64.b64decode(data["jpeg"]),
                change=data["change"],
            ),
        )

    async def _capture(self, origin: float):
        clock = asyncio.get_running_loop().time
        seq = 1
        while True:
            due = origin + seq * self._period
            await asyncio.sleep(max(0, due - self._budget - clock()))
            if clock() < due:
                try:
                    data, captured_at = await self._read(seq)
                except NativeError as exc:
                    if str(exc) not in RETRYABLE_FRAME_ERRORS:
                        raise
                else:
                    if clock() < due:
                        self._accept(data, origin, captured_at)
            seq = max(seq + 1, int((clock() - origin) / self._period))

    def _emit(self, event: str, body: dict):
        if self._events.full():
            if self.record and event not in {"error", "stopped"}:
                self._begin_close("pawlive_recording_overflow")
                return
            self._events.get_nowait()
        if self.record:
            body = {
                **body,
                "session_ms": round((monotonic() - self._started_at) * 1000),
            }
        self._events.put_nowait((event, body))

    def evidence(self) -> dict | None:
        cached = self._executor.latest_view
        version = getattr(self, "_closing_version", self._executor.version)
        if cached is None or cached[1]["version"] != version:
            cached = self._latest_display
        if cached is None:
            return None
        captured, frame = cached
        written = self._executor.last_write_at
        return {
            **frame,
            "session_ms": round((captured - self._started_at) * 1000),
            "after_last_action": captured >= written
            if written is not None
            else None,
        }

    def _route_update(self, body: dict):
        if not self._closing:
            if (
                body["phase"] == "running"
                and self._routing.get("partial")
                and body["version"] == self._routing["version"] + 1
            ):
                self._executor.prefetch()
            self._routing = body
            self._snapshot("route")

    def _execution_update(self):
        if not self._closing:
            self._snapshot("execution")
            if self._waiting and not self._preparing():
                self._waiting = False
                self._boundary = asyncio.get_running_loop().call_soon(
                    self._commit_speech,
                )

    def _snapshot(self, event: str):
        self._emit(
            event,
            {
                **self._tick,
                "routing": self._routing,
                "execution": self._executor.snapshot(),
            },
        )

    def update_transcript(self, text: str, final: bool | None = None):
        previous = self.transcript.snapshot()
        if text == previous.text and not (final and previous.pending):
            return
        self.transcript.update(text, pending=self._planning)
        if not self._planning:
            self._executor.invalidate()
            return
        self._router.supersede()
        if self._boundary:
            self._boundary.cancel()
        self._waiting = False
        if (
            not previous.pending
            or self._prepared
            and self._router.interrupted(text)
        ):
            self._executor.invalidate()
            self._prepared = False
        if final:
            self._commit_speech()
            return
        if not self._prepared:
            packet = self._scheduler.submit(
                self.transcript.snapshot(),
                self._executor.progress(),
            )
            self._prepared = self._router.prepare(packet)
        if final is None:
            self._boundary = asyncio.get_running_loop().call_later(
                0.85,
                self._commit_speech,
            )

    def _preparing(self):
        pending = self._executor.snapshot()["pending"]
        return pending and pending["phase"] != "confirm_launch"

    def _commit_speech(self):
        if self._closing:
            return
        if self._prepared:
            if self._preparing():
                self._waiting = True
                return
            self._prepared = False
            self._executor.invalidate(prepared=True)
        self.transcript.update(self.transcript.snapshot().text)
        self._scheduler.submit(
            self.transcript.snapshot(),
            self._executor.progress(),
        )

    def retry(self):
        self._router.retry()

    def confirm_launch(self, action_id, confirmed):
        return self._executor.confirm_launch(action_id, confirmed)

    async def _sample(self, ready, display, ask):
        clock = asyncio.get_running_loop().time
        # Warm SCK before setting the cadence so F0 is available to pair.
        try:
            first, captured_at = await self._read(0)
        except NativeError as exc:
            if str(exc) not in RETRYABLE_FRAME_ERRORS:
                raise
            first, captured_at = await self._read(0)
        origin = clock()
        self._accept(first, origin, captured_at)
        self._scheduler.publish(0, 0, self.transcript.snapshot())
        if not self._decision_model:
            self._executor.find_app = partial(identify_app, ask)
            self._executor.suggest_app = partial(propose_app, ask)
        self._router = FastRouter(
            self._inbox,
            ask,
            self.transcript.snapshot,
            self._route_update,
            offer_local=self._executor.offer,
            progress=self._executor.progress,
            offer_plan=self._executor.offer if self._planning else None,
            allow_plan=self.routing_mode == "full",
            decision_model=self._decision_model,
        )
        self._execution_task = asyncio.create_task(self._executor.run())
        tasks = {
            asyncio.create_task(self._capture(origin)),
            asyncio.create_task(self._router.run()),
            self._execution_task,
        }
        try:
            self.ready = True
            ready.set_result(
                (
                    "ready",
                    {
                        "session_id": self.id,
                        **display,
                        "routing_mode": self.routing_mode,
                    },
                ),
            )
            missing = 0
            submitted = 0
            tick = 1
            while True:
                due = origin + tick * self._period
                done, _ = await asyncio.wait(
                    tasks,
                    timeout=max(0, due - clock()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if done:
                    for task in done:
                        task.result()
                    raise RuntimeError("PawLive worker exited")
                elapsed = clock() - origin
                tick = max(tick, int(elapsed / self._period))
                packet = self._scheduler.publish(
                    tick,
                    round(1000 * elapsed),
                    self.transcript.snapshot(),
                    progress=self._executor.progress(),
                )
                if packet:
                    submitted += 1
                    missing += packet.current is None
                    self._tick = {
                        "tick": tick,
                        "submitted": submitted,
                        "previous": packet.previous.seq
                        if packet.previous
                        else None,
                        "current": packet.current.seq
                        if packet.current
                        else None,
                        "previous_bytes": len(packet.previous.jpeg)
                        if packet.previous
                        else 0,
                        "current_bytes": len(packet.current.jpeg)
                        if packet.current
                        else 0,
                        "change": packet.change,
                        "missing": missing,
                        "skipped": tick - submitted,
                        "rev": packet.speech.rev,
                        "added": len(packet.speech.patch.suffix)
                        if packet.speech.patch
                        else 0,
                        "delay_ms": packet.submitted_ms - packet.due_ms,
                    }
                    self._snapshot("tick")
                tick += 1
        finally:
            self.ready = False
            readers = tasks - {self._execution_task}
            for task in readers:
                task.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            self._router = None

    async def _run(self, ready):
        code = "pawlive_input_failed"
        try:
            await self._client.start()
            display = await self._client.request("begin_input")
            code = "router_model_unavailable"
            async with self._open_model() as ask:
                code = "pawlive_input_failed"
                await self._sample(ready, display, ask)
        except Exception as exc:
            if isinstance(exc, NativeError):
                code = str(exc)
            else:
                logger.warning(
                    "PawLive session failed (%s)",
                    type(exc).__name__,
                )
            self._begin_close(code)
            if not ready.done():
                ready.set_result(("error", {"code": code}))
        finally:
            if not ready.done():
                ready.cancel()

    async def events(self):
        try:
            if self._closing:
                return
            ready = asyncio.get_running_loop().create_future()
            self._task = asyncio.create_task(self._run(ready))
            event, body = await asyncio.shield(ready)
            yield event, body
            while event not in {"error", "stopped"}:
                event, body = await self._events.get()
                yield event, body
        finally:
            await self.close()

    def _begin_close(self, error=None):
        if self._cleanup is None:
            self._closing = True
            if self._boundary:
                self._boundary.cancel()
            self.ready = False
            self._closing_version = self._executor.version
            self._executor.stop()
            self.transcript.clear()
            self._cleanup = asyncio.create_task(self._finish(error))

    async def _finish(self, error):
        tasks = []
        if self._task is not None:
            self._task.cancel()
            tasks.append(self._task)
        worker = self._execution_task
        if worker is not None:
            done, _ = await asyncio.wait((worker,), timeout=0.4)
            if not done:
                worker.cancel()
            tasks.append(worker)

        self._executor.finish()
        body = self._final_state()
        self._emit(
            "error" if error else "stopped",
            {**body, "code": error} if error else body,
        )
        self._terminal.set()
        await asyncio.gather(
            self._executor.close(),
            self._client.close(),
            *tasks,
            return_exceptions=True,
        )
        self._scheduler = self._inbox = None
        self._routing = {}

    def _final_state(self):
        body = {"execution": self._executor.snapshot()}
        if self.record and (frame := self.evidence()):
            body["final_evidence"] = frame
        return body

    async def stop(self):
        self._begin_close()
        await self._terminal.wait()
        return self._final_state()

    async def close(self):
        self._begin_close()
        with CancelScope(shield=True):
            await asyncio.shield(self._cleanup)


class LiveStart(RouterSlot):
    routing_mode: RoutingMode = "three_routes"
    planner: RouterSlot | None = None
    hedge_planner: bool = False
    recovery_planner: RouterSlot | None = None
    navigation_planner: RouterSlot | None = None
    record: bool = False
    foreground: bool = False
    refocus_once: bool = False
    background_fields: bool = False
    min_window_width: int | None = Field(None, ge=320, le=4096)
    record_frames: bool = False
    window_rules: tuple[tuple[str, str], ...] = ()


class TranscriptUpdate(BaseModel):
    text: str
    final: bool | None = None


class LaunchConfirmation(BaseModel):
    action_id: int
    confirmed: bool


class SessionResponse(StreamingResponse):
    """Release the reservation even if the response body never starts."""

    def __init__(self, stream, release):
        super().__init__(
            stream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )
        self._release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._release()


def _local(request: Request):
    if (
        not request.client
        or not is_loopback_ip(request.client.host)
        or not is_loopback_ip(resolve_client_ip(request))
        or "forwarded" in request.headers
        or any(name.startswith("x-forwarded-") for name in request.headers)
    ):
        raise HTTPException(403, "pawlive_requires_local_desktop")


class LiveApp:
    def __init__(
        self,
        client_factory=Client,
        catalog=list_router_models,
        open_model=open_router_model,
        open_planner=open_planner_model,
        open_decision=open_decision_router,
    ):
        self._client_factory = client_factory
        self._catalog = catalog
        self._open_model = open_model
        self._open_planner = open_planner
        self._open_decision = open_decision
        self._session = None
        self._owner = None

    async def close(self):
        session, self._session = self._session, None
        self._owner = None
        if session:
            await session.close()

    def router(self) -> APIRouter:
        router = APIRouter(dependencies=[Depends(_local)])

        def preference(ctx, role="router"):
            return f"{role}_model/{ctx.user_id}"

        def owned_session(session_id, ctx):
            session = self._session
            if (
                session is None
                or not session.ready
                or session.id != session_id
                or self._owner != ctx.user_id
            ):
                raise HTTPException(404, "pawlive_session_unavailable")
            return session

        @router.get("/status")
        async def status(_ctx=Depends(get_scoped_ctx)):
            return {
                "scope": "main_display",
                "busy": self._session is not None,
                "recording": 2,
                "navigation_planner": True,
                "hedge_planner": True,
                "window_options": [
                    "refocus_once",
                    "background_fields",
                    "min_window_width",
                ],
                "routing_modes": ["three_routes", "full"],
            }

        @router.get("/models")
        async def models(ctx=Depends(get_scoped_ctx)):
            return {
                "models": await self._catalog(),
                "selected": await ctx.storage.get(preference(ctx)),
                "planner_selected": await ctx.storage.get(
                    preference(ctx, "planner"),
                ),
            }

        @router.post("/live")
        async def start(slot: LiveStart, ctx=Depends(get_scoped_ctx)):
            catalog = {
                (item.provider_id, item.model): item
                for item in await self._catalog()
            }

            def find(selected, role):
                item = catalog.get((selected.provider_id, selected.model))
                usable = item and (
                    role == "router"
                    if item.model_type == "decision"
                    else item.image_support is not False
                )
                if not usable:
                    raise HTTPException(400, f"{role}_model_unavailable")
                return item

            router_slot = RouterSlot(
                provider_id=slot.provider_id,
                model=slot.model,
            )
            routing_mode = slot.routing_mode
            planner_slot = slot.planner if routing_mode == "full" else None
            decision_model = (
                find(router_slot, "router").model_type == "decision"
            )
            planner = find(planner_slot, "planner") if planner_slot else None

            def optional_model(selected, role):
                if not selected:
                    return None
                if not planner or selected == planner_slot:
                    raise HTTPException(400, f"invalid_{role}_planner")
                find(selected, "planner")
                return (
                    partial(self._open_planner, ctx.agent_id, selected),
                    selected.model,
                )

            recovery = optional_model(slot.recovery_planner, "recovery")
            navigation = optional_model(slot.navigation_planner, "navigation")
            if self._session is not None:
                raise HTTPException(409, "pawlive_session_busy")
            record = slot.record
            if (
                slot.refocus_once or slot.background_fields
            ) and not slot.foreground:
                raise HTTPException(400, "refocus_requires_foreground")
            if slot.min_window_width and not (
                record and slot.window_rules and planner
            ):
                raise HTTPException(400, "resize_requires_authorized_plan")
            if slot.foreground and not (record and slot.window_rules):
                raise HTTPException(400, "foreground_requires_window_rules")
            open_router = (
                partial(self._open_decision, router_slot)
                if decision_model
                else partial(
                    self._open_model,
                    ctx.agent_id,
                    router_slot,
                )
            )
            session = self._session = LiveSession(
                self._client_factory(),
                open_router,
                client_factory=self._client_factory,
                open_planner=(
                    lambda: self._open_planner(ctx.agent_id, planner_slot)
                )
                if planner
                else None,
                planner_model_id=planner.model if planner else "",
                hedge_planner=slot.hedge_planner,
                recovery=recovery,
                navigation=navigation,
                record=record,
                foreground=slot.foreground,
                refocus_once=slot.refocus_once,
                background_fields=slot.background_fields,
                min_window_width=slot.min_window_width,
                record_frames=slot.record_frames,
                routing_mode=routing_mode,
                window_rules=slot.window_rules,
                decision_model=decision_model,
            )
            self._owner = ctx.user_id

            async def stream():
                async for event, data in session.events():
                    yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
                    if event == "ready" and not record:
                        try:
                            await ctx.storage.set(
                                preference(ctx),
                                router_slot.model_dump(),
                            )
                            if routing_mode == "full":
                                await ctx.storage.set(
                                    preference(ctx, "planner"),
                                    planner_slot.model_dump()
                                    if planner_slot
                                    else None,
                                )
                        except Exception as exc:
                            logger.warning(
                                "PawLive model preference not saved (%s)",
                                type(exc).__name__,
                            )

            async def release():
                try:
                    await session.close()
                finally:
                    if self._session is session:
                        self._session = self._owner = None

            return SessionResponse(stream(), release)

        @router.post("/live/{session_id}/transcript", status_code=204)
        async def update(
            session_id: str,
            update: TranscriptUpdate,
            ctx=Depends(get_scoped_ctx),
        ):
            session = owned_session(session_id, ctx)
            try:
                session.update_transcript(update.text, update.final)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            return Response(status_code=204)

        @router.post("/live/{session_id}/retry", status_code=204)
        async def retry(session_id: str, ctx=Depends(get_scoped_ctx)):
            owned_session(session_id, ctx).retry()
            return Response(status_code=204)

        @router.post("/live/{session_id}/launch-confirmation", status_code=204)
        async def confirm_launch(
            session_id: str,
            choice: LaunchConfirmation,
            ctx=Depends(get_scoped_ctx),
        ):
            if not owned_session(session_id, ctx).confirm_launch(
                choice.action_id,
                choice.confirmed,
            ):
                raise HTTPException(409, "app_launch_confirmation_expired")
            return Response(status_code=204)

        @router.get("/live/{session_id}/evidence")
        async def evidence(session_id: str, ctx=Depends(get_scoped_ctx)):
            session = owned_session(session_id, ctx)
            if not session.record:
                raise HTTPException(404, "pawlive_recording_not_enabled")
            frame = session.evidence()
            if frame is None:
                raise HTTPException(404, "pawlive_evidence_missing")
            return Response(
                json.dumps(frame),
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        @router.post("/live/{session_id}/stop")
        async def stop(session_id: str, ctx=Depends(get_scoped_ctx)):
            return await owned_session(session_id, ctx).stop()

        return router
