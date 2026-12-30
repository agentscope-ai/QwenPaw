# -*- coding: utf-8 -*-
"""Video template listing, save, and delete endpoints."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.dependencies import project_file_services
from services.media_files.user_templates import (
    UserVideoTemplate,
    delete_user_template,
    extract_template_from_project,
    list_builtin_replica_templates,
    list_user_templates,
    resolve_template,
    save_user_template,
)
from services.media_files.video_templates import (
    LEGACY_TEMPLATE_IDS,
    list_video_templates,
)
from services.project_files.facade import CreatorFileServices

router = APIRouter(prefix="/video-templates", tags=["video-templates"])


def _builtin_item(t: Any, *, source: str) -> dict[str, Any]:
    return {
        "templateId": t.template_id,
        "name": t.name,
        "description": t.description,
        "contentType": t.content_type,
        "scenario": t.scenario,
        "colorGrade": t.color_grade,
        "defaultTransitionKind": t.default_transition_kind,
        "previewDescription": t.preview_description,
        "iconEmoji": t.icon_emoji,
        "captionBlueprints": list(t.caption_blueprint_order),
        "energy": t.energy,
        "density": t.density,
        "decoration": t.decoration,
        "source": source,
    }


def _user_item(
    t: UserVideoTemplate,
    *,
    source: str = "user",
) -> dict[str, Any]:
    return {
        "templateId": t.template_id,
        "name": t.name,
        "description": t.description,
        "contentType": t.content_type,
        "scenario": t.scenario,
        "colorGrade": t.color_grade,
        "defaultTransitionKind": t.default_transition_kind,
        "previewDescription": t.preview_description,
        "iconEmoji": t.icon_emoji,
        "captionBlueprints": list(t.caption_blueprint_order),
        "energy": t.energy,
        "density": t.density,
        "decoration": t.decoration,
        # Measured structure and attribution, so a hand-written or
        # probed template can be verified from the listing alone.
        "shotCount": t.shot_count,
        "shotDurationsSeconds": list(t.shot_durations_seconds),
        "avgShotSeconds": t.avg_shot_seconds,
        "medianShotSeconds": t.median_shot_seconds,
        "totalDurationSeconds": t.total_duration_seconds,
        "aspectRatio": t.aspect_ratio,
        "pacing": t.pacing,
        "derivation": list(t.derivation),
        "provenance": {
            "sourceUrl": t.provenance.source_url,
            "sourcePlatform": t.provenance.source_platform,
            "sourceTitle": t.provenance.source_title,
            "sourceAuthor": t.provenance.source_author,
            "capturedAt": t.provenance.captured_at,
            "note": t.provenance.note,
        },
        "replica": (
            {
                "mode": t.replica.mode,
                "sourceUrl": t.replica.source_url,
                "sourcePlatform": t.replica.source_platform,
                "subjectReferences": list(t.replica.subject_references),
                "editModel": t.replica.edit_model,
                "segmentSeconds": t.replica.segment_seconds,
                "audioPolicy": t.replica.audio_policy,
                "narrativePrompt": t.replica.narrative_prompt,
                "editPrompt": t.replica.edit_prompt,
                "targets": [
                    {
                        "personRef": x.person_ref,
                        "subjectIndex": x.subject_index,
                    }
                    for x in t.replica.targets
                ],
                "backgroundRef": t.replica.background_ref,
            }
            if t.replica
            else None
        ),
        "source": source,
        "version": t.version,
    }


@router.get("")
async def list_templates() -> dict[str, Any]:
    builtins = [
        _builtin_item(t, source="builtin") for t in list_video_templates()
    ]
    # Replica templates shipped with the plugin (templates/<slug>/).
    builtin_replicas = [
        _user_item(t, source="builtin")
        for t in list_builtin_replica_templates()
    ]
    user_templates = [
        _user_item(t)
        for t in list_user_templates()
        if t.template_id not in LEGACY_TEMPLATE_IDS
    ]
    return {"items": builtins + builtin_replicas + user_templates}


class SaveAsTemplateRequest(BaseModel):
    project_id: str = Field(alias="projectId")
    name: str
    description: str = ""
    icon_emoji: str = Field(default="\u2728", alias="iconEmoji")
    timeline_id: str | None = Field(default=None, alias="timelineId")


@router.post("")
async def create_template(
    request: SaveAsTemplateRequest,
    services: CreatorFileServices = Depends(project_file_services),
) -> dict[str, Any]:
    snapshot = services.projects.read(request.project_id)
    project_data = snapshot.project.model_dump(mode="json")
    template = extract_template_from_project(
        project_data,
        name=request.name.strip(),
        description=request.description.strip(),
        icon_emoji=request.icon_emoji,
        timeline_id=request.timeline_id,
    )
    # Up to 200MB of media is copied here; keep it off the event loop.
    await asyncio.to_thread(
        _carry_replica_recipe,
        services,
        snapshot,
        template,
    )
    await asyncio.to_thread(save_user_template, template)
    return _user_item(template)


def _carry_replica_recipe(services, snapshot, template) -> None:
    """Replica projects save their recipe, not just style/rhythm.

    Copies the source MV / subject images / targeted person crops / background
    scene into a template-local refs dir so the saved template is
    self-contained; non-replica projects keep the legacy behaviour.
    """
    from services.media_files.user_templates import (
        ReplicaRecipe,
        ReplicaTarget,
        _template_path,
    )

    settings = snapshot.project.settings
    if settings.replica_template_id:
        source_tpl = resolve_template(settings.replica_template_id)
        if source_tpl is None or source_tpl.replica is None:
            return
        recipe = source_tpl.replica.model_copy(deep=True)
        recipe.edit_prompt = settings.replica_last_prompt or recipe.edit_prompt
    elif settings.replica_adhoc:
        # Template-free replica: synthesize the recipe from this run's own
        # configuration so saving it produces a real replica template
        # (otherwise it would only carry style fields).
        from models import config as model_config

        recipe = ReplicaRecipe(
            mode="subject_swap",
            edit_model=(model_config.get_video_model_name() or "wan3.0-video"),
            audio_policy="remux_origin",
            edit_prompt=(
                settings.replica_last_prompt
                or snapshot.project.description
                or ""
            ),
        )
    else:
        return
    refs = (
        _template_path(template.template_id).parent
        / "refs"
        / template.template_id.replace(":", "_")
    )
    refs.mkdir(parents=True, exist_ok=True)
    root = services.projects.project_root(snapshot.project.project_id)
    assets = snapshot.project.assets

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

    video_versions = sorted(
        (
            version
            for version in assets.source_versions_by_id.values()
            if version.media_kind == "video"
            and version.file_id in assets.files_by_id
            # Replica outputs are edits of this project, not the MV the
            # template was built from.
            and not version.logical_asset_id.startswith("replica-")
        ),
        key=lambda version: (version.created_at or "", version.version_id),
    )
    for version in video_versions:
        data = _bytes(version.version_id)
        if not data or len(data) > 200 * 1024 * 1024:
            continue
        path = refs / "source.mp4"
        path.write_bytes(data)
        recipe.source_url = str(path)
        break
    subject_versions = sorted(
        (
            v
            for v in assets.source_versions_by_id.values()
            if v.media_kind == "image"
            and not v.logical_asset_id.startswith("person-")
            and v.version_id != settings.replica_background
            and v.file_id in assets.files_by_id
        ),
        key=lambda version: (version.created_at or "", version.version_id),
    )
    if subject_versions:
        paths = []
        for i, version in enumerate(subject_versions):
            data = _bytes(version.version_id)
            if data:
                path = refs / f"subject-{i}.jpg"
                path.write_bytes(data)
                paths.append(str(path))
        if paths:
            recipe.subject_references = paths
    if settings.replica_targets:
        carried = []
        for i, sel in enumerate(settings.replica_targets):
            data = _bytes(sel.person_version_id)
            if data:
                path = refs / f"person-{i}.jpg"
                path.write_bytes(data)
                carried.append(
                    ReplicaTarget(
                        person_ref=str(path),
                        subject_index=sel.subject_index,
                    ),
                )
        if carried:
            recipe.targets = carried
    if settings.replica_background:
        data = _bytes(settings.replica_background)
        if data:
            path = refs / "background.jpg"
            path.write_bytes(data)
            recipe.background_ref = str(path)
    template.replica = recipe


@router.delete("/{template_id}")
async def remove_template(template_id: str) -> dict[str, Any]:
    if not template_id.startswith("user:"):
        raise HTTPException(
            status_code=400,
            detail="只能删除用户自定义模板",
        )
    if not delete_user_template(template_id):
        raise HTTPException(
            status_code=404,
            detail=f"模板不存在: {template_id}",
        )
    return {"deleted": template_id}


class ReplicateRequest(BaseModel):
    prompt: str = Field(min_length=1)
    project_id: str | None = Field(default=None, alias="projectId")
    resume: bool = False
    subject_base64: str | None = Field(default=None, alias="subjectBase64")
    subjects_base64: list[str] | None = Field(
        default=None,
        alias="subjectsBase64",
    )
    source_url: str | None = Field(default=None, alias="sourceUrl")
    source_base64: str | None = Field(default=None, alias="sourceBase64")


@router.post("/{template_id}/replicate")
async def replicate_template(
    template_id: str,
    request: ReplicateRequest,
    services: CreatorFileServices = Depends(project_file_services),
) -> dict[str, Any]:
    from services.media_files.video_replica import run_replica

    template = resolve_template(template_id)
    if template is None:
        raise HTTPException(status_code=404, detail=f"模板不存在: {template_id}")
    if template.replica is None:
        raise HTTPException(status_code=400, detail="模板未携带 replica 配方")
    subject = (
        base64.b64decode(request.subject_base64)
        if request.subject_base64
        else None
    )
    subjects = (
        [base64.b64decode(s) for s in request.subjects_base64]
        if request.subjects_base64
        else None
    )
    source_bytes = (
        base64.b64decode(request.source_base64)
        if request.source_base64
        else None
    )
    if request.project_id and request.resume:
        # Resume missing segments without stamping/clearing or injecting a
        # user message (verification and operator path).
        from services.media_files.video_replica import (
            begin_replica_pending,
            end_replica_pending,
            replica_running,
            resume_replica,
        )

        if await asyncio.to_thread(
            replica_running,
            services,
            request.project_id,
        ):
            return {"projectId": request.project_id, "alreadyRunning": True}
        if not begin_replica_pending(request.project_id):
            return {"projectId": request.project_id, "alreadyRunning": True}
        try:
            await resume_replica(services, request.project_id, request.prompt)
        finally:
            end_replica_pending(request.project_id)
        return {"projectId": request.project_id}
    if request.project_id:
        # Convert an existing project in place: stamp the replica mark (the
        # Agent coordinator then skips it), stop any running Agent, and let
        # the replica pipeline own the timeline from here on.
        from services.file_agent_runtime.registry import (
            interrupt_creator_agent_runtime,
        )
        from services.media_files.video_replica import (
            begin_replica_pending,
            end_replica_pending,
        )
        from services.runtime_files.models import ChangeOrigin, ReviewPolicy

        # Claim before the stamp/commit: everything below up to run_replica's
        # own registration is a window a second request could exploit.
        if not begin_replica_pending(request.project_id):
            return {"projectId": request.project_id, "alreadyRunning": True}
        try:
            snapshot = await asyncio.to_thread(
                services.projects.read,
                request.project_id,
            )
            candidate = snapshot.project.model_dump(mode="json")
            candidate["settings"]["replica_template_id"] = template.template_id
            candidate["settings"]["video_template_id"] = template.template_id
            # The Agent's competing output must not share the timeline with
            # the replica segments that are about to own it.
            candidate["timelines"]["items"]["timeline:main"][
                "elements_by_id"
            ] = {}
            await asyncio.to_thread(
                services.commits.commit,
                base=snapshot,
                candidate=candidate,
                origin=ChangeOrigin.RUNTIME_TASK,
                review_policy=ReviewPolicy.AUTO_FIX,
            )
            await interrupt_creator_agent_runtime(request.project_id)
            project_id = await run_replica(
                services,
                template,
                subject_bytes=subject,
                subjects_bytes=subjects,
                source_override=request.source_url,
                source_bytes=source_bytes,
                prompt=request.prompt,
                project_id=request.project_id,
            )
        finally:
            end_replica_pending(request.project_id)
        return {"projectId": project_id}
    project_id = await run_replica(
        services,
        template,
        subject_bytes=subject,
        subjects_bytes=subjects,
        source_override=request.source_url,
        source_bytes=source_bytes,
        prompt=request.prompt,
        project_id=request.project_id,
    )
    return {"projectId": project_id}
