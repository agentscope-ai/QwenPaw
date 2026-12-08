# Session storage plugins

Conversation storage keeps append-only facts (`event_log` and immutable
`content_objects`) separate from mutable, rebuildable projections. A terminal
turn commits its messages, runtime state, usage and status in one transaction.
Context compaction does not replace durable display history. Append-only is a
storage model, not a database engine: another backend must preserve these
semantics, but can implement its own connections, SQL and transactions.

## Select a provider

SQLite remains the default, using the existing catalog and per-session files.
Install and enable a storage plugin through the normal plugin mechanism, then
set `session_storage` in the agent's `agent.json` while QwenPaw is stopped:

```json
{
  "session_storage": {
    "backend": "my-storage/database",
    "options": {}
  }
}
```

The backend name is `<plugin-id>/<extension-id>`. Options are validated against
the provider's JSON Schema. Omitting `session_storage` selects `sqlite`; its
options must be empty. A missing provider or invalid configuration fails
explicitly, without falling back to a different, empty database.

Changing selection does **not** migrate existing conversations. Prepare the
target database and its chat bindings before switching. Restart after changing
the backend or options; hot reload cannot replace a live storage instance.
This feature replaces session persistence, not memory, configuration, scheduler
or other application databases. No PostgreSQL driver is bundled by this change.

## Register a provider

Use the existing SDK `extensions` capability. For example, `plugin.json`:

```json
{
  "id": "my-storage",
  "version": "1.0.0",
  "entry": {"backend": "main.py"},
  "sdk": {"version": "1.0", "capabilities": ["extensions"]},
  "extensions": [
    {"point": "qwenpaw.session_storage", "id": "database"}
  ]
}
```

This minimal, runnable `main.py` selects the built-in implementation through
the plugin boundary. Replace `open_storage` with your backend factory:

```python
from qwenpaw.plugins.session_storage import SESSION_STORAGE, SessionStorageSpec


def open_storage(context):
    from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog

    return TranscriptCatalog(
        context.workspace_dir,
        recover_orphaned_turns=context.recover_orphaned_turns,
        recover_on_open=context.recover_on_open,
    )


class Plugin:
    def register(self, ctx):
        ctx.register_extension(
            SESSION_STORAGE,
            SessionStorageSpec("database", open_storage),
        )


plugin = Plugin()
```

`SessionStorageSpec.config_schema` declares accepted options (by default an
empty object). The factory receives `SessionStorageContext`: workspace path,
an isolated options dictionary, and the two recovery flags. Providers can
declare dependency requirements on their extension using the normal SDK
`requires` mechanism. Selected dependencies are admitted before construction.
Registration runs before workspace startup; a factory must not depend on
plugin startup hooks or start connections during registration.

## Contract and ownership

[`SessionStorage`](storage_contracts.py) is the workspace contract. It includes
history, turn recording, runtime state, steering, fork/clone, durable deletion
and fork recovery, migration markers, checkpoints and final close. The smaller
`TranscriptReader` and `TranscriptWriter` protocols describe the history and
recorder consumers. Shared result types live in `transcript_models.py`.
Implementations need not inherit from a host class.

Calls are synchronous and may arrive from different worker threads. The host
offloads I/O and waits for admitted writes before propagating cancellation.
The provider owns thread safety, connection management and transactions:

- Scope identities to the workspace plus `(session_id, user_id, channel)`.
  Follow `session_storage_identity` normalization and preserve immutable storage
  IDs and chat bindings. A storage ID need not be a filesystem path.
- Keep retries idempotent; reject conflicting idempotency keys. Commit final
  messages, runtime, usage and terminal status atomically before returning.
- Honor stable pagination watermarks, independent forks, and durable recovery
  of interrupted turns, deletion operations and native forks.
- Honor both recovery flags. Secondary readers must not recover another
  writer's live turns or in-progress deletions.
- Raise `SessionStorageError` for backend I/O failures; never include database
  credentials in error text. Async methods returning coroutines are unsupported.

The workspace owns one instance, reuses it on reload, and closes it after its
users drain. Factories must clean up on failure. A failed `close()` retains
ownership so shutdown can retry. Reloading, disabling, uninstalling or updating
the provider is blocked while storage remains open. Application shutdown may
run plugin hooks before closing workspaces: each returned store must therefore
own its connections independently of plugin hooks and remain usable until
`close()` succeeds. There is no process-global connection pool in the host.

## Recall and portable snapshots

Live persistence can use another database engine, but the current host retains
two SQLite interoperability requirements:

- `recall_path()` returns a current local SQLite session projection for Scroll
  Recall and the sandboxed query tools. These tools can read and update the
  projection, including legacy Recall import. Providers must account for those
  writes; this file is not the authoritative runtime state of a remote backend.
- Checkpoint export/restore uses the existing SQLite session snapshot bytes.
  `export_workspace_snapshot()` writes a consistent canonical
  `transcript_catalog.db`, `transcripts/*.db`, and `chats.json` into an empty
  staging directory. Preserve the host schema, identities and chat bindings;
  fail rather than export incomplete deletion cleanup or a mixed snapshot.

Workspace backup calls the selected provider, validates its portable export,
and excludes stale local transcript files. Plugin-backed workspaces must be
running to create a backup. **Restoring an archive selects built-in SQLite**;
the archive is self-contained and does not overwrite the original external
database. Moving restored data back to an external backend is a provider-side
migration, not an automatic operation.

The built-in implementation remains the reference for these semantics.
`tests/unit/plugins/test_session_storage.py` exercises a separately loaded
provider with storage outside the workspace, including portable restoration
and refusal to unload before a successful close. Existing conversation tests
continue to cover the SQLite behavior.
