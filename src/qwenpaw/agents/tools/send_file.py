# -*- coding: utf-8 -*-
import mimetypes
import os

from agentscope.message import (
    DataBlock,
    TextBlock,
    ToolResultState,
    URLSource,
)
from agentscope.tool import ToolChunk

from ...runtime.tool_registry import tool_descriptor
from ...utils.media_paths import windows_io_path
from ...utils.outbound_media import stage_outbound_file
from .file_io import _path_to_file_url, _resolve_file_path


def _error_chunk(message: str) -> ToolChunk:
    """Build a terminal error ``ToolChunk`` visible to the model/caller."""
    return ToolChunk(
        is_last=True,
        state=ToolResultState.ERROR,
        content=[TextBlock(text=message)],
    )


@tool_descriptor(
    requires_sandbox=("file_read",),
    async_execution=True,
    tool_type="file",
    target_param="file_path",
    policy_name="SendFileToUser",
    default_policy="allow",
    policy_reason="File send to user (global)",
    ui_description="Send files to user",
    ui_icon="📤",
)
async def send_file_to_user(
    file_path: str,
) -> ToolChunk:
    """Prepare a local file attachment for delivery to the user.

    Args:
        file_path (`str`):
            Exact literal path to the file to send.

    Returns:
        `ToolChunk`:
            The tool response containing the staged attachment or an error.
    """
    try:
        resolved_path = _resolve_file_path(file_path)
        check_path = windows_io_path(resolved_path)
        exists = os.path.exists(check_path)
        is_file = os.path.isfile(check_path) if exists else False
    except ValueError as exc:
        return _error_chunk(f"Error: {exc}")

    if not exists:
        return _error_chunk(
            f"Error: The file {resolved_path} does not exist.",
        )

    if not is_file:
        return _error_chunk(
            f"Error: The path {resolved_path} is not a file.",
        )

    mime_type = (
        mimetypes.guess_type(resolved_path)[0] or f"application/octet-stream"
    )
    try:
        snapshot = await stage_outbound_file(check_path)
        file_url = _path_to_file_url(str(snapshot))

        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[
                DataBlock(
                    source=URLSource(
                        url=file_url,
                        media_type=mime_type,
                    ),
                    name=os.path.basename(resolved_path),
                ),
                TextBlock(text=f"File prepared for delivery."),
            ],
        )

    except Exception as exc:
        return _error_chunk(f"Error: Send file failed due to \n{exc}")
