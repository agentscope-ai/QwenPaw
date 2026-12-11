# -*- coding: utf-8 -*-
"""Replica orchestration: re-create a reference video into a project timeline.

Two modes (see ``user_templates.ReplicaRecipe``):

- ``subject_swap``: cut the reference into <=10s segments, edit each with the
  subject reference (wan3.0 All-in-One edit), remux the ORIGINAL audio back per
  segment, then import each produced segment as a source asset and place it on
  the timeline as an ``EditCreation`` (original_sound preserve) element. The
  existing compose concatenates while keeping the original song.
- ``narrative_rewrite``: keep character identity via the subject reference and
  drive a NEW plot with reference-to-video; produced segments keep their own
  (regenerated) audio. No remux.

Only produced segments enter the project; the raw reference is temporary and
cleaned up. Reuses Creator config (endpoint/key), the OSS temporary upload and
the sanctioned store/commit mutation path.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from models import config as model_config
from models.concurrency import model_slot
from models.media_transport import upload_reference_file_for_provider
from models.video_capabilities import video_edit_max_input_seconds
from domain.enums import CreatorGoalStatus
from domain.errors import ValidationError
from services.file_agent_runtime.models import (
    AgentRunStatus,
    CreatorAgentRunRecord,
)
from services.file_agent_runtime.run_store import CreatorAgentRunStore
from services.runtime_files.session_store import SessionStateConflict
from services.project_files.assets import AssetFileStore
from services.project_files.models import Project
from services.runtime_files.models import (
    ChangeOrigin,
    CreatorSessionStatus,
    ReviewPolicy,
)
from utils.logger import setup_logger

logger = setup_logger("services.media_files.video_replica")

_RUNNING: dict[str, asyncio.Task] = {}
# Projects that passed the entry guard and are still in their pre-registration
# window (upload polling + up to three LLM calls). Without this a second start
# sails through the same guard and both runs clear the timeline.
_PENDING: set[str] = set()
# Every replica background task, so the stop button can reach wrappers whose
# coroutine names differ (adhoc/Agent/resume paths).
_TASKS: dict[str, set[asyncio.Task]] = {}
# Hard cap for any reference file we read or download; a public endpoint must
# never be able to pull an unbounded body into memory or exfiltrate a large
# local file to the model provider.
_MAX_REFERENCE_BYTES = 200 * 1024 * 1024
_REFERENCE_ROOTS: tuple[Path, ...] | None = None
ADHOC_TEMPLATE_ID = "adhoc:replica"


def _reference_roots() -> tuple[Path, ...]:
    """Directories a replica may read references from (plugin + data root)."""
    global _REFERENCE_ROOTS
    if _REFERENCE_ROOTS is None:
        roots = [Path(__file__).resolve().parents[3]]
        try:
            from services.storage_root import require_creator_data_root

            roots.append(Path(require_creator_data_root()).resolve())
        except Exception:  # noqa: BLE001
            pass
        _REFERENCE_ROOTS = tuple(roots)
    return _REFERENCE_ROOTS


def _restricted_bytes(ref: str) -> bytes:
    """Read a local reference, confined to the plugin and data roots.

    Template refs reach this path from project settings / recipe JSON, so a
    forged path (``/etc/passwd``, ``~/.ssh/id_ed25519``) must not be read and
    base64'd to the model provider.
    """
    path = Path(ref).resolve()
    if not any(path.is_relative_to(root) for root in _reference_roots()):
        raise ValidationError("参考文件路径不在允许范围内")
    if not path.is_file():
        raise ValidationError(f"参考文件不存在: {path.name}")
    if path.stat().st_size > _MAX_REFERENCE_BYTES:
        raise ValidationError("参考文件超过 200MB 上限")
    return path.read_bytes()


def _public_http_url(url: str) -> str:
    """Reject non-http(s) and private/loopback/link-local hosts (SSRF)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationError("源视频必须是 http(s) 链接")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except OSError as exc:
        raise ValidationError("源视频域名无法解析") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValidationError("源视频链接不允许指向内网/本地地址")
    return url


def replica_template_for(snap):
    """Saved template recipe, or a synthesized one for template-free runs."""
    from services.media_files.user_templates import (
        ReplicaRecipe,
        UserVideoTemplate,
        resolve_template,
    )

    settings = snap.project.settings
    if settings.replica_template_id:
        template = resolve_template(settings.replica_template_id)
        if template is not None and template.replica is not None:
            return template
    if settings.replica_adhoc:
        return UserVideoTemplate(
            template_id=ADHOC_TEMPLATE_ID,
            name="无模板复刻",
            replica=ReplicaRecipe(
                edit_model=(
                    model_config.get_video_model_name() or "wan3.0-video"
                ),
            ),
        )
    return None


_CAP_RE = re.compile(
    r"前\s*(\d+(?:\.\d+)?|[一二两三四五六七八九十半]+)\s*(分钟|分种|秒|min|s|m)",
)
_ZH_DIGITS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _zh_num(text: str) -> float | None:
    if text.replace(".", "", 1).isdigit():
        return float(text)
    if text == "半":
        return 0.5
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _ZH_DIGITS.get(left, 1) if left else 1
        ones = _ZH_DIGITS.get(right, 0) if right else 0
        return float(tens * 10 + ones)
    return float(_ZH_DIGITS[text]) if text in _ZH_DIGITS else None


def begin_replica_pending(project_id: str) -> bool:
    """Claim the project before the first await; False means already claimed."""
    if project_id in _PENDING:
        return False
    _PENDING.add(project_id)
    return True


def end_replica_pending(project_id: str) -> None:
    _PENDING.discard(project_id)


def spawn_replica_task(project_id: str, coro) -> asyncio.Task:
    """Create a background replica task and keep a strong reference."""
    task = asyncio.create_task(coro)
    _TASKS.setdefault(project_id, set()).add(task)

    def _cleanup(done: asyncio.Task) -> None:
        _TASKS.get(project_id, set()).discard(done)

    task.add_done_callback(_cleanup)
    return task


def replica_running(
    services,
    project_id: str,
    ignore_run_id: str | None = None,
) -> bool:
    """True when a replica run owns the project (registry or durable lease).

    ``ignore_run_id`` skips the caller's own live run: the Agent invokes the
    orchestration tool from inside its own RUNNING run, which must not be
    mistaken for an in-flight replica.
    """
    task = _RUNNING.get(project_id)
    if task is not None and not task.done():
        return True
    if project_id in _PENDING:
        return True
    try:
        session = services.sessions.get_project_session_snapshot(project_id)
        if session.active_run_id and session.active_run_id != ignore_run_id:
            run = CreatorAgentRunStore(services.root).get(
                project_id,
                session.active_run_id,
            )
            return run.status is AgentRunStatus.RUNNING
    except Exception:  # noqa: BLE001
        return False
    return False


def replica_pipeline_active(project_id: str) -> bool:
    """True while this process hosts a live replica task for the project.

    Narrower than :func:`replica_running`: it ignores the Agent's own RUNNING
    run so tool-layer guards can be called from inside an Agent turn without
    self-blocking.
    """
    task = _RUNNING.get(project_id)
    if task is not None and not task.done():
        return True
    return project_id in _PENDING


def replica_start_blocked(services, project_id: str) -> bool:
    """True when a replica already owns the project (task or durable lease).

    The process-local ``_RUNNING`` map misses leases held by finished tool
    turns whose replica task is still generating under a replica-run record;
    the session's active replica-run lease covers that window (double-start
    race seen in project c891cf04).
    """
    if replica_pipeline_active(project_id):
        return True
    try:
        session = services.sessions.get_project_session_snapshot(project_id)
        run_id = session.active_run_id
        if run_id and run_id.startswith("replica-run-"):
            run = CreatorAgentRunStore(services.root).get(project_id, run_id)
            return run.status is AgentRunStatus.RUNNING
    except Exception:  # noqa: BLE001
        return False
    return False


def replica_status(services, project_id: str) -> dict:
    """Agent-facing snapshot for replica_orchestrate(action=status)."""
    running = replica_pipeline_active(project_id)
    try:
        snap = services.projects.read(project_id)
    except Exception:  # noqa: BLE001
        return {"running": running}
    settings = snap.project.settings
    committed = 0
    timeline = snap.project.timelines.items.get("timeline:main")
    if timeline is not None:
        committed = sum(
            1 for key in timeline.elements_by_id if key.startswith("replica-")
        )
    # Source availability, so the Agent never has to guess from the asset
    # list: a template-backed project legitimately has NO project video —
    # the source lives inside the template recipe.
    recipe = None
    template = replica_template_for(snap)
    if template is not None:
        recipe = template.replica
    template_source = bool(recipe and recipe.source_url)
    upload_source = any(
        version.media_kind == "video"
        and not version.logical_asset_id.startswith("replica-")
        for version in snap.project.assets.source_versions_by_id.values()
    )
    return {
        "running": running,
        "segmentsCommitted": committed,
        "lastInstruction": settings.replica_last_prompt or "",
        "lastError": settings.replica_last_error or "",
        "adhoc": bool(settings.replica_adhoc),
        "templateId": settings.replica_template_id or "",
        "sourceReady": bool(template_source or upload_source),
        "sourceFrom": (
            "template"
            if template_source
            else "upload"
            if upload_source
            else "none"
        ),
    }


async def start_adhoc_replica(
    services,
    project_id: str,
    prompt: str = "",
    resume: bool = False,
    interrupt_agent: bool = True,
    ignore_run_id: str | None = None,
    source_ref: str = "",
) -> dict:
    """Template-free replica trigger shared by the HTTP endpoint and the Agent.

    The Agent tool path passes ``interrupt_agent=False``: it must never abort
    its own turn. The adhoc stamp already makes later turns skip the Agent
    coordinator, and the background run owns production from here on.
    ``ignore_run_id`` keeps the caller's own live run out of the running
    guard (see ``replica_running``). ``source_ref`` picks the source video
    explicitly (version id / logical id / ``latest_replica``) instead of the
    oldest upload.
    """
    if replica_running(services, project_id, ignore_run_id=ignore_run_id):
        return {"projectId": project_id, "alreadyRunning": True}
    # Claim synchronously before the first await: upload polling plus up to
    # three LLM calls sit between the guard and run_replica's own
    # registration, and a concurrent HTTP/Agent double-click could pass the
    # same guard and clear the timeline twice.
    if not begin_replica_pending(project_id):
        return {"projectId": project_id, "alreadyRunning": True}
    try:
        snapshot = await asyncio.to_thread(services.projects.read, project_id)
        text = (prompt or snapshot.project.description or "").strip()
        if not text:
            raise ValidationError("请填写复刻目标描述（prompt）。")
        # A project launched from a replica template must keep its recipe: the
        # template owns the source video / subjects. Overwriting it with the
        # adhoc recipe (source_url="") made a restart fail with 缺少源视频.
        has_template = bool(snapshot.project.settings.replica_template_id)
        candidate = snapshot.project.model_dump(mode="json")
        if not has_template:
            candidate["settings"]["replica_adhoc"] = True
            candidate["settings"]["replica_template_id"] = None
        if not resume:
            candidate["timelines"]["items"]["timeline:main"][
                "elements_by_id"
            ] = {}
        await services.commit_candidate(
            base=snapshot,
            candidate=candidate,
            origin="runtime_task",
            review_policy="auto_fix",
        )
        if interrupt_agent:
            # Deferred import: registry imports the driver, which imports this
            # module lazily — a top-level import would close the cycle.
            from services.file_agent_runtime.registry import (
                interrupt_creator_agent_runtime,
            )

            await interrupt_creator_agent_runtime(project_id)
        refreshed = await asyncio.to_thread(services.projects.read, project_id)
        template = replica_template_for(refreshed)
        if template is None or template.replica is None:
            raise ValidationError("无法合成复刻配方。")
        if resume:

            async def _resume_background() -> None:
                try:
                    await resume_replica(services, project_id, text)
                finally:
                    end_replica_pending(project_id)

            spawn_replica_task(project_id, _resume_background())
        else:

            async def _background() -> None:
                try:
                    await run_replica(
                        services,
                        template,
                        prompt=text,
                        project_id=project_id,
                        source_ref=source_ref or None,
                    )
                except Exception as exc:  # noqa: BLE001
                    # str(exc) can be empty (e.g. httpx timeout subclasses);
                    # always surface the type and keep the traceback.
                    logger.error(
                        "replica background failed | project=%s | %s: %s",
                        project_id,
                        type(exc).__name__,
                        exc,
                        exc_info=True,
                    )
                    if not getattr(exc, "_replica_notified", False):
                        detail = (
                            f"{type(exc).__name__}: {exc}"
                            or type(exc).__name__
                        )
                        _persist_last_error(services, project_id, detail)
                        _notify_agent(
                            services,
                            project_id,
                            f"复刻启动/运行失败：{detail}。请分诊后回复用户，" "不要盲目重跑。",
                        )
                finally:
                    end_replica_pending(project_id)

            spawn_replica_task(project_id, _background())
    except BaseException:
        end_replica_pending(project_id)
        raise
    return {"projectId": project_id, "started": True, "resume": resume}


async def resume_replica(services, project_id: str, intent: str) -> None:
    """Restart a stopped replica for the segments missing from the timeline.

    A user message after a stop is a resume instruction, not a dead end: the
    run boundary re-activates the session and only missing segments generate.
    """
    snap = services.projects.read(project_id)
    template = replica_template_for(snap)
    if template is None or template.replica is None:
        return
    text = (intent or "").strip()
    if len(text) < 8 and not any(
        key in text for key in ("替换", "背景", "剧情", "复刻", "换成", "重做", "重新", "换人")
    ):
        # Chat-like filler (status questions, acknowledgements) is not an
        # edit instruction. Reuse the last verified instruction instead of
        # letting the composer improvise from a question.
        text = snap.project.settings.replica_last_prompt.strip() or text
    elements = snap.project.timelines.items["timeline:main"].elements_by_id
    present = {
        int(key.split("-")[1])
        for key in elements
        if key.startswith("replica-")
    }
    subjects_up, _names_up, source_up = await _uploaded_media(
        services,
        project_id,
        wait_seconds=1.0,
        exclude_image_versions=(
            {snap.project.settings.replica_background}
            if snap.project.settings.replica_background
            else set()
        ),
        wait_for_source=not bool(template.replica.source_url),
    )
    source = (
        source_up if source_up is not None else template.replica.source_url
    )
    work = Path(tempfile.mkdtemp(prefix="replica-resume-"))
    try:
        src = await asyncio.to_thread(_read_source, source, work)
        total = await asyncio.to_thread(_probe_duration, src)
        cap = (await _extract_intent([text, snap.project.description]))[
            "cap_seconds"
        ]
        if cap is not None:
            total = min(total, cap)
        model_max = video_edit_max_input_seconds(template.replica.edit_model)
        seg_seconds = (
            model_max
            if template.replica.segment_seconds <= 0
            else min(template.replica.segment_seconds, model_max)
        )
        count = int((total - 0.05) // seg_seconds) + 1 if total > 0.05 else 0
        missing = {i for i in range(count) if i not in present}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not missing:
        _say(services, project_id, "复刻段已全部在时间线，无需重跑。")
        return
    await run_replica(
        services,
        template,
        prompt=text or snap.project.description,
        project_id=project_id,
        subjects_bytes=subjects_up or None,
        source_bytes=source_up,
        skip_indices=present,
        cap_seconds=cap,
    )


def cancel_replica(project_id: str) -> bool:
    """Stop a project's replica run (the UI stop button path)."""
    cancelled = False
    task = _RUNNING.get(project_id)
    if task is not None and not task.done():
        task.cancel()
        cancelled = True
    for live in list(_TASKS.get(project_id, set())):
        if not live.done():
            live.cancel()
            cancelled = True
    # Runs orphaned by a hot reload are not in the registry; reach them by
    # coroutine frame so the stop button still works after a reload.
    for live in asyncio.all_tasks():
        coro = live.get_coro()
        if not getattr(coro, "__qualname__", "").endswith(
            ("run_replica", "_replica_background", "_background"),
        ):
            continue
        frame = getattr(coro, "cr_frame", None)
        if (
            frame is not None
            and frame.f_locals.get("project_id") == project_id
        ):
            live.cancel()
            cancelled = True
    return cancelled


def _say(services, project_id: str, text: str) -> None:
    """Answer in the project chat so replica runs are not silent waits."""
    try:
        snap = services.sessions.get_project_session_snapshot(project_id)
        convs = services.sessions.list_conversations(
            project_id,
            snap.session_id,
        )
        appended = services.sessions.append_message(
            project_id,
            snap.session_id,
            convs[0].conversation_id,
            role="assistant",
            content_parts=[{"type": "text", "text": text}],
            source="replica",
        )
        # The dock only catches up on message events; without one the bubble
        # and the session snapshot never refresh in the UI.
        services.sessions.append_event(
            project_id,
            snap.session_id,
            event_type="message.completed",
            actor="replica",
            message_id=appended.message.message_id,
            payload={
                "messageId": appended.message.message_id,
                "messageSeq": appended.message.message_seq,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica say failed | project=%s | %s", project_id, exc)


def _collect_instructions(services, project_id: str, state: dict) -> list[str]:
    """Consume pending user chat messages as replica instructions."""
    try:
        snap = services.sessions.get_project_session_snapshot(project_id)
        msgs = services.sessions.list_messages(
            project_id,
            snap.session_id,
            after_seq=state["seq"],
            limit=None,
        )
    except Exception:  # noqa: BLE001
        return []
    texts = [
        "".join(p.text for p in m.content_parts if getattr(p, "text", None))
        for m in msgs
        if m.role == "user"
    ]
    if msgs:
        state["seq"] = max(m.message_seq for m in msgs)
        try:
            services.sessions.mark_messages_consumed(
                project_id,
                snap.session_id,
                through_seq=state["seq"],
            )
        except Exception:  # noqa: BLE001
            pass
    return texts


def _parse_cap(texts: list[str]) -> float | None:
    caps = []
    for text in texts:
        match = _CAP_RE.search(text)
        if match:
            value = _zh_num(match.group(1))
            if not value:
                continue
            caps.append(
                value * 60
                if match.group(2) in ("分钟", "分种", "min", "m")
                else value,
            )
    return min(caps) if caps else None


_INTENT_SYSTEM_PROMPT = (
    "你是视频复刻任务的意图解析器。从用户指令中提取源片时长上限，"
    '只输出 JSON：{"cap_seconds": number|null}。'
    "cap_seconds 为用户希望复刻的源片前缀时长（秒）："
    "“前1分钟”=60、“前一分钟”=60、“前半分钟”=30、“前30秒”=30、“前一分半”=90。"
    "容忍错别字与口语（如“分种”=分钟）。未提及时长则为 null。"
    "不要输出 JSON 以外的任何内容。"
)


async def _extract_intent(texts: list[str]) -> dict:
    """Let the configured Creator text model judge the duration intent.

    Regex (_parse_cap) is only the offline/keyless fallback; natural phrasing
    and typos are the LLM's job, not a pattern's.
    """
    joined = "；".join(t for t in texts if t and t.strip())
    if not joined:
        return {"cap_seconds": None, "source": "none"}
    try:
        from models import text_model

        raw = await text_model.chat_completion(
            joined,
            system_prompt=_INTENT_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=60,
        )
        data = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
        cap = data.get("cap_seconds")
        resolved = (
            float(cap) if isinstance(cap, (int, float)) and cap > 0 else None
        )
        logger.info("replica intent parsed by llm | cap=%s", resolved)
        return {"cap_seconds": resolved, "source": "llm"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica intent llm failed, regex fallback | %s", exc)
        return {"cap_seconds": _parse_cap(texts), "source": "regex"}


class _ReplicaRunBoundary:
    """Mirror the driver's run lifecycle so the Creator session state machine
    owns replica runs: UI working/stopped/idle stays truthful and stop/resume
    go through the same durable run/goal records as Agent runs."""

    def __init__(self, services, project_id: str):
        self.services = services
        self.project_id = project_id
        self.runs = CreatorAgentRunStore(services.root)
        self.session_id: str | None = None
        self.run_id: str | None = None
        self.goal_id: str | None = None

    async def start(self) -> None:
        try:
            await asyncio.to_thread(self._start)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "replica run boundary start failed | project=%s | %s",
                self.project_id,
                exc,
            )
            self.run_id = None

    def _start(self) -> None:
        snap = self.services.projects.read(self.project_id)
        session = self.services.sessions.get_project_session_snapshot(
            self.project_id,
        )
        # Lease handoff: replica_orchestrate fires from inside an Agent turn,
        # so that agent run still owns the session while this background task
        # boots. Stealing the lease mid-run produced the "already owns"
        # boundary failure and the cursor-backwards crash; wait for the turn
        # to finish (bounded), else degrade to the old no-boundary path.
        deadline = time.monotonic() + 180.0
        while session.active_run_id and time.monotonic() < deadline:
            time.sleep(2.0)
            session = self.services.sessions.get_project_session_snapshot(
                self.project_id,
            )
        if session.active_run_id:
            raise RuntimeError(
                f"session lease still held after wait: {session.active_run_id}",
            )
        msgs = self.services.sessions.list_messages(
            self.project_id,
            session.session_id,
            after_seq=0,
            limit=None,
        )
        user_msgs = [m for m in msgs if m.role == "user"]
        if not user_msgs:
            return
        message = user_msgs[-1]
        self.session_id = session.session_id
        self.goal_id = session.active_goal_id
        if self.goal_id is None:
            goal = self.services.sessions.create_goal(
                self.project_id,
                session.session_id,
                message.conversation_id,
                root_message_seq=message.message_seq,
                intent="".join(
                    p.text
                    for p in message.content_parts
                    if getattr(p, "text", None)
                )
                or "replica",
                metadata={"source": "replica"},
            )
            self.goal_id = goal.goal_id
        self.run_id = f"replica-run-{uuid.uuid4().hex[:24]}"
        self.runs.create(
            CreatorAgentRunRecord(
                run_id=self.run_id,
                project_id=self.project_id,
                session_id=session.session_id,
                goal_id=self.goal_id,
                conversation_id=message.conversation_id,
                round_id=f"replica-round-{self.run_id}",
                caused_by_message_id=message.message_id,
                caused_by_message_seq=message.message_seq,
                origin=ChangeOrigin.RUNTIME_TASK,
                review_policy=ReviewPolicy.AUTO_FIX,
                input_generation=snap.generation,
                input_etag=snap.etag,
            ),
        )
        self.services.sessions.activate_run(
            self.project_id,
            session.session_id,
            goal_id=self.goal_id,
            run_id=self.run_id,
            status=CreatorSessionStatus.RUNNING,
        )
        self.services.sessions.set_goal_status(
            self.project_id,
            self.goal_id,
            CreatorGoalStatus.ACTIVE,
        )
        self.runs.transition(
            self.project_id,
            self.run_id,
            expected_status=AgentRunStatus.QUEUED,
            status=AgentRunStatus.RUNNING,
        )
        self.services.sessions.append_event(
            self.project_id,
            session.session_id,
            event_type="agent.run.started",
            actor="replica",
            payload={"runId": self.run_id, "goalId": self.goal_id},
        )

    async def finish(self, status: AgentRunStatus) -> None:
        if self.run_id is None:
            return
        try:
            await asyncio.to_thread(self._finish, status)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "replica run boundary finish failed | project=%s | %s",
                self.project_id,
                exc,
            )

    def _finish(self, status: AgentRunStatus) -> None:
        self.runs.transition(
            self.project_id,
            self.run_id,
            expected_status=AgentRunStatus.RUNNING,
            status=status,
        )
        if status is AgentRunStatus.SUCCEEDED:
            goal_status = CreatorGoalStatus.COMPLETED
            session_status = CreatorSessionStatus.IDLE
            event = "agent.run.completed"
        elif status is AgentRunStatus.FAILED:
            goal_status = CreatorGoalStatus.FAILED
            session_status = CreatorSessionStatus.IDLE
            event = "agent.run.failed"
        else:
            goal_status = CreatorGoalStatus.CANCELLED
            session_status = CreatorSessionStatus.CANCELLED
            event = "agent.run.cancelled"
        self.services.sessions.set_goal_status(
            self.project_id,
            self.goal_id,
            goal_status,
        )
        self.services.sessions.append_event(
            self.project_id,
            self.session_id,
            event_type=event,
            actor="replica",
            payload={"runId": self.run_id, "goalId": self.goal_id},
        )
        try:
            self.services.sessions.clear_active_run(
                self.project_id,
                self.session_id,
                expected_run_id=self.run_id,
                status=session_status,
            )
        except SessionStateConflict:
            # The interrupt path or a startup sweep may already have released
            # the lease and stamped a terminal status (reload during a run
            # marks it CANCELLED). A later successful finish still owns the
            # final word: restore the status without a lease expectation so
            # the project card does not stay "cancelled" after real output.
            try:
                self.services.sessions.set_session_status(
                    self.project_id,
                    self.session_id,
                    session_status,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "replica session status restore failed | project=%s | %s",
                    self.project_id,
                    exc,
                )


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> None:
    # -nostdin + DEVNULL: the server may run attached to a terminal (nohup
    # from a shell); an interactive ffmpeg waiting on stdin once held a
    # creator-io worker and the project lock behind it, freezing every
    # session_store reader with it (field incident 2026-12-05).
    try:
        subprocess.run(
            [
                _ffmpeg(),
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                *args,
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=600,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - guard
        raise RuntimeError(
            f"ffmpeg 执行超时（600s）：{' '.join(args[:4])}…",
        ) from exc


def _probe_duration(path: Path) -> float:
    try:
        out = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-nostdin", "-i", str(path)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        ).stderr
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - guard
        raise RuntimeError(
            f"ffmpeg 时长探测超时（60s）：{path.name}",
        ) from exc
    for line in out.splitlines():
        if "Duration:" in line:
            h, m, s = (
                line.split("Duration:")[1].split(",")[0].strip().split(":")
            )
            return int(h) * 3600 + int(m) * 60 + float(s)
    raise RuntimeError(f"cannot probe duration: {path}")


# DashScope edit models reject reference media below 240x240 with
# InvalidParameter; aim for 2x that floor so borderline crops survive.
_REFERENCE_MIN_SIDE = 480


def _ensure_min_image_bytes(
    data: bytes,
    min_side: int = _REFERENCE_MIN_SIDE,
) -> bytes:
    """Proportionally upscale reference images under the edit model's floor.

    Wiki-style character art and YOLO person crops are routinely smaller
    than 240px on the short side; the provider rejects them outright.
    Returns the original bytes untouched when they already qualify or
    when decoding fails (best-effort, never blocks the run).
    """
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            if min(width, height) >= min_side:
                return data
            scale = min_side / min(width, height)
            resized = im.resize(
                (
                    max(min_side, round(width * scale)),
                    max(min_side, round(height * scale)),
                ),
                Image.LANCZOS,
            )
            fmt = (im.format or "PNG").upper()
            if fmt not in ("PNG", "JPEG", "WEBP"):
                fmt = "PNG"
            if fmt == "JPEG" and im.mode not in ("RGB", "L"):
                resized = resized.convert("RGB")
            buf = io.BytesIO()
            resized.save(buf, format=fmt)
            logger.info(
                "replica reference upscaled | %dx%d -> %dx%d",
                width,
                height,
                resized.width,
                resized.height,
            )
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return data


def _friendly_task_failure(out: dict) -> str:
    """Translate provider task failures into actionable Chinese guidance."""
    code = str(out.get("code") or "")
    message = str(out.get("message") or "")
    if code == "IPInfringementSuspect":
        return (
            "参考图被模型服务判定疑似涉及版权形象，已拒收。" "请更换为原创形象或实拍素材后重试。" f"（原始信息：{message}）"
        )
    if code == "InvalidParameter":
        return f"参考图或源片段不符合模型要求：{message}"
    return f"replica segment task failed: {out}"


def _read_source(source, work: Path) -> Path:
    dest = work / "reference.mp4"
    if isinstance(source, bytes):
        dest.write_bytes(source)
        return dest
    text = str(source)
    if text.startswith(("http://", "https://")):
        _public_http_url(text)
        with httpx.Client(timeout=120, follow_redirects=False) as client:
            resp = client.get(text)
            resp.raise_for_status()
            if len(resp.content) > _MAX_REFERENCE_BYTES:
                raise ValidationError("源视频超过 200MB 上限")
            dest.write_bytes(resp.content)
        return dest
    raw = text.removeprefix("file://")
    dest.write_bytes(_restricted_bytes(raw))
    return dest


def _cut_segments(
    src: Path,
    seg_seconds: float,
    work: Path,
    max_seconds: float | None = None,
) -> list[dict]:
    total = _probe_duration(src)
    if max_seconds is not None:
        total = min(total, max_seconds)
    seg_seconds = max(0.5, seg_seconds)
    segments = []
    start = 0.0
    i = 0
    while start < total - 0.05:
        end = min(start + seg_seconds, total)
        out = work / f"seg{i}.mp4"
        _run_ffmpeg(
            [
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{end - start:.3f}",
                "-i",
                str(src),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(out),
            ],
        )
        segments.append({"path": out, "start": start, "end": end})
        start = end
        i += 1
    return segments


def _remux_original(
    seg: Path,
    src: Path,
    start: float,
    end: float,
    work: Path,
) -> Path:
    out = work / f"remux_{seg.stem}.mp4"
    _run_ffmpeg(
        [
            "-i",
            str(seg),
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{end - start:.3f}",
            "-i",
            str(src),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-shortest",
            str(out),
        ],
    )
    return out


async def _upload(
    path: Path,
    model: str,
    api_key: str,
) -> str:
    """Upload a reference video through the provider's own transport.

    A gateway (AgentScope model-proxy) key has no identity on the Bailian
    temp-upload API, so the hardcoded getPolicy call failed with 401. The
    provider-aware helper picks the platform media channel for gateways,
    the 1GB temp OSS route for DashScope/MaaS, and inline Base64 otherwise.
    """
    return await upload_reference_file_for_provider(
        path,
        api_key=api_key,
        model_name=model,
        media_type="video/mp4",
        base_url=model_config.get_video_base_url(),
        protocol=model_config.get_video_protocol(),
    )


_INSTRUCTION_SYSTEM_PROMPT = (
    "你是视频编辑指令组装器。输入 JSON 含 base(基准约束)、user_prompt(用户意图)、"
    "n_subjects(主体参考图数)、target_ordinals(定向人物映射的主体下标列表，顺序即定向人物图序)、"
    "background_ordinal(背景图序数或 null)。输出唯一一段中文编辑指令："
    "方向语义不得颠倒：定向人物图=原视频中被替换者的身份锚点，主体图=替换后的目标形象；"
    "逐人映射只能写成「将图{定向人物序号}中的人物替换为图{主体序号}中的角色」，"
    "例：n_subjects=4 且 target_ordinals=[0,2] 时写「将图5中的人物替换为图1中的角色，"
    "将图6中的人物替换为图3中的角色」；"
    "保留 base 的全部约束；逐人映射子句使用实际图序数（主体图1..N，定向人物图N+1..N+K，背景图最后一张）；"
    "每个定向人物必须声明：该角色外形、风格、材质、体型比例与四肢形态一律以对应主体图为最高优先级，"
    "高于原视频人物的体型与姿态；主体图为写实风格则保持写实解剖结构，为卡通风格则保持卡通特征；"
    "禁止为贴合原人物姿态而拉长或变形肢体；"
    "有定向人物时声明未被选中的人物完全保持原样；有背景时加背景替换子句且人物动作、运镜与前景光效不变；"
    "user_prompt 与复刻编辑无关（提问、闲聊、状态询问）时，仅基于 base 与映射输出指令，不得改变映射方向；"
    "target_ordinals 为空且 user_prompt 已含「图N…替换为图M」映射时，以该用户映射为唯一逐人子句，"
    "序号与方向原样保留，不得改写为全员替换；"
    "输出中只允许图序数，不得出现任何文件名；"
    "用户意图与 base(模板基准)冲突时以用户意图为准（尤其背景）：background_override=keep 时即使 base 提到背景替换也必须写「保持原背景不变」；"
    "丢弃用户意图中的时长/切段描述；保持原视频动作、节奏、运镜与画面其余部分不变。"
    "不要输出指令以外的任何内容。"
)

# Appended after any composed instruction: the reference image's design is
# authoritative over the source person's anatomy. The clause stays
# style-neutral on purpose: earlier plush-only wording (短圆四肢/无爪子)
# corrupted photoreal animal subjects into cartoon anatomy.
_STYLE_PRIORITY_CLAUSE = (
    "替换主体的外形、风格、材质、配色与四肢/手脚形态一律以参考图为最高优先级，"
    "以参考图自身风格为准：写实主体保持写实解剖结构，卡通主体保持卡通特征四肢；"
    "禁止为贴合原人物姿态而拉长或变形肢体；动作节奏与运镜跟随原视频"
)

_BG_INTENT_SYSTEM_PROMPT = (
    "从用户编辑意图中判断背景处理方式：keep = 明确要求保持/不换/保留原背景；"
    "set = 明确要求替换/更换背景或把背景换成某种场景；none = 未提及。"
    '只输出 JSON：{"background": "keep" | "set" | "none"}，不要输出其他内容。'
)

_BG_KEEP_HINTS = (
    "不换背景",
    "背景不变",
    "保持原背景",
    "保留原背景",
    "别换背景",
    "不要换背景",
    "背景保持",
    "背景不动",
)
_BG_SET_HINTS = (
    "换背景",
    "替换背景",
    "背景换成",
    "背景改为",
    "背景替换",
    "更换背景",
    "改背景",
)


async def _extract_background_intent(text: str) -> str:
    """User intent about the background beats template defaults.

    Returns ``keep`` (drop any template/settings background), ``set``
    (replace), or ``none`` (template behaviour). LLM is the main path;
    a deterministic keyword scan is the fallback.
    """
    normalized = (text or "").strip()
    if not normalized:
        return "none"

    def _fallback() -> str:
        if any(hint in normalized for hint in _BG_KEEP_HINTS):
            return "keep"
        if any(hint in normalized for hint in _BG_SET_HINTS):
            return "set"
        return "none"

    try:
        from models import text_model

        raw = await text_model.chat_completion(
            normalized,
            system_prompt=_BG_INTENT_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=30,
        )
        parsed = json.loads(raw)
        value = str(parsed.get("background") or "none")
        return value if value in {"keep", "set", "none"} else _fallback()
    except Exception:  # noqa: BLE001
        return _fallback()


# 「图N…替换为图M」 self-mapped prompts: the user already bound identity
# anchors to target appearances by ordinal. A configured targeted-person
# map must not override such a prompt (project 0946: a swapped panel
# mapping buried a correct user instruction and produced an unedited clip).
_SELF_MAPPED_RE = re.compile(
    r"(?:主体)?图\s*\d+[^。；]{0,60}?(?:替换为|换成)\s*(?:主体)?图\s*\d+",
)
_ORDINAL_RE = re.compile(r"(?:主体)?图\s*(\d+)")
# 「与 mainecoon_2.jpg 中…替换为 ragdoll_1.jpg 中…」 style pairs.
_FILE_MAPPED_RE = re.compile(
    r"[\w.\-]+\.(?:jpg|jpeg|png|webp)[^。；]{0,60}?(?:替换为|换成)"
    r"[^。；]{0,20}[\w.\-]+\.(?:jpg|jpeg|png|webp)",
    re.IGNORECASE,
)


def _prompt_is_self_mapped(user_prompt: str, n_subjects: int) -> bool:
    """True when the prompt carries its own image-to-image mapping."""
    text = (user_prompt or "").strip()
    if not (_SELF_MAPPED_RE.search(text) or _FILE_MAPPED_RE.search(text)):
        return False
    # Every referenced ordinal must resolve against the subject list alone;
    # a prompt written for the targeted layout (图N beyond the subjects) still
    # needs the person crops, so it is not self-mapped.
    refs = [int(n) for n in _ORDINAL_RE.findall(text)]
    return (
        all(1 <= n <= n_subjects for n in refs)
        if refs
        else bool(
            _FILE_MAPPED_RE.search(text),
        )
    )


def _regex_resolve_prompt(
    user_prompt: str,
    subject_names: list[str],
) -> str:
    """Deterministically swap known filenames for 图N ordinals."""
    text = user_prompt
    for i, name in enumerate(subject_names):
        if name and name in text:
            text = text.replace(name, f"图{i + 1}")
    return text


_MAPPING_RESOLVE_SYSTEM_PROMPT = (
    "输入 JSON: user_prompt(用户复刻意图)、n_subjects(主体参考图数量)、"
    "subject_names(按上传顺序的参考图文件名，下标+1 即图序)。"
    '只输出 JSON: {"self_mapped": bool, "resolved_prompt": str}。'
    "self_mapped：用户是否已自行给出逐人替换映射（用「图N」或用文件名指代都算，"
    "形式如「与X一致/穿某服装的人替换为Y的形象」）。"
    "resolved_prompt：把 user_prompt 中出现的 subject_names 文件名按上传顺序"
    "替换为「图N」（1-based），语义、标点、其余文字原样保留；"
    "输出中不得残留任何文件名；self_mapped 为 false 时原样返回 user_prompt。"
)


async def _resolve_prompt_mapping(
    user_prompt: str,
    n_subjects: int,
    subject_names: list[str],
) -> tuple[str, bool]:
    """LLM main path: detect a self-mapped prompt and normalize filenames.

    The edit model only ever sees positional 图N references, so filenames in
    a user prompt must be resolved to ordinals before composition. Regex
    handling stays as the deterministic fallback (same LLM-first pattern as
    duration intent parsing).
    """
    if not (user_prompt or "").strip():
        return user_prompt, False
    fallback_text = _regex_resolve_prompt(user_prompt, subject_names)
    fallback_mapped = _prompt_is_self_mapped(fallback_text, n_subjects)
    try:
        from models import text_model

        raw = await text_model.chat_completion(
            json.dumps(
                {
                    "user_prompt": user_prompt,
                    "n_subjects": n_subjects,
                    "subject_names": subject_names,
                },
                ensure_ascii=False,
            ),
            system_prompt=_MAPPING_RESOLVE_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=60,
        )
        data = json.loads(
            raw.strip().removeprefix("```json").removesuffix("```").strip(),
        )
        resolved = (
            str(data.get("resolved_prompt") or "").strip() or fallback_text
        )
        # Guard against a hallucinating resolver: ordinals beyond the subject
        # list would silently break the mapping, so revert to the regex swap.
        bad = [
            int(n)
            for n in _ORDINAL_RE.findall(resolved)
            if not 1 <= int(n) <= max(n_subjects, 1)
        ]
        if bad:
            resolved, mapped = fallback_text, fallback_mapped
        else:
            mapped = bool(data.get("self_mapped")) or fallback_mapped
        return resolved, mapped
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "replica prompt resolve llm failed, regex fallback | %s",
            exc,
        )
        return fallback_text, fallback_mapped


def _default_instruction(
    base: str,
    user_prompt: str,
    n_subjects: int,
    target_ordinals: list[int],
    has_background: bool,
    background_override: str = "none",
) -> str:
    parts: list[str] = []
    base = _strip_legacy_style(base)
    if base:
        parts.append(base)
    if target_ordinals:
        for i, subject in enumerate(target_ordinals):
            parts.append(
                f"将图{n_subjects + i + 1}中的人物替换为图{subject + 1}中的角色，"
                f"该角色外形、风格、材质与四肢/手脚形态一律以图{subject + 1}为最高优先级（高于原人物体型与姿态），"
                "主体图为写实风格则保持写实解剖结构，为卡通风格则保持卡通特征，"
                "禁止为匹配动作而拉长或变形肢体",
            )
        parts.append("未被选中的人物完全保持原样")
    else:
        if _prompt_is_self_mapped(user_prompt, n_subjects):
            # Composer LLM failed but the user already carries a verified
            # image-to-image mapping: it becomes the primary clause. The
            # generic "主人公替换为图1..N" opener would contradict it and
            # drag face-anchor images in as replacement targets.
            parts.append(user_prompt)
            user_prompt = ""
        else:
            ref_names = "、".join(f"图{i + 1}" for i in range(n_subjects))
            parts.append(
                f"将视频中的主人公替换为{ref_names}中的主体，主体外形、风格、材质与"
                "四肢/手脚形态以参考图为最高优先级，以参考图自身风格为准，"
                "禁止为贴合原人物姿态而拉长或变形肢体",
            )
    if has_background:
        parts.append(
            f"将背景替换为图{n_subjects + len(target_ordinals) + 1}中的场景，"
            "人物动作、运镜与前景光效保持不变",
        )
    elif background_override == "keep":
        parts.append(
            "以用户意图为准：保持原背景不变，即使基准约束提及背景替换也不替换背景",
        )
    if user_prompt:
        parts.append(f"用户意图：{user_prompt}")
    parts.append("保持原视频的动作、节奏、运镜与画面其余部分完全不变")
    parts.append(_STYLE_PRIORITY_CLAUSE)
    # Each clause may already end with its own stop mark (base prompts and
    # user intents usually do), so normalize before joining or the composed
    # instruction shows "。。".
    cleaned = [
        part.strip().rstrip("。；;.！!？? ")
        for part in parts
        if part and part.strip()
    ]
    return "。".join(cleaned) + "。"


# Retired plush-only anatomy wording. Old replica_last_prompt / template
# edit_prompt values carry it as ``base`` and the composer is told to keep
# base constraints, which would resurrect the clause after every run; strip
# those sentences before composing so the style-neutral clause wins.
# Per-person mapping sentences are dropped too: they are always regenerated
# from target_ordinals, and an old run may have stored a reversed-direction
# mapping ("将主体图1对应的人物替换为定向人物图5") that would otherwise
# survive inside base forever.
_LEGACY_PLUSH_MARKERS = ("短圆四肢", "短粗圆钝", "无爪子")


def _strip_legacy_style(text: str) -> str:
    if not text:
        return text
    kept = [
        part
        for part in text.split("。")
        if part.strip()
        and not any(marker in part for marker in _LEGACY_PLUSH_MARKERS)
        and "定向人物图" not in part
    ]
    return ("。".join(kept) + "。") if kept else ""


async def _compose_instruction(
    base: str,
    user_prompt: str,
    n_subjects: int,
    target_ordinals: list[int],
    has_background: bool,
    background_override: str = "none",
) -> str:
    base = _strip_legacy_style(base)
    fallback = _default_instruction(
        base,
        user_prompt,
        n_subjects,
        target_ordinals,
        has_background,
        background_override,
    )
    try:
        from models import text_model

        raw = await text_model.chat_completion(
            json.dumps(
                {
                    "base": base,
                    "user_prompt": user_prompt,
                    "n_subjects": n_subjects,
                    "target_ordinals": target_ordinals,
                    "background_ordinal": (
                        n_subjects + len(target_ordinals) + 1
                        if has_background
                        else None
                    ),
                    "background_override": background_override,
                },
                ensure_ascii=False,
            ),
            system_prompt=_INSTRUCTION_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=60,
        )
        composed = raw.strip() or fallback
        if _STYLE_PRIORITY_CLAUSE not in composed:
            # The model usually closes with "。"; avoid "。。" at the seam.
            composed = f"{composed.rstrip('。；;. ')}。{_STYLE_PRIORITY_CLAUSE}"
        return composed
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica instruction llm failed, fallback | %s", exc)
        return fallback


def _targeted_media(services, project_id, settings, recipe):
    """Resolve targeted person crops and the background scene to base64."""
    targets_b64: list[str] = []
    ordinals: list[int] = []
    background_b64: str | None = None
    if project_id is not None and settings is not None:
        snap = services.projects.read(project_id)
        root = services.projects.project_root(project_id)
        assets = snap.project.assets

        def _bytes(version_id: str) -> bytes | None:
            version = assets.source_versions_by_id.get(version_id)
            if (
                version is None
                or not version.file_id
                or version.file_id not in assets.files_by_id
            ):
                return None
            return (
                root / assets.files_by_id[version.file_id].relative_uri
            ).read_bytes()

        for sel in settings.replica_targets:
            data = _bytes(sel.person_version_id)
            if data:
                targets_b64.append(
                    base64.b64encode(_ensure_min_image_bytes(data)).decode(),
                )
                ordinals.append(sel.subject_index)
        if settings.replica_background:
            data = _bytes(settings.replica_background)
            if data:
                background_b64 = base64.b64encode(
                    _ensure_min_image_bytes(data),
                ).decode()
    if not targets_b64:
        for target in recipe.targets:
            if target.person_ref:
                targets_b64.append(
                    base64.b64encode(
                        _ensure_min_image_bytes(
                            _restricted_bytes(target.person_ref),
                        ),
                    ).decode(),
                )
                ordinals.append(target.subject_index)
    if background_b64 is None and recipe.background_ref:
        background_b64 = base64.b64encode(
            _ensure_min_image_bytes(
                _restricted_bytes(recipe.background_ref),
            ),
        ).decode()
    return targets_b64, ordinals, background_b64


def _persist_last_prompt(services, project_id: str, instruction: str) -> None:
    try:
        base = services.projects.read(project_id)
        candidate = base.project.model_dump(mode="json")
        candidate["settings"]["replica_last_prompt"] = instruction
        services.commits.commit(
            base=base,
            candidate=candidate,
            origin=ChangeOrigin.RUNTIME_TASK,
            review_policy=ReviewPolicy.AUTO_FIX,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica last prompt persist failed | %s", exc)


def _persist_self_mapped(services, project_id: str, self_mapped: bool) -> None:
    try:
        base = services.projects.read(project_id)
        if base.project.settings.replica_self_mapped is self_mapped:
            return
        candidate = base.project.model_dump(mode="json")
        candidate["settings"]["replica_self_mapped"] = bool(self_mapped)
        services.commits.commit(
            base=base,
            candidate=candidate,
            origin=ChangeOrigin.RUNTIME_TASK,
            review_policy=ReviewPolicy.AUTO_FIX,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica self-mapped persist failed | %s", exc)


def _persist_last_error(services, project_id: str, detail: str) -> None:
    try:
        base = services.projects.read(project_id)
        candidate = base.project.model_dump(mode="json")
        candidate["settings"]["replica_last_error"] = detail[:500]
        services.commits.commit(
            base=base,
            candidate=candidate,
            origin=ChangeOrigin.RUNTIME_TASK,
            review_policy=ReviewPolicy.AUTO_FIX,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica last error persist failed | %s", exc)


def _notify_agent(services, project_id: str, text: str) -> None:
    """Hand a replica outcome back to the Agent as a steered user message.

    The pipeline used to be a silent island: failures never reached the
    Agent and chat messages were auto-resumed by the router. A runtime
    notification wakes the Agent so it triages and talks to the user.
    """
    try:
        snap = services.sessions.get_project_session_snapshot(project_id)
        convs = services.sessions.list_conversations(
            project_id,
            snap.session_id,
        )
        appended = services.sessions.append_message(
            project_id,
            snap.session_id,
            convs[0].conversation_id,
            role="user",
            content_parts=[
                {
                    "type": "text",
                    "text": f"【系统自动消息 · Runtime 通知】\n{text}",
                },
            ],
            source="replica-runtime",
        )
        services.sessions.append_event(
            project_id,
            snap.session_id,
            event_type="message.completed",
            actor="replica",
            message_id=appended.message.message_id,
            payload={
                "messageId": appended.message.message_id,
                "messageSeq": appended.message.message_seq,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "replica agent notify failed | project=%s | %s",
            project_id,
            exc,
        )
        return
    try:
        from services.file_agent_runtime.registry import (
            notify_creator_agent_runtime,
        )

        notify_creator_agent_runtime(project_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "replica agent wake failed | project=%s | %s",
            project_id,
            exc,
        )


def _audit_payload_view(payload: dict) -> dict:
    """Request digest without the base64 bodies (auditable, small)."""
    media = []
    for item in payload.get("input", {}).get("media") or ():
        url = str(item.get("url") or "")
        if url.startswith("oss://"):
            media.append({"type": item.get("type"), "url": url})
        else:
            media.append(
                {
                    "type": item.get("type"),
                    "dataUrlBytes": len(url),
                    "dataUrlSha256": hashlib.sha256(url.encode()).hexdigest()[
                        :16
                    ],
                },
            )
    return {
        "model": payload.get("model"),
        "parameters": payload.get("parameters"),
        "prompt": payload.get("input", {}).get("prompt"),
        "media": media,
    }


def _audit_append(services, project_id: str, entry: dict) -> None:
    """Append one replica request audit line under the project runtime.

    The replica path talks to the provider directly (no task ledger), so
    without this the literal request is unrecoverable after the fact.
    """
    try:
        root = services.projects.project_root(project_id)
        directory = root / "runtime" / "replica-requests"
        directory.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
        with (directory / "requests.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "replica audit write failed | project=%s | %s",
            project_id,
            exc,
        )


def _source_from_ref(services, project_id: str, ref: str) -> bytes | None:
    """Resolve an explicit source video (version id / logical id / alias)."""
    wanted = (ref or "").strip()
    if not wanted:
        return None
    snap = services.projects.read(project_id)
    root = services.projects.project_root(project_id)
    files = snap.project.assets.files_by_id
    versions = snap.project.assets.source_versions_by_id
    version = None
    if wanted.casefold() in {
        "latest_replica",
        "latest_output",
        "last_replica",
    }:
        candidates = [
            item
            for item in versions.values()
            if item.media_kind == "video"
            and item.logical_asset_id.startswith("replica-")
        ]
        if candidates:
            version = max(
                candidates,
                key=lambda item: (item.created_at or "", item.version_id),
            )
    elif wanted.casefold() == "latest_upload":
        uploads = [
            item
            for item in versions.values()
            if item.media_kind == "video"
            and not item.logical_asset_id.startswith("replica-")
        ]
        if uploads:
            version = min(
                uploads,
                key=lambda item: (item.created_at or "", item.version_id),
            )
    else:
        version = versions.get(wanted) or next(
            (
                item
                for item in versions.values()
                if item.logical_asset_id == wanted
            ),
            None,
        )
    if version is None or not version.file_id or version.file_id not in files:
        return None
    return (root / files[version.file_id].relative_uri).read_bytes()


_OUTPUT_SOURCE_HINTS = ("成品", "上一轮", "已替换", "上一版", "前一轮", "上一次的产物")


def _prompt_wants_output_source(text: str) -> bool:
    normalized = text or ""
    return any(hint in normalized for hint in _OUTPUT_SOURCE_HINTS)


def _edit_payload(
    model,
    seg_url,
    subjects_b64,
    mode,
    prompt,
    seg_seconds,
    targets_b64: list[str] | None = None,
    background_b64: str | None = None,
):
    refs = [
        {"type": "reference_image", "url": "data:image/jpeg;base64," + b}
        for b in list(subjects_b64) + list(targets_b64 or [])
    ]
    if background_b64:
        mime = (
            "image/png"
            if background_b64.startswith("iVBORw0KGgo")
            else "image/jpeg"
        )
        refs.append(
            {
                "type": "reference_image",
                "url": f"data:{mime};base64," + background_b64,
            },
        )
    if mode == "narrative_rewrite":
        return {
            "model": model,
            "input": {"prompt": prompt, "media": refs},
            "parameters": {
                "resolution": "720P",
                "ratio": "adaptive",
                "duration": int(seg_seconds),
                "audio": True,
                "prompt_extend": False,
                "watermark": False,
            },
        }
    instruction = prompt
    return {
        "model": model,
        "input": {
            "prompt": instruction,
            "media": (
                [{"type": "reference_video", "url": seg_url}]
                if seg_url
                else []
            )
            + refs,
        },
        "parameters": {
            "resolution": "720P",
            "ratio": "adaptive",
            "duration": -1,
            "audio": True,
            "prompt_extend": False,
            "watermark": False,
        },
    }


async def _generate_segment(
    seg: dict,
    subjects_b64,
    recipe,
    api_key: str,
    work: Path,
    prompt: str,
    targets_b64: list[str] | None = None,
    background_b64: str | None = None,
    services=None,
    project_id: str | None = None,
    index: int | None = None,
) -> Path:
    model = recipe.edit_model
    if recipe.mode == "subject_swap":
        seg_url = await _upload(
            seg["path"],
            model,
            api_key,
        )
    else:
        seg_url = ""
    payload = _edit_payload(
        model,
        seg_url,
        subjects_b64,
        recipe.mode,
        prompt,
        recipe.segment_seconds,
        targets_b64,
        background_b64,
    )
    async with httpx.AsyncClient(timeout=120) as client:
        # Provider semaphore follows the global video convention; only the
        # submit is gated, task polling must not hold a slot.
        async with model_slot("video"):
            resp = await client.post(
                model_config.get_video_submit_url(),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "X-DashScope-Async": "enable",
                    "X-DashScope-OssResourceResolve": "enable",
                },
                json=payload,
            )
        resp.raise_for_status()
        task_id = resp.json()["output"]["task_id"]
        if services is not None and project_id:
            _audit_append(
                services,
                project_id,
                {
                    "phase": "submitted",
                    "seg": index,
                    "taskId": task_id,
                    "at": datetime.now(UTC).isoformat(),
                    "request": _audit_payload_view(payload),
                },
            )
        for _ in range(120):
            await asyncio.sleep(10)
            q = await client.get(
                model_config.get_video_task_url(task_id),
                headers={"Authorization": f"Bearer {api_key}"},
            )
            out = q.json()["output"]
            if out["task_status"] == "SUCCEEDED":
                dest = work / f"gen_{seg['path'].stem}.mp4"
                content = (await client.get(out["video_url"])).content
                dest.write_bytes(content)
                if services is not None and project_id:
                    _audit_append(
                        services,
                        project_id,
                        {
                            "phase": "succeeded",
                            "seg": index,
                            "taskId": task_id,
                            "at": datetime.now(UTC).isoformat(),
                            "videoSha256": hashlib.sha256(content).hexdigest()[
                                :16
                            ],
                            "videoBytes": len(content),
                        },
                    )
                return dest
            if out["task_status"] in ("FAILED", "CANCELED", "UNKNOWN"):
                if services is not None and project_id:
                    _audit_append(
                        services,
                        project_id,
                        {
                            "phase": "failed",
                            "seg": index,
                            "taskId": task_id,
                            "at": datetime.now(UTC).isoformat(),
                            "error": _friendly_task_failure(out),
                        },
                    )
                raise RuntimeError(_friendly_task_failure(out))
    raise RuntimeError("replica segment task timed out")


def _import_segment(
    services,
    project_id: str,
    candidate: dict,
    path: Path,
    name: str,
    duration: float,
) -> str:
    content = path.read_bytes()
    checksum = hashlib.sha256(content).hexdigest()
    root = services.projects.project_root(project_id)
    relative_uri = f"assets/sources/replica/{path.name}"
    store = AssetFileStore(root)
    store.publish(
        store.stage_bytes(content, staging_id=path.stem),
        relative_uri,
        expected_sha256=checksum,
        expected_size_bytes=len(content),
    )
    file_id = f"replica-file-{path.stem}"
    version_id = f"replica-src-{path.stem}"
    now = datetime.now(UTC).isoformat()
    candidate["assets"]["files_by_id"][file_id] = {
        "file_id": file_id,
        "kind": "source_original",
        "relative_uri": relative_uri,
        "sha256": checksum,
        "size_bytes": len(content),
        "media_type": "video/mp4",
        "created_at": now,
    }
    candidate["assets"]["source_versions_by_id"][version_id] = {
        "version_id": version_id,
        "logical_asset_id": f"replica-{path.stem}",
        "name": name,
        "file_id": file_id,
        "checksum": checksum,
        "media_kind": "video",
        "media_type": "video/mp4",
        "duration_seconds": duration,
        "created_at": now,
    }
    return version_id


def _commit_segment(
    services,
    project_id: str,
    index: int,
    seg: dict,
    produced: Path,
    duration: float,
    tps: int,
    instruction: str = "",
    reference_version_ids: list[str] | None = None,
) -> None:
    """Publish one produced segment and commit it onto the timeline alone.

    Incremental commits keep each finished segment visible in the UI while
    the rest still generate, and never carry a stale base across the run.
    The edit creation carries the actual instruction and the reference image
    versions, so the overview panel is as informative as any generated shot.
    """
    # Immutable asset paths must not collide across runs of one project:
    # give every published segment a run-unique name.
    unique = produced.with_name(
        f"{produced.stem}-{uuid.uuid4().hex[:8]}{produced.suffix}",
    )
    produced.rename(unique)
    produced = unique
    base = services.projects.read(project_id)
    candidate = base.project.model_dump(mode="json")
    version_id = _import_segment(
        services,
        project_id,
        candidate,
        produced,
        f"复刻段{index + 1}",
        duration,
    )
    start_tick = round(seg["start"] * tps)
    dur_tick = round(duration * tps)
    elements = candidate["timelines"]["items"]["timeline:main"][
        "elements_by_id"
    ]
    elements[f"replica-{index}"] = {
        "element_id": f"replica-{index}",
        "label": f"复刻段{index + 1}",
        "span": {"start_tick": start_tick, "duration_tick": dur_tick},
        "location": {},
        "creation": {
            "type": "edit",
            "intent": instruction or "复刻参考片",
            "reason": "replica",
            "original_sound": "preserve",
        },
        "render_source": {
            "type": "source_asset_version",
            "version_id": version_id,
            "source_in_tick": 0,
            "source_out_tick": dur_tick,
        },
        "provenance_refs": [
            f"asset-version:{vid}" for vid in (reference_version_ids or [])
        ],
    }
    services.commits.commit(
        base=base,
        candidate=candidate,
        origin=ChangeOrigin.RUNTIME_TASK,
        review_policy=ReviewPolicy.AUTO_FIX,
    )
    logger.info(
        "replica segment committed | project=%s | seg=%d | duration=%.1fs",
        project_id,
        index,
        duration,
    )


async def _uploaded_media(
    services,
    project_id: str,
    wait_seconds: float = 20.0,
    exclude_image_versions: set[str] | None = None,
    wait_for_source: bool = False,
):
    """Pick up user-uploaded attachments as replica subjects/source.

    The create box uploads images/videos as project source assets right after
    create; poll briefly so we don't race the upload. Images become subject
    references, the first video (oldest upload, replica outputs excluded)
    becomes the source MV. Empty subjects means fall back to the recipe
    defaults. ``wait_for_source`` keeps polling until the deadline even once
    a subject image landed: images finish before the (much larger) video, and
    returning early was the "缺少源视频" race seen in practice.
    """
    deadline = asyncio.get_event_loop().time() + wait_seconds
    source: bytes | None = None
    while True:
        snap = services.projects.read(project_id)
        root = services.projects.project_root(project_id)
        files = snap.project.assets.files_by_id
        subjects: list[bytes] = []
        names: list[str] = []
        # 图N 语义必须等于真实的“上传顺序”。project.json 的 map 会被
        # 按键名哈希排序存储，直接迭代得到的是随机顺序（曾导致图序错乱）；
        # 统一按 created_at 升序、version_id 断平，与前端面板同序。
        ordered_versions = sorted(
            snap.project.assets.source_versions_by_id.values(),
            key=lambda version: (version.created_at or "", version.version_id),
        )
        for version in ordered_versions:
            if not version.file_id or version.file_id not in files:
                continue
            path = root / files[version.file_id].relative_uri
            if version.media_kind == "image":
                if (
                    exclude_image_versions
                    and version.version_id in exclude_image_versions
                ):
                    continue
                # Person crops are extraction artifacts, not user subjects.
                if version.logical_asset_id.startswith("person-"):
                    continue
                subjects.append(path.read_bytes())
                names.append(version.name or path.name)
            elif (
                version.media_kind == "video"
                and source is None
                # Replica outputs are edits, not the user's source upload;
                # picking them made a template "redo" re-edit the finished
                # cut while status reported the original upload.
                and not version.logical_asset_id.startswith("replica-")
            ):
                source = path.read_bytes()
        timed_out = asyncio.get_event_loop().time() >= deadline
        if timed_out or (
            subjects and (source is not None or not wait_for_source)
        ):
            return subjects, names, source
        await asyncio.sleep(1)


async def run_replica(
    services,
    template,
    subject_bytes: bytes | None = None,
    subjects_bytes: list[bytes] | None = None,
    source_override: str | None = None,
    source_bytes: bytes | None = None,
    prompt: str = "",
    project_id: str | None = None,
    skip_indices: set[int] | None = None,
    cap_seconds: float | None = None,
    source_ref: str | None = None,
) -> str:
    recipe = template.replica
    if recipe is None:
        raise ValueError("模板未携带 replica 配方")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("请填写 prompt（目标描述），复刻必须由用户 prompt 驱动")
    settings = None
    if project_id is not None:
        try:
            settings = services.projects.read(project_id).project.settings
        except Exception:  # noqa: BLE001
            settings = None
    exclude = (
        {settings.replica_background}
        if settings is not None and settings.replica_background
        else set()
    )
    if project_id is not None and source_bytes is None:
        # Explicit source (or "the previous replica output" requested in the
        # prompt) outranks the oldest-upload default; without it a second
        # round silently re-cut the ORIGINAL clip while the prompt claimed
        # it was editing the finished piece.
        resolved_source: bytes | None = None
        if source_ref:
            resolved_source = await asyncio.to_thread(
                _source_from_ref,
                services,
                project_id,
                source_ref,
            )
        elif _prompt_wants_output_source(prompt):
            resolved_source = await asyncio.to_thread(
                _source_from_ref,
                services,
                project_id,
                "latest_replica",
            )
        if resolved_source is not None:
            source_bytes = resolved_source
    names_up = []
    if project_id is not None and subjects_bytes is None:
        # Attached to an existing project: its uploaded attachments are the
        # intended subjects, ahead of the recipe defaults. The image picked
        # as background is not a subject reference. The source video is only
        # taken from uploads when no explicit/existing source was resolved.
        subjects_up, names_up, source_up = await _uploaded_media(
            services,
            project_id,
            wait_seconds=5.0,
            exclude_image_versions=exclude,
            # A template recipe brings its own source; only upload-driven
            # runs must keep polling until the video lands.
            wait_for_source=not bool(
                recipe.source_url or source_override or source_bytes,
            ),
        )
        if subjects_up:
            subjects_bytes = subjects_up
        if source_bytes is None and source_up is not None:
            source_bytes = source_up
    source = (
        source_bytes
        if source_bytes is not None
        else (source_override or recipe.source_url)
    )
    if not source:
        raise ValueError(
            "缺少源视频：本项目没有关联带复刻配方的模板，且项目里也没有上传视频。" "请上传原视频，或从复刻模板（带配方）新建项目。",
        )
    if subjects_bytes:
        subjects = list(subjects_bytes)
        subject_names = list(names_up)
    elif subject_bytes is not None:
        subjects = [subject_bytes]
        subject_names = []
    else:
        refs = list(recipe.subject_references)
        subjects = [_restricted_bytes(r) for r in refs]
        subject_names = [Path(r).name for r in refs]
    if not subjects:
        raise ValueError(
            "缺少主体参考图（subject_references / subjectBase64 / subjectsBase64）",
        )
    if len(subject_names) != len(subjects):
        subject_names = [f"主体图{i + 1}" for i in range(len(subjects))]
    subjects_b64 = [
        base64.b64encode(_ensure_min_image_bytes(s)).decode() for s in subjects
    ]
    # LLM main path (regex fallback): understand the user's mapping even
    # when it is written with filenames, by resolving those names to the
    # ordinal positions the edit model actually sees.
    prompt, self_mapped = await _resolve_prompt_mapping(
        prompt,
        len(subjects_b64),
        subject_names,
    )
    if project_id is not None:
        # Persist the LLM judgement so the frontend tray reads a flag
        # instead of running its own regex on the prompt.
        _persist_self_mapped(services, project_id, self_mapped)
    targets_b64, target_ordinals, background_b64 = _targeted_media(
        services,
        project_id,
        settings,
        recipe,
    )
    # User-prompt sovereignty: a verified image-to-image mapping in the
    # prompt outranks the panel's targeted pairs; injecting the crops would
    # silently replace the user's mapping (and did, swapped).
    if target_ordinals and self_mapped:
        logger.info(
            "replica targeted mapping skipped | project=%s | "
            "用户 prompt 已含图对图映射，定向人物配置不注入",
            project_id,
        )
        targets_b64, target_ordinals = [], []
    # subject_index is 0-based everywhere (UI panel writes it, instruction
    # composer reads it); an out-of-range value means a 1-based writer crept
    # in, so fail loudly with the resolved mapping instead of silently
    # swapping subjects.
    for ordinal in target_ordinals:
        if not 0 <= int(ordinal) < len(subjects_b64):
            raise ValueError(
                f"定向替换的 subject_index={ordinal} 超出 0-based 范围 "
                f"[0, {len(subjects_b64) - 1}]；主体图共 {len(subjects_b64)} 张，"
                "索引从 0 数起（显示主体图N = 索引+1）。请在定向替换面板重新选择。",
            )
    if target_ordinals:
        logger.info(
            "replica target mapping | project=%s | 定向人物图%s -> 主体图%s",
            project_id,
            [len(subjects_b64) + i + 1 for i in range(len(target_ordinals))],
            [int(o) + 1 for o in target_ordinals],
        )
    if (
        len(subjects_b64) + len(targets_b64) + (1 if background_b64 else 0)
        > 10
    ):
        raise ValueError("参考图组合超过模型上限 10 张，请减少选择的人物或主体图")
    # The user's own wording outranks the template/settings defaults.
    background_override = await _extract_background_intent(prompt)
    if background_override == "keep":
        background_b64 = None
    elif background_override == "set" and background_b64 is None:
        raise ValueError(
            "用户要求替换背景，但当前没有可用的场景图：请先上传场景图" "（或去掉背景替换的要求）",
        )
    # Record which reference images this run used, in display order:
    # targeted person crops, then subject images, then the scene background.
    reference_version_ids: list[str] = []
    if project_id is not None and settings is not None:
        target_ids = [
            sel.person_version_id for sel in settings.replica_targets
        ]
        scene_bg = settings.replica_background
        subject_ids = [
            version.version_id
            for version in services.projects.read(
                project_id,
            ).project.assets.source_versions_by_id.values()
            if version.media_kind == "image"
            and not version.logical_asset_id.startswith("person-")
            and version.version_id != scene_bg
        ]
        reference_version_ids = [
            *target_ids,
            *subject_ids,
            *(
                [scene_bg]
                if scene_bg and background_override != "keep"
                else []
            ),
        ]
    api_key = (
        model_config.get_video_api_key()
        or model_config.get_oss_policy_api_key()
    )

    if project_id is None:
        project_id = (
            f"project-replica-{template.template_id.replace(':', '-')}"
            f"-{uuid.uuid4().hex[:8]}"
        )
        project = Project.new(
            project_id=project_id,
            name=f"复刻 · {template.name}",
            scenario="video_edit",
        )
        project.settings.replica_template_id = template.template_id
        services.projects.create(project)

    _RUNNING[project_id] = asyncio.current_task()
    boundary = _ReplicaRunBoundary(services, project_id)
    if cap_seconds is None:
        cap_seconds = (await _extract_intent([prompt]))["cap_seconds"]
    state = {
        "seq": 0,
        "prompt": prompt,
        "cap": cap_seconds,
        "background_override": background_override,
        "instruction": await _compose_instruction(
            recipe.edit_prompt,
            prompt,
            len(subjects_b64),
            target_ordinals,
            background_b64 is not None,
            background_override,
        ),
    }
    try:
        state["seq"] = services.sessions.get_project_session_snapshot(
            project_id,
        ).last_consumed_message_seq
    except Exception:  # noqa: BLE001
        pass
    _say(services, project_id, f"收到，复刻任务启动：{template.name}。")
    work = Path(tempfile.mkdtemp(prefix="replica-"))
    try:
        await boundary.start()
        src = await asyncio.to_thread(_read_source, source, work)
        texts = await asyncio.to_thread(
            _collect_instructions,
            services,
            project_id,
            state,
        )
        if texts:
            state["prompt"] += "。" + "；".join(texts)
            cap = (await _extract_intent(texts))["cap_seconds"]
            if cap is not None:
                state["cap"] = cap
            state["instruction"] = await _compose_instruction(
                recipe.edit_prompt,
                state["prompt"],
                len(subjects_b64),
                target_ordinals,
                background_b64 is not None,
                state["background_override"],
            )
        model_max = video_edit_max_input_seconds(recipe.edit_model)
        seg_seconds = (
            model_max
            if recipe.segment_seconds <= 0
            else min(recipe.segment_seconds, model_max)
        )
        segments = await asyncio.to_thread(
            _cut_segments,
            src,
            seg_seconds,
            work,
            state["cap"],
        )
        tps = (
            services.projects.read(project_id)
            .project.timelines.items["timeline:main"]
            .ticks_per_second
        )
        logger.info(
            "replica run started | project=%s | segments=%d | subjects=%d | model=%s | mode=%s",
            project_id,
            len(segments),
            len(subjects_b64),
            recipe.edit_model,
            recipe.mode,
        )
        cap_note = f"，仅前 {state['cap']:.0f}s" if state["cap"] else ""
        # Same limit as the global video convention: no replica-specific cap.
        limit = model_config.get_video_concurrency()
        parallel = min(limit, len(segments))
        _say(
            services,
            project_id,
            f"源片切为 {len(segments)} 段（每段≤{seg_seconds:.0f}s{cap_note}），"
            f"{parallel} 路并行生成，完成一段上一段时间线。",
        )
        gate = asyncio.Semaphore(limit)

        async def _produce(index: int, seg: dict):
            async with gate:
                if skip_indices and index in skip_indices:
                    return None
                # Late chat instructions apply to segments not yet submitted.
                texts = await asyncio.to_thread(
                    _collect_instructions,
                    services,
                    project_id,
                    state,
                )
                if texts:
                    state["prompt"] += "。" + "；".join(texts)
                    cap = (await _extract_intent(texts))["cap_seconds"]
                    if cap is not None:
                        state["cap"] = cap
                    state["instruction"] = await _compose_instruction(
                        recipe.edit_prompt,
                        state["prompt"],
                        len(subjects_b64),
                        target_ordinals,
                        background_b64 is not None,
                        state["background_override"],
                    )
                    _say(services, project_id, "收到新意图：" + "；".join(texts))
                if state["cap"] is not None and seg["start"] >= state["cap"]:
                    return None
                logger.info(
                    "replica edit prompt | project=%s | seg=%d | prompt=%s",
                    project_id,
                    index,
                    state["instruction"],
                )
                produced = await _generate_segment(
                    seg,
                    subjects_b64,
                    recipe,
                    api_key,
                    work,
                    state["instruction"],
                    targets_b64,
                    background_b64,
                    services,
                    project_id,
                    index,
                )
            if (
                recipe.mode == "subject_swap"
                and recipe.audio_policy == "remux_origin"
            ):
                produced = await asyncio.to_thread(
                    _remux_original,
                    produced,
                    src,
                    seg["start"],
                    seg["end"],
                    work,
                )
            return (
                index,
                seg,
                produced,
                await asyncio.to_thread(_probe_duration, produced),
            )

        tasks = [
            asyncio.create_task(_produce(i, seg))
            for i, seg in enumerate(segments)
        ]
        committed = 0
        try:
            for done in asyncio.as_completed(tasks):
                result = await done
                if result is None:
                    continue
                index, seg, produced, duration = result
                _commit_segment(
                    services,
                    project_id,
                    index,
                    seg,
                    produced,
                    duration,
                    tps,
                    instruction=state["instruction"],
                    reference_version_ids=reference_version_ids,
                )
                committed += 1
                if committed == 1:
                    _persist_last_prompt(
                        services,
                        project_id,
                        state["instruction"],
                    )
                _say(
                    services,
                    project_id,
                    f"复刻段{index + 1} 已上时间线（{committed}/{len(segments)}）。",
                )
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            _say(services, project_id, "复刻已停止，已完成段落保留在时间线。")
            raise
        except Exception as exc:  # noqa: BLE001
            for task in tasks:
                task.cancel()
            detail = (
                f"{type(exc).__name__}: {exc}"
                if str(exc)
                else (f"{type(exc).__name__}（无详细信息，见服务端日志）")
            )
            _say(services, project_id, f"复刻失败：{detail}")
            _persist_last_error(services, project_id, detail)
            _notify_agent(
                services,
                project_id,
                f"复刻管线失败：{detail}"
                "\n请分诊后回复用户：参考图尺寸/参数类错误说明系统已自动放大的"
                "修复策略；版权拦截（IPInfringementSuspect）建议更换为原创形象"
                "或实拍素材；超时/网络类失败询问用户是否 resume。"
                "未经用户确认不得自行重跑。",
            )
            setattr(exc, "_replica_notified", True)
            raise
        _say(
            services,
            project_id,
            f"复刻完成：{committed} 段已上时间线，可合成成片。",
        )
        _persist_last_error(services, project_id, "")
        _notify_agent(
            services,
            project_id,
            f"复刻完成：{committed} 段已上时间线。"
            "直接向用户简报（一两句即可），不要为此委派素材理解或读片核对——"
            "仅当用户明确要求核对质量时才按需核验。若用户之后反馈偏差，再按需核对；"
            "严禁未经用户明确同意就发起新一轮生成。",
        )
        await boundary.finish(AgentRunStatus.SUCCEEDED)
        return project_id
    except asyncio.CancelledError:
        # Covers cancels landing in any phase (upload wait, cut, generate).
        await boundary.finish(AgentRunStatus.CANCELLED)
        raise
    except Exception:
        await boundary.finish(AgentRunStatus.FAILED)
        raise
    finally:
        _RUNNING.pop(project_id, None)
        end_replica_pending(project_id)
        shutil.rmtree(work, ignore_errors=True)
