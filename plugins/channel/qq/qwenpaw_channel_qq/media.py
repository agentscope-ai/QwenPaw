# -*- coding: utf-8 -*-
"""QQ native media and JSON parts, preserving the original support matrix."""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from qwenpaw.app.channels.utils import (
    file_url_to_local_path,
    parse_data_url,
)

try:
    from qwenpaw.utils.media_paths import (
        comparison_path,
        to_windows_extended_path,
        windows_path_has_verbatim_component,
    )
except ImportError:
    _WIN_RESERVED_NAMES = frozenset(
        {
            f"con",
            f"prn",
            f"aux",
            f"nul",
            *(f"com{idx}" for idx in range(1, 10)),
            *(f"lpt{idx}" for idx in range(1, 10)),
        },
    )

    def _strip_win_verbatim(value: str) -> str:
        if value[:8].casefold() in (f"\\\\?\\unc\\", f"//?/unc/"):
            prefix = f"\\\\" if value.startswith(f"\\\\") else f"//"
            return f"{prefix}{value[8:]}"
        if value.startswith((f"\\\\?\\", f"//?/")):
            rest = value[4:]
            if (
                len(rest) >= 3
                and rest[0].isalpha()
                and rest[1] == f":"
                and rest[2] in (f"\\", f"/")
            ):
                return rest
        return value

    def comparison_path(path):
        raw = str(path)
        stripped = _strip_win_verbatim(raw)
        return type(path)(stripped) if stripped != raw else path

    def to_windows_extended_path(path: str) -> str:
        if not path or path.startswith((f"\\\\?\\", f"//?/")):
            return path
        if path.startswith(f"\\\\"):
            return f"\\\\?\\UNC\\{path[2:]}"
        if path.startswith(f"//"):
            rest = path[2:].replace(f"/", f"\\")
            return f"\\\\?\\UNC\\{rest}"
        if (
            len(path) >= 3
            and path[0].isalpha()
            and path[1] == f":"
            and path[2] in (f"\\", f"/")
        ):
            normalized = path.replace(f"/", f"\\")
            return f"\\\\?\\{normalized}"
        return path

    def windows_path_has_verbatim_component(path: str) -> bool:
        if not path:
            return False
        body = _strip_win_verbatim(path).replace(f"\\", f"/")
        skip = 0
        if len(body) >= 3 and body[0].isalpha() and body[1:3] == f":/":
            body = body[3:]
        elif body.startswith(f"//"):
            body = body[2:]
            skip = 2
        segs = [seg for seg in body.split(f"/") if seg]
        for seg in segs[skip:]:
            if seg in (f".", f".."):
                continue
            if seg.endswith((f".", f" ")):
                return True
            stem = seg.rstrip(f". ").split(f".", 1)[0].casefold()
            if stem in _WIN_RESERVED_NAMES:
                return True
        return False


from .errors import QQDeliveryError
from .formatting import _media_path, _resolve_send_path

logger = logging.getLogger(__name__)

_EXT_TYPE_MAP = {
    **dict.fromkeys(
        (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"),
        "image",
    ),
    **dict.fromkeys(
        (".mp4", ".avi", ".mov", ".mkv", ".webm", ".mpeg"),
        "video",
    ),
    **dict.fromkeys((".mp3", ".wav", ".ogg", ".m4a", ".aac", ".wma"), "audio"),
}


def _resolve_attachment_type(att_type, file_name):
    if not att_type:
        return _EXT_TYPE_MAP.get(Path(file_name).suffix.lower(), "file")
    if att_type == "voice":
        return "audio"
    if att_type in ("image", "video", "audio", "file"):
        return att_type
    mime = att_type.split(";")[0].strip().lower()
    for prefix in ("image/", "video/", "audio/"):
        if mime.startswith(prefix):
            return prefix.rstrip("/")
    return "file"


def _content_type_to_media_type(content_type, source_path=""):
    content_type = getattr(content_type, "value", content_type)
    if source_path and Path(source_path).suffix.lower() in {
        ".amr",
        ".silk",
        ".slk",
    }:
        return 3
    return {"image": 1, "video": 2, "audio": 4, "file": 4}.get(content_type)


def _value(part, key):
    return (
        part.get(key) if isinstance(part, dict) else getattr(part, key, None)
    )


def _resolve_existing_local_file(path):
    """Return *path* (or Windows verbatim form) when it refers to a file."""
    if os.name == f"nt" and windows_path_has_verbatim_component(path):
        extended = to_windows_extended_path(path)
        return extended if os.path.isfile(extended) else None
    if os.path.isfile(path):
        return path
    if os.name == f"nt":
        extended = to_windows_extended_path(path)
        if extended != path and os.path.isfile(extended):
            return extended
    return None


def _resolve_media_url_and_path(part):
    kind = _value(part, "type")
    kind = getattr(kind, "value", kind)
    key = "data" if kind == "audio" else str(kind) + "_url"
    raw = _value(part, key) or ""
    if kind not in {"image", "video", "audio", "file"} or not raw:
        return None, None
    if raw.startswith("file://"):
        local = file_url_to_local_path(raw) or raw
        return None, _resolve_existing_local_file(local)
    if raw.startswith(("http://", "https://")):
        return raw, None
    existing = _resolve_existing_local_file(raw)
    return (None, existing) if existing else (raw, None)


def _make_content_part(resolved_type, local_path, file_name):
    if resolved_type not in {"image", "video", "audio", "file"}:
        return None
    key = "data" if resolved_type == "audio" else resolved_type + "_url"
    part = {"type": resolved_type, key: local_path}
    if resolved_type == "file":
        part["filename"] = file_name
    return part


class QQMedia:
    def __init__(self, platform, config):
        self.platform = platform
        workspace = config.get("workspace_dir")
        working = workspace or os.getenv("QWENPAW_WORKING_DIR") or os.getcwd()
        default = (
            Path(working) / "media"
            if workspace
            else Path(working) / "media/qq"
        )
        self.directory = Path(config.get("media_dir") or default).expanduser()
        self.root = (
            Path(workspace).expanduser().resolve()
            if workspace
            else self.directory.resolve()
        )

    def _safe_path(self, value, *, exists=True):
        raw_value = os.fspath(value)
        if (
            os.name == f"nt"
            and isinstance(raw_value, str)
            and windows_path_has_verbatim_component(raw_value)
        ):
            candidate = Path(to_windows_extended_path(raw_value))
        else:
            candidate = Path(value).expanduser()
            if os.name == f"nt" and exists and not candidate.exists():
                extended = Path(to_windows_extended_path(str(candidate)))
                if extended != candidate and extended.exists():
                    candidate = extended
        path = candidate.resolve()
        path_cmp = comparison_path(path)
        root_cmp = comparison_path(self.root)
        if not path_cmp.is_relative_to(root_cmp):
            raise QQDeliveryError(f"MEDIA_PATH_UNAUTHORIZED")
        if exists:
            if not path.is_file() and os.name == f"nt":
                anchored = self.root / path_cmp.relative_to(root_cmp)
                extended = Path(to_windows_extended_path(str(anchored)))
                if extended.is_file():
                    path = extended
            if not path.is_file():
                logger.warning(f"QQ local media file unavailable")
                raise QQDeliveryError(f"MEDIA_FILE_NOT_FOUND")
        return path

    def _read_file(self, value):
        """Recheck authorization in the I/O thread; refuse replaced symlinks."""
        path = self._safe_path(value)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        directory = None
        try:
            if os.open in os.supports_dir_fd:
                directory = os.open(
                    self.root,
                    flags | getattr(os, "O_DIRECTORY", 0),
                )
                relative = path.relative_to(self.root)
                for name in relative.parts[:-1]:
                    child = os.open(
                        name,
                        flags | getattr(os, "O_DIRECTORY", 0),
                        dir_fd=directory,
                    )
                    os.close(directory)
                    directory = child
                descriptor = os.open(
                    relative.parts[-1],
                    flags,
                    dir_fd=directory,
                )
            else:
                descriptor = os.open(path, flags)
            with os.fdopen(descriptor, "rb") as source:
                return source.read()
        finally:
            if directory is not None:
                os.close(directory)

    async def _download(self, url, filename):
        name = Path(filename.replace("\\", "/")).name if filename else f""
        if name in {"", ".", ".."}:
            logger.warning(f"QQ attachment has no usable filename")
            return None
        try:
            directory = self._safe_path(self.directory, exists=False)
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / name
            # Reject an existing escaped symlink instead of reading or replacing it.
            self._safe_path(target, exists=False)
            response = await self.platform._request("GET", url)
            if response.status_code != 200:
                logger.warning(
                    f"QQ attachment download failed: "
                    f"HTTP {response.status_code}",
                )
                return None
            self._safe_path(directory, exists=False)
            self._safe_path(target, exists=False)
            fd, temporary = tempfile.mkstemp(
                prefix=".qq-download-",
                dir=directory,
            )
            os.close(fd)
            try:
                await self.platform._file_io(
                    Path(temporary).write_bytes,
                    response.content,
                )
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
            return str(target)
        except Exception as exc:
            logger.warning(
                f"QQ attachment download failed ({type(exc).__name__})",
            )
            return None

    async def parse_attachments(self, attachments):
        parts = []
        for attachment in attachments or ():
            if not isinstance(attachment, dict):
                continue
            url = attachment.get("url", "")
            filename = attachment.get("filename", "")
            kind = attachment.get("content_type", attachment.get("type", ""))
            voice = kind == "voice" or Path(filename).suffix.lower() in {
                ".amr",
                ".silk",
                ".slk",
            }
            if voice and attachment.get("asr_refer_text"):
                parts.append(
                    {"type": "text", "text": attachment["asr_refer_text"]},
                )
                continue
            if voice and attachment.get("voice_wav_url"):
                url = attachment["voice_wav_url"]
                filename = filename.rsplit(".", 1)[0] + ".wav"
            if not url:
                continue
            path = await self._download(url, filename)
            if path:
                part = _make_content_part(
                    _resolve_attachment_type(kind, filename),
                    path,
                    filename,
                )
                if part:
                    parts.append(part)
        return parts

    async def send(self, route, part, *, reply=False, inline=False):
        kind = part.get("type")
        if kind not in {"image", "video", "audio", "file"}:
            logger.warning(f"QQ rejected unsupported media part")
            raise QQDeliveryError("MEDIA_TYPE_UNSUPPORTED")
        url, local = _resolve_media_url_and_path(part)
        if not url and not local:
            logger.warning(f"QQ {kind} send has no media locator")
            raise QQDeliveryError("MEDIA_FILE_NOT_FOUND")
        if local:
            local = str(self._safe_path(local))
        if url and not url.startswith("data:"):
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise QQDeliveryError("MEDIA_FILE_NOT_FOUND")
        message_type = route["message_type"]
        msg_id = route.get("message_id") if reply else None
        if message_type in {"c2c", "group"}:
            return await self._send_rich(
                route,
                kind,
                url,
                local,
                msg_id,
                inline=inline,
            )
        if message_type not in {"guild", "dm"} or kind not in {
            "image",
            "video",
        }:
            logger.warning(f"QQ destination does not support {kind} media")
            raise QQDeliveryError("MEDIA_TYPE_UNSUPPORTED")
        try:
            path, _, _ = _resolve_send_path(
                message_type,
                route.get("sender_id"),
                route.get("channel_id"),
                route.get("group_openid"),
                route.get("guild_id"),
            )
        except ValueError:
            logger.warning(f"QQ guild or DM media target unavailable")
            raise
        if url and not url.startswith("data:"):
            body = {"image": url}
            if msg_id:
                body["msg_id"] = msg_id
            result = await self.platform._api_request_async("POST", path, body)
            logger.debug(f"QQ {kind} send acknowledged by guild or DM API")
            return result
        temporary = None
        try:
            if url:
                data = await self.platform._file_io(parse_data_url, url)
                if data is None:
                    logger.warning(f"QQ {kind} media data URL is invalid")
                    raise QQDeliveryError("MEDIA_DATA_INVALID")
                directory = self._safe_path(self.directory, exists=False)
                directory.mkdir(parents=True, exist_ok=True)
                fd, temporary = tempfile.mkstemp(
                    prefix="qq-media-",
                    suffix=data.suffix,
                    dir=directory,
                )
                os.close(fd)
                await self.platform._file_io(
                    Path(temporary).write_bytes,
                    data.data,
                )
                local, filename = temporary, "image" + data.suffix
            else:
                filename = Path(local).name
            content = await self.platform._file_io(self._read_file, local)
            result = await self.platform._api_request_async(
                "POST",
                path,
                None,
                data={"msg_id": msg_id} if msg_id else {},
                files={"file_image": (filename, content)},
            )
            logger.debug(f"QQ {kind} send acknowledged by guild or DM API")
            return result
        except (ValueError, OSError) as exc:
            logger.warning(
                f"QQ {kind} media preparation failed ({type(exc).__name__})",
            )
            raise QQDeliveryError("MEDIA_DATA_INVALID") from exc
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    async def _send_rich(
        self,
        route,
        kind,
        url,
        local,
        msg_id,
        *,
        inline=False,
    ):
        media_type = _content_type_to_media_type(kind, url or local or "")
        message_type = route["message_type"]
        if message_type == "group" and media_type == 4:
            logger.warning(f"QQ group does not support file media")
            raise QQDeliveryError("MEDIA_TYPE_UNSUPPORTED")
        target = (
            route.get("sender_id")
            if message_type == "c2c"
            else route.get("group_openid")
        )
        if not target or target == "unknown":
            logger.warning(f"QQ {message_type} media target unavailable")
            raise QQDeliveryError("OUTBOUND_TARGET_UNKNOWN")
        body = {"file_type": media_type, "srv_send_msg": False}
        try:
            if local:
                content = await self.platform._file_io(self._read_file, local)
                filename = Path(local).name
                body.update(
                    file_data=base64.b64encode(content).decode("ascii"),
                    file_name=filename,
                )
            elif url.startswith("data:"):
                data = await self.platform._file_io(parse_data_url, url)
                if data is None:
                    logger.warning(f"QQ {kind} media data URL is invalid")
                    raise QQDeliveryError("MEDIA_DATA_INVALID")
                filename = "file" + data.suffix
                body.update(
                    file_data=base64.b64encode(data.data).decode("ascii"),
                    file_name=filename,
                )
            else:
                filename = Path(url.split("?")[0]).name
                body["url"] = url
        except (ValueError, OSError) as exc:
            logger.warning(
                f"QQ {kind} media preparation failed ({type(exc).__name__})",
            )
            raise QQDeliveryError("MEDIA_DATA_INVALID") from exc
        try:
            uploaded = await self.platform._api_request_async(
                "POST",
                _media_path(message_type, target, "files"),
                body,
            )
        except QQDeliveryError as exc:
            logger.warning(
                f"QQ {kind} upload failed: reason={exc.reason_code}",
            )
            raise
        file_info = uploaded.get("file_info")
        if not isinstance(file_info, str) or not file_info:
            logger.warning(f"QQ media upload returned no file receipt")
            raise QQDeliveryError(
                "MEDIA_UPLOAD_INVALID_RECEIPT",
                side_effect_possible=True,
            )
        outgoing = {
            "msg_type": 7,
            "media": {"file_info": file_info},
            "msg_seq": self.platform._next_seq(
                route,
                msg_id,
                message_type + "_media",
            ),
        }
        if filename and not inline:
            outgoing["content"] = filename
        if msg_id:
            outgoing["msg_id"] = msg_id
        result = await self.platform._api_request_async(
            "POST",
            _media_path(message_type, target, "messages"),
            outgoing,
        )
        logger.debug(
            f"QQ {kind} send acknowledged: destination={message_type}",
        )
        return result
