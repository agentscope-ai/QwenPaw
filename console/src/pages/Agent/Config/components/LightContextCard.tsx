import { NumberStepper } from "@/components/interaction/NumberStepper";
import { LimitInput } from "./LimitInput";
import { ContextBudgetOverview, RatioControl } from "./RuntimeVisuals";
import { SettingsField } from "@/components/interaction/SettingsField";
import { Form, Switch, Input, Collapse, Select } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { SliderWithValue } from "./SliderWithValue";
import {
  calculateReserveThreshold,
  usesTieredToolResultSettings,
} from "./toolResultSettings";
import { DecisionCompactSettings } from "./DecisionCompactSettings";
import { VisualCompactSettings } from "./VisualCompactSettings";
import styles from "../index.module.less";

interface LightContextCardProps {
  maxInputLength: number;
}

// Retention windows longer than this many days trigger a (non-blocking)
// storage warning. 0 (keep forever) warns separately.
const HISTORY_RETENTION_LARGE_WARN_DAYS = 30;

function StrategySwitch({ name, label }: { name: string; label: string }) {
  return (
    <div
      className={styles.strategySwitch}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <SettingsField
        name={["light_context_config", name, "enabled"]}
        valuePropName="checked"
        label={label}
        initialValue={name === "decision_compact_config" ? false : undefined}
      >
        <Switch aria-label={label} />
      </SettingsField>
    </div>
  );
}
// Match ContextCompactConfig without writing a default into the draft.
const effectiveCompact = (enabled?: boolean | null) => enabled ?? true;

export function LightContextCard({ maxInputLength }: LightContextCardProps) {
  const { t } = useTranslation();

  const autoCompact = effectiveCompact(
    Form.useWatch([
      "light_context_config",
      "context_compact_config",
      "enabled",
    ]),
  );
  const compactThresholdRatio = Form.useWatch([
    "light_context_config",
    "context_compact_config",
    "compact_threshold_ratio",
  ]);
  const reserveThresholdRatio = Form.useWatch([
    "light_context_config",
    "context_compact_config",
    "reserve_threshold_ratio",
  ]);
  const contextStrategy =
    Form.useWatch(["light_context_config", "strategy"]) ?? "scroll";
  const showTieredToolResultSettings =
    usesTieredToolResultSettings(contextStrategy);

  // history_retention_days only applies to the scroll strategy.
  const isScrollStrategy = contextStrategy === "scroll";
  const historyRetentionDays = Form.useWatch([
    "light_context_config",
    "scroll_config",
    "history_retention_days",
  ]);
  // Warn (never block): 0 keeps history forever, a very large window eats disk.
  let historyRetentionWarning: string | null = null;
  if (
    isScrollStrategy &&
    historyRetentionDays !== undefined &&
    historyRetentionDays !== null
  ) {
    if (historyRetentionDays <= 0) {
      historyRetentionWarning = t(
        "agentConfig.historyRetentionDaysForeverWarning",
      );
    } else if (historyRetentionDays > HISTORY_RETENTION_LARGE_WARN_DAYS) {
      historyRetentionWarning = t(
        "agentConfig.historyRetentionDaysLargeWarning",
      );
    }
  }

  const compactThreshold = Math.floor(
    (maxInputLength ?? 0) * (compactThresholdRatio ?? 0.8),
  );
  const reserveThreshold = calculateReserveThreshold(
    maxInputLength ?? 0,
    reserveThresholdRatio ?? 0.1,
    contextStrategy,
  );

  return (
    <div className={styles.workspace}>
      <section>
        <h2>{t("runtimeDesign.budgetTitle")}</h2>
        <div className={styles.runtimeRows}>
          <SettingsField
            label={
              <>
                <span>{t("agentConfig.contextCompactEnabled")}</span>
                {!autoCompact && (
                  <span className={styles.dependentNames}>
                    {[
                      "contextCompactRatio",
                      "contextCompactReserveRatio",
                      "decisionCompactLabel",
                      "decisionCompactEnabled",
                    ].map((key) => (
                      <span key={key}>{t("agentConfig." + key)}</span>
                    ))}
                  </span>
                )}
              </>
            }
            name={["light_context_config", "context_compact_config", "enabled"]}
            getValueProps={(value) => ({ checked: effectiveCompact(value) })}
            valuePropName="checked"
          >
            <Switch aria-label={t("agentConfig.contextCompactEnabled")} />
          </SettingsField>

          {autoCompact && (
            <>
              <ContextBudgetOverview
                capacity={maxInputLength}
                trigger={compactThreshold}
                retained={reserveThreshold}
              />
              <SettingsField
                label={<span>{t("agentConfig.contextCompactRatio")}</span>}
                name={[
                  "light_context_config",
                  "context_compact_config",
                  "compact_threshold_ratio",
                ]}
                rules={[
                  {
                    required: true,
                    message: t("agentConfig.contextCompactRatioRequired"),
                  },
                ]}
              >
                <RatioControl
                  min={10}
                  max={90}
                  label={t("agentConfig.contextCompactRatio")}
                />
              </SettingsField>

              <SettingsField
                label={t("agentConfig.contextCompactReserveRatio")}
                name={[
                  "light_context_config",
                  "context_compact_config",
                  "reserve_threshold_ratio",
                ]}
                rules={[
                  {
                    required: true,
                    message: t(
                      "agentConfig.contextCompactReserveRatioRequired",
                    ),
                  },
                ]}
                tooltip={t("agentConfig.contextCompactReserveRatioTooltip")}
              >
                <RatioControl
                  min={1}
                  max={30}
                  label={t("agentConfig.contextCompactReserveRatio")}
                />
              </SettingsField>
            </>
          )}
        </div>
      </section>
      <section>
        <h2>{t("runtimeDesign.compression")}</h2>
        <div className={styles.runtimeRows}>
          <Collapse
            expandIconPosition="start"
            className={styles.contextSections}
            ghost
            items={[
              {
                key: "toolResultPruning",
                label: t("agentConfig.toolResultPruningCollapseLabel"),
                extra: (
                  <StrategySwitch
                    name="tool_result_pruning_config"
                    label={t("agentConfig.toolResultCompactEnabled")}
                  />
                ),
                forceRender: true,
                children: (
                  <>
                    {showTieredToolResultSettings && (
                      <>
                        <SettingsField
                          label={
                            <span>
                              {t("agentConfig.toolResultCompactRecentN")}
                            </span>
                          }
                          name={[
                            "light_context_config",
                            "tool_result_pruning_config",
                            "pruning_recent_n",
                          ]}
                          rules={[
                            {
                              required: true,
                              message: t(
                                "agentConfig.toolResultCompactRecentNRequired",
                              ),
                            },
                          ]}
                        >
                          <SliderWithValue
                            label={t("agentConfig.toolResultCompactRecentN")}
                            min={1}
                            max={10}
                            step={1}
                            marks={{ 1: "1", 5: "5", 10: "10" }}
                          />
                        </SettingsField>

                        <SettingsField
                          label={
                            <span>
                              {t("agentConfig.toolResultCompactOldThreshold")}
                            </span>
                          }
                          name={[
                            "light_context_config",
                            "tool_result_pruning_config",
                            "pruning_old_msg_max_bytes",
                          ]}
                          rules={[
                            {
                              required: true,
                              message: t(
                                "agentConfig.toolResultCompactOldThresholdRequired",
                              ),
                            },
                          ]}
                        >
                          <NumberStepper
                            min={100}
                            precision={0}
                            aria-label={t(
                              "agentConfig.toolResultCompactOldThreshold",
                            )}
                            placeholder={t(
                              "agentConfig.toolResultCompactOldThresholdPlaceholder",
                            )}
                          />
                        </SettingsField>
                      </>
                    )}

                    <SettingsField
                      label={
                        <span>
                          {t("agentConfig.toolResultCompactRecentThreshold")}
                        </span>
                      }
                      name={[
                        "light_context_config",
                        "tool_result_pruning_config",
                        "pruning_recent_msg_max_bytes",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.toolResultCompactRecentThresholdRequired",
                          ),
                        },
                      ]}
                    >
                      <NumberStepper
                        min={1000}
                        precision={0}
                        aria-label={t(
                          "agentConfig.toolResultCompactRecentThreshold",
                        )}
                        placeholder={t(
                          "agentConfig.toolResultCompactRecentThresholdPlaceholder",
                        )}
                      />
                    </SettingsField>

                    <SettingsField
                      label={
                        <span>
                          {t("agentConfig.toolResultCompactRetentionDays")}
                        </span>
                      }
                      name={[
                        "light_context_config",
                        "tool_result_pruning_config",
                        "offload_retention_days",
                      ]}
                      rules={[
                        {
                          required: true,
                          message: t(
                            "agentConfig.toolResultCompactRetentionDaysRequired",
                          ),
                        },
                      ]}
                    >
                      <LimitInput
                        kind="files"
                        label={t("agentConfig.toolResultCompactRetentionDays")}
                      />
                    </SettingsField>

                    {showTieredToolResultSettings && (
                      <>
                        <SettingsField
                          label={t("agentConfig.exemptFileExtensions")}
                          name={[
                            "light_context_config",
                            "tool_result_pruning_config",
                            "exempt_file_extensions",
                          ]}
                        >
                          <Select
                            mode="tags"
                            placeholder={t(
                              "agentConfig.exemptFileExtensionsPlaceholder",
                            )}
                            tokenSeparators={[",", " "]}
                            style={{ width: "100%" }}
                          />
                        </SettingsField>

                        <SettingsField
                          label={t("agentConfig.exemptToolNames")}
                          name={[
                            "light_context_config",
                            "tool_result_pruning_config",
                            "exempt_tool_names",
                          ]}
                        >
                          <Select
                            mode="tags"
                            placeholder={t(
                              "agentConfig.exemptToolNamesPlaceholder",
                            )}
                            tokenSeparators={[",", " "]}
                            style={{ width: "100%" }}
                          />
                        </SettingsField>
                      </>
                    )}
                  </>
                ),
              },
              ...(autoCompact
                ? [
                    {
                      key: "decisionCompact",
                      label: t("agentConfig.decisionCompactLabel"),
                      extra: (
                        <StrategySwitch
                          name="decision_compact_config"
                          label={t("agentConfig.decisionCompactEnabled")}
                        />
                      ),
                      forceRender: true,
                      children: <DecisionCompactSettings externalSwitch />,
                    },
                  ]
                : []),
              {
                key: "visualCompact",
                label: t("agentConfig.visualCompactCollapseLabel"),
                extra: (
                  <StrategySwitch
                    name="visual_compact_config"
                    label={t("agentConfig.visualCompactEnabled")}
                  />
                ),
                forceRender: true,
                children: <VisualCompactSettings externalSwitch />,
              },
            ]}
          />
        </div>
      </section>
      <section>
        <h2>{t("runtimeDesign.storageAndEstimation")}</h2>
        <div className={styles.runtimeRows}>
          {isScrollStrategy && (
            <SettingsField
              label={<span>{t("agentConfig.historyRetentionDays")}</span>}
              name={[
                "light_context_config",
                "scroll_config",
                "history_retention_days",
              ]}
              rules={[
                {
                  required: true,
                  message: t("agentConfig.historyRetentionDaysRequired"),
                },
                {
                  type: "integer",
                  min: 0,
                  message: t("runtimeDesign.integer"),
                },
              ]}
              extra={
                historyRetentionWarning ? (
                  <span style={{ color: "var(--app-warning-text)" }}>
                    {historyRetentionWarning}
                  </span>
                ) : undefined
              }
            >
              <LimitInput
                kind="days"
                label={t("agentConfig.historyRetentionDays")}
              />
            </SettingsField>
          )}
          <SettingsField
            label={t("agentConfig.dialogPath")}
            name={["light_context_config", "dialog_path"]}
          >
            <Input
              className={styles.runtimeTextField}
              placeholder={t("agentConfig.dialogPathPlaceholder")}
            />
          </SettingsField>

          <SettingsField
            label={t("agentConfig.tokenCountEstimateDivisor")}
            name={["light_context_config", "token_count_estimate_divisor"]}
            rules={[
              {
                required: true,
                message: t("agentConfig.tokenCountEstimateDivisorRequired"),
              },
            ]}
            tooltip={t("agentConfig.tokenCountEstimateDivisorTooltip")}
          >
            <NumberStepper
              aria-label={t("agentConfig.tokenCountEstimateDivisor")}
              min={2}
              max={5}
              step={0.25}
            />
          </SettingsField>
        </div>
      </section>
    </div>
  );
}
