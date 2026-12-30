# Codex Harness

The optional `qwenpaw-harness-codex` plugin provides the `codex` backend
independently of Qoder. It requires QwenPaw 2.3.2b1 or later with Python
plugin SDK 1.4.0 or a newer 1.x release for session handoff.

Install this plugin through QwenPaw's plugin manager. The backend checks
the device's `binary` setting, `CODEX_BINARY`, the backend process's `PATH`,
and the standard standalone install directory, in that order. A specific
path takes precedence even when it is invalid. Fix or clear that setting
to resume automatic detection. App and editor extension binaries are excluded.

When no local CLI is found and no path is pinned, the backend uses the
executable from the plugin's pinned `openai-codex==0.144.4` dependency.
Dependency preparation belongs to explicit plugin installation or repair,
never ordinary host startup. To use a newer model, check the selected
executable in Harness settings.

After installation, select Codex for a chat or as the Agent default. Existing Codex model, reasoning,
approval/sandbox settings and native account remain valid. The backend forwards
text, reasoning, tools, image/file attachments, model/effort selection and the
`compact`, `review`, `skills`, `status`, `new` and `clear` commands. Account login
and logout are explicit management operations. Approvals use the current host
call's public approval callback; unknown or completed calls cannot request them.

Each workspace stores its mappings in
`plugin-data/qwenpaw-harness-codex/codex_sessions.json`. On its first actual open,
a missing target is atomically copied from `harnesses/codex_sessions.json` after
validation. The old file remains untouched and an existing new target wins.
Corrupt state raises an error instead of replacing it with an empty map. Legacy
plain session mappings are claimed once into trusted user/channel/session keys;
a different user or channel with the same session ID receives its own thread.
Regenerable projection configuration stays in memory; native Codex account and
thread data are not moved or deleted by plugin disable/uninstall/close.

PawPort requires this plugin to be active before inspecting Codex sources. Its
online operations use the host's admitted archive facade. The existing explicit
source-home local-only behavior and rollout recovery remain available after that
plugin check; this plugin does not introduce an import path without the plugin.

For development, install `requirements-test.txt` in an isolated environment
containing the host SDK, then run `python -m pytest plugins/harness/codex/tests`.
Tests use synthetic app-server messages, temporary state and public SDK contexts;
they do not require a Codex account or launch the real executable. CLI/platform
acceptance is a separate release check.

The native host and `full` extra do not include or enable this backend. The
transitional `qwenpaw[codex]` extra only prepares Python dependencies; it does
not install the plugin. Install the verified plugin ZIP separately. Disable or
uninstall preserves saved Agent settings, materialized history, plugin data and
the vendor's native account. A saved Agent with an unavailable backend remains
manageable and returns an explicit unavailable error when run.

For an upgrade from the old builtin backend, stop the old host and prepare the
verified plugin package and its matching offline dependencies before starting
the new host. Run the shared migration first with `--dry-run`, then `--apply`:

```sh
QWENPAW_WORKING_DIR="$HOME/.qwenpaw" qwenpaw plugin migrate-legacy-harnesses \
  --plugin-dir /path/to/verified-local-packages --dry-run
QWENPAW_WORKING_DIR="$HOME/.qwenpaw" qwenpaw plugin migrate-legacy-harnesses \
  --plugin-dir /path/to/verified-local-packages --apply
```

The installed CLI uses the working directory selected before process startup.
The source distribution also provides `scripts/pack/migrate_legacy_harnesses.py`
with an explicit `--working-dir`. Both entry points use one implementation and
the formal offline installation transaction. Only used backends are planned;
explicit disable wins, repeated apply is idempotent, and missing packages or
dependencies produce installation actions without replacing Agent/data files.
The migration does not download dependencies or activate resources. Existing
automatic desktop updates do not perform this preparation; a skipped preparation
requires explicit plugin installation and is not a seamless upgrade.

## Frontend build

The plugin owns its locale assets and wraps the private shared settings panel and
connection hook in `../_shared/ui`. Each frontend bundles its own copy; the
installed plugin has no runtime dependency on another Harness plugin.
The Console renders this settings component only for its selected active owner.
API calls use public `host.fetch`, preserving Bearer authentication and the
selected Agent header. No private Console imports or copied SDK types are used.

Keep the sibling `../_shared` source directory when building either plugin
independently. Install normal build dependencies, then the actual public SDK npm directory
(exported from the installed host with `python -m qwenpaw.plugins.check .
--frontend /path/to/qwenpaw-plugin-sdk`):

```sh
cd frontend
npm install
npm install --no-save --package-lock=false /path/to/qwenpaw-plugin-sdk
npm run build
```

For checkout validation the public SDK directory is
`src/qwenpaw/plugins/frontend`. Release builders must explicitly prepare that
same exported package before building. `frontend/dist/index.js` is the actual
self-contained manifest entry; source/build files are excluded from the runtime
archive. Build before packing. Registration uses SDK `harnesses.register` and
host cleanup disposes the extension when disabled or removed.

## Core tests

Build the frontend and package both Harness ZIPs from the repository root:

```sh
bash scripts/pack/build_harness_frontends.sh
python scripts/pack/generate_plugin_metadata.py --plugins-root plugins --dist dist/plugins \
  --metadata-out dist/plugins/index.json --only qwenpaw-harness-codex --only qwenpaw-harness-qoder
```

In an environment containing only this plugin's pinned vendor SDK and the host
SDK, run `python -m pytest plugins/harness/codex/tests/test_codex_harness.py -q`.
This includes installing the built ZIP through the host; a missing ZIP fails the
test. Live account and packaged desktop checks remain release acceptance steps.

## Shared IO helper maintenance

Edit only `plugins/harness/_shared/io_helpers.py`, then run from the repository root:

```sh
python scripts/pack/sync_harness_helpers.py --write
python scripts/pack/sync_harness_helpers.py --check
```

The generated local helper remains versioned and ships inside this plugin ZIP,
so Python imports do not depend on the repository's shared directory. Build,
packaging and Harness CI reject unsynchronized copies. For a single-plugin
checkout, synchronization checks only the official plugin directories present;
`--plugin codex` explicitly selects this plugin.
