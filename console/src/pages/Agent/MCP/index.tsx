import {
  reserveCatalog,
  releaseCatalog,
  useCatalogBusy,
} from "../../Settings/PluginManager/pluginOperations";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import record from "@/components/interaction/RecordDetail.module.less";
import { useIsMobile } from "@/hooks/useIsMobile";
import { CollectionToolbar, CollectionViewToggle } from "../CollectionToolbar";
import { type CollectionView } from "@/components/interaction/ViewToggle";

import { isOAuthExpired } from "./oauthStatus";
import { transportLabel } from "./transportLabel";
import { PluginNotice } from "@/components/PluginNotice";
import { Cascade } from "@/components/interaction/Cascade";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { useState, useCallback, useLayoutEffect, useRef, useId } from "react";
import { Button, Input, Select } from "@agentscope-ai/design";
import { Tabs, Alert } from "antd";
import InlineHelp from "@/components/InlineHelp";
import { LockKeyhole, Plus, Globe, Terminal } from "lucide-react";
import type { MCPClientInfo } from "../../../api/types";
import { MCPConnectionDialog } from "./components/MCPConnectionDialog";
import { MCPClientCard } from "./components";
import { useMCP } from "./useMCP";
import { useMCPPlugin } from "./useMCPPlugin";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigationType } from "react-router-dom";
import { useAgentStore } from "@/stores/agentStore";
import { settingsOrigin } from "../../SettingsCenter/settingsOrigin";
import { CollectionPageShell } from "@/components/PageShell";
import styles from "./index.module.less";

type MCPTransport = "stdio" | "streamable_http" | "sse";

const recoveryGuidance: Record<string, string> = {
  invalid_upgrade_record: "Review the MCP installation record, then retry",
  orphaned_installation_record:
    "Review the MCP installation record, then retry",
  offline_upgrade_failed_check_dependencies_and_storage:
    "Check offline dependencies and storage, then retry",
  workspace_needs_review:
    "Review this workspace’s saved MCP configuration, then retry",
  invalid_plugin_settings: "Review the MCP plugin settings, then retry",
  plugin_runtime_failed:
    "The MCP plugin failed to load. Open Plugin Manager and select Repair and retry.",
};

function normalizeTransport(raw?: unknown): MCPTransport | undefined {
  if (typeof raw !== "string") return undefined;
  const value = raw.trim().toLowerCase();
  switch (value) {
    case "stdio":
      return "stdio";
    case "sse":
      return "sse";
    case "streamablehttp":
    case "streamable_http":
    case "streamable-http":
    case "http":
      return "streamable_http";
    default:
      return undefined;
  }
}

function normalizeClientData(key: string, rawData: Record<string, unknown>) {
  const transport =
    normalizeTransport(
      (rawData.transport as string) ?? (rawData.type as string),
    ) ??
    (rawData.url || rawData.baseUrl || !rawData.command
      ? "streamable_http"
      : "stdio");

  const command =
    transport === "stdio" ? ((rawData.command ?? "") as string) : "";

  return {
    name: (rawData.name as string) || key,
    description: (rawData.description as string) || "",
    enabled:
      (rawData.enabled as boolean) ?? (rawData.isActive as boolean) ?? true,
    transport,
    url: (rawData.url || rawData.baseUrl || "") as string,
    headers: (rawData.headers as Record<string, string>) || {},
    command,
    args: Array.isArray(rawData.args) ? (rawData.args as string[]) : [],
    env: (rawData.env as Record<string, string>) || {},
    cwd: (rawData.cwd || "") as string,
  };
}

// ---------------------------------------------------------------------------
// Form-mode state defaults
// ---------------------------------------------------------------------------

const defaultForm = {
  key: "",
  name: "",
  description: "",
  transport: "streamable_http" as MCPTransport,
  url: "",
  command: "",
  args: "",
  env: "",
  cwd: "",
};

function ReadOnlyServer({
  server,
  expired,
  description,
  kind,
}: {
  server: {
    name: string;
    enabled: boolean;
    transport?: string;
    key?: string;
    provider_id?: string;
  };
  expired?: boolean;
  description?: string;
  kind?: string;
}) {
  const { t } = useTranslation();
  const compact = useIsMobile();
  const state = t(server.enabled ? "common.enabled" : "common.disabled");
  const protocol = [kind, transportLabel(server.transport)]
    .filter(Boolean)
    .join(" · ");
  return (
    <article className={styles.providerCard}>
      <span className={styles.glyph} aria-hidden>
        {server.transport === "stdio" ? (
          <Terminal size={19} />
        ) : (
          <Globe size={19} />
        )}
      </span>
      <div className={styles.providerCardHeader}>
        <ResponsiveDetail
          compact={compact}
          title={server.name}
          triggerTitle={server.name + " · " + t("skills.itemDetails")}
          triggerClassName={styles.inspect}
          trigger={<strong>{server.name}</strong>}
          bodyClassName={record.body}
        >
          {description && <p className={record.description}>{description}</p>}
          <dl>
            {(server.key || server.provider_id) && (
              <div>
                <dt>ID</dt>
                <dd>{server.key || server.provider_id}</dd>
              </div>
            )}
            {protocol && (
              <div>
                <dt>{t("mcp.form.transport")}</dt>
                <dd>{protocol}</dd>
              </div>
            )}
            <div>
              <dt>{t("skills.statusLabel")}</dt>
              <dd>
                {state} · {t("mcp.readOnly")}
              </dd>
            </div>
          </dl>
        </ResponsiveDetail>
        <div className={styles.providerMeta}>
          {protocol}
          {expired && (
            <span className={styles.expired}>{t("mcp.oauth.expired")}</span>
          )}
        </div>
      </div>
      {description && (
        <span className={styles.readDescription}>{description}</span>
      )}
      <span className={styles.providerState}>{state}</span>
    </article>
  );
}
function NameRepair({
  client,
  busy,
  onSave,
}: {
  client: MCPClientInfo;
  busy: boolean;
  onSave: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const triggerId = useId();
  const [name, setName] = useState<string | null>(null);
  const disabled = busy || !name?.trim() || name.trim() === client.name;
  return (
    <>
      <Button
        id={triggerId}
        size="small"
        aria-label={t("mcp.repairName") + " · " + client.name}
        aria-expanded={name !== null}
        aria-disabled={busy}
        onClick={() => {
          if (!busy) setName(name === null ? client.name : null);
        }}
      >
        {t("mcp.repairName")}
      </Button>
      {name !== null && (
        <form
          className={styles.nameRepair}
          onSubmit={(event) => {
            event.preventDefault();
            if (!disabled) void onSave(name);
          }}
          onKeyDown={(event) => {
            if (event.key !== "Escape" || event.nativeEvent.isComposing || busy)
              return;
            event.preventDefault();
            setName(null);
            document.getElementById(triggerId)?.focus({ preventScroll: true });
          }}
        >
          <Input
            autoFocus
            size="small"
            aria-label={t("mcp.form.name") + " · " + client.key}
            value={name}
            readOnly={busy}
            onChange={(event) => setName(event.target.value)}
          />
          <Button size="small" htmlType="submit" aria-disabled={disabled}>
            {t("common.save")}
          </Button>
        </form>
      )}
    </>
  );
}

// One return trip, scoped to this window, history entry and agent. Keep
// client search terms out of URLs and persisted navigation state.
let returnTrip:
  | {
      key: string;
      agentId: string;
      query: string;
      filter: string;
      unsubscribe: () => void;
    }
  | undefined;

function forgetTrip() {
  returnTrip?.unsubscribe();
  returnTrip = undefined;
}

function usePluginManagerLink(
  agentId: string,
  loadFailed: boolean,
  recovery: boolean,
) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const focusOnReturn = useRef<{ key: string; agentId: string }>();
  const { t } = useTranslation();
  const { key, pathname, state } = useLocation();
  const action = useNavigationType();
  const settings = pathname.startsWith("/settings/");
  const link = useRef<HTMLAnchorElement>(null);

  useLayoutEffect(() => {
    const saved = returnTrip;
    if (!saved) return;
    forgetTrip();
    if (action !== "POP" || saved.key !== key || saved.agentId !== agentId)
      return;
    setQuery(saved.query);
    setFilter(saved.filter);
    focusOnReturn.current = { key, agentId };
  }, [action, key, agentId]);

  // The list can be usable before plugin discovery finishes. A failed
  // lookup or a new focus target ends the original focus request.
  useLayoutEffect(() => {
    const origin = focusOnReturn.current;
    if (!origin) return;
    if (
      origin.key !== key ||
      origin.agentId !== agentId ||
      loadFailed ||
      document.activeElement !== document.body
    ) {
      focusOnReturn.current = undefined;
    } else if (link.current) {
      focusOnReturn.current = undefined;
      link.current.focus();
    }
  });

  const managerLink = (
    <Link
      ref={link}
      className={recovery ? undefined : styles.manageLink}
      to={
        (settings ? "/settings/marketplace" : "/market") +
        "?tab=plugins&view=installed&plugin=qwenpaw-mcp"
      }
      state={settings ? settingsOrigin(state) : null}
      onClick={(e) => {
        if (e.button || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey)
          return;
        forgetTrip();
        returnTrip = {
          key,
          agentId,
          query,
          filter,
          unsubscribe: useAgentStore.subscribe((next) => {
            if ((next.selectedAgent || "default") !== agentId) forgetTrip();
          }),
        };
      }}
    >
      {t("nav.pluginManager")}
    </Link>
  );
  return { query, filter, setQuery, setFilter, managerLink };
}

function MCPPage({
  managementAvailable = false,
  managementMounted = false,
  admissionFailed,
  pluginControls,
}: {
  managementAvailable?: boolean;
  managementMounted?: boolean;
  admissionFailed?: boolean;
  // Older installed wrappers delegate admission recovery to the host.
  pluginControls?: { agentId: string; error: string; retry: () => void };
}) {
  const { t } = useTranslation();
  const plugin = useMCPPlugin(managementMounted);
  const workspace = useMCP(plugin.pendingCheck);
  const activeButUnavailable =
    plugin.state?.status === "active" && plugin.state.available === false;
  const readOnly =
    plugin.busy ||
    !managementMounted ||
    admissionFailed ||
    Boolean(
      pluginControls &&
        (pluginControls.error || pluginControls.agentId !== workspace.agentId),
    ) ||
    !managementAvailable ||
    plugin.state?.status !== "active" ||
    activeButUnavailable ||
    plugin.state.workspace?.eligible === false;
  const recoveryCodes = [
    ...new Set([
      ...(plugin.state?.diagnostics ?? []),
      ...(plugin.state?.workspace?.diagnostics ?? []),
    ]),
  ].filter((code) => recoveryGuidance[code]);
  const {
    agentId,
    clients,
    unconfirmed = new Set<string>(),
    pendingKeys,
    providerServers,
    providerLoading,
    providerError,
    providerWarning,
    refreshProvider,
    loading,
    error,
    ready,
    toggleEnabled,
    deleteClient,
    createClient,
    updateClient,
    refreshConnection,
    reconnectClient,
    canStillEdit,
    captureAccessError,
    updatePolicy,
    refreshClients,
  } = workspace;
  const { query, filter, setQuery, setFilter, managerLink } =
    usePluginManagerLink(
      agentId,
      Boolean(plugin.error),
      recoveryCodes.includes("plugin_runtime_failed"),
    );
  // A filter or a poll may remove the trigger while a save is pending.
  // Only the full authorized collection determines editor membership.
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const editingClient =
    ready &&
    !readOnly &&
    editingKey !== null &&
    !pendingKeys?.has(editingKey) &&
    !unconfirmed.has(editingKey)
      ? clients.find(({ key }) => key === editingKey)
      : undefined;
  useLayoutEffect(() => {
    if (!editingClient) setEditingKey(null);
  }, [editingClient]);
  const searchBox = useRef<HTMLInputElement>(null);
  const recovery = useRef<HTMLSpanElement>(null);
  const [view, setView] = useState<CollectionView>(() => {
    try {
      return localStorage.getItem("qwenpaw.mcp.view") === "list"
        ? "list"
        : "card";
    } catch {
      return "card";
    }
  });
  const changeView = (next: CollectionView) => {
    setView(next);
    try {
      localStorage.setItem("qwenpaw.mcp.view", next);
    } catch {
      /* Session-only preference when storage is unavailable. */
    }
  };
  const confirmed = clients.filter((client) => !unconfirmed.has(client.key));
  const enabledCount = confirmed.filter((client) => client.enabled).length;
  const showProvider =
    providerLoading ||
    providerError ||
    providerWarning ||
    providerServers.length > 0;
  const visibleClients = clients.filter(
    (client) =>
      (filter === "all" ||
        (!unconfirmed.has(client.key) &&
          client.enabled === (filter === "enabled"))) &&
      `${client.name} ${client.description ?? ""} ${client.key}`
        .toLocaleLowerCase()
        .includes(query.toLocaleLowerCase().trim()),
  );
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<"json" | "form">("form");
  const [createError, setCreateError] = useState<string | null>(null);

  // JSON-import state
  const [newClientJson, setNewClientJson] = useState(`{
  "mcpServers": {
    "example-client": {
      "command": "npx",
      "args": ["-y", "@example/mcp-server"],
      "env": {
        "API_KEY": "<YOUR_API_KEY>"
      }
    }
  }
}`);

  // Form state
  const [form, setForm] = useState({ ...defaultForm });

  const setField = useCallback(
    <K extends keyof typeof defaultForm>(k: K, v: (typeof defaultForm)[K]) => {
      setForm((prev) => ({ ...prev, [k]: v }));
    },
    [],
  );

  const resetModal = useCallback(() => {
    setNewClientJson(`{
  "mcpServers": {
    "example-client": {
      "command": "npx",
      "args": ["-y", "@example/mcp-server"],
      "env": {
        "API_KEY": "<YOUR_API_KEY>"
      }
    }
  }
}`);
    setForm({ ...defaultForm });
    setActiveTab("form");
    setCreateError(null);
  }, []);
  // A denied grant cannot carry connection details into a renewed grant.
  useLayoutEffect(() => {
    if (createModalOpen && !ready && error) {
      setCreateModalOpen(false);
      resetModal();
    }
  }, [createModalOpen, ready, error, resetModal]);
  const activeAgentRef = useRef(agentId);

  useLayoutEffect(() => {
    if (activeAgentRef.current === agentId) return;
    activeAgentRef.current = agentId;
    setQuery("");
    setFilter("all");
    setCreateModalOpen(false);
    resetModal();
  }, [agentId, resetModal, setFilter, setQuery]);

  // A fast response can resolve before the verification action mounts.
  // Restore only after this item's pending state has actually committed.
  const toggleOrigin = useRef<{
    agent: string;
    key: string;
    button: HTMLElement;
  } | null>(null);
  useLayoutEffect(() => {
    const origin = toggleOrigin.current;
    if (!origin || pendingKeys?.has(origin.key)) return;
    toggleOrigin.current = null;
    if (origin.agent !== agentId || document.activeElement !== document.body)
      return;
    const target =
      unconfirmed.has(origin.key) || error
        ? recovery.current?.querySelector("button")
        : origin.button.isConnected && !origin.button.matches(":disabled")
        ? origin.button
        : null;
    (target ?? searchBox.current)?.focus({ preventScroll: true });
  }, [agentId, pendingKeys, unconfirmed, error]);

  const handleToggleEnabled = async (
    client: MCPClientInfo,
    e?: React.MouseEvent,
  ) => {
    e?.stopPropagation();
    const button = document.activeElement;
    if (
      button instanceof HTMLElement &&
      button.getAttribute("role") === "switch"
    )
      toggleOrigin.current = { agent: agentId, key: client.key, button };
    await toggleEnabled(client);
  };

  const handleDelete = async (client: MCPClientInfo, e?: React.MouseEvent) => {
    e?.stopPropagation();
    await deleteClient(client);
  };

  // ---------- JSON import ----------
  const handleCreateFromJson = async () => {
    const submitAgent = agentId;
    if (activeAgentRef.current !== submitAgent) return;
    setCreateError(null);
    try {
      const parsed = JSON.parse(newClientJson) as Record<string, unknown>;
      const clientsToCreate: Array<{
        key: string;
        data: ReturnType<typeof normalizeClientData>;
      }> = [];

      if (parsed.mcpServers) {
        Object.entries(parsed.mcpServers as Record<string, unknown>).forEach(
          ([key, data]) => {
            clientsToCreate.push({
              key,
              data: normalizeClientData(key, data as Record<string, unknown>),
            });
          },
        );
      } else if (
        parsed.key &&
        (parsed.command || parsed.url || parsed.baseUrl)
      ) {
        const { key, ...clientData } = parsed as Record<string, unknown>;
        clientsToCreate.push({
          key: key as string,
          data: normalizeClientData(key as string, clientData),
        });
      } else {
        Object.entries(parsed).forEach(([key, data]) => {
          if (
            typeof data === "object" &&
            data !== null &&
            ((data as Record<string, unknown>).command ||
              (data as Record<string, unknown>).url ||
              (data as Record<string, unknown>).baseUrl)
          ) {
            clientsToCreate.push({
              key,
              data: normalizeClientData(key, data as Record<string, unknown>),
            });
          }
        });
      }

      if (clientsToCreate.length === 0) {
        setCreateError(t("mcp.invalidJson"));
        return;
      }
      let allSuccess = true;
      for (const { key, data } of clientsToCreate) {
        const success = await createClient(key, data);
        if (activeAgentRef.current !== submitAgent) return;
        if (!success) allSuccess = false;
      }

      if (allSuccess) {
        setCreateModalOpen(false);
        resetModal();
      }
    } catch {
      setCreateError(t("mcp.invalidJson"));
    }
  };

  // ---------- Form create ----------
  const handleCreateFromForm = async () => {
    const submitAgent = agentId;
    if (activeAgentRef.current !== submitAgent) return;
    setCreateError(null);
    const key = form.key.trim();
    const name = form.name.trim();
    if (!key) {
      setCreateError(t("mcp.form.keyRequired"));
      return;
    }
    if (!name) {
      setCreateError(t("mcp.form.nameRequired"));
      return;
    }

    const isHttp =
      form.transport === "streamable_http" || form.transport === "sse";

    if (isHttp && !form.url.trim()) {
      setCreateError(t("mcp.form.urlRequired"));
      return;
    }
    if (form.transport === "stdio" && !form.command.trim()) {
      setCreateError(t("mcp.form.commandRequired"));
      return;
    }

    // Parse args: split on newlines, commas, or spaces
    const args = form.args
      .split(/[\n, ]+/)
      .map((s) => s.trim())
      .filter(Boolean);

    // Parse env (KEY=VALUE lines)
    const env: Record<string, string> = {};
    form.env
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean)
      .forEach((line) => {
        const idx = line.indexOf("=");
        if (idx > 0) {
          env[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
        }
      });

    const clientData = {
      name,
      description: form.description,
      transport: form.transport,
      url: isHttp ? form.url.trim() : "",
      command: form.transport === "stdio" ? form.command.trim() : "",
      args,
      env,
      cwd: form.cwd.trim(),
    };

    const success = await createClient(key, clientData);
    if (activeAgentRef.current !== submitAgent) return;
    if (success) {
      setCreateModalOpen(false);
      resetModal();
    }
  };

  const isHttpTransport =
    form.transport === "streamable_http" || form.transport === "sse";

  // The frontend wrapper admits a workspace separately from plugin startup.
  const awaitingAdmission =
    managementMounted &&
    !managementAvailable &&
    plugin.state?.status === "active" &&
    !activeButUnavailable &&
    plugin.state.workspace?.eligible !== false;
  const legacyAdmission =
    awaitingAdmission && pluginControls?.error === "admission";
  const wrapperOwnsNotice =
    awaitingAdmission &&
    (admissionFailed || (admissionFailed === undefined && !pluginControls));
  const checkingPlugin = !plugin.error && (!plugin.state || awaitingAdmission);
  const missingWrapper =
    !managementMounted && plugin.state?.status === "active";
  const busyPlugin = useCatalogBusy();
  const pluginLocked = plugin.busy || busyPlugin("qwenpaw-mcp");
  const pluginWriting = useRef(false);
  const runPluginAction = async (action: () => Promise<void>) => {
    if (
      pluginLocked ||
      pluginWriting.current ||
      activeAgentRef.current !== agentId
    )
      return;
    if (!reserveCatalog("qwenpaw-mcp")) return;
    pluginWriting.current = true;
    try {
      await action();
    } finally {
      releaseCatalog("qwenpaw-mcp");
      pluginWriting.current = false;
    }
  };
  const activatePlugin = () => void runPluginAction(plugin.activate);
  return (
    <CollectionPageShell
      className={styles.mcpPage}
      title={t("mcp.title")}
      extra={
        ready && !readOnly ? (
          <Button
            type="primary"
            icon={<Plus size={14} />}
            onClick={() => setCreateModalOpen(true)}
          >
            {t("mcp.create")}
          </Button>
        ) : undefined
      }
    >
      <div className={styles.mcpSections}>
        <section
          className={styles.mcpSection}
          aria-label={t("mcp.qwenpawManaged")}
        >
          {!readOnly &&
            plugin.error &&
            !plugin.state?.update_diagnostics?.length && (
              <Alert type="error" showIcon message={t("mcp.plugin.failed")} />
            )}

          {plugin.state?.legacy_mcp_archived && (
            <Alert type="warning" showIcon message={t("mcp.legacyArchived")} />
          )}

          {recoveryCodes.length > 0 && (
            <Alert
              type="warning"
              showIcon
              message={t("mcp.recovery.title", {
                defaultValue: "MCP needs attention",
              })}
              description={recoveryCodes.map((code) => (
                <div key={code}>
                  {t(`mcp.recovery.${code}`, {
                    defaultValue: recoveryGuidance[code],
                  })}
                </div>
              ))}
              action={
                recoveryCodes.includes("plugin_runtime_failed") ? (
                  managerLink
                ) : (
                  <Button
                    disabled={pluginLocked}
                    loading={plugin.busy}
                    onClick={activatePlugin}
                  >
                    {t("common.retry", { defaultValue: "Retry" })}
                  </Button>
                )
              }
            />
          )}

          {!readOnly && Boolean(plugin.state?.update_diagnostics?.length) && (
            <Alert
              type="warning"
              showIcon
              message={t("mcp.plugin.versionCheckUnavailable")}
              action={
                <Button onClick={plugin.recheckVersion}>
                  {t("common.retry")}
                </Button>
              }
            />
          )}
          {legacyAdmission && pluginControls.agentId === agentId && (
            <PluginNotice
              type="error"
              message={t("mcp.plugin.active")}
              action={
                <Button onClick={pluginControls.retry}>
                  {t("common.retry")}
                </Button>
              }
            />
          )}
          {readOnly &&
            checkingPlugin &&
            !wrapperOwnsNotice &&
            !legacyAdmission &&
            !admissionFailed &&
            recoveryCodes.length === 0 && (
              <span role="status">{t("mcp.plugin.loading")}</span>
            )}
          {readOnly &&
            !checkingPlugin &&
            !admissionFailed &&
            recoveryCodes.length === 0 && (
              <PluginNotice
                type={
                  plugin.error || plugin.state?.status === "failed"
                    ? "error"
                    : "info"
                }
                message={
                  plugin.error && !plugin.state
                    ? t("mcpFeature.readFailed")
                    : plugin.error
                    ? t("mcp.plugin.failed")
                    : t("mcp.plugin." + (plugin.state?.status ?? "loading"))
                }
                description={
                  plugin.state ? t("mcpFeature.readOnlyImpact") : undefined
                }
                action={
                  (plugin.error ||
                    missingWrapper ||
                    activeButUnavailable ||
                    (plugin.state && plugin.state.status !== "active")) && (
                    <Button
                      disabled={pluginLocked}
                      loading={plugin.busy}
                      onClick={
                        !plugin.state || plugin.state.status === "active"
                          ? plugin.refresh
                          : activatePlugin
                      }
                    >
                      {plugin.error ||
                      plugin.state?.status === "failed" ||
                      missingWrapper ||
                      activeButUnavailable
                        ? t("common.retry", { defaultValue: "Retry" })
                        : plugin.state?.installed
                        ? t("common.enable", { defaultValue: "Enable" })
                        : t("pluginManager.installBtn")}
                    </Button>
                  )
                }
              />
            )}

          <div className={styles.sectionHeader}>
            <h2>{t("mcp.qwenpawManaged")}</h2>
            <InlineHelp subject={t("mcp.qwenpawManaged")}>
              {t("mcp.qwenpawManagedHint")}
              {plugin.state?.version && (
                <div>
                  {t("mcp.plugin.version", { version: plugin.state.version })}
                </div>
              )}
            </InlineHelp>
            {plugin.state?.installed &&
              !recoveryCodes.includes("plugin_runtime_failed") &&
              managerLink}
          </div>
          {ready &&
            !readOnly &&
            clients.map((client) => {
              const target = workspace.declinedTarget?.(client.key);
              if (
                target === undefined ||
                target === client.enabled ||
                unconfirmed.has(client.key)
              )
                return null;
              const busy = loading || pendingKeys?.has(client.key);
              return (
                <Alert
                  key={client.key}
                  type="warning"
                  showIcon
                  message={t("mcp.switchNotApplied", {
                    name: client.name,
                    current: t(
                      client.enabled ? "common.enabled" : "common.disabled",
                    ),
                    target: t(target ? "common.enable" : "common.disable"),
                  })}
                  description={
                    <div className={styles.switchRecovery}>
                      <Button
                        size="small"
                        disabled={busy}
                        onClick={() =>
                          void workspace.retrySwitch(client.key, target)
                        }
                      >
                        {t(target ? "common.enable" : "common.disable")}
                      </Button>
                      <Button
                        size="small"
                        disabled={busy}
                        onClick={() => workspace.dismissSwitch(client.key)}
                      >
                        {t("mcp.keepSwitch")}
                      </Button>
                    </div>
                  }
                />
              );
            })}
          {(error || (ready && unconfirmed.size > 0)) && (
            <Alert
              type={ready ? "warning" : "error"}
              showIcon
              message={error || t("mcp.verifyToggle")}
              description={
                !error &&
                !readOnly &&
                clients.map((client) => {
                  const target = workspace.retryTarget?.(client.key);
                  if (target === undefined) return null;
                  const busy = loading || pendingKeys?.has(client.key) || false;
                  const restoreFocus = (origin: Element | null) =>
                    requestAnimationFrame(() => {
                      if (
                        agentId === activeAgentRef.current &&
                        origin &&
                        !origin.isConnected &&
                        document.activeElement === document.body
                      ) {
                        searchBox.current?.focus({ preventScroll: true });
                      }
                    });
                  return (
                    <div
                      className={styles.switchRecovery}
                      key={JSON.stringify([agentId, client.key, target])}
                    >
                      <Button
                        size="small"
                        aria-disabled={busy}
                        onClick={async (event) => {
                          if (busy) return;
                          const origin = event.currentTarget;
                          await workspace.retrySwitch(client.key, target);
                          restoreFocus(origin);
                        }}
                      >
                        <span>
                          {t("common.retry")} ·{" "}
                          {t(target ? "common.enable" : "common.disable")} ·{" "}
                          {client.name}
                        </span>
                      </Button>
                      {workspace.canRepairName(client.key) && (
                        <NameRepair
                          client={client}
                          busy={busy}
                          onSave={async (name) => {
                            const origin = document.activeElement;
                            await workspace.repairName(
                              client.key,
                              target,
                              name,
                            );
                            restoreFocus(origin);
                          }}
                        />
                      )}
                    </div>
                  );
                })
              }
              action={
                <span ref={recovery}>
                  <Button
                    aria-disabled={loading}
                    onClick={async (event) => {
                      if (loading) return;
                      const origin = event.currentTarget;
                      await refreshClients();
                      requestAnimationFrame(() => {
                        if (
                          agentId === activeAgentRef.current &&
                          !origin.isConnected &&
                          document.activeElement === document.body
                        )
                          searchBox.current?.focus({ preventScroll: true });
                      });
                    }}
                  >
                    {t(unconfirmed.size ? "common.refresh" : "common.retry")}
                  </Button>
                </span>
              }
            />
          )}
          {!ready && !error && <p role="status">{t("common.loading")}</p>}
          {ready && clients.length > 0 && (
            <>
              <CollectionToolbar
                counts={[
                  clients.length,
                  enabledCount,
                  confirmed.length - enabledCount,
                ]}
                statusLabels={[
                  t("common.all"),
                  t("common.enabled"),
                  t("common.disabled"),
                ]}
                resetLabel={t("mcp.resetFilters")}
                status={filter}
                onStatus={setFilter}
                searchRef={searchBox}
                placeholder={t("mcp.managedSearch")}
                query={query}
                onQuery={setQuery}
                matched={visibleClients.length}
                view={view}
                onView={changeView}
                onReset={() => {
                  setQuery("");
                  setFilter("all");
                }}
              />
              {visibleClients.length === 0 ? (
                <div role="status" className={styles.sectionEmpty}>
                  {query.trim() || loading || error
                    ? t("mcp.noMatches")
                    : t(
                        filter === "enabled"
                          ? "mcp.noneEnabled"
                          : "mcp.noneDisabled",
                      )}
                </div>
              ) : (
                <div
                  className={styles.mcpGrid}
                  data-view={view}
                  aria-busy={loading}
                >
                  {visibleClients.map((client, index) => (
                    <Cascade key={`${agentId}:${client.key}`} index={index}>
                      {readOnly ? (
                        <ReadOnlyServer
                          server={client}
                          expired={isOAuthExpired(client.oauth_status)}
                          description={client.description}
                          kind={t(
                            client.transport === "streamable_http" ||
                              client.transport === "sse"
                              ? "mcp.remote"
                              : "mcp.local",
                          )}
                        />
                      ) : (
                        <MCPClientCard
                          list={view === "list"}
                          client={client}
                          readOnly={pendingKeys?.has(client.key)}
                          unconfirmed={unconfirmed.has(client.key)}
                          onToggle={handleToggleEnabled}
                          onDelete={handleDelete}
                          onConfigure={setEditingKey}
                          onRefreshConnection={refreshConnection}
                          onReconnect={reconnectClient}
                          canStillEdit={canStillEdit}
                          captureAccessError={captureAccessError}
                          onUpdatePolicy={updatePolicy}
                          onRefresh={refreshClients}
                        />
                      )}
                    </Cascade>
                  ))}
                </div>
              )}
            </>
          )}
          {ready && !loading && !error && clients.length === 0 && (
            <div className={styles.sectionEmpty} role="status">
              {t(readOnly ? "mcp.noVisibleClients" : "mcp.emptyState")}
            </div>
          )}
        </section>
        {showProvider && (
          <section
            className={styles.mcpSection}
            aria-label={t("mcp.providerSection")}
          >
            <div className={styles.sectionHeader}>
              <h2>
                {providerServers.length
                  ? t("mcp.providerManaged", {
                      provider: providerServers[0].provider_id,
                    })
                  : t("mcp.providerSection")}
              </h2>
              <span className={styles.readOnly}>
                <LockKeyhole size={13} />
                {t("mcp.readOnly")}
              </span>
              <InlineHelp subject={t("mcp.providerSection")}>
                {t("mcp.providerManagedHint")}
              </InlineHelp>
              {(!ready || !clients.length) && !!providerServers.length && (
                <CollectionViewToggle value={view} onChange={changeView} />
              )}
            </div>
            {providerLoading && <p role="status">{t("common.loading")}</p>}
            {providerError && (
              <Alert
                type="error"
                showIcon
                message={providerError}
                action={
                  <Button onClick={() => void refreshProvider()}>
                    {t("common.retry")}
                  </Button>
                }
              />
            )}
            {providerWarning && (
              <Alert type="warning" showIcon message={providerWarning} />
            )}
            {providerServers.length > 0 && (
              <div className={styles.providerGrid} data-view={view}>
                {providerServers.map((server) => (
                  <ReadOnlyServer
                    server={server}
                    key={server.provider_id + ":" + server.name}
                  />
                ))}
              </div>
            )}
          </section>
        )}
      </div>
      {editingClient && (
        <MCPConnectionDialog
          key={JSON.stringify([agentId, editingClient.key])}
          client={editingClient}
          onUpdate={updateClient}
          editorFlush={workspace.editorFlush}
          recovery={workspace.unfinishedEdit?.(editingClient.key)}
          onEditorExit={workspace.releaseEditor}
          canStillEdit={canStillEdit}
          afterClose={() => {
            setEditingKey(null);
            if (document.activeElement === document.body)
              searchBox.current?.focus({ preventScroll: true });
          }}
        />
      )}
      <Modal
        centered
        title={t("mcp.create")}
        open={ready && createModalOpen && !readOnly}
        onCancel={() => {
          setCreateModalOpen(false);
          resetModal();
        }}
        footer={
          <div className={styles.modalFooter}>
            <Button
              onClick={() => {
                setCreateModalOpen(false);
                resetModal();
              }}
              style={{ marginRight: 8 }}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="primary"
              onClick={
                activeTab === "json"
                  ? handleCreateFromJson
                  : handleCreateFromForm
              }
            >
              {t("common.create")}
            </Button>
          </div>
        }
        width={800}
      >
        {createError && (
          <Alert
            type="error"
            showIcon
            message={createError}
            style={{ marginBottom: 16 }}
          />
        )}
        <Tabs
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as "json" | "form")}
          items={[
            {
              key: "json",
              label: t("mcp.tab.json"),
              children: (
                <div>
                  <div className={styles.importHint}>
                    <p className={styles.importHintTitle}>
                      {t("mcp.formatSupport")}:
                    </p>
                    <ul className={styles.importHintList}>
                      <li>
                        {t("mcp.standardFormat")}:{" "}
                        <code>{`{ "mcpServers": { "key": {...} } }`}</code>
                      </li>
                      <li>
                        {t("mcp.directFormat")}:{" "}
                        <code>{`{ "key": {...} }`}</code>
                      </li>
                      <li>
                        {t("mcp.singleFormat")}:{" "}
                        <code>{`{ "key": "...", "name": "...", "command": "..." }`}</code>
                      </li>
                    </ul>
                  </div>
                  <Input.TextArea
                    value={newClientJson}
                    onChange={(e) => setNewClientJson(e.target.value)}
                    autoSize={{ minRows: 15, maxRows: 25 }}
                    className={styles.jsonTextArea}
                  />
                </div>
              ),
            },
            {
              key: "form",
              label: t("mcp.tab.form"),
              children: (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 10 }}
                >
                  {/* Key + Name */}
                  <div style={rowStyle}>
                    <div style={fieldStyle}>
                      <label className={styles.formLabel}>
                        {t("mcp.form.key")}
                        <span className={styles.formRequired}> *</span>
                      </label>
                      <Input
                        placeholder={t("mcp.form.keyPlaceholder")}
                        value={form.key}
                        onChange={(e) => setField("key", e.target.value)}
                      />
                    </div>
                    <div style={fieldStyle}>
                      <label className={styles.formLabel}>
                        {t("mcp.form.name")}
                        <span className={styles.formRequired}> *</span>
                      </label>
                      <Input
                        placeholder={t("mcp.form.namePlaceholder")}
                        value={form.name}
                        onChange={(e) => setField("name", e.target.value)}
                      />
                    </div>
                  </div>

                  {/* Transport */}
                  <div>
                    <label className={styles.formLabel}>
                      {t("mcp.form.transport")}
                    </label>
                    <Select
                      value={form.transport}
                      onChange={(v) => setField("transport", v as MCPTransport)}
                      style={{ width: "100%" }}
                      options={[
                        {
                          label: "Streamable HTTP",
                          value: "streamable_http",
                        },
                        { label: "SSE", value: "sse" },
                        { label: "Stdio", value: "stdio" },
                      ]}
                    />
                  </div>

                  {/* URL (HTTP/SSE) or Command (stdio) */}
                  {isHttpTransport ? (
                    <div>
                      <label className={styles.formLabel}>
                        {t("mcp.form.url")}
                        <span className={styles.formRequired}> *</span>
                      </label>
                      <Input
                        placeholder="https://mcp.example.com/mcp"
                        value={form.url}
                        onChange={(e) => setField("url", e.target.value)}
                      />
                    </div>
                  ) : (
                    <>
                      <div>
                        <label className={styles.formLabel}>
                          {t("mcp.form.command")}
                          <span className={styles.formRequired}> *</span>
                        </label>
                        <Input
                          placeholder="npx"
                          value={form.command}
                          onChange={(e) => setField("command", e.target.value)}
                        />
                      </div>
                      <div>
                        <label className={styles.formLabel}>
                          {t("mcp.form.args")}
                        </label>
                        <Input
                          placeholder="-y @example/mcp-server"
                          value={form.args}
                          onChange={(e) => setField("args", e.target.value)}
                        />
                      </div>
                    </>
                  )}

                  {/* Description */}
                  <div>
                    <label className={styles.formLabel}>
                      {t("mcp.form.description")}
                    </label>
                    <Input
                      placeholder={t("mcp.form.descriptionPlaceholder")}
                      value={form.description}
                      onChange={(e) => setField("description", e.target.value)}
                    />
                  </div>

                  {/* Env (only for stdio) */}
                  {form.transport === "stdio" && (
                    <div>
                      <label className={styles.formLabel}>
                        {t("mcp.form.env")}
                      </label>
                      <Input.TextArea
                        placeholder={t("mcp.form.envPlaceholder")}
                        value={form.env}
                        onChange={(e) => setField("env", e.target.value)}
                        autoSize={{ minRows: 2, maxRows: 5 }}
                      />
                    </div>
                  )}
                </div>
              ),
            },
          ]}
        />
      </Modal>
    </CollectionPageShell>
  );
}

const rowStyle: React.CSSProperties = {
  display: "flex",
  gap: 12,
};

const fieldStyle: React.CSSProperties = {
  flex: 1,
  display: "flex",
  flexDirection: "column",
  gap: 4,
};

export default MCPPage;
