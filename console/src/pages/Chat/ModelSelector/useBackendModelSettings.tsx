import { useEffect, useRef, useState, type MouseEvent } from "react";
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
import { agentsApi } from "@/api/modules/agents";
import {
  harnessApi,
  type HarnessModel,
  type HarnessCapabilities,
} from "@/api/modules/harness";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import thinkingStyles from "@/features/thinking/thinking.module.less";
import {
  findHarnessModel,
  harnessModelChoices,
} from "@/features/harness/modelCatalog";
import { navigateChoices } from "./SessionBackendChoices";
import styles from "./SessionModelPicker.module.less";

export interface BackendModelSettings {
  backendId: string;
  capabilities?: Partial<HarnessCapabilities>;
  disabled?: boolean;
  sessionControl?: {
    values: HarnessPreferences;
    save: (preferences: HarnessPreferences) => Promise<void>;
  };
}

interface ModelOptions {
  models: HarnessModel[];
  error?: string;
}

// Share display names between tabs without starting a CLI to restore a chat.
// Never send cached labels to the plugin. Reopening the picker refreshes them.
const LABEL_LIFETIME = 24 * 60 * 60 * 1000;
function modelLabelHint(key: string, name?: string, defaultEffort?: string) {
  try {
    if (name) {
      localStorage.setItem(
        key,
        JSON.stringify({ name, defaultEffort, time: Date.now() }),
      );
      return null;
    }
    const hint = JSON.parse(localStorage.getItem(key) ?? "null");
    if (
      typeof hint?.name === "string" &&
      Date.now() - hint.time < LABEL_LIFETIME
    ) {
      return {
        name: hint.name as string,
        defaultEffort:
          typeof hint.defaultEffort === "string"
            ? hint.defaultEffort
            : undefined,
      };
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
  const { backendId, capabilities } = settings ?? {};
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { selectedAgent, agents, updateAgent } = useAgentStore();
  const agent = agents.find((item) => item.id === selectedAgent);
  const key = JSON.stringify([selectedAgent, backendId]);
  const [catalogs, setCatalogs] = useState<
    Record<string, ModelOptions | undefined>
  >({});
  const requests = useRef(
    new Map<string, ReturnType<typeof harnessApi.listModels>>(),
  );
  const [retry, setRetry] = useState(0);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState({ key, text: "" });
  const [effortPage, setEffortPage] = useState("");
  const inherited = backendId
    ? agent?.backend_model_defaults?.[backendId]
    : undefined;
  const isAgentHarness = agent?.backend === backendId;
  // A chat that keeps no settings of its own edits the Agent's model, which
  // has no default above it.
  const editsAgent = !settings?.sessionControl && isAgentHarness;
  const sessionControl =
    settings?.sessionControl ??
    (editsAgent
      ? {
          values: {
            model: agent?.backend_model,
            reasoning_effort: agent?.backend_reasoning_effort,
          },
          // Model and level are saved together, as they always were: one
          // page cannot join its level to a model chosen in another.
          save: async (change: HarnessPreferences) => {
            const {
              model = agent?.backend_model ?? null,
              reasoning_effort = agent?.backend_reasoning_effort ?? null,
            } = change;
            const takesEffort = capabilities?.reasoning_effort;
            await agentsApi.updateBackendSettings(selectedAgent, {
              model,
              ...(takesEffort && { reasoning_effort }),
            });
            updateAgent(selectedAgent, {
              backend_model: model,
              ...(takesEffort && {
                backend_reasoning_effort: reasoning_effort,
              }),
            });
          },
        }
      : undefined);
  const agentModel = editsAgent
    ? undefined
    : inherited?.model ?? (isAgentHarness ? agent?.backend_model : undefined);
  const modelId = sessionControl?.values.model ?? agentModel;
  const current = catalogs[key];
  const models = current?.models ?? [];
  const recommended = findHarnessModel(models);
  const defaultModel = findHarnessModel(models, agentModel);
  const model = findHarnessModel(models, modelId);
  const agentEffort =
    capabilities?.reasoning_effort && !editsAgent
      ? inherited?.reasoning_effort ??
        (isAgentHarness ? agent?.backend_reasoning_effort : undefined)
      : undefined;
  // The Agent's level is only inherited together with the Agent's model.
  const inheritedEffort = modelId === agentModel ? agentEffort : undefined;
  const options = capabilities?.reasoning_effort
    ? model?.reasoning_efforts ?? []
    : [];
  const explicitEffort = sessionControl?.values.reasoning_effort;
  const supported = (levels: (string | null | undefined)[]) =>
    levels.find((level) => level && options.includes(level)) ?? undefined;
  const defaultEffort = supported([
    inheritedEffort,
    model?.default_reasoning_effort,
  ]);
  const effort = supported([explicitEffort, defaultEffort]);
  // With no default above it, the Agent marks only a level it saved. The
  // choice that clears the level is marked otherwise.
  const markedEffort = editsAgent ? supported([explicitEffort]) : effort;
  const defaultLabel = t("agent.backend.defaultBadge");
  const labelKey = JSON.stringify([
    "harness-model-label",
    key,
    modelId ?? null,
  ]);
  const hint =
    backendId && (!current || current.error) ? modelLabelHint(labelKey) : null;
  const label =
    model?.name ??
    hint?.name ??
    (backendId === "claude-agent" &&
    modelId &&
    /^(opus|sonnet|haiku)$/.test(modelId)
      ? modelId[0].toUpperCase() + modelId.slice(1)
      : modelId) ??
    defaultLabel;
  // Cache only the model default. A chat's override stays in its own settings.
  const modelDefault = options.find(
    (level) => level === model?.default_reasoning_effort,
  );
  useEffect(() => {
    if (model?.name) modelLabelHint(labelKey, model.name, modelDefault);
  }, [labelKey, model?.name, modelDefault]);
  const query = search.key === key ? search.text : "";
  const defaultBadge = (item: HarnessModel) =>
    item === recommended ? defaultLabel : undefined;
  const filtered = harnessModelChoices(models).filter((item) =>
    [item.name, item.id, defaultBadge(item)]
      .join(" ")
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  const locked = settings?.disabled || saving;
  const pageKey = JSON.stringify([key, model?.id]);
  // An Agent without a saved model gets the recommended one, so its models
  // are also listed once before the panel opens.
  const needsModel = Boolean(backendId) && editsAgent && !modelId;
  const listing = open || (needsModel && !current);

  useEffect(() => {
    // List models once per visited Harness while open. Reopening refreshes
    // the list in place, without starting CLIs for unselected Harnesses.
    const loads = requests.current;
    if (!listing) {
      loads.clear();
      return;
    }
    if (!backendId) return;
    let active = true;
    setSearch({ key, text: "" });
    setEffortPage("");
    setCatalogs((prev) =>
      prev[key]?.error ? { ...prev, [key]: undefined } : prev,
    );
    const request = loads.get(key) ?? harnessApi.listModels(backendId);
    loads.set(key, request);
    request.then(
      (result) => {
        if (!active) return;
        setCatalogs((prev) => ({ ...prev, [key]: { models: result.models } }));
        if (result.message) message.warning(result.message);
      },
      (error) => {
        if (loads.get(key) === request) loads.delete(key);
        if (active)
          setCatalogs((prev) => ({
            ...prev,
            [key]: { models: [], error: String(error) },
          }));
      },
    );
    return () => {
      active = false;
    };
  }, [listing, backendId, key, message, retry]);

  async function save(change: HarnessPreferences) {
    if (!sessionControl || locked || !Object.keys(change).length) return;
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
  // A narrow panel shows models and effort one at a time. Focus follows.
  function turnPage(
    event: MouseEvent<HTMLElement>,
    page: string,
    target: string,
  ) {
    const region = event.currentTarget.closest("[data-effort]");
    setEffortPage(page);
    requestAnimationFrame(
      () => region?.querySelector<HTMLButtonElement>(target)?.focus(),
    );
  }
  const selectModel = (id: string | null): HarnessPreferences => {
    const next = findHarnessModel(models, id ?? agentModel);
    // The Agent's model is saved with that model's own default level.
    // Selecting its saved model again changes nothing, so its level stays.
    if (editsAgent)
      return id === modelId
        ? {}
        : {
            model: id,
            ...(capabilities?.reasoning_effort && {
              reasoning_effort: (id && next?.default_reasoning_effort) || null,
            }),
          };
    // Nor does selecting the model that the chat saved itself: its level
    // stays, also one that was cleared.
    if (id && id === sessionControl?.values.model) return {};
    const inherits = (id ?? agentModel) === agentModel;
    const level = explicitEffort ?? (inherits ? undefined : agentEffort);
    if (level && next?.reasoning_efforts?.includes(level))
      return { model: id, reasoning_effort: level };
    return { model: id, ...(explicitEffort && { reasoning_effort: null }) };
  };
  // Save the recommended model for an Agent that has none: once per Agent
  // and Harness, so clearing it in this panel does not select it again.
  const autoSelected = useRef("");
  useEffect(() => {
    const first = recommended ?? models[0];
    if (!needsModel || locked || !first || autoSelected.current === key) return;
    autoSelected.current = key;
    void save(selectModel(first.id));
  });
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
        {/* These choices change the Agent itself, not this chat alone. */}
        {editsAgent && (
          <div className={styles.caption}>
            {t("agent.backend.chatModelHint")}
          </div>
        )}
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
                defaultBadge(item),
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
            onClick={(event) => turnPage(event, pageKey, "[data-effort-back]")}
          >
            {t("agent.backend.reasoningEffort")} · {effort ?? defaultLabel}{" "}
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
            onClick={(event) => turnPage(event, "", `.${styles.effortOpen}`)}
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
            {(editsAgent || !defaultEffort) &&
              choice("inherit", defaultLabel, !markedEffort, {
                reasoning_effort: null,
              })}
            {options.map((level) =>
              choice(
                level,
                level,
                markedEffort === level,
                // A chat clears its own level on the default one. The Agent
                // saves the level itself.
                {
                  reasoning_effort:
                    level === defaultEffort && !editsAgent ? null : level,
                },
                level === defaultEffort ? defaultLabel : undefined,
              ),
            )}
          </div>
        </div>
      )}
    </div>
  );
  return {
    label,
    effort: capabilities?.reasoning_effort
      ? current && !current.error
        ? effort
        : explicitEffort ?? inheritedEffort ?? hint?.defaultEffort
      : undefined,
    panel,
  };
}
