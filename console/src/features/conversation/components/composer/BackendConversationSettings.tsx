import styles from "./ConversationComposer.module.less";
import { requestErrorMessage } from "../../transport/requestError";
import { AgentModelDialog, AgentModelField } from "./AgentModelDialog";
import { agentModelOptions } from "./agentModelOptions";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import type {
  AgentProfileConfig,
  AgentSummary,
} from "../../../../api/types/agents";
import { agentsApi } from "../../../../api/modules/agents";
import {
  harnessApi,
  type HarnessCapabilities,
  type HarnessModel,
} from "../../../../api/modules/harness";
import { useAgentStore } from "../../../../stores/agentStore";
import BackendApprovalToggle from "../../../../pages/Chat/components/BackendApprovalToggle";
import { conversationActivity } from "../../../conversation-host/activityGate";

// Keep an uncertain write tied to the exact cached summary across chat mounts.
// A fresh agent snapshot supersedes it. Never retain the payload or replay it.
const unconfirmed = new WeakSet<AgentSummary>();

// A confirmed empty model means "use the agent default". A new chat with
// the same cached profile must not overwrite that choice with a catalog ID.
const confirmedDefaults = new WeakSet<AgentSummary>();

// The directory also drives automatic initialization. Validate the full
// response before choosing a default, even when a plugin hides the launcher.
function validCatalog(
  result: Awaited<ReturnType<typeof harnessApi.listModels>>,
) {
  const nonblank = (value: unknown) =>
    typeof value === "string" && value.trim().length > 0;
  return (
    Array.isArray(result?.models) &&
    (result.message == null || typeof result.message === "string") &&
    result.models.every(
      (item) =>
        nonblank(item?.id) &&
        typeof item.name === "string" &&
        typeof item.is_default === "boolean" &&
        Array.isArray(item.reasoning_efforts) &&
        item.reasoning_efforts.every(nonblank) &&
        (item.default_reasoning_effort === null ||
          nonblank(item.default_reasoning_effort)),
    )
  );
}

// An empty object confirms a reset. Other JSON shapes cannot confirm it.
function hasModelSettings(
  settings: AgentProfileConfig["backend_settings"],
): settings is NonNullable<AgentProfileConfig["backend_settings"]> {
  return (
    settings != null &&
    typeof settings === "object" &&
    !Array.isArray(settings) &&
    (settings.model == null || typeof settings.model === "string") &&
    (settings.reasoning_effort == null ||
      typeof settings.reasoning_effort === "string")
  );
}

function applyConfirmedSettings(
  agentId: string,
  settings: Pick<AgentSummary, "backend_model" | "backend_reasoning_effort">,
) {
  useAgentStore.getState().updateAgent(agentId, settings);
  if (settings.backend_model != null) return;
  const updated = useAgentStore.getState().agents.find((a) => a.id === agentId);
  if (updated && updated.backend_model == null) confirmedDefaults.add(updated);
}

/** Mount one owner per agent/backend. Backend model settings are agent-wide. */
export function BackendConversationSettings({
  agentId,
  backendId,
  settingsId,
  capabilities,
  preparing,
  onBusy,
  onControls,
}: {
  agentId: string;
  backendId: string;
  settingsId: string;
  capabilities?: Partial<HarnessCapabilities>;
  preparing: boolean;
  onBusy(busy: boolean): void;
  onControls(controls: Record<string, unknown> | undefined): void;
}) {
  const { t } = useTranslation();
  const agent = useAgentStore((state) =>
    state.agents.find((item) => item.id === agentId),
  );
  const status = useSyncExternalStore(conversationActivity.subscribe, () => {
    const operations = conversationActivity.getAgentOperations(agentId);
    if (operations.includes("agent-settings")) return "saving";
    if (agent && unconfirmed.has(agent)) return "unconfirmed";
    if (
      conversationActivity.isFrozen() ||
      operations.some((op) => op !== "upload")
    )
      return "blocked";
    return "idle";
  });
  const [catalog, setCatalog] = useState<HarnessModel[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setError] = useState<string | null>("");
  const error = failure ?? t("modelSelector.partialLoadFailed");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const mounted = useRef(false);
  const inFlight = useRef(false);
  const verifySave = useRef(false);
  const initialized = useRef(Boolean(agent?.backend_model));
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    onBusy(saving);
    return () => onBusy(false);
  }, [saving, onBusy]);
  useEffect(() => {
    if (!capabilities?.model_selection) return;
    const controller = new AbortController();
    if (verifySave.current) {
      const before = useAgentStore
        .getState()
        .agents.find((item) => item.id === agentId);
      setLoading(true);
      void agentsApi
        .getAgent(agentId, controller.signal)
        .then((profile) => {
          if (controller.signal.aborted) return;
          const store = useAgentStore.getState();
          const current = store.agents.find((item) => item.id === agentId);
          if (
            profile?.id !== agentId ||
            !hasModelSettings(profile.backend_settings) ||
            profile.backend !== backendId ||
            current?.backend !== backendId ||
            before?.backend_model !== current.backend_model ||
            before?.backend_reasoning_effort !==
              current.backend_reasoning_effort
          ) {
            // A newer configuration owns the store. Leave verification available.
            return;
          }
          initialized.current = true;
          applyConfirmedSettings(agentId, {
            backend_model: profile.backend_settings.model ?? null,
            backend_reasoning_effort:
              profile.backend_settings.reasoning_effort ?? null,
          });
          verifySave.current = false;
          setError("");
        })
        .catch((reason) => {
          if (!controller.signal.aborted) setError(requestErrorMessage(reason));
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
      return () => controller.abort();
    }
    setLoading(true);
    setError("");
    void harnessApi
      .listModels(backendId)
      .then((result) => {
        if (controller.signal.aborted) return;
        if (!validCatalog(result)) {
          setCatalog([]);
          setNotice("");
          setError(null);
          return;
        }
        setCatalog(result.models);
        setNotice(result.message ?? "");
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(requestErrorMessage(reason));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [agentId, backendId, capabilities?.model_selection, revision]);
  const save = useCallback(
    async (modelId: string | null, effort: string | null) => {
      const current = useAgentStore
        .getState()
        .agents.find((item) => item.id === agentId);
      if (
        !mounted.current ||
        preparing ||
        inFlight.current ||
        current?.backend !== backendId ||
        verifySave.current ||
        unconfirmed.has(current) ||
        !capabilities?.model_selection
      )
        return false;
      if (
        conversationActivity
          .getAgentOperations(agentId)
          .some((operation) => operation !== "upload")
      )
        return false;
      const lease = conversationActivity.begin(
        { agentId, chatId: "" },
        "agent-settings",
      );
      if (!lease) return false;
      // Metadata can change while the write is pending. Resolve its owner
      // again on settlement without locking a newer model configuration.
      const matchingAgent = () => {
        const latest = useAgentStore
          .getState()
          .agents.find((item) => item.id === agentId);
        return latest?.backend === backendId &&
          latest.backend_model === current.backend_model &&
          latest.backend_reasoning_effort === current.backend_reasoning_effort
          ? latest
          : undefined;
      };
      if (!mounted.current || !matchingAgent()) {
        lease.release();
        return false;
      }
      // A denied attempt has not sent anything. Only a dispatched write
      // consumes the one-time initialization, including a lost response.
      initialized.current = true;
      inFlight.current = true;
      verifySave.current = false;
      setSaving(true);
      setError("");
      try {
        const profile = await agentsApi.updateBackendSettings(agentId, {
          model: modelId,
          ...(capabilities.reasoning_effort
            ? { reasoning_effort: effort }
            : {}),
        });
        const latest = matchingAgent();
        if (!latest) return false;
        const confirmed = profile?.backend_settings;
        if (
          profile?.id !== agentId ||
          profile.backend !== backendId ||
          !hasModelSettings(confirmed) ||
          (confirmed.model ?? null) !== modelId ||
          (capabilities.reasoning_effort &&
            (confirmed.reasoning_effort ?? null) !== effort)
        ) {
          unconfirmed.add(latest);
          if (mounted.current) {
            verifySave.current = true;
            setError(t("chat.modelUnconfirmed"));
          }
          return false;
        }
        applyConfirmedSettings(agentId, {
          backend_model: confirmed.model ?? null,
          ...(capabilities.reasoning_effort
            ? { backend_reasoning_effort: confirmed.reasoning_effort ?? null }
            : {}),
        });
        return true;
      } catch (reason) {
        const latest = matchingAgent();
        if (!latest) return false;
        unconfirmed.add(latest);
        if (mounted.current) {
          verifySave.current = true;
          setError(requestErrorMessage(reason));
        }
        return false;
      } finally {
        lease.release();
        inFlight.current = false;
        if (mounted.current) setSaving(false);
      }
    },
    [
      agentId,
      backendId,
      capabilities?.model_selection,
      capabilities?.reasoning_effort,
      preparing,
      t,
    ],
  );
  useEffect(() => {
    if (
      initialized.current ||
      status !== "idle" ||
      loading ||
      error ||
      !catalog.length ||
      !agent
    )
      return;
    if (agent.backend_model || confirmedDefaults.has(agent)) {
      initialized.current = true;
      return;
    }
    const model = catalog.find((item) => item.is_default) ?? catalog[0];
    void save(model.id, model.default_reasoning_effort);
  }, [agent, catalog, error, loading, save, status]);
  const approvalChange = useCallback(
    (settings: Record<string, unknown>) =>
      onControls({ backend_controls: settings }),
    [onControls],
  );
  const model = catalog.find((item) => item.id === agent?.backend_model);
  const disabled =
    preparing ||
    status === "saving" ||
    saving ||
    loading ||
    agent?.backend !== backendId;
  // Both selectors write the pair. Keep recovery available without
  // letting a stale effort selection restore the previous model.
  const fieldsDisabled = disabled || status !== "idle" || !!error;
  const currentModel = agent?.backend_model ?? "";
  const options = agentModelOptions(
    catalog.map((item) => ({
      value: item.id,
      label: item.name || item.id,
    })),
  );
  const selected = options.find((item) => item.value === currentModel);
  const defaultLabel =
    agent && confirmedDefaults.has(agent)
      ? t("agent.backend.modelDefault")
      : t("agent.backend.model");
  const effort = agent?.backend_reasoning_effort ?? "";
  const efforts = model?.reasoning_efforts ?? [];
  return (
    <>
      {capabilities?.model_selection && (
        <AgentModelDialog
          title={t("chat.modelSettings")}
          label={selected?.label || currentModel || defaultLabel}
          hint={t("chat.backendAgentSettingsHint")}
          disabled={disabled}
          saving={saving}
          notice={notice}
          error={
            error ||
            (status === "unconfirmed" ? t("chat.modelUnconfirmed") : "")
          }
          retry={() => {
            if (status === "unconfirmed" && !error) verifySave.current = true;
            setRevision((value) => value + 1);
          }}
        >
          <AgentModelField
            label={t("agent.backend.model")}
            disabled={fieldsDisabled}
            value={currentModel}
            options={[
              { value: "", label: t("agent.backend.modelDefault") },
              ...(currentModel && !model
                ? [{ value: currentModel, label: currentModel, disabled: true }]
                : []),
              ...options,
            ]}
            onChange={(id) => {
              const next = catalog.find((item) => item.id === id);
              void save(
                next?.id ?? null,
                next?.default_reasoning_effort ?? null,
              );
            }}
          />
          {capabilities.reasoning_effort && (
            <AgentModelField
              label={t("agent.backend.reasoningEffort")}
              disabled={fieldsDisabled || !efforts.length}
              value={effort}
              options={[
                { value: "", label: t("agent.backend.reasoningDefault") },
                ...(effort && !efforts.includes(effort)
                  ? [{ value: effort, label: effort, disabled: true }]
                  : []),
                ...efforts.map((value) => ({ value, label: value })),
              ]}
              onChange={(value) =>
                void save(agent?.backend_model ?? null, value || null)
              }
            />
          )}
        </AgentModelDialog>
      )}
      <BackendApprovalToggle
        className={styles.approval}
        backend={backendId}
        sessionId={JSON.stringify([agentId, settingsId])}
        presets={capabilities?.approval_presets ?? EMPTY_PRESETS}
        onChange={approvalChange}
      />
    </>
  );
}
const EMPTY_PRESETS: NonNullable<HarnessCapabilities["approval_presets"]> = [];
