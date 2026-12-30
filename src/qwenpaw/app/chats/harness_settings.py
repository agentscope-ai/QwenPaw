# -*- coding: utf-8 -*-
"""The Harness, model and permission that a Console chat runs with.

The chat page reads and saves them here. A message is admitted here, on
every route that takes one, by the settings that its chat has by then.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ...config.config import agent_backend_settings
from ...plugins.activity import PluginBusyError
from ...plugins.errors import SDKError
from ...plugins.harnesses import (
    HarnessModel,
    HarnessOperationNotSupportedError,
)
from ...runtime.backends.approval import (
    NATIVE_PRESETS,
    Approval,
    ApprovalChanged,
    chat_approval,
    preview_switch,
    shown_by_older_client,
)
from ...runtime.backends.execution import HarnessResumeError
from ...runtime.backends.session import own_console_chat
from ...utils.io_utils import run_sync_io
from .harness_selection import (
    SelectionError,
    approval_changed,
    harness_changed,
    require_usable,
    resolve_selection,
)
from .models import chat_identity
from .resolver import is_app_owned_chat


class SessionModeChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(max_length=128)
    mode: str | None = Field(default=None, max_length=64)


class SessionHarnessSettings(BaseModel):
    session_mode: SessionModeChoice | None = None
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, min_length=1, max_length=256)
    reasoning_effort: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )
    approval_preset: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
    )


class HarnessSwitchExpectation(BaseModel):
    """The choices shown before switching. None of these grant permission."""

    source: str
    source_approval: str | None
    target: str
    target_approval: str | None


class SessionBackendUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backend_id: str | None = Field(min_length=1, max_length=128)
    settings: SessionHarnessSettings | None = None
    expected_switch: HarnessSwitchExpectation | None = None
    migrate_approval: bool = False
    preferences_only: bool = False
    draft_settings: dict[str, SessionHarnessSettings] = Field(
        default_factory=dict,
    )


def merge_harness_settings(
    runtime: dict,
    patches: dict[str, dict],
    **selection,
) -> dict:
    """A chat's runtime settings with these changes, as they are stored.

    ``patches`` holds the changed preferences of each Harness, where None
    clears one. ``selection`` replaces the chat's own Harness.
    """
    saved = runtime.get("harness_settings") or {}
    merged = {
        name: {
            key: value
            for key, value in {
                **saved.get(name, {}),
                **patches.get(name, {}),
            }.items()
            if value is not None
        }
        for name in saved | patches
    }
    runtime = {
        **runtime,
        **selection,
        "harness_settings": {k: v for k, v in merged.items() if v},
    }
    # A cleared choice is removed, not stored as an empty one.
    for key in ("backend", "harness_settings"):
        if not runtime.get(key):
            runtime.pop(key, None)
    return runtime


@dataclass(frozen=True)
class ModelCatalog:
    """The models of a Harness, and what its Agent sets for it."""

    models: Sequence[HarnessModel]
    defaults: dict


@dataclass(frozen=True)
class PreparedPreferences:
    """A change and its model catalog, prepared before locking the chat.

    A draft may remember preferences for other Harnesses. An unsupported
    model or effort in those preferences cannot block the current choice.
    """

    patch: dict
    catalog: ModelCatalog | None = None
    remembered: bool = False


async def _read_model_catalog(workspace, backend_id) -> ModelCatalog:
    from ...config.config import load_agent_config_async

    config = await load_agent_config_async(workspace.agent_id)
    defaults = agent_backend_settings(config, backend_id)
    models = await workspace.backend_runtime.call(
        backend_id,
        "models",
        defaults,
    )
    return ModelCatalog(models, defaults)


def _preferred_model(catalog: ModelCatalog, preferences):
    """Find the listed model that these preferences run on.

    Returns it with whether it takes their effort, or None and False when
    it is not listed.
    """
    models = catalog.models
    selected = preferences.get("model") or catalog.defaults.get("model")
    model = (
        next((m for m in models if m.id == selected), None)
        if selected
        else next(
            (m for m in models if m.is_default),
            next(iter(models), None),
        )
    )
    if model is None:
        return None, False
    effort = preferences.get("reasoning_effort")
    return model, not effort or effort in model.reasoning_efforts


class UnusablePreference(ValueError):
    """A model or effort that the Harness of the chat cannot take."""


@contextmanager
def _selection_conflicts():
    """Answer a request that its chat's selection stops with a conflict."""
    try:
        yield
    except SelectionError as exc:
        raise HTTPException(409, exc.detail()) from exc


def _usable_preferences(prepared: PreparedPreferences, saved):
    """Complete a change to a Harness's preferences from the saved ones.

    One ``remembered`` for another Harness loses a model that is no longer
    listed, and an effort that its model does not take.
    """
    catalog = prepared.catalog
    if catalog is None:
        return prepared.patch
    patch = dict(prepared.patch)
    combined = {**saved, **patch}
    model, takes_effort = _preferred_model(catalog, combined)
    if not prepared.remembered:
        if model is None:
            raise UnusablePreference("Model unavailable for this backend")
        if not takes_effort:
            raise UnusablePreference(
                "Unsupported reasoning effort for this model",
            )
    else:
        if not takes_effort:
            patch.pop("reasoning_effort", None)
            combined.pop("reasoning_effort", None)
        if model is None:
            patch.pop("model", None)
            return patch
    # The Agent's level is only inherited together with its model. Save a
    # compatible one with a model that the chat selects.
    inherited = catalog.defaults.get("reasoning_effort")
    if (
        model.id != catalog.defaults.get("model")
        and "reasoning_effort" not in combined
        and inherited in model.reasoning_efforts
    ):
        patch["reasoning_effort"] = inherited
    return patch


def _routing(runtime):
    """What the chat itself says of its Harness. None of it once unset."""
    return runtime.get("backend"), bool(runtime.get("backend_initialized"))


def _has_selection(runtime):
    """Whether a chat saved a choice that the draft of one must not replace."""
    return any(_routing(runtime)) or bool(runtime.get("harness_settings"))


def _restricts_approval(config, harness, runtime, capabilities, preset_id):
    """Whether a browser's own permission may become the chat's.

    It is only an upper bound. Never overwrite a decision saved by another
    tab or relax the current Agent policy.
    """
    saved = (runtime.get("harness_settings") or {}).get(harness, {})
    presets = capabilities.approval_presets if capabilities else ()
    preset = next((p for p in presets if p.id == preset_id), None)
    if saved.get("approval_preset") or preset is None:
        return False
    active = chat_approval(config, harness, runtime, capabilities)
    prior = Approval(preset.id, preset.settings, preset)
    return active is not None and prior.accepts(active.key, presets)


async def _chat_has_started(workspace, chat):
    """Whether a turn or a native thread already belongs to this chat.

    A turn that was sent and then failed counts: it may have been read.
    """
    identity = chat_identity(chat)
    await workspace.session.ensure_legacy_migrated(**identity)
    state = await run_sync_io(
        workspace.transcript_store.read_provider_state,
        **identity,
    )
    return bool(
        state["has_history"]
        or state["binding"]
        or state["has_failed_delivery"],
    )


async def _first_choice_came_late(workspace, chat, target):
    """A started chat keeps its Harness and settings, whatever a draft says.

    Returns that chat as it is now, or None while it has not started.
    """
    if not await _chat_has_started(workspace, chat):
        return None
    # The turn that started the chat may have come with another choice.
    current = await workspace.chat_manager.get_chat(chat.id)
    if current is None or is_app_owned_chat(current):
        raise HTTPException(404, "Chat not found")
    if target and target != await workspace.chat_harness(
        workspace.config,
        current,
    ):
        raise HTTPException(
            409,
            "This chat already has history. Select its Harness again before sending.",
        )
    return current


async def _prepare_preferences(
    workspace,
    backend,
    settings,
    *,
    remembered=False,
) -> PreparedPreferences:
    """Resolve what ``settings`` change, before locking chat admission.

    A field that was not sent keeps what the chat saved. One sent as null
    clears it. This is strict for the Harness the chat selects. One that is
    ``remembered`` for another loses what that Harness cannot take, except a
    permission it no longer offers: that is saved as sent, and shows as
    unavailable until the user chooses.
    """
    patch = settings.model_dump(exclude_unset=True) if settings else {}
    if "model" in patch and patch["model"] is None:
        # The effort was chosen for that model.
        patch.setdefault("reasoning_effort", None)
    if not patch:
        return PreparedPreferences({}, remembered=remembered)
    if not backend or (
        backend == "qwenpaw" and set(patch) != {"approval_preset"}
    ):
        raise HTTPException(422, "Native models use the chat model settings")

    chosen = patch.get("approval_preset")
    catalog, presets = None, NATIVE_PRESETS
    if backend != "qwenpaw":
        require = workspace.backend_runtime.require_session_handoff
        try:
            capabilities = require(backend)
            if "session_mode" in patch and (
                not capabilities.session_modes
                or not patch["session_mode"]
                or "approval_preset" in patch
            ):
                raise HTTPException(422, "Invalid native Harness mode")
            for field, offered, label in (
                ("model", capabilities.model_selection, "model selection"),
                (
                    "reasoning_effort",
                    capabilities.reasoning_effort,
                    "reasoning effort",
                ),
            ):
                if not patch.get(field) or offered:
                    continue
                if not remembered:
                    raise HTTPException(
                        422,
                        f"This backend does not support {label}",
                    )
                del patch[field]
            if patch.get("model") or patch.get("reasoning_effort"):
                try:
                    catalog = await _read_model_catalog(workspace, backend)
                except (SDKError, OSError, PluginBusyError):
                    # Its process may have ended, or its plugin was busy.
                    if not remembered:
                        raise
                    patch.pop("model", None)
                    patch.pop("reasoning_effort", None)
            if chosen:
                # It may have gone away while its models were read.
                presets = require(backend).approval_presets
        except SDKError as exc:
            if not remembered:
                raise HTTPException(409, str(exc)) from exc
            # A Harness that cannot switch takes nothing.
            return PreparedPreferences({}, remembered=True)
    if chosen and not remembered and all(p.id != chosen for p in presets):
        raise HTTPException(422, "Unknown chat permission")
    return PreparedPreferences(patch, catalog, remembered)


@asynccontextmanager
async def _editable_chat(workspace, chat, *, or_running=False):
    """Yield the chat as it is now, and let no turn of it start meanwhile.

    A turn keeps the model and permission that it started with. The user can
    choose them for the next one ``or_running``, but not its Harness.
    """
    async with workspace.sessions.edit_idle_chat(
        chat,
        or_running=or_running,
    ) as editable:
        if not editable:
            raise HTTPException(409, "Wait for the active chat turn to finish")
        current = await workspace.chat_manager.get_chat(chat.id)
        if current is None:
            raise HTTPException(404, "Chat not found")
        yield current


async def _write_selection(workspace, chat, edit):
    """Save what ``edit`` makes of the chat's settings, or say why not.

    Its caller has read the plugins, the models and the older binding of the
    chat. What the chat saved since is only known to ``edit``, which may not
    wait for anything.
    """
    try:
        with _selection_conflicts():
            updated = await workspace.chat_manager.edit_runtime_context(
                chat.id,
                edit,
            )
    except UnusablePreference as exc:
        raise HTTPException(422, str(exc)) from exc
    if updated is None:
        raise HTTPException(404, "Chat not found")
    return updated


def _check_routing(chat, runtime):
    """Refuse once the chat is routed another way than when it was read."""
    read = (chat.meta or {}).get("runtime_context") or {}
    if _routing(runtime) != _routing(read):
        raise _backend_changed()


def _backend_changed():
    return SelectionError(
        "The chat backend changed. Review its current selection before saving.",
    )


def _switch_changed():
    return SelectionError(
        "The chat permissions changed. Review them before switching.",
        code="harness_switch_changed",
    )


def _check_preview(workspace, choice, runtime, source, effective, prepared):
    """Hold a choice to the preview that comes with it, if one does.

    A preview never grants a write or lets another tab silently replace the
    confirmed policy.
    """
    if choice.expected_switch is None:
        return
    expected = preview_switch(
        workspace.config,
        workspace.backend_runtime.approval_capabilities,
        runtime,
        source,
        effective,
    )["expected_switch"]
    if choice.expected_switch.model_dump() != expected or any(
        "approval_preset" in change.patch for change in prepared.values()
    ):
        raise _switch_changed()


def _merge_choice(workspace, choice, runtime, source, effective, prepared):
    """The chat's settings with this choice, from the ones it saved last.

    ``prepared`` has the change of each Harness.
    """
    _check_preview(workspace, choice, runtime, source, effective, prepared)
    saved = runtime.get("harness_settings") or {}
    patches = {
        backend: _usable_preferences(change, saved.get(backend, {}))
        for backend, change in prepared.items()
        if change.patch
    }
    if not choice.preferences_only and effective != "qwenpaw":
        caps = workspace.backend_runtime.approval_capabilities(effective)
        if (
            caps
            and getattr(caps, "session_modes", False)
            and not patches.get(effective, {}).get("session_mode")
            and not saved.get(effective, {}).get("session_mode")
        ):
            raise HTTPException(409, "Select a Harness mode first")
    if choice.preferences_only:
        return merge_harness_settings(runtime, patches)
    return merge_harness_settings(
        runtime,
        patches,
        backend=choice.backend_id,
        backend_initialized=True,
    )


async def _selected_harness(workspace, chat, source, target):
    """The Harness that a chat gets with this choice, if it can take it.

    No ``target`` is the Agent's own.
    """
    from ...config.config import load_agent_config_async

    if not target:
        target = (await load_agent_config_async(workspace.agent_id)).backend
    if target == "qwenpaw":
        return target
    try:
        if target == source:
            workspace.backend_runtime.require_available(target)
        else:
            workspace.backend_runtime.require_session_handoff(target)
    except HarnessOperationNotSupportedError as exc:
        # The first choice of a chat without history is no switch, whether or
        # not it comes with a message.
        if await _chat_has_started(workspace, chat):
            raise HTTPException(409, str(exc)) from exc
    except SDKError as exc:
        raise HTTPException(409, str(exc)) from exc
    return target


def _check_preferences_named(choice):
    if not (choice.settings and choice.backend_id):
        raise HTTPException(
            422,
            "Specify the backend and chat preferences to update",
        )


def _check_takes_choice(chat):
    if not own_console_chat(chat):
        raise HTTPException(
            422,
            "Backend switching is available in console chats",
        )


async def save_first_choice(workspace, chat, choice, *, queued=False):
    """Save the draft that came with the message that starts its chat.

    A chat that started or saved a choice meanwhile keeps its own.
    """
    _check_takes_choice(chat)
    target = choice.backend_id
    # The draft of a message that waited in a queue gives way to a chat
    # that started meanwhile: the message runs as that chat is set.
    drafted = None if queued else target
    late = await _first_choice_came_late(workspace, chat, drafted)
    if late:
        return late
    if choice.migrate_approval:
        raise HTTPException(422, "Expected a saved chat permission only")
    if target in choice.draft_settings:
        raise HTTPException(422, "The same backend was specified twice")
    # Preferences alone leave the chat with the Harness of its Agent.
    inherits = choice.preferences_only
    if inherits:
        _check_preferences_named(choice)
    prepared = {
        backend: await _prepare_preferences(
            workspace,
            backend,
            settings,
            remembered=True,
        )
        for backend, settings in choice.draft_settings.items()
    }
    prepared[target] = await _prepare_preferences(
        workspace,
        target,
        choice.settings,
    )
    async with _editable_chat(
        workspace,
        chat,
        or_running=inherits,
    ) as current:
        # A first turn may have ended while the model catalog was read.
        late = await _first_choice_came_late(workspace, current, drafted)
        if late:
            return late
        source = await workspace.chat_harness(workspace.config, current)
        effective = source
        if not inherits:
            effective = await _selected_harness(
                workspace,
                current,
                source,
                target,
            )

        def edit(runtime):
            if _has_selection(runtime):
                return None
            _check_routing(current, runtime)
            if inherits and source != target:
                raise _backend_changed()
            return _merge_choice(
                workspace,
                choice,
                runtime,
                source,
                effective,
                prepared,
            )

        return await _write_selection(workspace, current, edit)


async def _save_preferences(workspace, chat, choice):
    """Set the model, effort or permission of the Harness that a chat has."""
    _check_preferences_named(choice)
    target = choice.backend_id
    change = await _prepare_preferences(workspace, target, choice.settings)
    async with _editable_chat(workspace, chat, or_running=True) as current:
        source = await workspace.chat_harness(workspace.config, current)

        def edit(runtime):
            _check_routing(current, runtime)
            if source != target:
                raise _backend_changed()
            return _merge_choice(
                workspace,
                choice,
                runtime,
                source,
                source,
                {target: change},
            )

        return await _write_selection(workspace, current, edit)


async def _migrate_approval(workspace, chat, choice):
    """Adopt the permission that an older page kept in its browser.

    It only ever restricts a chat that saved none.
    """
    if (
        not choice.preferences_only
        or not choice.settings
        or not choice.settings.approval_preset
        or choice.settings.model_fields_set != {"approval_preset"}
    ):
        raise HTTPException(422, "Expected a saved chat permission only")
    _check_preferences_named(choice)
    target, preset = choice.backend_id, choice.settings.approval_preset
    if target == "qwenpaw":
        raise HTTPException(422, "Expected a plugin permission")
    change = await _prepare_preferences(workspace, target, choice.settings)
    async with _editable_chat(workspace, chat) as current:
        source = await workspace.chat_harness(workspace.config, current)

        def edit(runtime):
            _check_routing(current, runtime)
            if source != target:
                raise _backend_changed()
            capabilities = workspace.backend_runtime.approval_capabilities(
                source,
            )
            if not _restricts_approval(
                workspace.config,
                source,
                runtime,
                capabilities,
                preset,
            ):
                return None
            return _merge_choice(
                workspace,
                choice,
                runtime,
                source,
                source,
                {target: change},
            )

        return await _write_selection(workspace, current, edit)


async def _switch_harness(workspace, chat, choice):
    """Give a chat another Harness, or its Agent's when none is named."""
    target = choice.backend_id
    # A mode for the Agent default belongs to the previewed Harness.
    # Keep the chat following the Agent when the default changes.
    named = target
    if not named and choice.settings and choice.settings.session_mode:
        if not choice.expected_switch:
            raise HTTPException(422, "Missing session mode target")
        named = choice.expected_switch.target
    change = await _prepare_preferences(workspace, named, choice.settings)
    async with _editable_chat(workspace, chat) as current:
        source = await workspace.chat_harness(workspace.config, current)
        effective = await _selected_harness(workspace, current, source, target)

        def edit(runtime):
            _check_routing(current, runtime)
            if choice.expected_switch is None and source != effective:
                raise _switch_changed()
            return _merge_choice(
                workspace,
                choice,
                runtime,
                source,
                effective,
                {named: change},
            )

        return await _write_selection(workspace, current, edit)


async def save_session_backend(workspace, chat, choice):
    """Save one change to a chat that exists.

    What a draft chose is saved by ``save_first_choice``.
    """
    _check_takes_choice(chat)
    if choice.draft_settings:
        raise HTTPException(
            422,
            "Initial settings are only accepted with the first message",
        )
    if choice.migrate_approval:
        save = _migrate_approval
    elif choice.preferences_only:
        save = _save_preferences
    else:
        save = _switch_harness
    return await save(workspace, chat, choice)


async def chat_harness_view(workspace, chat, *, draft=False):
    """The settings of a chat, as its page shows them.

    With a ``draft``, the browser holds a first choice that it has not seen
    saved, and is told whether the chat still takes one.
    """
    # Only a chat that a user opened in the Console takes a first choice.
    draft = draft and own_console_chat(chat)
    started = None
    if draft:
        # Whether one can still start this chat follows the rule of the
        # first message.
        started = await _first_choice_came_late(workspace, chat, None)
        chat = started or chat
    runtime = (chat.meta or {}).get("runtime_context") or {}
    backend, approval = await resolve_selection(workspace, chat)
    notice, needs_handoff = None, False
    own = own_console_chat(chat)
    store = workspace.transcript_store
    if own and store is not None:
        identity = chat_identity(chat)
        notice = await asyncio.to_thread(
            store.latest_delivery_notice,
            **identity,
        )
        # Preview the same gap used on send. Selecting a Harness must not
        # open a native thread or deliver any messages.
        state = await asyncio.to_thread(
            store.harness_resume_state,
            harness=backend,
            **identity,
        )
        needs_handoff = state.needs_handoff
    view = {
        "backend_id": runtime.get("backend"),
        "effective_harness": backend,
        "effective_approval": approval.key if approval else None,
        # Only a chat a user opened in the Console saves a Harness, model
        # or permission of its own.
        "session_controls": own,
        "settings": runtime.get("harness_settings") or {},
        "delivery_notice": notice,
        "needs_handoff": needs_handoff,
    }
    if draft:
        view["accepts_draft"] = not (started or _has_selection(runtime))
    return view


def _check_older_page(workspace, harness, approval, controls, level):
    """Compare a chat with the permission that an older page showed.

    Such a page names its own permission with each message, and nothing
    else. Its user has not chosen among the chat's permissions: only the
    same one goes out, not even a tighter one.
    """
    if controls is not None:
        if harness == "qwenpaw":
            # Only a page that shows another Harness sends one.
            raise harness_changed()
        shown = shown_by_older_client(
            workspace.backend_runtime.approval_capabilities(harness),
            controls,
        )
    elif level:
        if harness != "qwenpaw":
            # Only a page that shows the built-in agent sends a level alone.
            raise harness_changed()
        # The built-in agent's permissions are named as its levels are.
        shown = str(level).upper()
    else:
        return
    # The built-in agent of a chat that saved none runs with the level sent,
    # as it always did.
    current = approval.key if approval else None
    if shown and shown != current and (current or harness != "qwenpaw"):
        raise approval_changed(ApprovalChanged(current))


async def check_harness_selection(
    workspace,
    chat,
    *,
    expected=None,
    expected_approval=None,
    legacy_controls=None,
    legacy_level=None,
):
    """Check only local state, and answer a conflict by naming it."""
    with _selection_conflicts():
        harness, approval = await resolve_selection(
            workspace,
            chat,
            expected=expected,
            expected_approval=expected_approval,
        )
        if expected_approval is None and own_console_chat(chat):
            _check_older_page(
                workspace,
                harness,
                approval,
                legacy_controls,
                legacy_level if expected is None else None,
            )
        # An older page is told first that the permission is another one.
        require_usable(approval)
    return harness, approval


async def check_harness_admission(
    workspace,
    chat,
    *,
    expected=None,
    expected_approval=None,
    legacy_controls=None,
    legacy_level=None,
    verify_live=True,
    resume=True,
):
    """Check local ownership on every request and probe the CLI at preflight.

    A request that leaves the saved thread, /new or /clear, does not
    ``resume`` it. A chat that no user opened in the Console runs as the
    Agent says: there is nothing to check. While a turn is running, nobody
    knows yet where it will leave the thread: a message sent meanwhile waits,
    and its own turn checks the thread before it starts.
    """
    if not own_console_chat(chat):
        return {
            "harness": workspace.config.backend,
            "issue": None,
            "effective_approval": None,
        }
    harness, approval = await check_harness_selection(
        workspace,
        chat,
        expected=expected,
        expected_approval=expected_approval,
        legacy_controls=legacy_controls,
        legacy_level=legacy_level,
    )
    issue = None
    resume = resume and not workspace.sessions.is_replying(chat)
    if harness != "qwenpaw" and resume:
        try:
            cwd = await workspace.harness_project(
                workspace.config,
                chat,
                harness,
            )
            await workspace.backend_runtime.resume_binding(
                harness,
                chat_identity(chat),
                cwd=cwd,
                verify_live=verify_live,
                allow_legacy=True,
            )
        except HarnessResumeError as exc:
            issue = exc.detail()
        except SDKError as exc:
            if not str(exc).startswith("backend_unavailable:"):
                raise
            issue = {
                "code": "backend_unavailable",
                "harness": harness,
                "message": str(exc).removeprefix("backend_unavailable: "),
            }
        except ValueError as exc:
            issue = {
                "code": "harness_project_unavailable",
                "harness": harness,
                "message": str(exc),
            }
    return {
        "harness": harness,
        "issue": issue,
        "effective_approval": approval.key if approval else None,
    }
