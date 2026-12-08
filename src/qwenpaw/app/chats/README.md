# Conversation storage boundaries

Conversation storage keeps append-only facts (`event_log` and immutable
`content_objects`) separate from mutable, rebuildable projections. A terminal
turn commits its messages, runtime state, usage and status in one transaction.
Context compaction does not replace the durable display history.

## Consumer contracts

`storage_contracts.py` describes the operations used by two consumers:

- `TranscriptReader` supplies typed history pages and user-message navigation
  to `TranscriptHistoryStore`. The adapter owns the public cursor encoding.
- `TranscriptWriter` supplies recording and steering operations to
  `TranscriptRecorder`. Calls carry the full logical identity: session, user
  and channel. Consumers do not branch on the implementation's class.

These synchronous protocols match the existing worker-thread I/O boundary.
Implementations own transaction atomicity, idempotency and thread safety.
The recorder waits for admitted writes to settle before propagating
cancellation. Changing to an asynchronous driver will require an explicit
change at that boundary; returning a coroutine from a synchronous method is
not supported.

Shared records and `TurnStatus` live in `transcript_models.py`. The consumer
contracts do not import a SQLite implementation. `TranscriptStore` and
`TranscriptCatalog` satisfy the contracts structurally, without inheriting
from a new base class.

## Construction and ownership

Host code opens workspace catalogs through
`storage_factory.create_transcript_catalog()`. The factory currently constructs
the existing SQLite catalog with its existing layout and schema. It neither
caches instances nor owns their shutdown.

| Caller | Recovery | Owner |
| --- | --- | --- |
| Workspace | Deferred until the service start hook | `ServiceManager`; reused on reload and closed at final shutdown |
| Statistics fallback | Startup and orphaned-turn recovery disabled | Statistics call |
| Checkpoint fallback | Existing startup recovery | Checkpoint operation |
| Plugin test host | Existing startup recovery | Test host |

Keep both recovery options explicit. Opening a secondary catalog must not
recover a live writer's turns or undo an in-progress staged deletion. Tests
of the SQLite implementation may still construct it directly.

## Follow-up plugin work

This is an internal refactoring boundary, not a selectable storage plugin API.
Runtime snapshots, legacy Recall import, catalog deletion recovery, forks,
checkpoint blobs and workspace backup still have SQLite-specific dependencies.
The factory intentionally continues to return `TranscriptCatalog` rather than
claiming those operations are backend-independent.

The next change should define the lifecycle and snapshot operations required
by those consumers, then connect backend registration and selection to the
existing plugin extension and dependency-admission mechanisms. Workspace
startup must resolve its selected provider before opening storage; shutdown
must drain users before releasing the provider. Missing providers must fail
explicitly rather than selecting an empty fallback store.

A PostgreSQL implementation can then validate the complete boundary against
the same conversation semantics. Backend switching, cross-backend migration,
hot unloading and replacement of unrelated databases are separate changes.
