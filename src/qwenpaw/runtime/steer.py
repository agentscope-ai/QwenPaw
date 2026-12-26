# -*- coding: utf-8 -*-
"""Request-bound steering at native agent reasoning boundaries."""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import isasyncgen
from typing import Any

from agentscope.event import ReplyEndEvent
from agentscope.message import TextBlock
from agentscope.middleware import MiddlewareBase
from agentscope.types import ReplyFinishedReason

from .._session_signals import TRANSCRIPT_TURN_ID_CONTEXT_KEY
from ..utils.io_utils import run_async_to_completion
from ..schemas import Message
from .message_convert import (
    _request_input_to_msgs,
    context_hint,
    set_model_text,
)

logger = logging.getLogger(__name__)

current_steer: ContextVar[Any] = ContextVar("current_steer", default=None)


class _NewInput(BaseException):
    """A queued input ended the generation, but neither run nor turn.

    No Exception, because those are retried, and no CancelledError, because
    AgentScope ends the reply on one.
    """


@dataclass
class SteerOutput:
    """A standard envelope already prepared at the input boundary."""

    output: Any
    type: str = "qwenpaw.steer"


class SteerControl:
    """Own one turn's admission and next-step commit decisions."""

    def __init__(self, recorder):
        self.recorder = recorder
        self.turn_id = recorder.turn_id
        # The task that runs the turn makes its control. Whoever follows a
        # run by its task can tell from this whether the control is its own.
        self.run_task = asyncio.current_task()
        self.scope = ""
        self.lock = asyncio.Lock()
        self.agent = None
        self.envelope = None
        self.closed = False
        self.pending = []
        self.on_accept = None  # gets the IDs of each input once it is queued
        # Optional. Context that only the model gets, just before a typed
        # input: ``freeze()`` fixes what an input can get when it is queued.
        # ``hints(frozen)`` makes the texts of a batch from that, by input
        # ID, and returns them with what to call once the batch is stored.
        self.background = None
        self.interruptible = False  # see allow_interrupts
        self._responding = False  # a response has begun and is not complete
        self._generating = None  # the task that waits for the model

    def owns_request(self, request):
        context = getattr(request, "request_context", None) or {}
        return context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY) == self.turn_id

    @property
    def unavailable(self):
        if self.closed or self.agent is None or self.envelope is None:
            return "no_active_turn"
        if not self.recorder.ready:
            return "transcript_unavailable"
        if self.agent.state.reply_context.structured_schema is not None:
            return "structured_output"
        if self.agent.state.has_awaiting_tool_calls(self.agent.name):
            return "blocking_interaction"
        if self.agent.state.cur_iter >= self.agent.react_config.max_iters:
            return "iteration_limit"
        return None

    async def accept(
        self,
        client_message_id,
        content,
        *,
        model_text="",
        user_message_id="",
        interrupt=False,
        allowed=None,
    ):
        """Admit input. The model reads ``model_text``, the chat ``content``.

        ``user_message_id`` names a display row of this turn that turns into
        the input, in its place. ``interrupt`` ends the generation that is
        under way, once the input is queued. Tools go on. ``allowed`` is
        awaited when the turn can take the input, and can still refuse it.
        If it fails, nothing is stored and ``admission_unavailable`` is
        raised.
        """
        fields = {
            "text": "text",
            "image": "image_url",
            "audio": "data",
            "video": "video_url",
            "file": "file_url",
        }
        if not content or any(
            part.get("type") not in fields
            or not isinstance(part.get(fields[part["type"]]), str)
            or not part[fields[part["type"]]].strip()
            for part in content
        ):
            raise ValueError("unsupported_content")
        # Validate with the same envelope schema as ordinary user input.
        Message(role="user", content=content)
        async with self.lock:
            if self.unavailable:
                raise ValueError(self.unavailable)
            # Asked here, so that no wait for the lock comes after the answer.
            if allowed is not None:
                try:
                    admitted = await allowed()
                except Exception as exc:  # pylint: disable=broad-except
                    # Nothing is stored yet, so the same input can be retried.
                    logger.warning(
                        "Steer admission failed (%s)",
                        type(exc).__name__,
                    )
                    raise ValueError("admission_unavailable") from exc
                if not admitted:
                    raise ValueError("not_allowed")

            async def persist():
                receipt = await self.recorder.steer_io(
                    "accept_steer",
                    client_message_id=client_message_id,
                    content=content,
                    user_message_id=user_message_id,
                )
                if receipt["status"] == "accepted" and not any(
                    r["client_message_id"] == client_message_id
                    for r in self.pending
                ):
                    # Kept with the queued input only, and never stored.
                    background = None if model_text else self._freeze()
                    self.pending.append(
                        {
                            **receipt,
                            "model_text": model_text,
                            "interrupt": interrupt,
                            "background": background,
                        },
                    )
                    if interrupt:
                        self.allow_interrupts()
                    if self._generating and self.interrupting:
                        task, self._generating = self._generating, None
                        task.cancel()
                    if self.on_accept:
                        try:
                            # pylint: disable-next=not-callable
                            self.on_accept(client_message_id, user_message_id)
                        except (asyncio.CancelledError, Exception) as exc:
                            logger.warning(
                                "Steer observer failed (%s)",
                                type(exc).__name__,
                            )
                return receipt

            return await run_async_to_completion(persist())

    def _freeze(self):
        if self.background is None:
            return None
        try:
            return self.background.freeze()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Steer context failed (%s)", type(exc).__name__)
            return None

    async def _hints(self, batch):
        """Return the context of a batch by input ID, and its confirmation.

        If that fails, the inputs are applied without it. A stop of the
        agent is no failure, and goes on.
        """
        frozen = {
            r["client_message_id"]: r["background"]
            for r in batch
            if r.get("background")
        }
        if frozen and self.background is not None:
            try:
                return await self.background.hints(frozen)
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning("Steer context failed (%s)", type(exc).__name__)
        return {}, lambda: None

    async def show(self, message):
        """Display something said during this turn. It is never an input.

        The row takes the current position, which later versions of it keep.
        Return False if the turn is over and does not have the row yet.
        """
        async with self.lock:
            over = self.envelope is None or self.envelope.finalized
            if over and not self.recorder.has_row(message.id):
                return False
            if self.envelope is not None:
                self.envelope.number_row(message)
            await self.recorder.record_row(message)
            if not over and message.content:
                self.envelope.show(message)
            return True

    def allow_interrupts(self):
        """Expect inputs that interrupt, from now to the end of the turn.

        Until then a tool call is stored as soon as the model has ended it.
        From now on that waits for the whole response, the current one too.
        """
        if not self.interruptible:
            self.interruptible = True
            if self._responding:
                self.recorder.hold_calls()

    def begin_response(self):
        self._responding = True
        if self.interruptible:
            self.recorder.hold_calls()

    async def end_response(self):
        """The response is complete or over, so its calls are final."""
        self._responding = False
        await self.recorder.release_calls()

    @property
    def interrupting(self):
        """Whether a queued input has to be read before generating on.

        A response with a call in the history is not cut off any more, as
        the call would stay there without a result. The input then follows
        the tools of that response, like an ordinary one.
        """
        return (
            any(r["interrupt"] for r in self.pending)
            and not self.unavailable
            and self.recorder.holds_calls(self.envelope.waiting_calls())
        )

    async def generate(self, call, *args, **kwargs):
        """Await one step of the model, unless a new input ends it.

        Like Codex, this checks what is queued already and then watches for
        more. ``accept`` cancels the wait and clears ``_generating``, which
        tells that apart from a stop.
        """
        if self.interrupting:
            raise _NewInput
        task = asyncio.current_task()
        stops = task.cancelling()
        self._generating = task
        result = None
        try:
            result = await call(*args, **kwargs)
        except (asyncio.CancelledError, Exception) as exc:
            if self._generating:
                raise
            if not isinstance(exc, asyncio.CancelledError):
                logger.warning(
                    "Interrupted generation failed (%s)",
                    type(exc).__name__,
                )
        finally:
            interrupted = self._generating is None
            self._generating = None
        if not interrupted:
            return result
        stopped = task.uncancel() > stops
        if isasyncgen(result):
            await result.aclose()
        if stopped:
            raise asyncio.CancelledError
        raise _NewInput

    async def apply(self, agent):
        async with self.lock:
            if not self.pending or self.closed:
                return
            if self.unavailable:
                await self._close(self.unavailable)
                return
            batch = list(self.pending)
        # The consumer records this segment before allocating steer ordinals.
        # Never hold admission's lock while waiting for that consumer.
        async for obj in self.envelope.close_input_segment():
            yield SteerOutput(obj)
        async with self.lock:
            if self.closed:
                return
            if self.unavailable:
                await self._close(self.unavailable)
                return
            messages = [self.envelope.prepare_steer(r) for r in batch]
            converted = _request_input_to_msgs(messages)
            if len(converted) != len(messages) or any(
                len(msg.content) != len(source.content)
                for msg, source in zip(converted, messages)
            ):
                await self._close("unsupported_content")
                return
            for receipt, msg, source in zip(batch, converted, messages):
                msg.id = source.id
                if receipt["model_text"]:
                    set_model_text(msg, receipt["model_text"])
            hints, taken = await self._hints(batch)
            context = list(agent.state.context)
            for receipt, msg in zip(batch, converted):
                hint = hints.get(receipt["client_message_id"])
                if hint:
                    # A message of its own, so the input keeps its blocks.
                    context.append(context_hint(hint))
                context.append(msg)

            async def commit():
                await self.recorder.apply_steers(
                    messages,
                    agent.state.cur_iter,
                )
                agent.state.context = context
                try:
                    taken()  # the model has the hints from here on
                except Exception as exc:  # pylint: disable=broad-except
                    logger.warning(
                        "Steer context failed (%s)",
                        type(exc).__name__,
                    )
                marker = agent.state.middle_context.get(
                    "qwenpaw_steer_boundary",
                )
                applied = (
                    marker["message_ids"]
                    if marker and marker["turn_id"] == self.turn_id
                    else []
                )
                agent.state.middle_context["qwenpaw_steer_boundary"] = {
                    "turn_id": self.turn_id,
                    "message_ids": [*applied, *(m.id for m in messages)],
                }
                applied_ids = {r["client_message_id"] for r in batch}
                self.pending[:] = [
                    r
                    for r in self.pending
                    if r["client_message_id"] not in applied_ids
                ]
                for message in messages:
                    self.envelope.append_steer(message)

            await run_async_to_completion(commit())
        for message in messages:
            yield SteerOutput(message)

    async def continue_reply(self, reason):
        async with self.lock:
            if (
                reason == ReplyFinishedReason.COMPLETED
                and self.pending
                and not self.unavailable
            ):
                return True
            await self._close(
                self.unavailable or str(reason),
            )
            return False

    async def _close(self, reason):
        self.closed = True
        if self.pending:
            await self.recorder.steer_io("fail_steers", reason=reason)
        self.pending.clear()

    async def close(self, reason="turn_finished"):
        async with self.lock:
            await self._close(reason)


class SteerMiddleware(MiddlewareBase):
    """Continue normal exits only when a pending input has budget."""

    def __init__(self, control):
        self.control = control

    async def on_reply(self, agent, input_kwargs, next_handler):
        self.control.agent = agent
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ReplyEndEvent):
                if await self.control.continue_reply(event.finished_reason):
                    continue
            yield event

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        while True:
            async for event in self.control.apply(agent):
                yield event
            try:
                async for event in next_handler(**input_kwargs):
                    yield event
                return
            except _NewInput:
                # Ask again with the input, in the same turn and without
                # spending an iteration.
                pass
            envelope = self.control.envelope
            # AgentScope saves a response only as a whole. Texts that it
            # finished before the interruption were sent, so they are kept.
            if envelope.finished_texts:
                # pylint: disable-next=protected-access
                agent._save_to_context(
                    [TextBlock(text=text) for text in envelope.finished_texts],
                )
            async for obj in envelope.interrupt_segment():
                yield SteerOutput(obj)

    async def on_model_call(self, agent, input_kwargs, next_handler):
        """Pass the response on unchanged, and note where it is complete.

        Only here can that be seen: a cancelled model also ends its stream
        with a last chunk. An input that interrupts can come at any time, so
        the wait has to be known before anyone asks to end it.
        """
        control, generate = self.control, self.control.generate
        result = await generate(next_handler, **input_kwargs)
        if not isasyncgen(result):
            return result

        async def stream():
            complete = False
            # AgentScope ends a tool call once a chunk has nothing more of
            # it, but the call is final only when the response is.
            control.begin_response()
            try:
                while True:
                    try:
                        if complete:
                            chunk = await anext(result)
                        else:
                            chunk = await generate(anext, result)
                    except StopAsyncIteration:
                        return
                    if chunk.is_last and not complete:
                        complete = True
                        await control.end_response()
                    yield chunk
            except _NewInput:
                control.recorder.drop_calls()
                raise
            finally:
                await control.end_response()
                await result.aclose()

        return stream()
