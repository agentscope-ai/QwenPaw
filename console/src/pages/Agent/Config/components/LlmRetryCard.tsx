import { RetryTimeline } from "./RuntimeVisuals";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import { SettingsField } from "@/components/interaction/SettingsField";
import { Form, Switch } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import styles from "../index.module.less";

interface LlmRetryCardProps {
  llmRetryEnabled?: boolean;
}

export function LlmRetryCard({ llmRetryEnabled = true }: LlmRetryCardProps) {
  const { t } = useTranslation();
  const form = Form.useFormInstance();

  return (
    <div className={styles.workspace}>
      <section>
        <div className={styles.retryHeader} data-setting-block="">
          <h2>
            {t("agentConfig.llmRetryTitle")}
            {!llmRetryEnabled && (
              <span className={styles.dependentNames}>
                {["llmMaxRetries", "llmBackoffBase", "llmBackoffCap"].map(
                  (key) => (
                    <span key={key}>{t("agentConfig." + key)}</span>
                  ),
                )}
              </span>
            )}
          </h2>
          <Form.Item name="llm_retry_enabled" valuePropName="checked" noStyle>
            <Switch aria-label={t("agentConfig.llmRetryEnabled")} />
          </Form.Item>
        </div>
        {llmRetryEnabled ? (
          <div className={styles.runtimeRows}>
            <SettingsField
              label={<span>{t("agentConfig.llmMaxRetries")}</span>}
              name="llm_max_retries"
              rules={[
                {
                  required: true,
                  message: t("agentConfig.llmMaxRetriesRequired"),
                },
                {
                  type: "number",
                  min: 1,
                  message: t("agentConfig.llmMaxRetriesMin"),
                },
              ]}
            >
              <NumberStepper
                min={1}
                suffix={t("runtimeDesign.times")}
                step={1}
                placeholder={t("agentConfig.llmMaxRetriesPlaceholder")}
              />
            </SettingsField>

            <SettingsField
              label={<span>{t("agentConfig.llmBackoffBase")}</span>}
              name="llm_backoff_base"
              rules={[
                {
                  required: true,
                  message: t("agentConfig.llmBackoffBaseRequired"),
                },
                {
                  type: "number",
                  min: 0.1,
                  message: t("agentConfig.llmBackoffBaseMin"),
                },
              ]}
            >
              <NumberStepper
                suffix={t("runtimeDesign.shortSeconds")}
                step={0.1}
                placeholder={t("agentConfig.llmBackoffBasePlaceholder")}
              />
            </SettingsField>

            <SettingsField
              label={<span>{t("agentConfig.llmBackoffCap")}</span>}
              name="llm_backoff_cap"
              dependencies={["llm_backoff_base"]}
              rules={[
                {
                  required: true,
                  message: t("agentConfig.llmBackoffCapRequired"),
                },
                {
                  type: "number",
                  min: 0.5,
                  message: t("agentConfig.llmBackoffCapMin"),
                },
                {
                  validator: async (_, value) => {
                    const backoffBase = form.getFieldValue("llm_backoff_base");
                    if (
                      typeof value !== "number" ||
                      typeof backoffBase !== "number" ||
                      value >= backoffBase
                    ) {
                      return;
                    }
                    throw new Error(t("agentConfig.llmBackoffCapGteBase"));
                  },
                },
              ]}
            >
              <NumberStepper
                suffix={t("runtimeDesign.shortSeconds")}
                step={0.5}
                placeholder={t("agentConfig.llmBackoffCapPlaceholder")}
              />
            </SettingsField>
            <RetryTimeline />
          </div>
        ) : (
          <div className={styles.editorTitle}>
            <small>{t("runtimeDesign.retryOff")}</small>
          </div>
        )}
      </section>
    </div>
  );
}
