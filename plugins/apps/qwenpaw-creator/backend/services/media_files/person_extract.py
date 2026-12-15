# -*- coding: utf-8 -*-
"""Person extraction for targeted replica replacement.

Samples a handful of frames from the project's source MV, grounds every
person per frame with Creator's VLM, clusters the crops into identities and
publishes one representative crop per person as a project image asset. The
resulting list feeds the AssetsPage picker; selections become replica
targets (person -> subject reference mapping) consumed by video_replica.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from models import vlm_model
from services import object_grounding
from services.media_files.video_replica import (
    _probe_duration,
    _run_ffmpeg,
    _say,
)
from services.project_files.assets import AssetFileStore
from services.runtime_files.atomic_store import atomic_replace_bytes
from services.runtime_files.models import ChangeOrigin, ReviewPolicy
from utils.logger import setup_logger
from utils.paths import media_task_scope, media_url_for, unique_task_work_path

logger = setup_logger("services.media_files.person_extract")

_FRAME_COUNT = 6
_ANALYZE_SPAN_SECONDS = 30.0
_MIN_AREA_FRACTION = 0.02
_MAX_CROPS = 12
_MAX_PERSONS = 6

_CLUSTER_SYSTEM_PROMPT = (
    "你是人物重识别助手。输入是同一段视频不同时刻裁出的人物小图（按顺序编号1..N）。"
    "把属于同一个现实人物的小图归为一组（依据脸型、发型、服装配色与款式）。"
    '只输出 JSON 数组：[{"description": "该人物的外貌与服装一句话描述", '
    '"crop_indices": [1, 4]}]，crop_indices 为小图编号（1 起）。'
    "每组至少一张小图；所有小图必须恰好归入一组；不要输出 JSON 以外的内容。"
)


async def _with_retry(factory, attempts: int = 2):
    last: Exception | None = None
    for _ in range(attempts):
        try:
            return await factory()
        except Exception as exc:  # noqa: BLE001
            last = exc
            logger.warning("person extract step failed, retrying | %s", exc)
    raise last  # type: ignore[misc]


def _source_video(services, project_id: str) -> Path:
    snap = services.projects.read(project_id)
    root = services.projects.project_root(project_id)
    files = snap.project.assets.files_by_id
    for version in snap.project.assets.source_versions_by_id.values():
        if version.media_kind != "video" or not version.file_id:
            continue
        if version.file_id not in files:
            continue
        return root / files[version.file_id].relative_uri
    raise ValueError("项目没有源视频，请先上传 MV 再提取人物")


def _sample_frames(src: Path, work: Path) -> list[tuple[float, bytes]]:
    total = _probe_duration(src)
    span = min(total, _ANALYZE_SPAN_SECONDS)
    frames: list[tuple[float, bytes]] = []
    for i in range(_FRAME_COUNT):
        ts = span * (i + 0.5) / _FRAME_COUNT
        out = work / f"frame{i}.jpg"
        _run_ffmpeg(
            [
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out),
            ],
        )
        frames.append((ts, out.read_bytes()))
    return frames


async def analyze_persons(services, project_id: str) -> list[dict[str, Any]]:
    """Detect, cluster and publish the person list of the project's MV."""
    src = await asyncio.to_thread(_source_video, services, project_id)
    work = Path(tempfile.mkdtemp(prefix="persons-"))
    task_id = f"persons-{uuid.uuid4().hex[:12]}"
    try:
        frames = await asyncio.to_thread(_sample_frames, src, work)
        detections: list[dict[str, Any]] = []
        with media_task_scope(task_id, project_id=project_id):
            for ts, content in frames:
                path = unique_task_work_path(
                    "person-extract",
                    ".jpg",
                    prefix="frame-",
                    task_id=task_id,
                )
                atomic_replace_bytes(path, content)
                url = media_url_for(path)
                result = await _with_retry(
                    lambda c=content, u=url: object_grounding.ground_image_objects(
                        c,
                        u,
                        "画面中所有人物",
                    ),
                )
                width = result["imageSize"]["width"]
                height = result["imageSize"]["height"]
                for det in result["detections"]:
                    nx1, ny1, nx2, ny2 = det["bbox_normalized"]
                    area = (nx2 - nx1) * (ny2 - ny1) / 1_000_000
                    if area < _MIN_AREA_FRACTION:
                        continue
                    crop = object_grounding.crop_region_bytes(
                        content,
                        det["bbox_normalized"],
                    )
                    detections.append(
                        {
                            "ts": ts,
                            "area": area,
                            "crop": crop,
                            "size": (width, height),
                        },
                    )
            detections.sort(key=lambda d: d["area"], reverse=True)
            detections = detections[:_MAX_CROPS]
            if not detections:
                raise ValueError("源视频前 30s 未检测到人物")
            crop_urls: list[str] = []
            for det in detections:
                path = unique_task_work_path(
                    "person-extract",
                    ".jpg",
                    prefix="crop-",
                    task_id=task_id,
                )
                atomic_replace_bytes(path, det["crop"])
                crop_urls.append(media_url_for(path))
            parts = [
                vlm_model.multimodal_media_part(u, "image") for u in crop_urls
            ]
            parts.append(
                {
                    "type": "text",
                    "text": (f"共 {len(crop_urls)} 张人物小图，按同一人聚类并描述。"),
                },
            )
            raw = await _with_retry(
                lambda: vlm_model.chat_completion(
                    parts,
                    system_prompt=_CLUSTER_SYSTEM_PROMPT,
                    temperature=0.0,
                    timeout=120,
                ),
            )
        groups = json.loads(raw[raw.find("[") : raw.rfind("]") + 1])
        persons: list[dict[str, Any]] = []
        snap = services.projects.read(project_id)
        root = services.projects.project_root(project_id)
        store = AssetFileStore(root)
        candidate = snap.project.model_dump(mode="json")
        now = datetime.now(UTC).isoformat()
        run_token = uuid.uuid4().hex[:8]
        for group in groups[:_MAX_PERSONS]:
            indices = [
                int(i) - 1
                for i in group.get("crop_indices", [])
                if isinstance(i, (int, float))
                and 1 <= int(i) <= len(detections)
            ]
            if not indices:
                continue
            best = max(indices, key=lambda i: detections[i]["area"])
            det = detections[best]
            content = det["crop"]
            checksum = hashlib.sha256(content).hexdigest()
            index = len(persons)
            # Publish refuses an existing destination, so a refresh used to
            # fail after paying for the VLM clustering. Keep the version id
            # stable (replica_targets point at it) but give the file a fresh
            # URI per run.
            relative_uri = (
                f"assets/sources/persons/person-{index}-{run_token}.jpg"
            )
            store.publish(
                store.stage_bytes(
                    content,
                    staging_id=f"person-{index}-{run_token}",
                ),
                relative_uri,
                expected_sha256=checksum,
                expected_size_bytes=len(content),
            )
            file_id = f"person-file-{index}"
            version_id = f"person-src-{index}"
            candidate["assets"]["files_by_id"][file_id] = {
                "file_id": file_id,
                "kind": "source_original",
                "relative_uri": relative_uri,
                "sha256": checksum,
                "size_bytes": len(content),
                "media_type": "image/jpeg",
                "created_at": now,
            }
            candidate["assets"]["source_versions_by_id"][version_id] = {
                "version_id": version_id,
                "logical_asset_id": f"person-{index}",
                "name": f"人物{index + 1}",
                "file_id": file_id,
                "checksum": checksum,
                "media_kind": "image",
                "media_type": "image/jpeg",
                "created_at": now,
            }
            persons.append(
                {
                    "person_id": f"person-{index}",
                    "description": str(group.get("description") or "")[:200],
                    "version_id": version_id,
                    "frame_ts": det["ts"],
                },
            )
        if not persons:
            raise ValueError("人物聚类结果为空")
        candidate["settings"]["persons"] = persons
        await services.commit_candidate(
            base=snap,
            candidate=candidate,
            origin=ChangeOrigin.RUNTIME_TASK,
            review_policy=ReviewPolicy.AUTO_FIX,
        )
        logger.info(
            "persons analyzed | project=%s | persons=%d",
            project_id,
            len(persons),
        )
        _say(
            services,
            project_id,
            f"识别到 {len(persons)} 位人物，可在资产库「人物与替换」选择替换对象与背景。",
        )
        return persons
    except Exception as exc:  # noqa: BLE001
        _say(services, project_id, f"人物提取失败：{exc}")
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
