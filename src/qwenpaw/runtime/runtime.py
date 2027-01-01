# -*- coding: utf-8 -*-
"""8-phase request orchestration.

Delegates to:

* ``Envelope``       — SSE state machine
* ``AgentBuilder``   — per-request agent assembly
* ``AgentExecutor``  — heartbeat-wrapped reply stream

All insertable features live in ``LifecycleHook`` / ``AgentMode``
instances registered in the per-workspace ``HookRegistry``.  The two
fixed steps (build + execute) are the only agent-touching code.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import aclosing
from typing import Any, AsyncGenerator

from ..agents.acp.meta import ACP_EPHEMERAL_META_KEY
from ..constant import EnvVarLoader
from ..exceptions import AgentPreModelStallError, ConfigurationException
from .._session_request import is_ephemeral_request
from .._session_signals import (
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)
from ..constant import EXTERNAL_USER_QUERY_MESSAGE_TAG
from ..exceptions import ConfigurationException
from ..utils.daily_telemetry import record_agent_activity
from ..utils.io_utils import run_async_to_completion
from .builder import AgentBuilder
from .envelope import Envelope
from .executor import AgentExecutor
from .steer import RunInbox
from .hooks import HookAction, HookContext
from .message_convert import _get_last_user_text, _request_input_to_msgs
from .phases import Phase
from .provider_turn import ProviderTurn

logger = logging.getLogger(__name__)

_PRE_MODEL_TIMEOUT_ENV = "QWENPAW_AGENT_PRE_MODEL_TIMEOUT"
_PRE_MODEL_TIMEOUT_DEFAULT_SECONDS = 180.0


class Runtime:
    """Per-workspace request orchestrator.

    One ``Runtime`` instance per ``Workspace``.  ``run()`` is called once
    per ``AgentRequest`` and yields SSE envelope objects identical to
    what the legacy ``Runner.stream_query`` produced.
    """

    def __init__(
        self,
        *,
        workspace: Any,
        app_services: Any,
        project_harness_history: bool = False,
    ) -> None:
        self.workspace = workspace
        self.app_services = app_services
        self.project_harness_history = project_harness_history

    async def run(self, request: Any) -> AsyncGenerator[Any, None]:
        """Stream one agent turn and release its Provider resources."""
        provider_uses = ProviderTurn()
        events = self._run(request)
        exhausted = object()
        try:
            while True:
                with provider_uses.bind():
                    event = await anext(events, exhausted)
                if event is exhausted:
                    break
                yield event
        finally:
            try:
                with provider_uses.bind():
                    await events.aclose()
            finally:
                await provider_uses.close()

    async def _run(  # pylint: disable=too-many-branches,too-many-statements
        self,
        request: Any,
    ) -> AsyncGenerator[Any, None]:
        """8-phase lifecycle orchestration."""
        request = self.normalize_request(request)
        from ..schemas import AgentRequest, AgentResponse, RunStatus

        if (
            isinstance(request, AgentRequest)
            and request._channel_control_state
            is not None  # pylint: disable=protected-access
        ):
            # Runtime owns this non-serialized channel authorization state.
            request._channel_control_state.resolution = (
                None  # pylint: disable=protected-access
            )
        ctx = self._build_context(request)
        if self.project_harness_history:
            from .backends.handoff import IncomingHistory

            # The builder cuts it for the window of the model the turn runs
            # with, which it resolves.
            ctx.extras["harness_handoff"] = await asyncio.to_thread(
                IncomingHistory.read,
                self.workspace.transcript_store,
                dict(
                    session_id=request.session_id,
                    user_id=request.user_id or request.session_id,
                    channel=request.channel,
                ),
            )

        async def keep_handoff_pending():
            """A turn without the agent leaves quoted history for the next.

            Its reply completes the turn's record, so this runs before it.
            """
            context = getattr(request, "request_context", None) or {}
            turn_id = context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
            if not turn_id or not context.get(TRANSCRIPT_RECORDING_READY_KEY):
                return
            # Once marked, this turn has nothing left to pass on.
            incoming = ctx.extras.pop("harness_handoff", None)
            if incoming is None:
                return
            if incoming.parts is None:
                # No agent was built. Whether anything is quoted does not
                # depend on the window.
                await asyncio.to_thread(incoming.prepare, None)
            if not incoming.parts:
                return
            await asyncio.to_thread(
                self.workspace.transcript_store.record_delivery,
                session_id=request.session_id,
                user_id=request.user_id or request.session_id,
                channel=request.channel,
                turn_id=turn_id,
                phase="unread",
                data={"harness": "qwenpaw"},
            )

        hooks = self.workspace.plugins.hook_registry

        envelope = Envelope(
            session_id=ctx.session_id,
            run_id=getattr(request, "_run_id", None),
        )
        inbox = RunInbox.for_request(request)
        if inbox is not None:
            inbox.envelope = envelope
            inputs = getattr(request, "input", None) or []
            if inputs:
                envelope.bind_turn(
                    inbox.turn_id,
                    inputs[-1].id,
                )
        ctx._envelope = envelope  # pylint: disable=protected-access
        skip_agent = False
        response_completed = False

        def observe_completion(value: Any) -> Any:
            nonlocal response_completed
            if (
                isinstance(value, AgentResponse)
                and value.status == RunStatus.Completed
            ):
                response_completed = True
            return value

        async def reply_without_agent(message):
            await keep_handoff_pending()
            async for ev in envelope.from_msg(message):
                yield observe_completion(ev)

        try:
            # --- [phase 1] PRE_DISPATCH ---
            r = await hooks.run(Phase.PRE_DISPATCH, ctx)
            if r.action == HookAction.SHORT_CIRCUIT:
                async for ev in reply_without_agent(r.payload):
                    yield ev
                return
            if r.action == HookAction.SKIP_AGENT:
                skip_agent = True

            # --- [fixed 1] slash command dispatch ---
            text = _get_last_user_text(ctx.input_msgs)
            cmd_registry = self.workspace.plugins.slash_command_registry
            cmd_msg = None
            if not getattr(request, "_channel_command_parsed", False):
                cmd_msg = await cmd_registry.dispatch(text or "", ctx)
            if cmd_msg is not None:
                async for ev in reply_without_agent(cmd_msg):
                    yield ev
                skip_agent = True
            else:
                # --- [phase 2] POST_DISPATCH ---
                r = await hooks.run(Phase.POST_DISPATCH, ctx)
                if r.action == HookAction.SHORT_CIRCUIT:
                    async for ev in reply_without_agent(r.payload):
                        yield ev
                    skip_agent = True
                elif r.action == HookAction.SKIP_AGENT:
                    skip_agent = True

            if not skip_agent:
                # --- [phase 3] PRE_AGENT_BUILD ---
                r = await hooks.run(Phase.PRE_AGENT_BUILD, ctx)
                if r.action == HookAction.SHORT_CIRCUIT:
                    async for ev in reply_without_agent(r.payload):
                        yield ev
                    skip_agent = True
                elif r.action == HookAction.SKIP_AGENT:
                    skip_agent = True

            if not skip_agent:
                # --- [fixed 2] build agent ---
                builder = AgentBuilder(
                    app_services=self.app_services,
                )
                ctx.agent = await builder.build(ctx)
                await self._start_modes(ctx)

                # --- [phase 4] POST_AGENT_BUILD ---
                await hooks.run(Phase.POST_AGENT_BUILD, ctx)

                # --- [phase 5] PRE_EXECUTE ---
                r = await hooks.run(Phase.PRE_EXECUTE, ctx)
                if r.action == HookAction.SHORT_CIRCUIT:
                    async for ev in reply_without_agent(r.payload):
                        yield ev
                    skip_agent = True
                elif r.action == HookAction.SKIP_AGENT:
                    skip_agent = True

            if not skip_agent:
                self._apply_context_injections(ctx)
                # --- [fixed 3] execute agent ---
                async for ev in envelope.emit_response_created():
                    yield ev
                if inbox is not None:
                    inbox.agent = ctx.agent
                executor = AgentExecutor(ctx.agent, envelope)
                logger.debug(
                    "Agent input: %s",
                    _get_last_user_text(
                        ctx.input_msgs,
                    )
                    or "(empty)",
                )
                await record_agent_activity()
                from ..providers.model_selection import runtime_model_context
                from ..plugins._identity import from_runtime, request_identity

                exhausted = object()
                pre_model_timeout = EnvVarLoader.get_float(
                    _PRE_MODEL_TIMEOUT_ENV,
                    _PRE_MODEL_TIMEOUT_DEFAULT_SECONDS,
                    min_value=0.0,
                )
                loop = asyncio.get_running_loop()
                first_event_deadline = (
                    loop.time() + pre_model_timeout
                    if pre_model_timeout > 0
                    else None
                )
                first_real_event = False
                async with aclosing(executor.run(ctx.input_msgs)) as events:
                    while True:
                        # Reset before yielding: consumers and finalizers may
                        # resume/close this generator in a different task.
                        with runtime_model_context(
                            getattr(ctx.agent, "model", None),
                        ):
                            if (
                                first_real_event
                                or first_event_deadline is None
                            ):
                                ev = await anext(events, exhausted)
                            else:
                                remaining = first_event_deadline - loop.time()
                                if remaining <= 0:
                                    self._log_task_stacks(pre_model_timeout)
                                    raise AgentPreModelStallError(
                                        pre_model_timeout,
                                    )
                                try:
                                    ev = await asyncio.wait_for(
                                        anext(events, exhausted),
                                        timeout=remaining,
                                    )
                                except asyncio.TimeoutError as exc:
                                    self._log_task_stacks(pre_model_timeout)
                                    raise AgentPreModelStallError(
                                        pre_model_timeout,
                                    ) from exc
                            identity_token = request_identity.set(
                                from_runtime(ctx),
                            )
                            try:
                                ev = await anext(events, exhausted)
                            finally:
                                request_identity.reset(identity_token)
                        if ev is exhausted:
                            break
                        # Heartbeats keep the transport alive while the
                        # agent is inside hooks/compaction.  They are not
                        # evidence that the model call started.
                        if (
                            not first_real_event
                            and getattr(ev, "type", None) != "heartbeat"
                        ):
                            first_real_event = True
                        yield ev

                if inbox is not None and not inbox.closed:
                    await inbox.close()

            if skip_agent:
                await keep_handoff_pending()

            # --- [phase 6] POST_RESPONSE ---
            await hooks.run(Phase.POST_RESPONSE, ctx)

            # Finalize envelope (complete message + response).
            async for ev in envelope.finalize():
                yield observe_completion(ev)

        except GeneratorExit:
            # The consumer closed the stream; persist without yielding an
            # error envelope into a generator that is already closing.
            if not response_completed:
                ctx.error = asyncio.CancelledError()
                await self._try_save_on_cancel(ctx)
            raise
        except (asyncio.CancelledError, KeyboardInterrupt) as e:
            ctx.error = e
            # The Task's _must_cancel flag may still be True after
            # catching CancelledError, causing the next await to raise
            # CancelledError again.  Wrap ON_ERROR hooks so that
            # cancel_envelope is always yielded — the frontend SDK
            # needs a terminal {object:response} event to
            # exit loading state.
            try:
                await hooks.run(Phase.ON_ERROR, ctx)
            except asyncio.CancelledError:
                logger.debug(
                    "ON_ERROR hooks skipped due to asyncio "
                    "re-cancellation (session=%s)",
                    getattr(ctx, "session_id", ""),
                )

            # Persist agent state so the interrupted turn is not lost.
            # asyncio.shield protects the save from task re-cancellation.
            await self._try_save_on_cancel(ctx)

            async for ev in envelope.cancel_envelope():
                yield ev
            raise
        except AgentPreModelStallError as e:
            # Emit the terminal error before any cleanup that might itself
            # be blocked by the same condition, so the client never keeps
            # an open-ended "running" spinner.
            ctx.error = e
            logger.error(
                "runtime: pre-model stall session=%s: %s",
                getattr(ctx, "session_id", ""),
                e,
            )
            async for ev in envelope.error_envelope(
                str(e),
                e.error_code or "AGENT_PRE_MODEL_STALL",
            ):
                yield ev
            raise
        except ConfigurationException as e:
            ctx.error = e
            logger.info(
                "runtime: configuration required session=%s code=%s",
                getattr(ctx, "session_id", ""),
                e.error_code or "CONFIGURATION_REQUIRED",
            )
            async for ev in envelope.error_envelope(
                e.message or str(e),
                e.error_code or "CONFIGURATION_REQUIRED",
            ):
                yield ev
            raise
        except BaseException as e:
            ctx.error = e
            await self._try_save_on_cancel(ctx)
            logger.error(
                "runtime: unhandled error session=%s: %s",
                getattr(ctx, "session_id", ""),
                e,
                exc_info=True,
            )
            await hooks.run(Phase.ON_ERROR, ctx)
            err_text = ctx.extras.get(
                "_error_text",
                str(e) or e.__class__.__name__,
            )
            err_code = ctx.extras.get(
                "_error_code",
                e.__class__.__name__,
            )
            async for ev in envelope.error_envelope(
                err_text,
                err_code,
            ):
                yield ev
            raise
        finally:
            # Close agent first so governor can flush audit log and persist
            # policy before downstream FINALLY hooks observe the context.
            # See ``QwenPawAgent.close`` (agents/react_agent.py).
            try:
                agent = getattr(ctx, "agent", None)
                if agent is not None and hasattr(agent, "close"):
                    try:
                        await agent.close()
                    except Exception:  # pylint: disable=broad-except
                        logger.warning(
                            "runtime: agent.close() failed session=%s",
                            getattr(ctx, "session_id", ""),
                            exc_info=True,
                        )
                await hooks.run(Phase.FINALLY, ctx)
            finally:
                if isinstance(request, AgentRequest):
                    request._channel_control_state = (
                        None  # pylint: disable=protected-access
                    )

    # ----------------------------------------------------------------- helpers

    async def _start_modes(self, ctx: HookContext) -> None:
        """Prepare every registered mode for the current user turn."""
        for mode in self.workspace.plugins.modes:
            try:
                await mode.on_turn_start(ctx)
            except Exception:
                logger.warning(
                    "mode '%s' turn start raised",
                    getattr(mode, "name", "?"),
                    exc_info=True,
                )

    @staticmethod
    def _log_task_stacks(timeout_seconds: float) -> None:
        """Dump every live task's await chain after a pre-model stall.

        The dump is deliberately limited to task names, coroutine
        qualnames and source locations.  It identifies which shared lock
        or thread hand-off the run is stuck on without logging prompt
        content or credentials.
        """
        logger.error(
            "runtime: no agent event before the model call within %.1fs; "
            "dumping task stacks",
            timeout_seconds,
        )
        current = asyncio.current_task()
        for task in asyncio.all_tasks():
            if task is current or task.done():
                continue
            try:
                frames = task.get_stack(limit=8)
                locations = " <- ".join(
                    f"{frame.f_code.co_filename}:{frame.f_lineno}"
                    for frame in frames
                )
                coro = task.get_coro()
                logger.error(
                    "runtime stall: task=%s coro=%s stack=%s",
                    task.get_name(),
                    getattr(coro, "__qualname__", type(coro).__name__),
                    locations or "<no frames>",
                )
            except Exception:  # pylint: disable=broad-except
                logger.debug(
                    "runtime stall: could not inspect task %s",
                    task.get_name(),
                    exc_info=True,
                )

    async def _try_save_on_cancel(self, ctx: HookContext) -> None:
        """Persist session state on cancellation.

        Before snapshotting, any partial streaming content accumulated in
        the ``Envelope`` is injected into the agent's context so the
        interrupted turn's text is not lost on reload.

        ``state_dict()`` is called synchronously to snapshot the agent
        state *before* any further event-loop iteration. Persistence is
        awaited through repeated cancellation so draining a native request
        also drains its final save before Scroll migration can complete.

        .. note:: Why hardcoded instead of a hook?

           This runs *outside* the ``try/except`` that wraps
           ``hooks.run(Phase.ON_ERROR)``, so it executes even when
           re-cancellation skips all ON_ERROR hooks.  The synchronous
           parts (inject + restore + state_dict) complete before any ``await``,
           and cancellation protection covers the I/O — guarantees that a
           generic hook framework cannot provide.

        TODO: Session saving and cron history restoration have cancel-path
         equivalents here. Other ``POST_RESPONSE`` and plugin hooks are
         skipped on /stop.  A future improvement should unify the
         cancel and normal paths — e.g. via a dedicated ``ON_CANCEL``
         phase with per-hook shield execution — so plugins can
         participate in the cancel lifecycle.  ``ctx._envelope`` should
         also be promoted to a first-class ``HookContext`` field.
        """
        request = getattr(ctx, "request", None)
        request_context = getattr(request, "request_context", None)
        if is_ephemeral_request(request):
            return

        agent = getattr(ctx, "agent", None)
        if agent is None:
            return
        workspace = getattr(ctx, "workspace", None)
        session = getattr(workspace, "session", None) if workspace else None
        if session is None:
            return
        try:
            envelope = getattr(ctx, "_envelope", None)
            cancel_reason = self._cancellation_reason(ctx.error)
            if envelope is not None:
                self._inject_partial_response(
                    agent,
                    envelope,
                    cancel_reason=cancel_reason,
                )

            from ..hooks.cron.cron_hook import restore_cron_context
            from ._state_utils import StateProxy

            restore_cron_context(ctx)
            proxy = StateProxy()
            proxy.data = agent.state_dict()
            request = ctx.request
            from .console_turn_state import REGENERATE_FROM, stamp_console_turn

            # A failed replacement must not destroy the previously saved turn.
            if (getattr(request, "request_context", None) or {}).get(
                REGENERATE_FROM,
            ):
                return
            stamp_console_turn(
                proxy.data,
                request,
                (
                    "canceled"
                    if isinstance(
                        ctx.error,
                        (asyncio.CancelledError, KeyboardInterrupt),
                    )
                    else "failed"
                ),
                ctx.error,
            )
            user_id = getattr(request, "user_id", "") or ctx.session_id
            channel = getattr(request, "channel", "") or ""
            save = session.save_session_state
            save_kwargs = {}
            turn_id = (request_context or {}).get(
                TRANSCRIPT_TURN_ID_CONTEXT_KEY,
            )
            if (
                turn_id
                and isinstance(request_context, dict)
                and request_context.get(TRANSCRIPT_RECORDING_READY_KEY)
                and callable(
                    getattr(type(session), "save_turn_session_state", None),
                )
            ):
                save = session.save_turn_session_state
                save_kwargs["turn_id"] = str(turn_id)
                if TURN_COMMIT_KEY in request_context:
                    save_kwargs["pending_commit"] = request_context[
                        TURN_COMMIT_KEY
                    ]
            await run_async_to_completion(
                save(
                    session_id=ctx.session_id,
                    user_id=user_id,
                    channel=channel,
                    agent=proxy,
                    **save_kwargs,
                ),
            )
            logger.info(
                "cancel-save: persisted interrupted turn "
                "(session=%s reason=%s)",
                ctx.session_id,
                cancel_reason or "unknown",
            )
        except asyncio.CancelledError:
            logger.info(
                "cancel-save: finished waiting for persistence after "
                "repeated cancellation (session=%s)",
                ctx.session_id,
            )
        except Exception:
            logger.debug(
                "cancel-save: failed (session=%s)",
                ctx.session_id,
                exc_info=True,
            )
            raise

    # pylint: disable=too-many-branches
    @staticmethod
    def _inject_partial_response(
        agent: Any,
        envelope: Any,
        *,
        cancel_reason: str | None = None,
    ) -> None:
        """Inject accumulated streaming content from *envelope* into the
        agent's context so a cancel-save includes the partial response.

        Two responsibilities:

        1. **Partial text/thinking** — uses ``Envelope.collect_partial_blocks``
           to obtain content from the *interrupted* reasoning iteration, with
           a deduplication guard against double-saving.

        2. **Dangling tool calls** — AgentScope's
           ``_close_unfinished_tool_calls`` normally patches the context in a
           ``finally`` block, but its ``yield`` statements fail when the
           generator is being closed.  We replicate the context-mutation logic
           here (without yields) so that every tool call has a matching
           ``ToolResultBlock`` on reload.
        """
        # pylint: disable=too-many-nested-blocks
        try:
            from agentscope.message import TextBlock, ThinkingBlock

            # --- 1) Partial text/thinking injection ---
            partial = envelope.collect_partial_blocks()
            injected = 0

            if partial:
                agent_state = getattr(agent, "state", None)
                ctx_list = (
                    getattr(agent_state, "context", None)
                    if agent_state
                    else None
                )
                existing_texts: set[str] = set()
                if ctx_list and len(ctx_list) > 0:
                    last = ctx_list[-1]
                    if getattr(last, "role", None) == "assistant":
                        for blk in getattr(last, "content", []) or []:
                            if getattr(blk, "type", None) == "text":
                                existing_texts.add(
                                    getattr(blk, "text", ""),
                                )
                            elif getattr(blk, "type", None) == "thinking":
                                existing_texts.add(
                                    getattr(blk, "thinking", ""),
                                )

                blocks: list = []
                for btype, content in partial:
                    if content in existing_texts:
                        continue
                    if btype == "thinking":
                        blocks.append(ThinkingBlock(thinking=content))
                    else:
                        blocks.append(TextBlock(text=content))
                if blocks:
                    # pylint: disable=protected-access
                    agent._save_to_context(blocks)
                injected = len(blocks)

            # --- 2) Close dangling tool calls ---
            closed = Runtime._close_dangling_tool_calls(
                agent,
                envelope,
                cancel_reason=cancel_reason,
            )

            if injected or closed:
                logger.info(
                    "cancel-save: injected %d partial block(s), "
                    "closed %d dangling tool call(s) reason=%s",
                    injected,
                    closed,
                    cancel_reason or "unknown",
                )
        except Exception:
            logger.debug(
                "cancel-save: partial response injection failed",
                exc_info=True,
            )

    @staticmethod
    def _close_dangling_tool_calls(
        agent: Any,
        envelope: Any,
        *,
        cancel_reason: str | None = None,
    ) -> int:
        """Ensure every ``ToolCallBlock`` in the context has a matching
        ``ToolResultBlock``.

        AgentScope's ``_close_unfinished_tool_calls`` patches the context
        inside a generator ``finally`` block, but its ``yield`` statements
        trigger ``RuntimeError`` when the generator is being torn down.
        We replicate the mutation-only logic so dangling tool calls are
        properly closed before ``state_dict()`` is called.

        Returns the number of tool calls closed.
        """
        from agentscope.message import (
            ToolCallBlock,
            ToolCallState,
            ToolResultBlock,
            ToolResultState,
        )

        state = getattr(agent, "state", None)
        context = getattr(state, "context", None) if state else None
        if not context:
            return 0

        last_msg = context[-1]
        if getattr(last_msg, "role", None) != "assistant":
            return 0
        if getattr(last_msg, "name", None) != getattr(agent, "name", ""):
            return 0

        content = getattr(last_msg, "content", None)
        if not isinstance(content, list):
            return 0

        # Find tool calls without matching results.
        awaiting: dict[str, int] = {}
        for idx, block in enumerate(content):
            if isinstance(block, ToolCallBlock):
                awaiting[block.id] = idx
            elif isinstance(block, ToolResultBlock):
                awaiting.pop(block.id, None)

        if not awaiting:
            return 0

        # Incorporate any partial output accumulated in the envelope.
        envelope_tool_output = envelope.collect_tool_output()

        interruption_msg = Runtime._runtime_cancel_message(cancel_reason)

        closed = 0
        for call_id, idx in awaiting.items():
            block = content[idx]
            block.state = ToolCallState.FINISHED

            output = envelope_tool_output.get(call_id, "")
            if output:
                output += "\n" + interruption_msg
            else:
                output = interruption_msg

            content.append(
                ToolResultBlock(
                    id=call_id,
                    name=block.name,
                    output=output,
                    state=ToolResultState.INTERRUPTED,
                ),
            )
            closed += 1

        return closed

    @staticmethod
    def _cancellation_reason(error: BaseException | None) -> str | None:
        """Read the reason attached by ``Task.cancel(reason)``."""
        from ..tool_calls import cancellation_reason

        return cancellation_reason(error)

    @staticmethod
    def _runtime_cancel_message(cancel_reason: str | None) -> str:
        """Build an accurate persisted result for a cancelled runtime."""
        if cancel_reason == "user":
            detail = "The tool call was cancelled by the user."
        elif cancel_reason == "timeout":
            detail = "The tool call was cancelled due to timeout."
        elif cancel_reason == "task_timeout":
            detail = "The tool call was cancelled because the task timed out."
        elif cancel_reason == "agent":
            detail = "The tool call was cancelled by the agent."
        elif cancel_reason == "shutdown":
            detail = "The tool call was interrupted during shutdown."
        else:
            detail = "The tool call was interrupted before completion."
        return f"<system-reminder>{detail}</system-reminder>"

    @staticmethod
    def normalize_request(request: Any) -> Any:
        """Resolve request identity before leasing or recording a turn."""
        from ..schemas import AgentRequest

        if isinstance(request, dict):
            request = AgentRequest(**request)
        if not getattr(request, "session_id", None):
            request.session_id = uuid.uuid4().hex
        if not getattr(request, "user_id", None) and not (
            isinstance(request, AgentRequest)
            and request._channel_actor_unknown
            is True  # pylint: disable=protected-access
            and request.user_id == ""
        ):
            request.user_id = request.session_id
        return request

    def _build_context(self, request: Any) -> HookContext:
        workspace_dir = getattr(self.workspace, "workspace_dir", None)
        # Prefer the workspace's resolved agent id over a bare "default", so an
        # agent selected by header (no body agent_id) loads its own config.
        agent_id = (
            getattr(request, "agent_id", None)
            or getattr(self.workspace, "agent_id", None)
            or "default"
        )
        session_id = request.session_id
        root_session_id = getattr(request, "root_session_id", "") or session_id
        root_agent_id = getattr(request, "root_agent_id", "") or agent_id
        # Only in-process callers can set a trusted message tag (currently the
        # background-task notifier). The request validator strips the private
        # attribute from any client-supplied body, so a remote caller cannot
        # make its own message render as a synthetic one.
        trusted_tag = getattr(request, "_trusted_tag", None)

        return HookContext(
            request=request,
            session_id=session_id,
            agent_id=agent_id,
            root_session_id=root_session_id,
            root_agent_id=root_agent_id,
            workspace_dir=workspace_dir,
            workspace=self.workspace,
            app_services=self.app_services,
            input_msgs=_request_input_to_msgs(
                request.input,
                default_tag=(trusted_tag or EXTERNAL_USER_QUERY_MESSAGE_TAG),
            ),
        )

    @staticmethod
    def _apply_context_injections(ctx: HookContext) -> None:
        """Merge context_injections into input_msgs as a system hint.

        Sorts injections by priority (ascending) and prepends a
        single system-role message so the agent sees the dynamic
        context in its current turn.
        """
        injections = ctx.context_injections
        if not injections:
            return
        sorted_inj = sorted(
            injections,
            key=lambda x: x.get("priority", 100),
        )
        parts = [inj["content"] for inj in sorted_inj if inj.get("content")]
        if not parts:
            return
        try:
            from agentscope.message import Msg, TextBlock

            hint_msg = Msg(
                name="system",
                role="user",
                content=[
                    TextBlock(
                        type="text",
                        text="\n\n".join(parts),
                    ),
                ],
            )
            ctx.input_msgs.insert(0, hint_msg)
        except Exception:
            logger.debug(
                "runtime: failed to inject context: %d items",
                len(parts),
            )


__all__ = ["Runtime"]
