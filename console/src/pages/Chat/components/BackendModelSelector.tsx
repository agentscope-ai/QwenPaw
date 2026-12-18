import { useEffect, useState } from "react";
import {
  ArrowLeft,
  Check,
  ChevronRight,
  RotateCcw,
  Search,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { HarnessPreferences } from "@/features/session-settings/sessionBackend";
import {
  harnessApi,
  type HarnessModel,
  type HarnessCapabilities,
} from "@/api/modules/harness";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import thinkingStyles from "@/features/thinking/thinking.module.less";
import { harnessModelCatalog } from "@/features/harness/modelCatalog";
import { navigateChoices } from "./SessionBackendChoices";
import styles from "./BackendModelSelector.module.less";

export interface BackendModelSettings {
  backendId: string;
  backendLabel?: string;
  capabilities?: Partial<HarnessCapabilities>;
  disabled?: boolean;
  sessionControl?: {
    values: HarnessPreferences;
    save: (preferences: HarnessPreferences) => Promise<void>;
  };
}

interface ModelOptions {
  key: string;
  models: HarnessModel[];
  error?: string;
}

// Share display names between tabs without starting a CLI to restore a chat.
// Never send cached labels to the plugin. Reopening the picker refreshes them.
const LABEL_LIFETIME = 24 * 60 * 60 * 1000;
function modelLabelHint(key: string, name?: string): string | null {
  try {
    if (name) {
      localStorage.setItem(key, JSON.stringify({ name, time: Date.now() }));
      return name;
    }
    const hint = JSON.parse(localStorage.getItem(key) ?? "null");
    if (typeof hint?.name === "string" && Date.now() - hint.time < LABEL_LIFETIME) {
      return hint.name;
    }
  } catch {
    // Storage can be unavailable in private browsing.
  }
  return null;
}

export function useBackendModelSettings(
  settings: BackendModelSettings | undefined,
  open: boolean,
) {
  const { backendId, capabilities, sessionControl } = settings ?? {};
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { selectedAgent, agents } = useAgentStore();
  const agent = agents.find((item) => item.id === selectedAgent);
  const key = JSON.stringify([selectedAgent, backendId]);
  const [catalog, setCatalog] = useState<ModelOptions>();
  const [retry, setRetry] = useState(0);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState({ key, text: "" });
  const [effortPage, setEffortPage] = useState("");
  const inherited = backendId
    ? agent?.backend_model_defaults?.[backendId]
    : undefined;
  const isAgentHarness = agent?.backend === backendId;
  const agentModel =
    inherited?.model ?? (isAgentHarness ? agent?.backend_model : undefined);
  const modelId = sessionControl?.values.model ?? agentModel;
  const current = catalog?.key === key ? catalog : undefined;
  const catalogModels = harnessModelCatalog(current?.models ?? []);
  const defaultModel = catalogModels.selected(agentModel);
  const model = catalogModels.selected(modelId);
  const inheritedEffort =
    inherited?.reasoning_effort ??
    (isAgentHarness ? agent?.backend_reasoning_effort : undefined);
  const options = capabilities?.reasoning_effort
    ? model?.reasoning_efforts ?? []
    : [];
  const explicitEffort = sessionControl?.values.reasoning_effort;
  // The catalog describes the model recommendation. Omitting effort lets
  // the CLI use its own configuration, which can differ from that value.
  const effort = explicitEffort ?? inheritedEffort;
  const follow = inheritedEffort
    ? t("harnessSettings.agentEffort", { level: inheritedEffort })
    : t("harnessSettings.followEffort", {
        name: settings?.backendLabel ?? backendId,
      });
  const labelKey = JSON.stringify([
    "harness-model-label",
    key,
    modelId ?? null,
  ]);
  const label =
    model?.name ??
    (backendId && (!current || current.error)
      ? modelLabelHint(labelKey)
      : null) ??
    (backendId === "claude-agent" && modelId && /^(opus|sonnet|haiku)$/.test(modelId)
      ? modelId[0].toUpperCase() + modelId.slice(1)
      : modelId) ??
    t("agent.backend.defaultBadge");
  useEffect(() => {
    if (model?.name) modelLabelHint(labelKey, model.name);
  }, [labelKey, model?.name]);
  const query = search.key === key ? search.text : "";
  const filtered = catalogModels.choices.filter((item) =>
    [
      item.name,
      item.id,
      item === catalogModels.recommended ? t("agent.backend.defaultBadge") : "",
    ]
      .join(" ")
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  const locked = settings?.disabled || saving;
  const pageKey = JSON.stringify([key, model?.id]);

  useEffect(() => {
    if (!open || !backendId) return;
    let active = true;
    setSearch({ key, text: "" });
    setEffortPage("");
    setCatalog(undefined);
    harnessApi.listModels(backendId).then(
      (result) => {
        if (!active) return;
        setCatalog({ key, models: result.models });
        if (result.message) message.warning(result.message);
      },
      (error) => {
        if (active) setCatalog({ key, models: [], error: String(error) });
      },
    );
    return () => {
      active = false;
    };
  }, [open, backendId, key, message, retry]);

  async function save(change: HarnessPreferences) {
    if (!sessionControl || locked) return;
    setSaving(true);
    try {
      await sessionControl.save(change);
      if (
        "model" in change &&
        explicitEffort &&
        change.reasoning_effort === null
      ) {
        message.warning(
          t("harnessSettings.effortReset", { level: explicitEffort }),
        );
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  }
  function choice(
    id: string,
    name: string,
    selected: boolean,
    change: HarnessPreferences,
    badge?: string,
  ) {
    return (
      <button
        key={id}
        type="button"
        aria-label={badge ? name : undefined}
        aria-description={badge}
        aria-pressed={selected}
        aria-disabled={locked}
        onClick={() => void save(change)}
      >
        <span>{name}</span>
        {badge && <small className={styles.defaultBadge}>{badge}</small>}
        {selected && <Check size={14} />}
      </button>
    );
  }
  const selectModel = (id: string | null): HarnessPreferences => {
    const next = catalogModels.selected(id ?? agentModel);
    const reset =
      capabilities?.reasoning_effort &&
      explicitEffort &&
      (next?.id !== model?.id || id === null) &&
      !next?.reasoning_efforts?.includes(explicitEffort);
    return {
      model: id,
      // Resetting to the Agent model clears effort on the server by
      // default. Preserve an explicitly selected, compatible level.
      ...(reset
        ? { reasoning_effort: null }
        : id === null && explicitEffort
        ? { reasoning_effort: explicitEffort }
        : {}),
    };
  };
  const resetLabel = [
    agentModel
      ? t("agent.backend.modelDefault")
      : t("thinkingControl.resetModel"),
    defaultModel?.name ?? agentModel,
  ]
    .filter(Boolean)
    .join(" · ");
  const panel = !sessionControl ? (
    <div className={styles.fallback}>
      <span>{label}</span>
      <Link to="/agents">{t("agent.backend.manageAgentModel")}</Link>
    </div>
  ) : (
    <div
      className={styles.columns}
      data-effort={options.length > 0}
      data-effort-page={effortPage === pageKey}
    >
      <div className={styles.models}>
        <div className={styles.search}>
          <Search size={15} aria-hidden="true" />
          <input
            type="search"
            aria-label={t("modelSelector.searchModels")}
            placeholder={t("modelSelector.searchModels")}
            value={query}
            onChange={(event) => setSearch({ key, text: event.target.value })}
          />
          {sessionControl.values.model && (
            <button
              type="button"
              className={thinkingStyles.iconButton}
              title={resetLabel}
              aria-label={resetLabel}
              disabled={locked}
              onClick={() => void save(selectModel(null))}
            >
              <RotateCcw size={15} aria-hidden="true" />
            </button>
          )}
        </div>
        {!current ? (
          <p role="status">{t("common.loading")}</p>
        ) : current.error ? (
          <p role="alert">
            {current.error}{" "}
            <button
              type="button"
              onClick={() => setRetry((value) => value + 1)}
            >
              {t("common.retry")}
            </button>
          </p>
        ) : (
          <div
            className={styles.choices}
            role="group"
            aria-label={t("agent.model")}
            onKeyDown={navigateChoices}
          >
            {filtered.map((item) =>
              choice(
                item.id,
                item.name,
                model?.id === item.id,
                selectModel(item.id),
                item === catalogModels.recommended
                  ? t("agent.backend.defaultBadge")
                  : undefined,
              ),
            )}
            {modelId && !model && (
              <p role="status">
                {t("harnessSettings.unavailableModel", { name: modelId })}
              </p>
            )}
            {!filtered.length && (
              <p role="status">
                {t(
                  query
                    ? "modelSelector.noModelsFound"
                    : "harnessSettings.emptyModels",
                )}
              </p>
            )}
          </div>
        )}
        {options.length > 0 && (
          <button
            type="button"
            className={styles.effortOpen}
            onClick={(event) => {
              const region = event.currentTarget.closest("[data-effort]");
              setEffortPage(pageKey);
              requestAnimationFrame(
                () =>
                  region
                    ?.querySelector<HTMLButtonElement>("[data-effort-back]")
                    ?.focus(),
              );
            }}
          >
            {t("agent.backend.reasoningEffort")} · {explicitEffort ?? follow}{" "}
            <ChevronRight size={14} />
          </button>
        )}
      </div>
      {options.length > 0 && (
        <div className={styles.efforts}>
          <button
            type="button"
            data-effort-back
            className={styles.back}
            onClick={(event) => {
              const region = event.currentTarget.closest("[data-effort]");
              setEffortPage("");
              requestAnimationFrame(
                () =>
                  region
                    ?.querySelector<HTMLButtonElement>(`.${styles.effortOpen}`)
                    ?.focus(),
              );
            }}
          >
            <ArrowLeft size={14} />
            {t("common.back")}
          </button>
          <div className={`${styles.caption} ${styles.effortCaption}`}>
            {t("agent.backend.reasoningEffort")}
          </div>
          <div
            className={styles.choices}
            role="group"
            aria-label={t("agent.backend.reasoningEffort")}
            onKeyDown={navigateChoices}
          >
            {choice("inherit", follow, !explicitEffort, {
              reasoning_effort: null,
            })}
            {options.map((level) =>
              choice(level, level, explicitEffort === level, {
                reasoning_effort: level,
              }),
            )}
          </div>
        </div>
      )}
    </div>
  );
  return {
    label,
    effort: capabilities?.reasoning_effort ? effort : undefined,
    panel,
  };
}
