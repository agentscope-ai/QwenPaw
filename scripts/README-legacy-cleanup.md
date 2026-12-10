# Legacy migration recovery and offline maintenance

New legacy migrations keep display/search history and only the final runtime
anchor. Earlier imported turns cannot be forked; normal turns created after
migration retain their fork states. No database schema change is required.

## Online recovery

Accessing an incomplete migrated conversation joins its shared migration task.
If no migration is running, the task validates the legacy sources, drains old
catalog leases, deletes the failed transcript and its sidecars, atomically publishes an
initialized replacement, and runs the normal migration again. The catalog
mapping remains registered during recovery. The storage ID, chat ID,
session/user/channel identity and channel binding remain unchanged.

There is no startup database scan and no backup. Original legacy JSON, history
and binding sources remain untouched. Missing/corrupt sources, conflicting
identities, real post-import revisions or unrecoverable provider bindings cause
an error before deletion. An active migration is awaited, not deleted. A failed
attempt is reported once; the next access can retry after the cause is fixed.

## Unified offline cleanup, migration and recovery

The cleanup script accepts either a conversation DB path or a workspace with
an explicit conversation selection. Workspace mode chooses migration, recovery
or cleanup from each conversation's recorded state.

Run with the updated QwenPaw Python environment from the repository root. Pass
an actual agent workspace, not a parent containing several agents. Targets
come from `chats.json` and the catalog, including catalog-only ACP sessions. Stop every service using this workspace before applying changes.

```bash
# Read-only preview of one conversation.
python scripts/cleanup_legacy_sessions.py \
  --workspace "/absolute/path/to/workspace" --chat-id "chat-id"

# Apply to one conversation; no backup is created.
python scripts/cleanup_legacy_sessions.py \
  --workspace "/absolute/path/to/workspace" --chat-id "chat-id" \
  --apply --offline

# Select a catalog-only conversation, such as an ACP session.
python scripts/cleanup_legacy_sessions.py \
  --workspace "/absolute/path/to/workspace" --storage-id "storage-id" \
  --apply --offline

# Explicitly inspect and process all recorded conversations serially.
python scripts/cleanup_legacy_sessions.py \
  --workspace "/absolute/path/to/workspace" --all --apply --offline
```

The module entry point is `python -m qwenpaw.app.chats.legacy_maintenance`.
`--offline` acknowledges downtime; it does not stop services. The maintenance
lock excludes another maintenance script, not the app itself. Concurrent service
processes writing the same workspace are not supported by this operation.

Actions:

- Unmigrated conversation: migrate using the online implementation.
- Incomplete migration: delete disposable import storage and migrate again.
- Completed migration: reclaim obsolete approximate revisions and compact.
- Native conversation without a legacy source: skip.
- Invalid or unavailable source/identity: report the error and continue the batch.

Codex-bound migrations requiring native turn-history recovery need the online
backend runtime. The standalone script reports this before deleting anything;
open that conversation in the app to migrate it. Already completed Codex
migrations can still be reclaimed offline. Qoder source recovery uses the same
existing migration logic as online access.

The stored channel is preserved exactly: ACP uses `""`, not `console` or
`acp`. Conflicting ChatSpec/catalog identities are reported, not merged.

Preview and execution both check surviving provider bindings against the
failed import before reporting it recoverable. Execution rechecks under the
reset owner before deletion. Preview releases each JSON snapshot after its
conversation is checked instead of retaining the online migration cache.
Preview does not initialize writable catalog services. Orphan legacy files with
no registered chat identity are not guessed or automatically registered.
Results include action, elapsed time, DB+WAL sizes and success/error per chat.
A batch with any error exits nonzero. No message bodies are included in reports.

## Cleanup of an individual completed database

The same script also retains the positional DB-path mode for completed
migrations, without a backup parameter:

```bash
python scripts/cleanup_legacy_sessions.py "/absolute/path/to/chat.db"
python scripts/cleanup_legacy_sessions.py "/absolute/path/to/chat.db" \
  --apply --offline
```

Target the conversation database, not `transcript_catalog.db` or the shared
legacy `history.db`. The module is `qwenpaw.app.chats.legacy_cleanup`.

Cleanup checks integrity, foreign keys, migration completion, final anchor and
running turns. It retires only obsolete `migration_approximate` revisions before
the final anchor, preserves current state and normal revisions, and conservatively
collects unreferenced content. Retained-state digests are checked before commit.
The existing retirement events prevent projection rebuilds from restoring old
fork boundaries. VACUUM and checkpoint reclaim physical space afterward.

## Failure and retry

- Failure before cleanup commit rolls back the transaction.
- Compaction failure reports `cleanup committed; compaction incomplete`.
  Keep services stopped and rerun; already retired states are skipped, while
  compaction is retried. Allow space for SQLite VACUUM temporary files and WAL.
- Interrupted incomplete-migration removal can leave a catalog mapping without
  its main DB. Recovery validates the source and finishes removal, including
  sidecars, before initializing a replacement in `<storage>.db.migrating`.
  The replacement is closed (checkpointing its WAL) before an atomic rename
  publishes it. Initialization/publication failure leaves the formal DB absent
  or fully initialized; the next retry removes abandoned staging files.
- Deletion waits for an active reset. The deletion API records its existing
  durable deletion owner before draining migration tasks, preventing new imports
  from starting while files are staged. Mapping rollback preserves the session.
- Interrupted reimport leaves another incomplete migration; the next access or
  maintenance execution starts again from the surviving source.
- Once completion is recorded, accesses use the new state without reimporting.

No backup or rollback copy is produced. Keep using an application version that
understands migration retirement events after cleanup.
