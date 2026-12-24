# QwenPaw MCP

## MCP optional runtime

The official plugin ID is `qwenpaw-mcp`; the protocol is `mcp`. This release adds
MCP as an optional plugin and public SDK 1.2 driver support. Agent Mail and ACP
are outside this migration.

- **New or unused installations:** no plugin directory, load record, MCP connection,
  driver manager or MCP polling task is created. The `/mcp` navigation and initial
  page remain available. Opening the page does not install or activate the plugin.
  Choose **Install** there to install the bundled offline resource, then configure
  servers in the same page. An installed disabled plugin offers **Enable**.
- **Existing custom MCP configuration:** startup inventories workspaces and installs
  the bundled resource offline when eligible, preserving source settings, credentials,
  OAuth, policy and whitelist. All-disabled custom configurations remain manageable
  without opening connections. Legacy `mcp.clients` conversion is one-time; existing
  DriverCards and migration watermarks prevent duplicate conversion or resurrection.
  The untouched default disabled AnySearch configuration alone does not opt users in.
- **Explicit disable or uninstall:** startup honors that choice and keeps configuration
  and credentials. Re-enable through the MCP page; after uninstall, explicitly install
  again to reuse retained settings. Disabling a source only closes that source; disabling
  the plugin stops its runtime. Update through normal plugin management. Startup never
  overwrites installed plugin code or downloads plugin dependencies in the background.

Upgrade preserves `command`, `args`, `cwd`, `env`, `url`, `headers`, `timeout`,
display names and per-source enabled state, together with credential references,
OAuth, policy and tool whitelists. A configured `tools: []` remains deny-all.
Sources with the same name in different workspaces keep separate identities.

When enabled MCP configuration needs monitoring, the existing **two-second** file scan
continues, including while all custom sources are temporarily disabled. Editing a source
to enable it takes effect on the next scan; connection/discovery may take longer.
An uninstalled or disabled plugin performs no MCP scan. The monitor and connection
conditions are separate, so disabling every source need not disable manual-edit monitoring.

### Explicit legacy Streamable HTTP

For a known handshake-era server that returns HTTP 404 / JSON-RPC -32601
to `server/discover` (see issue #8424), opt in on that source only.
In its workspace's `drivers/mcp/<name>.yaml` DriverCard, configure:

```yaml
endpoint:
  transport: streamable_http
  url: https://your-legacy-server.example/mcp
  protocol_mode: legacy
```

Keep the source's existing headers, credential references and policy. The
explicit mode uses the existing `initialize` handshake directly; it is not
the deprecated SSE transport and does not change authorization. The default
(`auto` or omitted) still uses modern discovery and its existing error rules.
The MCP management API accepts `protocol_mode: "legacy"` in a create/update
client payload; set it to `"auto"` to restore automatic detection. A partial
API update that changes transport or HTTP origin resets legacy mode unless
explicitly requested again. Only Streamable HTTP accepts legacy mode. The
mode is configured through the DriverCard or API, not a new Console field.
Normal Console edits do not explicitly reselect an existing mode. An advanced
JSON edit can explicitly select it. Invalid handwritten mode values are not
connected; the updated host reports a configuration error and requires an
explicit correction. Changing URL userinfo also resets legacy mode.
The management API and Console behavior require the host update that includes
this option; installing plugin 1.0.2 alone on an earlier compatible host only
enables the manual DriverCard option. Do not edit that card through an earlier
host's management API. This is not a field in the historical `mcp.clients`
configuration.

### Recovery

Tool discovery caches schemas for 10 seconds. If a refresh fails because
of a temporary connection or server error, the same connection can reuse
schemas fetched up to 60 seconds ago. This does not extend their lifetime.
Without a usable cache, a fast transient failure gets one retry within
three seconds of starting the lookup. Authentication failures invalidate
the cache. Tool calls still require current permissions and are never
retried by discovery.

If installation or enabling fails, the original MCP page remains visible with retry.
First check the displayed error and logs. Repair missing local dependencies with the
normal application installer; startup does not run pip/uv. Retry the explicit operation
without deleting DriverCards, credentials or upgrade records. A failed update retains
or rolls back the prior plugin generation; busy resources can require a restart before
retrying. Interrupted upgrades resume through the transaction journal. Invalid metadata
or ambiguous legacy configuration is held for review rather than guessed or discarded.
Back up the affected workspace/configuration before manually repairing damaged files.

Wheel, sdist and desktop resources come from `plugins/protocol/mcp`, including the
prebuilt frontend. They are inert installation resources, separate from plugin discovery.
The Python environment may still contain upstream `mcp` packages for shared consumers;
the guarantee concerns the optional project runtime, not removal of all `mcp.*` imports.

Author SDK: [DriverProtocolSpec](../../../website/public/docs/plugins.en.md).

### Plugin versions and updates

Use Extensions → Plugins to check the installed version, update, disable, or uninstall MCP. The plugin catalog includes bundled and online releases. Updates preserve configuration and enabled intent. Opening MCP Clients does not install or update the plugin. MCP 1.0.2 requires SDK 1.2.0 and QwenPaw 2.3.1 or later with that SDK; publish the compatible host before the plugin.
