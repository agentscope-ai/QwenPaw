"""将本人历史产物绑定到持久登记，不依赖旧服务器地址、文件根目录或访问令牌。"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from uuid import UUID

from ...access.agent_repository import agent_database_id
from ...constant import WORKING_DIR
from ...services.workspace_files import resolve_workspace_path
from ...workspaces.resolver import WorkspaceKind, WorkspaceResolver

_ARTIFACT_PATH = re.compile(r"^/api/console/artifacts/([0-9a-f-]{36})/download$", re.I)
_TEXT_ARTIFACT = re.compile(r"(?:https?://[^\s<>\"'()]+)?/api/console/artifacts/[0-9a-f-]{36}/download(?:\?[^\s<>\"'()]*)?", re.I)
_URL_FIELDS = {"file_url", "image_url", "video_url", "url"}
_MEDIA_TYPES = {"data", "file", "image", "audio", "video"}
_PREVIEW_PREFIX = "/api/files/preview/"


def _artifact_id(value: str) -> str | None:
    try:
        match = _ARTIFACT_PATH.fullmatch(urlsplit(value).path)
        return str(UUID(match[1])) if match else None
    except ValueError:
        return None


def _local_reference(value: str) -> tuple[str, tuple[str, ...]] | None:
    """仅解析绝对文件引用；不按本机平台解释旧盘符，也不消解越界片段。"""
    try:
        parsed = urlsplit(value)
        if re.match(r"^[a-z]:[\\/]", value, re.I):
            raw = value
        elif parsed.scheme == "file":
            if parsed.netloc.lower() not in {"", "localhost"}:
                return None
            raw = unquote(parsed.path)
        elif parsed.scheme in {"", "http", "https"} and parsed.path.startswith(_PREVIEW_PREFIX):
            raw = unquote(parsed.path[len(_PREVIEW_PREFIX):])
            if not re.match(r"^[a-z]:[\\/]", raw, re.I) and not raw.startswith(("/", "\\")):
                raw = "/" + raw
        elif not parsed.scheme and value.startswith(("/", "\\")) and not value.startswith("/api/"):
            raw = value
        else:
            return None
        raw = raw.replace("\\", "/")
        if raw.startswith("//") or any(ord(character) < 32 for character in value + raw):
            return None
        if re.match(r"^/[a-z]:/", raw, re.I):
            raw = raw[1:]
        if not raw.startswith("/") and not re.match(r"^[a-z]:/", raw, re.I):
            return None
        parts = tuple(raw.lstrip("/").split("/"))
        if any(not part or part in {".", ".."} for part in parts):
            return None
        return raw, parts
    except (ValueError, OSError):
        return None


def _local_path(value: str) -> Path | None:
    reference = _local_reference(value)
    if reference is None:
        return None
    path = Path(reference[0])
    return path.resolve() if path.is_absolute() else None


def _registered_relative(value: str, owner_user_id, agent_key: str) -> str | None:
    """迁移兼容只认同一用户、Agent 下完整的登记快照路径，不匹配文件名。"""
    reference = _local_reference(value)
    if reference is None or reference[1].count("user_workspaces") != 1:
        return None
    parts = reference[1][reference[1].index("user_workspaces") + 1:]
    if (len(parts) < 6 or parts[0] != str(owner_user_id) or parts[1] != agent_key
            or parts[2:4] != ("artifacts", ".registered")):
        return None
    return "/".join(parts[2:])


def _local_reference_hint(value: str) -> bool:
    if value.startswith("/api/") and not value.startswith(_PREVIEW_PREFIX):
        return False
    return (value.lower().startswith("file:") or value.startswith(("/", "\\", "user_workspaces/", "artifacts/"))
            or bool(re.match(r"^[a-z]:", value, re.I)) or _PREVIEW_PREFIX in value)


def has_artifact_history_references(messages) -> bool:
    """普通文本或已登记上传附件不会触发额外的产物查询。"""
    for message in messages:
        for part in message.content or ():
            for field in ("file_url", "image_url", "video_url", "data"):
                value = getattr(part, field, None)
                if isinstance(value, str) and (_artifact_id(value) or _local_reference_hint(value)):
                    return True
            text = getattr(part, "text", None)
            if isinstance(text, str) and _TEXT_ARTIFACT.search(text):
                return True
            data = getattr(part, "data", None)
            if isinstance(data, dict) and "output" in data:
                # 大型外置载荷的历史摘要不含真实文件；完整载荷按需读取。
                output = data["output"]
                text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                if ("/api/console/artifacts/" in text or "file://" in text or _PREVIEW_PREFIX in text
                        or ("user_workspaces" in text and ".registered" in text)):
                    return True
    return False


def normalize_owned_artifact_history(messages, artifacts, *, owner_user_id, agent_key,
                                     conversation_id, working_dir=WORKING_DIR,
                                     attachments=()) -> frozenset[str]:
    """只凭当前 owner、Agent、会话的有效登记重绑展示副本，不按文件名猜测。"""
    agent_id = agent_database_id(agent_key)
    root = WorkspaceResolver(working_dir=Path(working_dir)).resolve(
        kind=WorkspaceKind.USER_RUNTIME, resource_id=agent_key, actor_user_id=owner_user_id,
    ).path.resolve()
    by_id, by_path, by_relative = {}, {}, {}
    attachment_paths = set()
    for attachment in attachments:
        if attachment.lifecycle != "deleted":
            path = _local_path(attachment.storage_key)
            if path is not None:
                attachment_paths.add(path)
    for artifact in artifacts:
        if (artifact.owner_user_id != owner_user_id or artifact.agent_id != agent_id
                or artifact.conversation_id != conversation_id or artifact.status != "active"):
            continue
        try:
            path = resolve_workspace_path(root, artifact.relative_path, portable=True)
        except (ValueError, OSError):
            continue
        by_id[str(artifact.id)] = artifact
        by_path.setdefault(path, {})[str(artifact.id)] = artifact
        relative_parts = artifact.relative_path.split("/")
        if len(relative_parts) >= 4 and relative_parts[:2] == ["artifacts", ".registered"]:
            by_relative.setdefault(artifact.relative_path, {})[str(artifact.id)] = artifact

    for message in messages:
        unresolved = []

        def report_unresolved(ambiguous=False):
            unresolved.append({"code": "artifact_reference_ambiguous" if ambiguous else "artifact_reference_unavailable",
                "message": "文件引用对应多个产物版本，无法安全确定文件；请核对产物记录。" if ambiguous
                else "文件缺少当前会话的有效归属登记，无法自动恢复链接；请核对原件和产物记录。"})

        def reference_candidates(value):
            if not isinstance(value, str):
                return {}, False
            identifier = _artifact_id(value)
            path = _local_path(value) if identifier is None else None
            if path is not None and path in attachment_paths:
                return {}, False
            relative = _registered_relative(value, owner_user_id, agent_key) if identifier is None else None
            if identifier:
                return ({identifier: by_id[identifier]} if identifier in by_id else {}), True
            return {**by_path.get(path, {}), **by_relative.get(relative, {})}, _local_reference_hint(value)

        def replace_url(value):
            candidates, recognized = reference_candidates(value)
            record = next(iter(candidates.values())) if len(candidates) == 1 else None
            if record is not None:
                return f"/api/console/artifacts/{record.id}/download", record
            if recognized:
                report_unresolved(len(candidates) > 1)
            return value, None

        def replace_text(value):
            return _TEXT_ARTIFACT.sub(lambda match: replace_url(match[0])[0], value)

        def walk(value):
            if isinstance(value, list):
                return [walk(item) for item in value]
            if isinstance(value, dict):
                restored = {key: replace_url(item)[0] if key in _URL_FIELDS and isinstance(item, str)
                        else replace_text(item) if key == "text" and isinstance(item, str)
                        else walk(item) for key, item in value.items()}
                source = restored.get("source")
                if restored.get("type") in _MEDIA_TYPES and isinstance(source, dict):
                    record = by_id.get(_artifact_id(str(source.get("url", ""))))
                    if record is not None:
                        restored["name"] = record.original_name
                return restored
            return value

        def normalize_tool_output(value):
            if not isinstance(value, list):
                return walk(value)
            # 旧发送结果的路径可能来自已迁移的服务器。只有同一条工具结果
            # 明确给出的唯一登记 ID，且它确属本人当前会话，才可替代该路径。
            media = [item for item in value if isinstance(item, dict)
                     and item.get("type") in _MEDIA_TYPES
                     and isinstance(item.get("source"), dict)]
            identifiers = {
                identifier
                for item in value if isinstance(item, dict) and item.get("type") == "text"
                for match in _TEXT_ARTIFACT.finditer(str(item.get("text", "")))
                if (identifier := _artifact_id(match[0]))
            }
            if len(media) == 1:
                source_url = media[0]["source"].get("url")
                candidates, _ = reference_candidates(source_url)
                source_id = _artifact_id(source_url) if isinstance(source_url, str) else None
                versions = candidates.keys() | identifiers | ({source_id} if source_id else set())
                if len(versions) > 1:
                    # 路径、媒体 ID 与文本必须指向同一版本；不得用文本抹掉冲突。
                    report_unresolved(True)
                    return value
                reference = _local_reference(source_url) if isinstance(source_url, str) else None
                # 旧非受控目录可凭同结果内的登记 ID 恢复；明确的错误作用域、
                # 已删除 ID 或未知登记快照不得被文本中的另一个 ID 静默替代。
                legacy_unscoped = reference is not None and "user_workspaces" not in reference[1]
                if len(identifiers) == 1 and identifiers <= by_id.keys() and (candidates or legacy_unscoped):
                    artifact = by_id[next(iter(identifiers))]
                    media[0]["source"]["url"] = f"/api/console/artifacts/{artifact.id}/download"
                    media[0]["name"] = artifact.original_name
            return walk(value)

        for part in message.content or ():
            for field in ("file_url", "image_url", "video_url", "data"):
                value = getattr(part, field, None)
                if isinstance(value, str):
                    replaced, record = replace_url(value)
                    setattr(part, field, replaced)
                    if record is not None and field == "file_url":
                        part.filename = record.original_name
            text = getattr(part, "text", None)
            if isinstance(text, str):
                part.text = replace_text(text)
            data = getattr(part, "data", None)
            if isinstance(data, dict) and "output" in data:
                # 不改写数据库/会话原始事实中共享的嵌套对象。
                data = deepcopy(data)
                data.pop("artifact_reference_status", None)
                previous_errors = len(unresolved)
                output = data["output"]
                original_output = deepcopy(output)
                if isinstance(output, str) and len(output) < 128 * 1024:
                    try:
                        decoded = json.loads(output)
                    except ValueError:
                        data["output"] = replace_text(output)
                    else:
                        data["output"] = json.dumps(normalize_tool_output(decoded), ensure_ascii=False)
                elif not isinstance(output, str):
                    data["output"] = normalize_tool_output(output)
                output_errors = unresolved[previous_errors:]
                if output_errors:
                    data["artifact_reference_status"] = (
                        "ambiguous" if any(item["code"] == "artifact_reference_ambiguous" for item in output_errors)
                        else "unavailable"
                    )
                    data["output"] = original_output
                part.data = data
        if unresolved:
            message.metadata = {**(message.metadata or {}), "qwenpaw_file_reference_status": unresolved[:20]}
    return frozenset(f"/api/console/artifacts/{identifier}/download" for identifier in by_id)
