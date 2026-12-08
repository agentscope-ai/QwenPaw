# -*- coding: utf-8 -*-
"""Construction boundary for workspace-owned conversation storage."""

from pathlib import Path

from .transcript_catalog import TranscriptCatalog


def create_transcript_catalog(
    workspace_dir: str | Path,
    *,
    recover_orphaned_turns: bool = True,
    recover_on_open: bool = True,
) -> TranscriptCatalog:
    """Open the current SQLite catalog; the caller owns its lifetime.

    Workspace startup defers recovery to ServiceManager's start hook. Readers
    such as statistics disable recovery so they cannot settle another owner's
    live turns or roll back its staged deletions. Keep those choices explicit
    until backend selection and lifecycle capabilities are introduced.
    """
    return TranscriptCatalog(
        workspace_dir,
        recover_orphaned_turns=recover_orphaned_turns,
        recover_on_open=recover_on_open,
    )
