import { NumberStepper } from "@/components/interaction/NumberStepper";
import { SettingsField } from "@/components/interaction/SettingsField";
import { Collapse, Form, Input, Select, Switch } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { BadgeCheck, RefreshCw } from "lucide-react";

import { api, agentsApi } from "@/api";
import type { EmbeddingModelConfig } from "@/api/types/agent";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import { isMemoryReindexConflict } from "@/utils/error";
import {
  getEmbeddingConfigFingerprint,
  isEmbeddingEnabled,
} from "./embeddingUtils";
import styles from "../index.module.less";
import { useMemoryMaintenance } from "../memoryMaintenanceContext";
import { useEmbeddingVerification } from "./useEmbeddingVerification";

const EMBEDDING_BACKEND_OPTIONS = [
  { value: "openai", label: "OpenAI" },
  { value: "dashscope", label: "DashScope" },
  { value: "dashscope_multimodal", label: "DashScope Multimodal" },
  { value: "gemini", label: "Gemini" },
  { value: "ollama", label: "Ollama" },
];

function isValidHealthCheckTimeout(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isFinite(value) &&
    value > 0 &&
    value <= 300
  );
}

export function EmbeddingModelCard() {
  const { t } = useTranslation();
  const positiveIntegerRule = {
    type: "integer" as const,
    min: 1,
    message: t("agentConfig.memoryPositiveIntegerRequired"),
  };
  const { message, modal } = useAppMessage();
  const { selectedAgent } = useAgentStore();
  const form = Form.useFormInstance();
  const {
    needsReindex,
    setNeedsReindex,
    reindexing,
    setReindexing,
    persistedEmbeddingFingerprint,
    setPersistedEmbeddingFingerprint,
    runtimeStatus,
    checkMemoryStatus,
  } = useMemoryMaintenance();

  const embeddingConfig = Form.useWatch(
    ["reme_light_memory_config", "embedding_model_config"],
    form,
  ) as EmbeddingModelConfig | undefined;
  const backend = embeddingConfig?.backend ?? "openai";
  const modelName = embeddingConfig?.model_name ?? "";
  const apiKey = embeddingConfig?.api_key ?? "";
  const normalizedBackend = String(backend);
  const showApiKey = normalizedBackend !== "ollama";
  const showBaseUrl = normalizedBackend !== "gemini";
  const baseUrlIsHost = normalizedBackend === "ollama";
  const embeddingEnabled = isEmbeddingEnabled({
    backend,
    model_name: modelName,
    api_key: apiKey,
  });
  const {
    testingEmbedding,
    setTestingEmbedding,
    testedEmbedding,
    testedEmbeddingIsCurrent,
    markVerified,
    clearVerification,
  } = useEmbeddingVerification(embeddingConfig, embeddingEnabled);
  const embeddingCacheEnabled = embeddingConfig?.enable_cache ?? true;
  const hasUnsavedEmbeddingChanges =
    persistedEmbeddingFingerprint !== undefined &&
    getEmbeddingConfigFingerprint(embeddingConfig) !==
      persistedEmbeddingFingerprint;
  const undoEmbeddingAvailable =
    needsReindex &&
    runtimeStatus.type === "healthy" &&
    runtimeStatus.data.embedding_reindex_undo_available;

  const rebuildEmbeddingIndex = () => {
    modal.confirm({
      title: t("agentConfig.rebuildEmbeddingIndexConfirmTitle"),
      content: t("agentConfig.rebuildEmbeddingIndexConfirm"),
      okText: t("agentConfig.rebuildEmbeddingIndex"),
      cancelText: t("common.cancel"),
      onOk: async () => {
        setReindexing(true);
        try {
          await agentsApi.rebuildMemoryIndex(
            selectedAgent || "default",
            "embedding",
          );
          setNeedsReindex(false);
          message.success(t("agentConfig.rebuildEmbeddingIndexSuccess"));
        } catch (error) {
          if (isMemoryReindexConflict(error)) {
            message.error(t("agentConfig.memoryIndexMaintenanceConflict"));
          } else {
            message.error(
              t("agentConfig.rebuildEmbeddingIndexFailed", {
                error: error instanceof Error ? error.message : String(error),
              }),
            );
          }
          throw error;
        } finally {
          setReindexing(false);
          void checkMemoryStatus();
        }
      },
    });
  };

  const undoEmbeddingChange = () => {
    modal.confirm({
      title: t("agentConfig.undoEmbeddingChangeConfirmTitle"),
      content: t("agentConfig.undoEmbeddingChangeConfirm"),
      okText: t("agentConfig.undoEmbeddingChange"),
      cancelText: t("common.cancel"),
      onOk: async () => {
        setReindexing(true);
        try {
          const result = await agentsApi.undoEmbeddingReindex(
            selectedAgent || "default",
          );
          form.setFieldValue(
            ["reme_light_memory_config", "embedding_model_config"],
            result,
          );
          setPersistedEmbeddingFingerprint?.(
            getEmbeddingConfigFingerprint(result),
          );
          setNeedsReindex(false);
          message.success(t("agentConfig.undoEmbeddingChangeSuccess"));
        } catch (error) {
          if (isMemoryReindexConflict(error)) {
            message.error(t("agentConfig.memoryIndexMaintenanceConflict"));
          } else {
            message.error(
              t("agentConfig.undoEmbeddingChangeFailed", {
                error: error instanceof Error ? error.message : String(error),
              }),
            );
          }
          throw error;
        } finally {
          setReindexing(false);
          void checkMemoryStatus();
        }
      },
    });
  };

  const testEmbedding = async () => {
    try {
      await form.validateFields([
        [
          "reme_light_memory_config",
          "embedding_model_config",
          "health_check_timeout",
        ],
      ]);
    } catch {
      return;
    }

    const config = form.getFieldValue([
      "reme_light_memory_config",
      "embedding_model_config",
    ]) as EmbeddingModelConfig | undefined;
    if (
      !config ||
      !isEmbeddingEnabled(config) ||
      !Number.isInteger(config.dimensions) ||
      config.dimensions < 1
    ) {
      modal.error({
        title: t("agentConfig.embeddingTestFailed"),
        content: t("agentConfig.embeddingTestIncomplete"),
      });
      return;
    }

    setTestingEmbedding(true);
    try {
      const result = await api.testEmbedding(config);
      if (result.success) {
        markVerified(
          result.actual_dimensions ?? config.dimensions,
          result.latency_ms,
        );
        modal.success({
          title: t("agentConfig.embeddingTestSuccess"),
          content: t("agentConfig.embeddingTestSuccessDetail", {
            dimensions: result.actual_dimensions,
            latency: result.latency_ms,
          }),
        });
      } else {
        clearVerification();
        modal.error({
          title: t("agentConfig.embeddingTestFailed"),
          content: result.message,
        });
      }
    } catch (error) {
      clearVerification();
      modal.error({
        title: t("agentConfig.embeddingTestFailed"),
        content: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTestingEmbedding(false);
    }
  };

  const [indexStatus, indexHint] = reindexing
    ? [
        t("agentConfig.embeddingIndexRebuilding"),
        t("agentConfig.embeddingIndexRebuildingHint"),
      ]
    : !embeddingEnabled
    ? [
        t("agentConfig.embeddingIndexDisabled"),
        t("agentConfig.embeddingIndexEnableFirst"),
      ]
    : hasUnsavedEmbeddingChanges
    ? [
        t("agentConfig.embeddingIndexSaveFirst"),
        t("agentConfig.embeddingIndexUnsavedHint"),
      ]
    : needsReindex
    ? [
        t("agentConfig.embeddingIndexNeedsRebuild"),
        t("agentConfig.rebuildMemoryIndexRequired"),
      ]
    : [
        t("agentConfig.embeddingIndexAvailable"),
        t("agentConfig.embeddingIndexMatchesConfig"),
      ];

  return (
    <div className={styles.workspace}>
      <section>
        <div className={styles.modelHeading}>
          <h2>{t("agentConfig.embeddingOverviewTitle")}</h2>
          <span>
            {t(
              !embeddingEnabled
                ? "agentConfig.embeddingSearchModeBm25"
                : needsReindex
                ? "agentConfig.embeddingSearchModeBm25Pending"
                : "agentConfig.embeddingSearchModeHybrid",
            )}
          </span>
        </div>
        <div className={styles.runtimeRows}>
          <section
            className={styles.memoryConfigPanel}
            aria-label={t("agentConfig.embeddingOverviewTitle")}
          >
            <SettingsField
              label={t("agentConfig.embeddingBackend")}
              name={[
                "reme_light_memory_config",
                "embedding_model_config",
                "backend",
              ]}
            >
              <Select
                className={styles.runtimeTextField}
                disabled={reindexing}
                options={EMBEDDING_BACKEND_OPTIONS}
                placeholder={t("agentConfig.embeddingBackendPlaceholder")}
                style={{ width: "100%" }}
              />
            </SettingsField>

            {showBaseUrl && (
              <SettingsField
                label={
                  baseUrlIsHost
                    ? t("agentConfig.embeddingHost")
                    : t("agentConfig.embeddingBaseUrl")
                }
                name={[
                  "reme_light_memory_config",
                  "embedding_model_config",
                  "base_url",
                ]}
              >
                <Input
                  className={styles.runtimeTextField}
                  disabled={reindexing}
                  placeholder={
                    baseUrlIsHost
                      ? t("agentConfig.embeddingHostPlaceholder")
                      : t("agentConfig.embeddingBaseUrlPlaceholder")
                  }
                />
              </SettingsField>
            )}

            <SettingsField
              label={t("agentConfig.embeddingModelName")}
              name={[
                "reme_light_memory_config",
                "embedding_model_config",
                "model_name",
              ]}
            >
              <Input
                className={styles.runtimeTextField}
                disabled={reindexing}
                placeholder={t("agentConfig.embeddingModelNamePlaceholder")}
              />
            </SettingsField>

            {showApiKey && (
              <SettingsField
                label={t("agentConfig.embeddingApiKey")}
                extra={
                  modelName.trim() && !apiKey.trim()
                    ? t("agentConfig.embeddingApiKeyTooltip")
                    : undefined
                }
                name={[
                  "reme_light_memory_config",
                  "embedding_model_config",
                  "api_key",
                ]}
              >
                <Input.Password
                  autoComplete="new-password"
                  className={styles.runtimeTextField}
                  disabled={reindexing}
                  placeholder={t("agentConfig.embeddingApiKeyPlaceholder")}
                />
              </SettingsField>
            )}

            <SettingsField
              label={<span>{t("agentConfig.embeddingDimensions")}</span>}
              name={[
                "reme_light_memory_config",
                "embedding_model_config",
                "dimensions",
              ]}
              rules={[
                {
                  required: true,
                  message: t("agentConfig.embeddingDimensionsRequired"),
                },
                positiveIntegerRule,
              ]}
            >
              <NumberStepper
                min={1}
                step={256}
                precision={0}
                disabled={reindexing || !embeddingEnabled}
              />
            </SettingsField>

            {normalizedBackend === "openai" && (
              <SettingsField
                label={t("agentConfig.embeddingUseDimensions")}
                name={[
                  "reme_light_memory_config",
                  "embedding_model_config",
                  "use_dimensions",
                ]}
                valuePropName="checked"
                tooltip={
                  <>
                    {t("agentConfig.embeddingUseDimensionsTooltip")}
                    <br />
                    {t("agentConfig.embeddingDimensionsTooltip")}
                  </>
                }
              >
                <Switch disabled={reindexing || !embeddingEnabled} />
              </SettingsField>
            )}
          </section>
          <div className={styles.workspaceRow} data-setting-block="">
            <div className={styles.workspaceLabel}>
              <span>{t("agentConfig.embeddingServiceTitle")}</span>
              <small aria-live="polite">
                {testingEmbedding ? (
                  t("common.loading")
                ) : !embeddingEnabled ? (
                  t("agentConfig.embeddingVerificationSetup")
                ) : testedEmbeddingIsCurrent && testedEmbedding ? (
                  <>
                    <span>{t("agentConfig.embeddingVerified")}</span> ·{" "}
                    <span>
                      {t("agentConfig.embeddingVerificationMetrics", {
                        dimensions: testedEmbedding.dimensions,
                        latency: testedEmbedding.latency,
                      })}
                    </span>
                  </>
                ) : (
                  t("agentConfig.embeddingNotVerified")
                )}
              </small>
            </div>
            <button
              type="button"
              className={styles.maintenanceButton}
              onClick={testEmbedding}
              disabled={!embeddingEnabled || testingEmbedding}
              aria-busy={testingEmbedding}
            >
              <BadgeCheck size={15} aria-hidden="true" />
              {t("agentConfig.embeddingTestConnection")}
            </button>
          </div>
          <div className={styles.workspaceRow} data-setting-block="">
            <div className={styles.workspaceLabel}>
              <span>{t("agentConfig.embeddingIndexStatus")}</span>
              <small aria-live="polite">
                <span title={indexHint}>{indexStatus}</span>
                {(reindexing ||
                  (embeddingEnabled && hasUnsavedEmbeddingChanges)) && (
                  <> · {indexHint}</>
                )}
              </small>
            </div>
            <div className={styles.maintenanceActions}>
              {undoEmbeddingAvailable && (
                <button
                  type="button"
                  className={styles.maintenanceButton}
                  disabled={reindexing}
                  onClick={undoEmbeddingChange}
                >
                  {t("agentConfig.undoEmbeddingChange")}
                </button>
              )}
              <button
                type="button"
                className={styles.maintenanceButton}
                onClick={rebuildEmbeddingIndex}
                disabled={
                  !embeddingEnabled || reindexing || hasUnsavedEmbeddingChanges
                }
                aria-busy={reindexing}
              >
                <RefreshCw size={14} aria-hidden="true" />
                {t("agentConfig.rebuildEmbeddingIndex")}
              </button>
            </div>
          </div>
          <Collapse
            className={styles.contextSections}
            ghost
            expandIconPosition="start"
            items={[
              {
                key: "index",
                forceRender: true,
                label: t("agentConfig.embeddingIndexTitle"),
                children: (
                  <div className={styles.runtimeDetails}>
                    <SettingsField
                      label={t("agentConfig.embeddingEnableCache")}
                      name={[
                        "reme_light_memory_config",
                        "embedding_model_config",
                        "enable_cache",
                      ]}
                      valuePropName="checked"
                    >
                      <Switch disabled={reindexing || !embeddingEnabled} />
                    </SettingsField>

                    <SettingsField
                      label={t("agentConfig.embeddingMaxCacheSize")}
                      name={[
                        "reme_light_memory_config",
                        "embedding_model_config",
                        "max_cache_size",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.embeddingMaxCacheSizeRequired",
                          ),
                        },
                        positiveIntegerRule,
                      ]}
                      tooltip={t("agentConfig.embeddingMaxCacheSizeTooltip")}
                    >
                      <NumberStepper
                        min={1}
                        step={100}
                        precision={0}
                        disabled={
                          reindexing ||
                          !embeddingEnabled ||
                          !embeddingCacheEnabled
                        }
                      />
                    </SettingsField>

                    <SettingsField
                      label={
                        <span>{t("agentConfig.embeddingMaxInputLength")}</span>
                      }
                      name={[
                        "reme_light_memory_config",
                        "embedding_model_config",
                        "max_input_length",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.embeddingMaxInputLengthRequired",
                          ),
                        },
                        positiveIntegerRule,
                      ]}
                    >
                      <NumberStepper
                        min={1}
                        step={1024}
                        precision={0}
                        disabled={reindexing || !embeddingEnabled}
                      />
                    </SettingsField>

                    <SettingsField
                      label={
                        <span>{t("agentConfig.embeddingMaxBatchSize")}</span>
                      }
                      name={[
                        "reme_light_memory_config",
                        "embedding_model_config",
                        "max_batch_size",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.embeddingMaxBatchSizeRequired",
                          ),
                        },
                        positiveIntegerRule,
                      ]}
                    >
                      <NumberStepper
                        min={1}
                        step={1}
                        precision={0}
                        disabled={reindexing || !embeddingEnabled}
                      />
                    </SettingsField>

                    <SettingsField
                      label={
                        <span>
                          {t("agentConfig.embeddingHealthCheckTimeout")}
                        </span>
                      }
                      name={[
                        "reme_light_memory_config",
                        "embedding_model_config",
                        "health_check_timeout",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.embeddingHealthCheckTimeoutRequired",
                          ),
                        },
                        {
                          validator: (_, value) =>
                            value == null || isValidHealthCheckTimeout(value)
                              ? Promise.resolve()
                              : Promise.reject(
                                  new Error(
                                    t(
                                      "agentConfig.embeddingHealthCheckTimeoutRange",
                                    ),
                                  ),
                                ),
                        },
                      ]}
                    >
                      <NumberStepper
                        step={0.001}
                        addonAfter="s"
                        disabled={reindexing || !embeddingEnabled}
                      />
                    </SettingsField>
                  </div>
                ),
              },
            ]}
          />
        </div>
      </section>
    </div>
  );
}
