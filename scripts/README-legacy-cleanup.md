# Offline cleanup of legacy migration states

New migrations retain only the final turn's actual runtime state. Earlier turns
remain available for viewing and search, but cannot be forked. New turns created
after migration are unaffected. This script reclaims obsolete states in a
single-conversation database whose legacy migration has already completed.
It does not change the schema or delete legacy JSON files, the global
`history.db`, or other backups.

## Usage

Run from the repository root using a QwenPaw Python environment with the current
code installed. Target an individual conversation database, not `catalog.db` or
the global `history.db`. Quote paths containing spaces. Process one database at
a time.

```bash
# Preview only by default; no data is deleted.
python scripts/cleanup_legacy_sessions.py "/absolute/path/to/chat.db"

# Stop QwenPaw and all other processes accessing this database first.
# --offline confirms that you have stopped them; it does not stop services.
python scripts/cleanup_legacy_sessions.py "/absolute/path/to/chat.db" \
  --apply --offline --backup "/absolute/path/to/chat.before-cleanup.db"
```

You can also use `python -m qwenpaw.app.chats.legacy_cleanup` with the same
arguments. The backup directory must exist, and the backup file must not exist.
The script never overwrites an existing file.

Allow enough disk space for a full backup, SQLite VACUUM temporary files, and the
WAL. Space requirements depend on the database size and filesystem; do not budget
only for the expected size after cleanup.

## Cleanup scope and validation

- Reject unsupported databases, incomplete migrations, missing final migration
  anchors, running turns, and failed integrity or foreign key checks.
- Recheck after acquiring the SQLite writer lock. Create and validate a backup
  using the SQLite backup API, including committed WAL data. Do not simply copy
  the main database file, which could omit WAL contents.
- Retire only `migration_approximate` revisions that precede the final migration
  anchor and are not the current state. Preserve the final migration anchor and
  normal revisions created after migration.
- Preserve revision metadata, parent chains, and original events. Append
  retirement events to the existing `event_log`, and remove the corresponding
  turn bindings and state components. Projection rebuilding recognizes these
  events and does not restore the retired bindings.
- Collect candidate objects and context nodes only from retired components.
  Preserve objects and ancestor chains still referenced by other components,
  events, context descriptors, or nodes outside the candidate set.
- Before committing, reread all retained runtime states and compare their
  digests, verify current runtime consistency, and run integrity and foreign key
  checks. Commit logical deletion and retirement events in the same transaction.
- After committing, run VACUUM, an integrity check, and a WAL checkpoint. Report
  the main database size in bytes before and after cleanup. If WAL data remains,
  the previewed main-file size does not represent the conversation's total disk
  usage. The byte difference is not an exact estimate of logical data reclaimed.
  Backup files continue to occupy disk space.

After cleanup, keep using a version of the application that includes this change.
An unchanged schema does not mean older application versions understand
retirement events.

## Failure handling and recovery

1. **Backup failure or failure before commit:** The cleanup transaction rolls
   back, and the original state remains available. A failure may leave an empty
   or incomplete backup file; its existence alone does not prove that the backup
   succeeded. Fix the cause and retry with a new backup path.
2. **VACUUM/checkpoint failure or interruption after commit:** Logical cleanup
   may already have succeeded. SQLite transaction guarantees still protect the
   database, but the file may not have shrunk. Keep the application offline,
   preview the database, and rerun with a new backup path. Already retired
   revisions are skipped, but compaction still runs.
3. **Restoring the state before cleanup:** Keep services stopped. First preserve
   the current database and its `-wal`/`-shm` files for investigation. Validate
   the backup with `PRAGMA integrity_check` and `PRAGMA foreign_key_check`, then
   restore the verified backup to the original path. Do not pair the restored
   database with an old WAL. The operator must explicitly perform this recovery;
   the script never automatically restores an older backup.
4. **Services have resumed and new data has been written:** Do not overwrite the
   database with the old backup, as that would discard data created after
   cleanup. Stop services and preserve the current state before deciding how to
   recover.

Delete backups manually once they are no longer needed. The script returns a
nonzero exit code on failure. Do not run failure retries as an online maintenance
job.
