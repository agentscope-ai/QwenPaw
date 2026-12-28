# -*- coding: utf-8 -*-
"""Standalone model download worker for source and packaged Python."""

from __future__ import annotations

import logging
import os
import shutil
import traceback
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    for stream_name in ("stdout", "stderr"):
        if getattr(sys, stream_name) is None:
            # Child stdio remains open until interpreter shutdown.
            # pylint: disable-next=consider-using-with
            setattr(
                sys,
                stream_name,
                open(os.devnull, "w", encoding="utf-8"),
            )

try:
    from .download_types import (
        DownloadTaskResult,
        DownloadTaskStatus,
    )
except ImportError:
    from download_types import (
        DownloadTaskResult,
        DownloadTaskStatus,
    )

logger = logging.getLogger(__name__)


class ModelDownloads:
    """Download an MLX model repository into a staged directory."""

    @staticmethod
    def _download_worker(payload: dict[str, Any], queue: Any) -> None:
        """Run the blocking Hugging Face download in a child process."""
        repo_id = payload["repo_id"]
        staging_dir = Path(payload["staging_dir"]).expanduser().resolve()

        try:
            ModelDownloads._cleanup_path(staging_dir)
            staging_dir.mkdir(parents=True, exist_ok=True)
            local_path = ModelDownloads._download_to_directory(
                repo_id=repo_id,
                local_dir=staging_dir,
            )
        except Exception:
            queue.put(
                DownloadTaskResult(
                    status=DownloadTaskStatus.FAILED,
                    error="Download failed: " + traceback.format_exc(),
                ).to_message(),
            )
            logger.error(
                "Error when downloading model [%s]:\n%s",
                repo_id,
                traceback.format_exc(),
            )
            raise
        queue.put(
            DownloadTaskResult(
                status=DownloadTaskStatus.COMPLETED,
                local_path=str(Path(local_path).resolve()),
            ).to_message(),
        )

    @staticmethod
    def _download_to_directory(
        repo_id: str,
        local_dir: Path,
    ) -> str:
        """Download an MLX model repository from Hugging Face Hub."""
        try:
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise ImportError(
                "huggingface_hub is required for MLX model downloads.",
            ) from exc

        return snapshot_download(
            repo_id=repo_id,
            local_dir=str(local_dir),
        )

    @staticmethod
    def _cleanup_path(path: Path) -> None:
        """Delete a file or directory if it exists."""
        if not path.exists():
            return
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            return
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    job = globals()
    target_name = job["worker_target"]
    target = job[target_name.split(".")[0]]
    for attribute in target_name.split(".")[1:]:
        target = getattr(target, attribute)
    target(job["worker_payload"], job["worker_messages"])
