import { requestErrorMessage } from "../../transport/requestError";
import { AgentModelDialog, AgentModelField } from "./AgentModelDialog";
import { agentModelOptions } from "./agentModelOptions";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { request } from "../../../../api/request";
import {
  slotKey,
  slotLabel,
  type AdvisorModeState,
  type Slot,
} from "../../../../api/modules/advisorMode";
import { useConversationCatalog } from "./useConversationCatalog";
import { buildEligibleProviders } from "../../../../pages/Chat/ModelSelector/modelSelectorModels";
import { conversationActivity } from "../../../conversation-host/activityGate";

type ModelField = "advisor_model" | "worker_model";

function validSlot(slot: Slot) {
  return (
    slot === null ||
    (typeof slot?.provider_id === "string" &&
      slot.provider_id.trim() !== "" &&
      typeof slot.model === "string" &&
      slot.model.trim() !== "")
  );
}

/** Mounted per agent. The existing Advisor API persists agent-wide settings. */
export function ConversationAdvisor({
  agentId,
  disabled,
  onBusy,
}: {
  agentId: string;
  disabled: boolean;
  onBusy(busy: boolean): void;
}) {
  const { t } = useTranslation();
  const [state, setState] = useState<AdvisorModeState>();
  const [checking, setChecking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>("");
  const accept = useCallback(
    (next: AdvisorModeState, saved?: { field: ModelField; key: string }) => {
      // Only explicit null denotes a default. A partial response cannot
      // confirm that an override was set or cleared.
      if (
        next?.agent_id !== agentId ||
        ![
          next.advisor_model,
          next.worker_model,
          next.advisor_model_override,
          next.worker_model_override,
          next.main_model,
          next.subagent_model,
        ].every(validSlot) ||
        (saved && slotKey(next[`${saved.field}_override`]) !== saved.key)
      ) {
        setError(null);
        return;
      }
      setState(next);
      setError("");
    },
    [agentId],
  );
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const mounted = useRef(false);
  const writing = useRef(false);
  const read = useRef<AbortController>();
  const { providers, load: loadCatalog } = useConversationCatalog();
  const [catalog, setCatalog] = useState<"loading" | "ready" | "failed">(
    "loading",
  );
  useEffect(() => {
    if (catalog !== "loading") return;
    let active = true;
    void loadCatalog(true).then(
      () => {
        if (active) setCatalog("ready");
      },
      () => {
        if (active) setCatalog("failed");
      },
    );
    return () => {
      active = false;
    };
  }, [loadCatalog, catalog]);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      read.current?.abort();
    };
  }, []);
  useEffect(() => {
    const visit = ++generation.current;
    const controller = new AbortController();
    read.current = controller;
    setChecking(true);
    // A previous chat can still own an agent-wide save after unmount.
    const load = () => {
      if (
        conversationActivity
          .getAgentOperations(agentId)
          .includes("agent-settings")
      )
        return;
      unsubscribe();
      void request<AdvisorModeState>("/advisor-mode", {
        headers: { "X-Agent-Id": agentId },
        signal: controller.signal,
      })
        .then((next) => {
          if (!controller.signal.aborted && visit === generation.current) {
            setChecking(false);
            accept(next);
          }
        })
        .catch((cause) => {
          if (!controller.signal.aborted && visit === generation.current) {
            setChecking(false);
            setError(requestErrorMessage(cause));
          }
        });
    };
    const unsubscribe = conversationActivity.subscribe(load);
    load();
    return () => {
      unsubscribe();
      controller.abort();
    };
  }, [agentId, revision, accept]);
  useEffect(() => {
    onBusy(saving);
    return () => onBusy(false);
  }, [saving, onBusy]);
  const options = agentModelOptions(
    buildEligibleProviders(providers ?? []).flatMap((provider) =>
      provider.models.map((model) => ({
        value: slotKey({ provider_id: provider.id, model: model.id }),
        label: `${provider.name} / ${model.name || model.id}`,
        slot: { provider_id: provider.id, model: model.id },
      })),
    ),
  );
  const option = (slot: Slot) =>
    options.find((item) => item.value === slotKey(slot));
  const label = (slot: Slot) => option(slot)?.label ?? (slotLabel(slot) || "-");
  const save = async (field: ModelField, key: string) => {
    if (
      disabled ||
      checking ||
      catalog !== "ready" ||
      error !== "" ||
      writing.current ||
      !mounted.current ||
      !state
    )
      return;
    const slot = key ? options.find((item) => item.value === key)?.slot : null;
    if (slot === undefined) return;
    const lease = conversationActivity.begin(
      { agentId, chatId: "" },
      "agent-settings",
    );
    if (!lease) return;
    if (!mounted.current) {
      lease.release();
      return;
    }
    writing.current = true;
    const visit = ++generation.current;
    read.current?.abort();
    setSaving(true);
    setError("");
    try {
      const next = await request<AdvisorModeState>("/advisor-mode", {
        method: "POST",
        headers: { "X-Agent-Id": agentId },
        body: JSON.stringify({ [field]: slot }),
      });
      if (mounted.current && visit === generation.current)
        accept(next, { field, key });
    } catch (cause) {
      if (mounted.current && visit === generation.current)
        setError(requestErrorMessage(cause));
    } finally {
      lease.release();
      writing.current = false;
      if (mounted.current && visit === generation.current) setSaving(false);
    }
  };
  // Without a Worker slot the agent keeps its primary model, even
  // when the Advisor has an independent override.
  const primary = state?.main_model
    ? label(state.main_model)
    : t("models.primaryModel");
  const shortLabel = (slot: Slot) =>
    option(slot ?? state?.main_model)?.shortLabel ??
    (slot ? label(slot) : primary);
  const modelLabel = state
    ? `${state.advisor_model ? label(state.advisor_model) : primary} → ${
        state.worker_model ? label(state.worker_model) : primary
      }`
    : t("loop.advisorSetup.title");
  return (
    <AgentModelDialog
      title={t("loop.advisorSetup.title")}
      label={modelLabel}
      pair={
        state && [
          shortLabel(state.advisor_model),
          shortLabel(state.worker_model),
        ]
      }
      hint={t("chat.advisorAgentScope")}
      disabled={disabled || checking || saving}
      saving={saving}
      catalogLoading={catalog === "loading"}
      error={
        (error ?? t("chat.modelUnconfirmed")) ||
        (catalog === "failed" ? t("modelSelector.partialLoadFailed") : "")
      }
      retry={() => {
        if (error === "" && catalog === "failed") setCatalog("loading");
        else setRevision((value) => value + 1);
      }}
    >
      {(checking || catalog === "loading") && (
        <span role="status">{t("common.loading")}</span>
      )}
      {state &&
        (["advisor_model", "worker_model"] as const).map((field) => {
          const current = state[`${field}_override`];
          const defaultLabel =
            field === "worker_model" && state.subagent_model
              ? t("loop.advisorSetup.subagentDefault", {
                  model: label(state.subagent_model),
                })
              : state.main_model
              ? t("loop.advisorSetup.primaryModelDefault", { model: primary })
              : primary;
          const known = options.some((item) => item.value === slotKey(current));
          return (
            <AgentModelField
              key={field}
              label={t(
                field === "advisor_model"
                  ? "loop.advisorSetup.advisorModel"
                  : "loop.advisorSetup.workerModel",
              )}
              value={slotKey(current)}
              disabled={
                disabled ||
                checking ||
                saving ||
                error !== "" ||
                catalog !== "ready"
              }
              onChange={(key) => void save(field, key)}
              options={[
                { value: "", label: defaultLabel },
                ...(current && !known
                  ? [
                      {
                        value: slotKey(current),
                        label: label(current),
                        disabled: true,
                      },
                    ]
                  : []),
                ...options,
              ]}
            />
          );
        })}
    </AgentModelDialog>
  );
}
