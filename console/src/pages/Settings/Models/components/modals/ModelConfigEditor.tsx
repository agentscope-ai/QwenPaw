import type { ReactNode } from "react";
import styles from "./ModelConfigEditor.module.less";
import InlineHelp from "../../../../../components/InlineHelp";
import { ThinkingControl } from "@/features/thinking/ThinkingControl";
import type { ThinkingLevel } from "@/features/thinking/types";
import { ThinkingCapabilityFields } from "./ThinkingCapabilityFields";
import type { ThinkingControlSpec } from "@/features/thinking/types";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Button, Switch } from "@agentscope-ai/design";
import { Select } from "antd";
import type { ModelInfo, ProviderInfo } from "../../../../../api/types";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import { ContextLengthField, OutputTokenLimitField } from "./ModelTokenFields";
import { JsonConfigEditor } from "./JsonConfigEditor";
import {
  ModelCapabilitiesFields,
  type CapabilityOverrides,
} from "./ModelCapabilitiesFields";

function requestMaxTokens(model: ModelInfo): number | null {
  const value = model.generate_kwargs?.max_tokens;
  return typeof value === "number" ? value : null;
}

function editableGenerateConfig(
  generateKwargs: Record<string, unknown>,
): Record<string, unknown> {
  const config = { ...generateKwargs };
  delete config.max_tokens;
  return config;
}

export function ModelConfigEditor({
  backAction,
  probeAction,
  providerId,
  model,
  onSaved,
  onDirty,
  onProviderUpdated,
  onClose,
  thinkingParamStyle,
  reasoningEffortOptions,
  thinkingBudgetRange = [1, 81920],
  chatModel,
}: {
  backAction?: ReactNode;
  probeAction?: ReactNode;
  providerId: string;
  model: ModelInfo;
  onDirty?: (dirty: boolean) => void;
  onSaved: () => void | Promise<void>;
  onProviderUpdated?: (provider: ProviderInfo) => void;
  onClose: () => void;
  thinkingParamStyle?: "budget" | "effort" | null;
  reasoningEffortOptions?: string[];
  thinkingBudgetRange?: [number, number];
  chatModel?: string;
}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [saving, setSaving] = useState(false);
  const [thinkingDeclaration, setThinkingDeclaration] = useState<
    ThinkingControlSpec | null | undefined
  >();
  const [capabilities, setCapabilities] = useState<CapabilityOverrides>({});
  const [modelType, setModelType] = useState<ModelInfo["model_type"]>();
  const isDecision = (modelType ?? model.model_type) === "decision";
  const configuredMaxTokens = requestMaxTokens(model);

  const [maxTokens, setMaxTokens] = useState<number | null>(
    configuredMaxTokens,
  );
  const resolvedContext =
    model.effective_max_input_length ?? model.max_input_length;
  const [maxInputLength, setMaxInputLength] = useState<number | null>(
    resolvedContext,
  );
  const [maxInputLengthDirty, setMaxInputLengthDirty] = useState(false);
  const [relayReasoning, setRelayReasoning] = useState<boolean>(
    model.relay_reasoning ?? true,
  );
  const [thinkingEnabled, setThinkingEnabled] = useState<boolean | null>(
    model.thinking_enabled ?? null,
  );
  const [thinkingBudget, setThinkingBudget] = useState<number | null>(
    model.thinking_budget ?? null,
  );
  const [reasoningEffort, setReasoningEffort] = useState<string | null>(
    model.reasoning_effort ?? null,
  );

  const initialText = useMemo(() => {
    const config = editableGenerateConfig(model.generate_kwargs);
    return Object.keys(config).length > 0
      ? JSON.stringify(config, null, 2)
      : "";
  }, [model.generate_kwargs]);

  const [text, setText] = useState(initialText);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    onDirty?.(dirty);
  }, [dirty, onDirty]);
  const [thinkingBudgetMinimum, thinkingBudgetMaximum] = thinkingBudgetRange;

  const inheritedThinkingControl = useMemo<ThinkingControlSpec | null>(() => {
    if (model.thinking_control) return model.thinking_control;
    if (!thinkingParamStyle) return null;
    return {
      kind: thinkingParamStyle === "budget" ? "budget" : "effort",
      supports_off: true,
      efforts: (reasoningEffortOptions ?? ["low", "medium", "high"]).filter(
        (value) => value !== "none",
      ) as ThinkingLevel[],
      budget_min: thinkingBudgetMinimum,
      budget_max: thinkingBudgetMaximum,
    };
  }, [
    model.thinking_control,
    thinkingParamStyle,
    reasoningEffortOptions,
    thinkingBudgetMinimum,
    thinkingBudgetMaximum,
  ]);
  const previewThinkingControl =
    thinkingDeclaration === undefined
      ? inheritedThinkingControl
      : thinkingDeclaration;

  useEffect(() => {
    setCapabilities({});
    setModelType(undefined);
    setThinkingDeclaration(undefined);
    setText(initialText);
    setMaxTokens(configuredMaxTokens);
    setMaxInputLength(resolvedContext);
    setMaxInputLengthDirty(false);
    setRelayReasoning(model.relay_reasoning ?? true);
    setThinkingEnabled(model.thinking_enabled ?? null);
    setThinkingBudget(model.thinking_budget ?? null);
    setReasoningEffort(model.reasoning_effort ?? null);
    setDirty(false);
  }, [
    model.id,
    model.model_type,
    initialText,
    configuredMaxTokens,
    resolvedContext,
    model.relay_reasoning,
    model.thinking_enabled,
    model.thinking_budget,
    model.reasoning_effort,
  ]);

  const effectiveMaxInputLength =
    maxInputLength ?? model.automatic_max_input_length ?? resolvedContext;

  const handleChange = useCallback((val: string) => {
    setText(val);
    setDirty(true);
  }, []);

  const handleMaxTokensChange = useCallback((val: number | null) => {
    setMaxTokens(val);
    setDirty(true);
  }, []);

  const handleMaxInputLengthChange = useCallback((val: number | null) => {
    setMaxInputLength(val);
    setMaxInputLengthDirty(true);
    setDirty(true);
  }, []);

  const handleThinkingDeclarationChange = useCallback(
    (next: ThinkingControlSpec | null) => {
      setThinkingDeclaration(next);
      setDirty(true);
      if (!next) {
        setThinkingEnabled(null);
        setThinkingBudget(null);
        setReasoningEffort(null);
        return;
      }

      if (next.kind === "unsupported" || next.kind === "unknown") {
        setThinkingEnabled(null);
        setThinkingBudget(null);
        setReasoningEffort(null);
        return;
      }

      if (!next.supports_off && thinkingEnabled === false) {
        setThinkingEnabled(null);
      }
      if (next.kind === "budget") {
        setReasoningEffort(null);
        return;
      }

      setThinkingBudget(null);
      if (
        reasoningEffort !== null &&
        !next.efforts.includes(reasoningEffort as ThinkingLevel)
      ) {
        setReasoningEffort(null);
      }
    },
    [reasoningEffort, thinkingEnabled],
  );

  const budgetConflict =
    !isDecision &&
    previewThinkingControl?.kind === "budget" &&
    thinkingEnabled !== false &&
    thinkingBudget != null &&
    (thinkingBudget < (previewThinkingControl.budget_min ?? 1) ||
      thinkingBudget > (previewThinkingControl.budget_max ?? Infinity));
  const handleSave = async () => {
    if (budgetConflict) return;
    const trimmed = isDecision ? "" : text.trim();
    let parsed: Record<string, unknown> = {};
    if (trimmed) {
      try {
        const obj = JSON.parse(trimmed);
        if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
          message.error(t("models.generateConfigMustBeObject"));
          return;
        }
        parsed = obj;
        delete parsed.max_tokens;
      } catch {
        message.error(t("models.generateConfigInvalidJson"));
        return;
      }
    }
    if (maxTokens !== null) {
      parsed.max_tokens = maxTokens;
    }

    setSaving(true);
    try {
      const updated = await api.configureModel(providerId, model.id, {
        model_type: modelType,
        ...(!isDecision
          ? {
              ...capabilities,
              ...(thinkingDeclaration !== undefined
                ? { thinking_control: thinkingDeclaration }
                : {}),
              ...(maxInputLengthDirty
                ? { max_input_length: maxInputLength }
                : {}),
              generate_kwargs: parsed,
              relay_reasoning: relayReasoning,
              thinking_enabled: thinkingEnabled,
              thinking_budget: thinkingBudget,
              reasoning_effort: reasoningEffort,
            }
          : {}),
      });
      message.success(t("models.modelConfigSaved", { name: model.name }));
      setDirty(false);
      setMaxInputLengthDirty(false);
      onProviderUpdated?.(updated);
      await onSaved();
      onClose();
    } catch (error) {
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.modelConfigSaveFailed");
      message.error(errMsg);
    } finally {
      setSaving(false);
    }
  };

  const chatFields = !isDecision && (
    <>
      <div className={styles.basics}>
        <section className={styles.limits}>
          <ContextLengthField
            value={effectiveMaxInputLength}
            onChange={handleMaxInputLengthChange}
            source={
              maxInputLengthDirty && maxInputLength !== null
                ? "user"
                : maxInputLength === null
                ? "automatic"
                : model.context_length_source
            }
            onReset={
              model.max_input_length_configured ||
              (maxInputLengthDirty && maxInputLength !== null)
                ? () => handleMaxInputLengthChange(null)
                : undefined
            }
          />
          <OutputTokenLimitField
            value={maxTokens}
            onChange={handleMaxTokensChange}
            model={model}
            chatModel={chatModel}
          />
        </section>
        {previewThinkingControl && (
          <section className={styles.thinking}>
            <div className={styles.thinkingHeading}>
              <span>{t("thinkingControl.title")}</span>
              <InlineHelp>{t("thinkingControl.modelSettingHint")}</InlineHelp>
            </div>
            {budgetConflict && (
              <div role="alert">
                {t("models.budgetConflict", { value: thinkingBudget })}
              </div>
            )}
            <ThinkingControl
              tone="quiet"
              control={previewThinkingControl}
              value={
                thinkingEnabled === false || reasoningEffort === "none"
                  ? { level: "off" }
                  : thinkingBudget != null
                  ? { level: "budget", budget_tokens: thinkingBudget }
                  : { level: (reasoningEffort || "inherit") as ThinkingLevel }
              }
              onChange={(next) => {
                setThinkingEnabled(
                  next.level === "inherit" ? null : next.level !== "off",
                );
                setThinkingBudget(
                  next.level === "budget" ? next.budget_tokens ?? null : null,
                );
                setReasoningEffort(
                  next.level !== "inherit" &&
                    next.level !== "off" &&
                    next.level !== "budget"
                    ? next.level
                    : null,
                );
                setDirty(true);
              }}
            />
          </section>
        )}
      </div>
      <section className={styles.advanced}>
        <details>
          <summary>{t("common.advancedSettings")}</summary>
          <div className={styles.typeRow}>
            <span>{t("models.capabilityTitle")}</span>
            {probeAction}
          </div>
          <section className={styles.capabilities}>
            <ModelCapabilitiesFields
              model={model}
              changes={capabilities}
              onChange={(value) => {
                setCapabilities(value);
                setDirty(true);
              }}
            />
          </section>
          <ThinkingCapabilityFields
            value={
              thinkingDeclaration === undefined
                ? model.thinking_control
                : thinkingDeclaration
            }
            onChange={handleThinkingDeclarationChange}
          />

          {/* Responses API models handle reasoning via native reasoning items
         that the API requires to be echoed back; relay_reasoning has no
         effect, so hide the toggle to avoid confusion. */}
          {chatModel !== "OpenAIResponseModel" && (
            <div className={styles.settingRow}>
              <div>
                <span className={styles.settingLabel}>
                  {t("models.relayReasoningLabel")}
                </span>
                <InlineHelp>{t("models.relayReasoningHint")}</InlineHelp>
              </div>
              <Switch
                checked={relayReasoning}
                onChange={(checked) => {
                  setRelayReasoning(checked);
                  setDirty(true);
                }}
              />
            </div>
          )}

          <div className={styles.jsonHeading}>
            <span>JSON</span>
            <InlineHelp>{t("models.modelGenerateConfigHint")}</InlineHelp>
          </div>
          <JsonConfigEditor
            value={text}
            onChange={handleChange}
            placeholder="{}"
          />
        </details>
      </section>
    </>
  );

  return (
    <div className={styles.editor}>
      <div className={styles.scroll}>
        <div className={styles.typeRow}>
          <span>{t("models.modelType")}</span>
          <Select
            style={{ width: 160 }}
            aria-label={t("models.modelType")}
            value={modelType ?? model.model_type ?? "chat"}
            options={[
              { value: "chat", label: t("models.modelTypeChat") },
              { value: "decision", label: t("models.modelTypeDecision") },
            ]}
            onChange={(value) => {
              setModelType(value);
              setDirty(true);
            }}
          />
        </div>
        {chatFields}
      </div>
      <div className={styles.actions}>
        {backAction}
        <Button
          type="primary"
          loading={saving}
          disabled={!dirty || budgetConflict}
          onClick={handleSave}
        >
          {t("models.save")}
        </Button>
      </div>
    </div>
  );
}
