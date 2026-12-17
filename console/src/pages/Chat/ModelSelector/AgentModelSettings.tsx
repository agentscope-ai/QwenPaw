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

/**
 * Cooldown duration choices.
 *
 * The backend doubles a candidate's cooldown per consecutive failure up to
 * a cap, so a choice is a (start, cap) pair rather than a single number.
 * Offering pairs keeps the two related values from drifting apart in the
 * UI; a value set through the API instead shows up as "custom".
 *
 * Display only: the stored values belong to the backend
 * (`FallbackPolicyConfig`), and these pairs merely decide which choice the
 * picker shows for a given (start, cap).
 */
const COOLDOWN_PRESETS = [
  { value: "short", baseSeconds: 30, maxSeconds: 600 },
  { value: "standard", baseSeconds: 60, maxSeconds: 3600 },
  { value: "long", baseSeconds: 300, maxSeconds: 21600 },
] as const;

const CUSTOM_COOLDOWN = "custom";
const DEFAULT_COOLDOWN_PRESET = "standard";
const DEFAULT_COOLDOWN = { baseSeconds: 60, maxSeconds: 3600 };

function cooldownPresetValue(
  baseSeconds: number | undefined,
  maxSeconds: number | undefined,
): string {
  const base = baseSeconds ?? DEFAULT_COOLDOWN.baseSeconds;
  const max = maxSeconds ?? DEFAULT_COOLDOWN.maxSeconds;
  const match = COOLDOWN_PRESETS.find(
    (preset) => preset.baseSeconds === base && preset.maxSeconds === max,
  );
  return match ? match.value : CUSTOM_COOLDOWN;
}

function cooldownValues(
  preset: string,
  custom: { baseSeconds: number; maxSeconds: number } | null,
): Pick<
  FallbackPolicyConfig,
  "cooldown_base_seconds" | "cooldown_max_seconds"
> {
  const match = COOLDOWN_PRESETS.find((item) => item.value === preset);
  if (match) {
    return {
      cooldown_base_seconds: match.baseSeconds,
      cooldown_max_seconds: match.maxSeconds,
    };
  }
  return {
    cooldown_base_seconds: custom?.baseSeconds ?? DEFAULT_COOLDOWN.baseSeconds,
    cooldown_max_seconds: custom?.maxSeconds ?? DEFAULT_COOLDOWN.maxSeconds,
  };
}

function formatSeconds(seconds: number): string {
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
  const [cooldownPreset, setCooldownPreset] = useState<string>(
    DEFAULT_COOLDOWN_PRESET,
  );
  const [customCooldown, setCustomCooldown] = useState<{
    baseSeconds: number;
    maxSeconds: number;
  } | null>(null);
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
  const cooldownOptions = useMemo(() => {
    const items = [
      { value: "short", label: t("modelSelector.cooldownShort") },
      { value: "standard", label: t("modelSelector.cooldownStandard") },
      { value: "long", label: t("modelSelector.cooldownLong") },
    ];
    // Cooldowns set through the API match no preset; surface them so a
    // later save writes the stored values back instead of overwriting them.
    if (cooldownPreset === CUSTOM_COOLDOWN) {
      items.push({
        value: CUSTOM_COOLDOWN,
        label: t("modelSelector.cooldownCustom", {
          base: formatSeconds(
            customCooldown?.baseSeconds ?? DEFAULT_COOLDOWN.baseSeconds,
          ),
          max: formatSeconds(
            customCooldown?.maxSeconds ?? DEFAULT_COOLDOWN.maxSeconds,
          ),
        }),
      });
    }
    return items;
  }, [cooldownPreset, customCooldown, t]);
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
    const preset = cooldownPresetValue(
      policy?.cooldown_base_seconds,
      policy?.cooldown_max_seconds,
    );
    setCooldownPreset(preset);
    setCustomCooldown(
      preset === CUSTOM_COOLDOWN
        ? {
            baseSeconds:
              policy?.cooldown_base_seconds ?? DEFAULT_COOLDOWN.baseSeconds,
            maxSeconds:
              policy?.cooldown_max_seconds ?? DEFAULT_COOLDOWN.maxSeconds,
          }
        : null,
    );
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
  function notifyDraft({
    fallbackEnabled: nextFallbackEnabled = fallbackEnabled,
    fallbackKeys: nextFallbackKeys = fallbackKeys,
    cooldownEnabled: nextCooldownEnabled = cooldownEnabled,
    cooldownPreset: nextCooldownPreset = cooldownPreset,
    subagentKey: nextSubagentKey = subagentKey,
    thinking: nextThinking = thinking,
  }: {
    fallbackEnabled?: boolean;
    fallbackKeys?: string[];
    cooldownEnabled?: boolean;
    cooldownPreset?: string;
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
      fallback_policy: {
        ...config.fallback_policy,
        enabled: nextFallbackEnabled,
        target_scope: config.fallback_policy?.target_scope ?? "configured",
        cooldown_enabled: nextCooldownEnabled,
        ...cooldownValues(nextCooldownPreset, customCooldown),
      },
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
        fallback_policy: {
          ...config.fallback_policy,
          enabled: fallbackEnabled,
          target_scope: config.fallback_policy?.target_scope ?? "configured",
          cooldown_enabled: cooldownEnabled,
          ...cooldownValues(cooldownPreset, customCooldown),
        },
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
                      setCooldownPreset(next);
                      notifyDraft({ cooldownPreset: next });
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
