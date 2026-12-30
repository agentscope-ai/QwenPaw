# -*- coding: utf-8 -*-
"""MLX model catalog and download manager."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Optional

from qwenpaw.plugins import SDKError

from . import hardware as system_info
from .download_manager import (
    DownloadProgressTracker,
    DownloadProgressUpdate,
    DownloadTaskResult,
    DownloadTaskStatus,
    ProcessDownloadController,
    ProcessDownloadTask,
    ProcessDownloadTaskSpec,
)
from .model_types import DownloadSource, LocalModelInfo
from .workers import ModelDownloads

logger = logging.getLogger(__name__)


class ModelManager(ModelDownloads):
    """Download and list MLX model repositories with progress tracking."""

    def __init__(self, *, data_dir: Path) -> None:
        self._model_dir = data_dir / "models"
        self._download_tmp_dir = data_dir / "tmp"
        self._progress = DownloadProgressTracker()
        self._download_controller = ProcessDownloadController(
            progress=self._progress,
        )

    def get_recommended_models(self) -> list[LocalModelInfo]:
        """Recommend 4-bit MLX models that fit unified memory."""
        memory_gb = self._detect_available_memory_gb()
        if memory_gb < 4:
            return []

        models = [
            LocalModelInfo(
                id="mlx-community/Qwen3-0.6B-4bit",
                name="Qwen3-0.6B-4bit",
                size_bytes=351386061,
                source=DownloadSource.HUGGINGFACE,
            ),
        ]
        if memory_gb > 8:
            models.append(
                LocalModelInfo(
                    id="mlx-community/Qwen3-4B-Instruct-2507-4bit",
                    name="Qwen3-4B-Instruct-2507-4bit",
                    size_bytes=2278972236,
                    source=DownloadSource.HUGGINGFACE,
                ),
            )
        if memory_gb > 16:
            models.append(
                LocalModelInfo(
                    id="mlx-community/Qwen3-8B-4bit",
                    name="Qwen3-8B-4bit",
                    size_bytes=4623784971,
                    source=DownloadSource.HUGGINGFACE,
                ),
            )
        if memory_gb > 32:
            models.append(
                LocalModelInfo(
                    id="mlx-community/Qwen3-30B-A3B-Instruct-2507-4bit",
                    name="Qwen3-30B-A3B-Instruct-2507-4bit",
                    size_bytes=17197087380,
                    source=DownloadSource.HUGGINGFACE,
                ),
            )
        for model in models:
            model.downloaded = self.is_downloaded(model.id)
            if model.downloaded:
                model.local_path = str(self.get_model_dir(model.id).resolve())
        return models

    def get_model_dir(self, model_id: str) -> Path:
        """Return the expected local directory for a model id or path."""
        path = Path(model_id).expanduser()
        if path.is_absolute():
            return path
        return self._model_dir.joinpath(*model_id.split("/"))

    def is_downloaded(self, model_id: str) -> bool:
        """Check whether a model directory contains MLX weights."""
        local_path = self.get_model_dir(model_id)
        return (local_path / "config.json").is_file() and any(
            local_path.glob("*.safetensors"),
        )

    def list_downloaded_models(self) -> list[LocalModelInfo]:
        """Return downloaded MLX model repositories."""
        if not self._model_dir.exists():
            return []
        models: list[LocalModelInfo] = []
        for repo_id, entry in self._downloaded_repositories().items():
            models.append(
                LocalModelInfo(
                    id=repo_id,
                    name=repo_id.rsplit("/", maxsplit=1)[-1],
                    source=DownloadSource.HUGGINGFACE,
                    size_bytes=self._calculate_downloaded_size(entry),
                    downloaded=True,
                    local_path=str(entry.resolve()),
                ),
            )
        return models

    def remove_downloaded_model(
        self,
        model_id: str,
        running_model_id: str | None = None,
    ) -> None:
        """Delete a downloaded MLX model by repo id, path or directory name."""
        repositories = self._downloaded_repositories()
        model_dirs = repositories.values()
        model_dir = repositories.get(model_id)
        if model_dir is None:
            candidate = self.get_model_dir(model_id)
            if candidate.exists():
                model_dir = next(
                    (
                        path
                        for path in model_dirs
                        if path.resolve() == candidate.resolve()
                    ),
                    None,
                )
        if model_dir is None:
            raise ValueError(f"Downloaded MLX model not found: {model_id}")

        root = self._model_dir.resolve()
        model_path = root / model_dir.relative_to(self._model_dir)
        if model_path.resolve() != model_path:
            raise ValueError(f"Downloaded MLX model not found: {model_id}")
        if any(
            path != model_dir and path.is_relative_to(model_dir)
            for path in model_dirs
        ):
            raise SDKError(
                "Cannot delete a directory that contains another model",
            )
        if running_model_id is not None:
            running_path = self.get_model_dir(running_model_id).resolve()
            if model_path.is_relative_to(running_path) or any(
                path.exists() and path.samefile(model_path)
                for path in (running_path, *running_path.parents)
            ):
                raise SDKError("Cannot delete a model while it is running")

        shutil.rmtree(model_path)
        self._cleanup_empty_parent_dirs(model_path.parent, root)

    def start_download(
        self,
        model_id: str,
        source: DownloadSource | None = None,
    ) -> None:
        """Start downloading an MLX model repository from Hugging Face."""
        if self._is_download_active():
            raise RuntimeError("A model download is already in progress.")
        if source not in (
            None,
            DownloadSource.AUTO,
            DownloadSource.HUGGINGFACE,
        ):
            raise ValueError(
                "MLX models can only be downloaded from Hugging Face.",
            )
        repo_id = model_id.strip().strip("/")
        if not repo_id or "/" not in repo_id:
            raise ValueError(
                "Enter a Hugging Face repository ID in owner/model form.",
            )
        final_dir = self.get_model_dir(repo_id).expanduser().resolve()
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        self._download_tmp_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = self._estimate_download_size(repo_id)
        has_files, error_msg = self._check_model_files_exist(repo_id)
        if not has_files:
            raise ValueError(error_msg)

        task_id = uuid.uuid4().hex
        staging_dir = (self._download_tmp_dir / task_id).resolve()
        payload = {
            "repo_id": repo_id,
            "staging_dir": str(staging_dir),
        }
        spec = ProcessDownloadTaskSpec(
            process_name=f"qwenpaw-mlx-download-{task_id}",
            destination=final_dir,
            task=ProcessDownloadTask(
                target=type(self)._download_worker,
                payload=payload,
                progress_probe=lambda: DownloadProgressUpdate(
                    downloaded_bytes=self._calculate_downloaded_size(
                        staging_dir,
                    ),
                    total_bytes=total_bytes,
                    model_name=repo_id,
                    source=DownloadSource.HUGGINGFACE.value,
                ),
                finalize_result=lambda result: self._finalize_download_result(
                    result,
                    staging_dir=staging_dir,
                    final_dir=final_dir,
                ),
                cleanup=lambda: self._cleanup_path(staging_dir),
            ),
            model_name=repo_id,
            source=DownloadSource.HUGGINGFACE.value,
            total_bytes=total_bytes,
        )
        self._download_controller.start(spec)

    def download_model(
        self,
        model_id: str,
        source: DownloadSource | None = None,
    ) -> None:
        """Left-prefix alias used by the local provider wrapper."""
        self.start_download(model_id, source=source)

    def get_download_progress(self) -> dict[str, Any]:
        """Return the current model download progress."""
        return self._download_controller.snapshot()

    def cancel_download(self) -> None:
        """Cancel the current model download task."""
        self._download_controller.cancel()

    def _is_download_active(self) -> bool:
        return self._download_controller.is_active()

    def _finalize_download_result(
        self,
        result: DownloadTaskResult,
        *,
        staging_dir: Path,
        final_dir: Path,
    ) -> tuple[DownloadTaskResult, int | None]:
        if result.status != DownloadTaskStatus.COMPLETED:
            return result, None
        local_path = self._promote_staging_directory(
            staging_dir=staging_dir,
            final_dir=final_dir,
            local_path=Path(result.local_path or staging_dir),
        )
        downloaded_bytes = self._calculate_downloaded_size(final_dir)
        return (
            DownloadTaskResult(
                status=result.status,
                local_path=str(local_path),
            ),
            downloaded_bytes,
        )

    def _estimate_download_size(self, repo_id: str) -> Optional[int]:
        """Estimate total download bytes from Hugging Face metadata."""
        try:
            from huggingface_hub import HfApi
        except ImportError:
            return None
        try:
            info = HfApi().repo_info(
                repo_id=repo_id,
                repo_type="model",
                files_metadata=True,
            )
        except (OSError, RuntimeError, TypeError, ValueError):
            return None

        siblings = getattr(info, "siblings", None) or []
        total = 0
        found = False
        for sibling in siblings:
            name = getattr(sibling, "rfilename", None)
            size = getattr(sibling, "size", None)
            if not isinstance(name, str) or not isinstance(size, int):
                continue
            if name.startswith(".") or name.startswith("original/"):
                continue
            if name.endswith((".gguf", ".pth", ".bin", ".msgpack")):
                continue
            total += size
            found = True
        return total if found else None

    def _check_model_files_exist(
        self,
        repo_id: str,
    ) -> tuple[bool, str]:
        """Return whether a Hugging Face repository contains MLX weights."""
        try:
            from huggingface_hub import HfApi
            from huggingface_hub.errors import RepositoryNotFoundError
        except ImportError:
            return False, "`huggingface_hub` is not installed"
        try:
            files = HfApi().list_repo_files(repo_id=repo_id)
            has_model = "config.json" in files and any(
                name.endswith(".safetensors") for name in files
            )
            if has_model:
                return True, ""
            return (
                False,
                f"{repo_id} is not an MLX model repository: it must contain "
                "config.json and safetensors weights.",
            )
        except RepositoryNotFoundError:
            return False, f"Repository {repo_id} not found"
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return False, f"Error when checking repository: {exc}"

    def _detect_available_memory_gb(self) -> float:
        """Return unified memory as available memory on Apple Silicon."""
        return system_info.get_memory_size_gb()

    @staticmethod
    def _calculate_downloaded_size(path: Path) -> int:
        if not path.exists():
            return 0
        if path.is_file():
            return path.stat().st_size
        return sum(
            entry.stat().st_size
            for entry in path.rglob("*")
            if entry.is_file()
        )

    @staticmethod
    def _promote_staging_directory(
        staging_dir: Path,
        final_dir: Path,
        local_path: Path,
    ) -> Path:
        """Move a finished staged download into the final directory."""
        try:
            relative = local_path.resolve().relative_to(staging_dir.resolve())
        except ValueError:
            relative = Path(".")
        published_path = final_dir / relative
        if final_dir.exists():
            shutil.rmtree(final_dir)
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staging_dir), str(final_dir))
        return published_path

    def _downloaded_repositories(self) -> dict[str, Path]:
        """Map repository IDs to their MLX model directories."""
        roots: list[Path] = []
        if self._model_dir.exists():
            candidates = sorted(
                (
                    entry
                    for entry in self._model_dir.rglob("*")
                    if entry.is_dir()
                    and not self._is_temporary_download_dir(entry)
                    and self.is_downloaded(str(entry))
                ),
                key=lambda item: len(item.parts),
            )
            for candidate in candidates:
                if any(candidate.is_relative_to(parent) for parent in roots):
                    continue
                roots.append(candidate)
        return {self._infer_repo_id_from_path(root): root for root in roots}

    def _is_temporary_download_dir(self, path: Path) -> bool:
        return any(
            part.startswith(".") or part.endswith(".downloading")
            for part in path.relative_to(self._model_dir).parts
        )

    def _infer_repo_id_from_path(self, model_dir: Path) -> str:
        relative_path = model_dir.relative_to(self._model_dir)
        return "/".join(relative_path.parts)

    @staticmethod
    def _cleanup_empty_parent_dirs(path: Path, root: Path) -> None:
        while path != root and path.exists():
            if any(path.iterdir()):
                return
            path.rmdir()
            path = path.parent
