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
  "sdk": {"version": "1.2", "capabilities": ["extensions"]},
  "extensions": [
    {"point": "qwenpaw.session_storage", "id": "database"}
  ]
}
```

Register your implementation from the plugin's own `storage.py` module:

```python
from qwenpaw.plugins.session_storage import SESSION_STORAGE, SessionStorageSpec
from .storage import open_storage


class Plugin:
    def register(self, ctx):
        ctx.register_extension(
            SESSION_STORAGE,
            SessionStorageSpec("database", open_storage),
        )


plugin = Plugin()
```

`SessionStorageSpec.api_version` defaults to 1. The version-1 operation set is
being reviewed in this PR and is not frozen until release. Once released,
incompatible changes require a new contract version, rather than adding
required methods to version 1. Unsupported versions fail before the factory
runs. Contract and result types can be imported from
`qwenpaw.plugins.session_storage`; provider authors need not import chat
implementation modules. `TranscriptMessage` is the persisted message model
used by this contract, distinct from the lightweight SDK messaging values.
The [JSON author fixture](../../../../tests/unit/plugins/fixtures/json_session_storage.py)
uses only public SDK imports and stores live state independently of SQLite.
Its integration test covers host registration, two committed turns, reopening,
reading, portable export and restoration into SQLite. It deliberately rejects
features outside that test (including Recall, fork and checkpoint import), so
it is not a production provider or full contract-conformance certification.

For portable encoding/decoding, `open_sqlite_snapshot(directory)` provides a
context-managed host adapter exposing the storage operations against an isolated
staging directory. Providers can populate it from their durable records without
copying SQLite schemas or importing `TranscriptCatalog`. Close the adapter before
publishing its files; never use it on a live workspace. The provider still owns
the consistency of its source snapshot and must preserve all supported facts.
`read_turn_context`, `replace_runtime_state` and `finish_turn` remain internal
SQLite helpers; they are not mandatory provider operations.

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
Startup rejects missing or asynchronous methods and inherited protocol stubs,
and reports the names requiring an implementation. This structural check does
not verify a provider's persistence or transaction semantics.

Calls are synchronous and may arrive from different worker threads. The host
tracks admitted provider calls and recording leases. Shutdown rejects new calls,
waits for admitted operations to finish, then closes storage and releases plugin
ownership. A failed close retains ownership and can be retried. The host
offloads I/O and waits for admitted writes before propagating cancellation.
The provider owns thread safety, connection management and transactions:

- For plugin-backed workspaces, before publishing a new chat the host calls
  `register_session` with its
  proposed storage ID. Atomically persist that binding or return the existing
  binding for the same identity. Reject IDs owned by another identity. Retries
  after a host index write failure must return the same durable ID. Recording
  and export use this binding; do not read `chats.json` to discover it.
  Built-in SQLite retains its existing lazy creation and legacy migration path.
- Scope identities to the workspace plus `(session_id, user_id, channel)`.
  Import `session_storage_identity` from `qwenpaw.plugins.session_storage`
  and use it for storage keys on reads and writes. It returns
  `(session_id, user_id or session_id, channel)`, so empty and self user IDs
  identify the same conversation; different users and channels stay distinct.
  Preserve immutable storage IDs and chat bindings. A storage ID need not be
  a filesystem path.
- Keep retries idempotent; reject conflicting idempotency keys. Commit final
  messages, runtime, usage and terminal status atomically before returning.
- Honor stable pagination watermarks, independent forks, and durable recovery
  of interrupted turns, deletion operations and native forks.
- Honor both recovery flags. Secondary readers must not recover another
  writer's live turns or in-progress deletions.
- Raise `SessionStorageError` for backend I/O failures; never include database
  credentials in error text. Async methods returning coroutines are unsupported.

The host runs the recording lease factory and entry together in a worker;
exit may use a different worker. Leases must not hold thread-affine locks or
transactions across the recording interval. Admitted writes are drained even
through repeated cancellation, before lease release or final settlement.

`PendingDeletion`, `DeletionTarget` and `PendingFork` describe the durable
recovery records consumed by the host. Deletion progresses from `prepared` to
`cleanup_pending` after host chat mappings are removed; cleanup is bound to the
captured storage ID, never a replacement session. Native forks progress from
`local_ready` through `provider_calling` to `provider_bound`; the middle phase
is ambiguous and must not blindly replay an external call. The protocol types
document the recovery and removal conditions.

The workspace owns one instance, reuses it on reload, and closes it after its
users drain. Host-owned handles expose an explicit, read-only `selection`;
providers are not responsible for supplying it. Checkpoint and statistics
fallbacks borrow a live plugin instance and never construct another one.
Offline SQLite fallbacks disable startup and orphaned-turn recovery.
Factories must clean up on failure. A failed `close()` retains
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
  `transcript_catalog.db` and `transcripts/*.db` into an empty staging directory.
  The host supplies `chats.json` and validates its bindings; a provider may
  include an identical index but does not need to read it from the workspace.
  Preserve the host schema, identities and chat bindings;
  fail rather than export incomplete deletion cleanup or a mixed snapshot.

Workspace backup calls the selected provider, validates its portable export,
and excludes stale local transcript files. Plugin-backed workspaces must be
running to create a backup. All selected providers are checked before any
workspace is archived; a stopped provider fails the complete backup with its
agent ID, instead of silently producing a partial backup.
Original workspace files and provider session snapshots share one archive
pass. External relative history paths resolve against the original workspace,
not the export staging directory. Portable session filenames must be unique
on case-insensitive filesystems as well; export and restore reject collisions.
Restore validates catalog/session identities before replacing a workspace.
**Restoring an archive selects built-in SQLite**;
the archive is self-contained and does not overwrite the original external
database. Moving restored data back to an external backend is a provider-side
migration, not an automatic operation.

Backup metadata records which agents were exported from plugins, so the
restore dialog can warn before selecting SQLite for those agents.

The built-in implementation remains the reference for these semantics.
`tests/unit/plugins/test_session_storage.py` exercises a separately loaded
provider with storage outside the workspace, including portable restoration
and refusal to unload before a successful close. Existing conversation tests
continue to cover the SQLite behavior. This fixture proves host routing and
ownership, not that an independent PostgreSQL or other database implementation
satisfies every transaction and recovery requirement. Such providers need their
own backend-specific conformance and integration tests; there is no complete
backend certification helper in this change.
