import { ModelChoice } from "./ModelChoice";
import { modelSlotLabel } from "./modelSelectorModels";
import { ThinkingControl } from "@/features/thinking/ThinkingControl";
import type {
  ThinkingPreference,
  ThinkingControlSpec,
} from "@/features/thinking/types";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  LoaderCircle,
  Save,
  Settings2,
  RotateCcw,
} from "lucide-react";
import { Switch, Select } from "antd";
import { useTranslation } from "react-i18next";

import { agentsApi } from "@/api/modules/agents";
import type {
  AgentProfileConfig,
  FallbackPolicyConfig,
  ModelInfo,
  ModelSlotConfig,
} from "@/api/types";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAutoSave } from "@/hooks/useAutoSave";
import { useSettingsSearchRequest } from "@/pages/SettingsCenter/SettingsSearchRequest";

import styles from "./index.module.less";

interface SettingsProvider {
  id: string;
  name: string;
  models: ModelInfo[];
}

interface AgentModelSettingsProps {
  expanded?: boolean;
  agentId?: string;
  providers: SettingsProvider[];
  decisionProviders?: SettingsProvider[];
  activeProviderId?: string;
  activeModelId?: string;
  showThinking?: boolean;
  initialConfig?: Pick<
    AgentProfileConfig,
    | "fallback_models"
    | "fallback_policy"
    | "subagent_model"
    | "thinking_level"
    | "thinking_budget"
  >;
  draftResetToken?: number;
  onDraftChange?: (
    settings: Pick<
      AgentProfileConfig,
      | "fallback_models"
      | "fallback_policy"
      | "subagent_model"
      | "thinking_level"
      | "thinking_budget"
    >,
  ) => void;
  surface?: "default" | "settings";
  autoSave?: boolean;
}

interface ModelOption {
  key: string;
  label: string;
  providerId: string;
  modelId: string;
  supportsThinking: boolean;
  thinkingControl?: ThinkingControlSpec | null;
}

const EMPTY_KEY = "";

/** Cooldown (base, max) presets; unrecognized API pairs display as custom. */
const COOLDOWN_PRESETS = [
  {
    value: "short",
    labelKey: "modelSelector.cooldownShort",
    baseSeconds: 30,
    maxSeconds: 600,
  },
  {
    value: "standard",
    labelKey: "modelSelector.cooldownStandard",
    baseSeconds: 60,
    maxSeconds: 3600,
  },
  {
    value: "long",
    labelKey: "modelSelector.cooldownLong",
    baseSeconds: 300,
    maxSeconds: 21600,
  },
] as const;

const CUSTOM_COOLDOWN = "custom";
const STANDARD_COOLDOWN = COOLDOWN_PRESETS[1];
const DEFAULT_COOLDOWN: CooldownDuration = {
  baseSeconds: STANDARD_COOLDOWN.baseSeconds,
  maxSeconds: STANDARD_COOLDOWN.maxSeconds,
};

type CooldownDuration = { baseSeconds: number; maxSeconds: number };

function formatSeconds(seconds: number): string {
  if (seconds === 0) return "0s";
  if (seconds % 3600 === 0) return `${seconds / 3600}h`;
  if (seconds % 60 === 0) return `${seconds / 60}m`;
  return `${seconds}s`;
}

function slotKey(providerId: string, modelId: string): string {
  return `${providerId}:${modelId}`;
}

function supportsThinking(_provider: SettingsProvider, model: ModelInfo) {
  return model.supports_agent_thinking === true;
}

export function AgentModelSettings({
  agentId,
  expanded = false,
  providers,
  decisionProviders,
  activeProviderId,
  activeModelId,
  showThinking = true,
  initialConfig,
  draftResetToken,
  onDraftChange,
  surface = "default",
  autoSave = false,
}: AgentModelSettingsProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [open, setOpen] = useState(!agentId);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [config, setConfig] = useState<AgentProfileConfig | null>(null);
  const searchRequest = useSettingsSearchRequest("agent-config");
  const [fallbackEnabled, setFallbackEnabled] = useState(true);
  const [fallbackKeys, setFallbackKeys] = useState<string[]>([]);
  const [cooldownEnabled, setCooldownEnabled] = useState(true);
  const [cooldownDuration, setCooldownDuration] =
    useState<CooldownDuration>(DEFAULT_COOLDOWN);
  const [subagentKey, setSubagentKey] = useState(EMPTY_KEY);
  const [decisionModel, setDecisionModel] = useState<ModelSlotConfig | null>(
    null,
  );
  const [thinking, setThinking] = useState<ThinkingPreference>({
    level: "inherit",
  });
  const loadRevision = useRef(0);
  const saveRevision = useRef(0);
  const configAgentId = useRef<string | null>(null);
  const agentIdRef = useRef(agentId);
  agentIdRef.current = agentId;
  const bodyId = useId();
  const draftTokenRef = useRef<number | undefined>();

  const options = useMemo<ModelOption[]>(
    () =>
      providers.flatMap((provider) =>
        provider.models.map((model) => ({
          key: slotKey(provider.id, model.id),
          label: `${provider.name} / ${model.name || model.id}`,
          providerId: provider.id,
          modelId: model.id,
          supportsThinking: supportsThinking(provider, model),
          thinkingControl: model.thinking_control,
        })),
      ),
    [providers],
  );
  const optionByKey = useMemo(
    () => new Map(options.map((option) => [option.key, option])),
    [options],
  );
  const slotByKey = useMemo(() => {
    const slots = new Map<string, ModelSlotConfig>();
    options.forEach((option) => {
      slots.set(option.key, {
        provider_id: option.providerId,
        model: option.modelId,
      });
    });
    (config?.fallback_models ?? []).forEach((slot) => {
      slots.set(slotKey(slot.provider_id, slot.model), slot);
    });
    if (config?.subagent_model) {
      slots.set(
        slotKey(config.subagent_model.provider_id, config.subagent_model.model),
        config.subagent_model,
      );
    }
    return slots;
  }, [config, options]);
  const cooldownPreset =
    COOLDOWN_PRESETS.find(
      (preset) =>
        preset.baseSeconds === cooldownDuration.baseSeconds &&
        preset.maxSeconds === cooldownDuration.maxSeconds,
    )?.value ?? CUSTOM_COOLDOWN;
  const cooldownOptions = useMemo(() => {
    const items: Array<{ value: string; label: string }> = COOLDOWN_PRESETS.map(
      (preset) => ({
        value: preset.value,
        label: t(preset.labelKey),
      }),
    );
    if (cooldownPreset === CUSTOM_COOLDOWN) {
      items.push({
        value: CUSTOM_COOLDOWN,
        label: t("modelSelector.cooldownCustom", {
          base: formatSeconds(cooldownDuration.baseSeconds),
          max: formatSeconds(cooldownDuration.maxSeconds),
        }),
      });
    }
    return items;
  }, [cooldownPreset, cooldownDuration, t]);
  const activeOption = optionByKey.get(
    slotKey(activeProviderId ?? "", activeModelId ?? ""),
  );
  const thinkingSupported = activeOption?.supportsThinking ?? false;
  function applyConfig(next: AgentProfileConfig, targetAgentId: string): void {
    configAgentId.current = targetAgentId;
    setConfig(next);
    setDecisionModel(next.decision_model ?? null);
    setFallbackEnabled(next.fallback_policy?.enabled ?? true);
    setFallbackKeys(
      (next.fallback_models ?? []).map((slot) =>
        slotKey(slot.provider_id, slot.model),
      ),
    );
    const policy = next.fallback_policy;
    setCooldownEnabled(policy?.cooldown_enabled ?? true);
    setCooldownDuration({
      baseSeconds:
        policy?.cooldown_base_seconds ?? DEFAULT_COOLDOWN.baseSeconds,
      maxSeconds: policy?.cooldown_max_seconds ?? DEFAULT_COOLDOWN.maxSeconds,
    });
    setSubagentKey(
      next.subagent_model
        ? slotKey(next.subagent_model.provider_id, next.subagent_model.model)
        : EMPTY_KEY,
    );
    setThinking({
      level: next.thinking_level ?? "inherit",
      budget_tokens: next.thinking_budget,
    });
  }

  useEffect(() => {
    if (agentId) return;
    if (draftTokenRef.current === draftResetToken && config) return;
    draftTokenRef.current = draftResetToken;
    applyConfig(
      {
        id: "draft",
        name: "",
        ...initialConfig,
      } as AgentProfileConfig,
      "draft",
    );
    setOpen(true);
  }, [agentId, config, draftResetToken, initialConfig]);

  useEffect(() => {
    if (!agentId) return;
    loadRevision.current += 1;
    saveRevision.current += 1;
    configAgentId.current = null;
    setConfig(null);
    setLoadError(null);
    setLoading(false);
    setSaving(false);
    setOpen(false);
  }, [agentId]);

  const loadConfig = async (force = false) => {
    if (!agentId) return;
    if ((!force && config) || loading) return;
    const targetAgentId = agentId;
    const revision = ++loadRevision.current;
    setLoadError(null);
    setLoading(true);
    try {
      const next = await agentsApi.getAgent(targetAgentId);
      if (revision !== loadRevision.current || targetAgentId !== agentId) {
        return;
      }
      applyConfig(next, targetAgentId);
    } catch (error) {
      if (revision !== loadRevision.current || targetAgentId !== agentId) {
        return;
      }
      const text =
        error instanceof Error
          ? error.message
          : t("modelSelector.agentSettingsLoadFailed");
      setLoadError(text);
      message.error(text);
    } finally {
      if (revision === loadRevision.current && targetAgentId === agentId) {
        setLoading(false);
      }
    }
  };

  const toggleOpen = async () => {
    const next = !open;
    setOpen(next);
    if (next) await loadConfig(true);
  };

  useEffect(() => {
    if (expanded && agentId) {
      setOpen(true);
      void loadConfig(true);
    }
    // Loading is keyed to the expansion mode and agent identity. Depending on
    // loadConfig would reload after applyConfig updates its closed-over state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expanded, agentId]);
  const pickSlot = (slot: ModelSlotConfig) => {
    const key = slotKey(slot.provider_id, slot.model);
    slotByKey.set(key, slot);
    return key;
  };
  function buildFallbackPolicy(
    enabled: boolean,
    nextCooldownEnabled: boolean,
    duration: CooldownDuration,
  ): FallbackPolicyConfig {
    return {
      ...config?.fallback_policy,
      enabled,
      target_scope: config?.fallback_policy?.target_scope ?? "configured",
      cooldown_enabled: nextCooldownEnabled,
      cooldown_base_seconds: duration.baseSeconds,
      cooldown_max_seconds: duration.maxSeconds,
    };
  }
  function notifyDraft({
    fallbackEnabled: nextFallbackEnabled = fallbackEnabled,
    fallbackKeys: nextFallbackKeys = fallbackKeys,
    cooldownEnabled: nextCooldownEnabled = cooldownEnabled,
    cooldownDuration: nextCooldownDuration = cooldownDuration,
    subagentKey: nextSubagentKey = subagentKey,
    thinking: nextThinking = thinking,
  }: {
    fallbackEnabled?: boolean;
    fallbackKeys?: string[];
    cooldownEnabled?: boolean;
    cooldownDuration?: CooldownDuration;
    subagentKey?: string;
    thinking?: ThinkingPreference;
  } = {}): void {
    if (agentId || !onDraftChange || !config) return;
    const fallbackModels = nextFallbackKeys.flatMap((key) => {
      const slot = slotByKey.get(key);
      return slot ? [slot] : [];
    });
    onDraftChange({
      fallback_models: fallbackModels,
      fallback_policy: buildFallbackPolicy(
        nextFallbackEnabled,
        nextCooldownEnabled,
        nextCooldownDuration,
      ),
      subagent_model: slotByKey.get(nextSubagentKey) ?? null,
      thinking_level: nextThinking.level,
      thinking_budget: nextThinking.budget_tokens ?? null,
    });
  }

  const save = async (automatic = false) => {
    if (!agentId || !config || configAgentId.current !== agentId) {
      return false;
    }
    const targetAgentId = agentId;
    const revision = ++saveRevision.current;
    setSaving(true);
    try {
      const fallbackModels = fallbackKeys.flatMap((key) => {
        const slot = slotByKey.get(key);
        return slot ? [slot] : [];
      });
      const subagentSlot = slotByKey.get(subagentKey);
      const settings = {
        ...(decisionProviders ? { decision_model: decisionModel } : {}),
        fallback_models: fallbackModels,
        fallback_policy: buildFallbackPolicy(
          fallbackEnabled,
          cooldownEnabled,
          cooldownDuration,
        ),
        subagent_model: subagentSlot ?? null,
        ...(showThinking && thinkingSupported
          ? {
              thinking_level: thinking.level,
              thinking_budget: thinking.budget_tokens ?? null,
            }
          : {}),
      };
      const updated = await agentsApi.updateModelSettings(
        targetAgentId,
        settings,
      );
      if (
        revision !== saveRevision.current ||
        targetAgentId !== agentIdRef.current
      ) {
        return;
      }
      applyConfig(updated, targetAgentId);
      if (!automatic) {
        message.success(t("modelSelector.agentSettingsSaved"));
      }
      return true;
    } catch (error) {
      if (
        revision !== saveRevision.current ||
        targetAgentId !== agentIdRef.current
      ) {
        return false;
      }
      if (automatic) throw error;
      message.error(
        error instanceof Error
          ? error.message
          : t("modelSelector.agentSettingsSaveFailed"),
      );
      return false;
    } finally {
      if (revision === saveRevision.current) {
        setSaving(false);
      }
    }
  };
  const { schedule: scheduleAutoSave } = useAutoSave(
    () => save(true),
    1000,
    autoSave,
  );

  const schedulePersistence = () => {
    if (autoSave && agentId) scheduleAutoSave();
  };

  return (
    <section
      className={styles.agentModelSettings}
      data-surface={surface}
      data-auto-save={autoSave}
    >
      {!expanded && (
        <button
          type="button"
          className={styles.agentSettingsToggle}
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={toggleOpen}
        >
          <Settings2 size={14} />
          <span>{t("modelSelector.agentModelSettings")}</span>
          {open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </button>
      )}
      {open && (
        <div id={bodyId} className={styles.agentSettingsBody}>
          {loading ? (
            <div className={styles.settingsStatus} role="status">
              <LoaderCircle size={16} className={styles.spinning} />
              <span>{t("modelSelector.loadingAgentSettings")}</span>
            </div>
          ) : loadError || !config ? (
            <div className={styles.settingsError} role="alert">
              <span>
                {loadError ?? t("modelSelector.agentSettingsLoadFailed")}
              </span>
              <button type="button" onClick={() => void loadConfig()}>
                {t("modelSelector.retry")}
              </button>
            </div>
          ) : (
            <>
              {showThinking &&
                (surface === "settings" ? (
                  <div
                    className={`${styles.settingLine} ${styles.thinkingSettingLine}`}
                  >
                    <span>{t("thinkingControl.title")}</span>
                    <ThinkingControl
                      tone="quiet"
                      control={
                        activeOption?.thinkingControl ?? {
                          kind: "unknown",
                          efforts: [],
                          supports_off: false,
                        }
                      }
                      value={thinking}
                      onChange={(next) => {
                        setThinking(next);
                        notifyDraft({ thinking: next });
                        schedulePersistence();
                      }}
                      disabled={saving}
                    />
                  </div>
                ) : (
                  <ThinkingControl
                    tone="default"
                    control={
                      activeOption?.thinkingControl ?? {
                        kind: "unknown",
                        efforts: [],
                        supports_off: false,
                      }
                    }
                    value={thinking}
                    onChange={(next) => {
                      setThinking(next);
                      notifyDraft({ thinking: next });
                      schedulePersistence();
                    }}
                    disabled={saving}
                  />
                ))}
              <div className={styles.settingLine}>
                <span data-settings-target="modelSelector.subagentModel">
                  {t("modelSelector.subagentModel")}
                </span>
                <ModelChoice
                  ariaLabel={t("modelSelector.subagentModel")}
                  value={slotByKey.get(subagentKey)}
                  label={
                    optionByKey.get(subagentKey)?.label ??
                    (subagentKey || t("modelSelector.sameAsPrimary"))
                  }
                  disabled={saving}
                  onChange={(slot) => {
                    const key = pickSlot(slot);
                    setSubagentKey(key);
                    notifyDraft({ subagentKey: key });
                    schedulePersistence();
                  }}
                />
                <button
                  type="button"
                  aria-label={t("modelSelector.sameAsPrimary")}
                  disabled={!subagentKey || saving}
                  onClick={() => {
                    setSubagentKey(EMPTY_KEY);
                    notifyDraft({ subagentKey: EMPTY_KEY });
                    schedulePersistence();
                  }}
                >
                  <RotateCcw size={15} />
                </button>
              </div>
              {decisionProviders && (
                <div className={styles.settingLine}>
                  <span data-settings-target="models.defaultDecisionModel">
                    {t("models.defaultDecisionModel")}
                  </span>
                  <ModelChoice
                    ariaLabel={t("models.defaultDecisionModel")}
                    modelType="decision"
                    value={decisionModel}
                    label={
                      modelSlotLabel(decisionProviders, decisionModel) ??
                      t("modelSelector.noFallback")
                    }
                    disabled={saving}
                    resetOption={{
                      label: t("modelSelector.noFallback"),
                      onReset: () => {
                        setDecisionModel(null);
                        schedulePersistence();
                      },
                    }}
                    onChange={(slot) => {
                      setDecisionModel(slot);
                      schedulePersistence();
                    }}
                  />
                </div>
              )}
              <div className={styles.settingLine}>
                <span data-settings-target="modelSelector.enableFallback">
                  {t("modelSelector.enableFallback")}
                </span>
                <Switch
                  aria-label={t("modelSelector.enableFallback")}
                  size="small"
                  checked={fallbackEnabled}
                  disabled={saving}
                  onChange={(next) => {
                    setFallbackEnabled(next);
                    notifyDraft({ fallbackEnabled: next });
                    schedulePersistence();
                  }}
                />
              </div>
              {!fallbackEnabled &&
                (searchRequest?.targetId === "modelSelector.chooseFallback" ||
                  searchRequest?.targetId === "modelSelector.cooldownEnabled" ||
                  searchRequest?.targetId ===
                    "modelSelector.cooldownDuration") && (
                  <p
                    role="status"
                    data-settings-target={searchRequest.targetId}
                  >
                    {t(
                      "settingsCenter.searchEnableFallback",
                      "Enable fallback models to configure the fallback list.",
                    )}
                  </p>
                )}
              <div
                data-settings-target={
                  fallbackEnabled ? "modelSelector.chooseFallback" : undefined
                }
              >
                {fallbackEnabled &&
                  (fallbackKeys.length ? fallbackKeys : [EMPTY_KEY]).map(
                    (key, index) => (
                      <div className={styles.settingLine} key={index}>
                        <span>{t("modelSelector.chooseFallback")}</span>
                        <ModelChoice
                          ariaLabel={t("modelSelector.chooseFallback")}
                          value={slotByKey.get(key)}
                          label={
                            optionByKey.get(key)?.label ??
                            (key || t("modelSelector.chooseFallback"))
                          }
                          disabled={saving}
                          onChange={(slot) => {
                            const keys = [...fallbackKeys];
                            keys[index] = pickSlot(slot);
                            setFallbackKeys(keys);
                            setFallbackEnabled(true);
                            notifyDraft({
                              fallbackKeys: keys,
                              fallbackEnabled: true,
                            });
                            schedulePersistence();
                          }}
                        />
                      </div>
                    ),
                  )}
              </div>
              {fallbackEnabled && (
                <div
                  className={styles.settingLine}
                  data-settings-target={
                    !cooldownEnabled &&
                    searchRequest?.targetId === "modelSelector.cooldownDuration"
                      ? "modelSelector.cooldownDuration"
                      : undefined
                  }
                >
                  <span data-settings-target="modelSelector.cooldownEnabled">
                    {t("modelSelector.cooldownEnabled")}
                  </span>
                  <Switch
                    aria-label={t("modelSelector.cooldownEnabled")}
                    size="small"
                    checked={cooldownEnabled}
                    disabled={saving}
                    onChange={(next) => {
                      setCooldownEnabled(next);
                      notifyDraft({ cooldownEnabled: next });
                      schedulePersistence();
                    }}
                  />
                </div>
              )}
              {fallbackEnabled && cooldownEnabled && (
                <div className={styles.settingLine}>
                  <span data-settings-target="modelSelector.cooldownDuration">
                    {t("modelSelector.cooldownDuration")}
                  </span>
                  <Select
                    aria-label={t("modelSelector.cooldownDuration")}
                    size="small"
                    value={cooldownPreset}
                    disabled={saving}
                    options={cooldownOptions}
                    onChange={(next) => {
                      const preset = COOLDOWN_PRESETS.find(
                        (item) => item.value === next,
                      );
                      if (!preset) return;
                      const duration = {
                        baseSeconds: preset.baseSeconds,
                        maxSeconds: preset.maxSeconds,
                      };
                      setCooldownDuration(duration);
                      notifyDraft({ cooldownDuration: duration });
                      schedulePersistence();
                    }}
                  />
                </div>
              )}
              {agentId && !autoSave && (
                <button
                  type="button"
                  className={styles.saveAgentSettings}
                  aria-label={t(
                    showThinking
                      ? "common.save"
                      : "modelSelector.saveAgentSettings",
                  )}
                  disabled={saving}
                  onClick={() => void save()}
                >
                  {saving ? (
                    <LoaderCircle size={14} className={styles.spinning} />
                  ) : (
                    <Save size={14} />
                  )}
                  {t(
                    showThinking
                      ? "common.save"
                      : "modelSelector.saveAgentSettings",
                  )}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
