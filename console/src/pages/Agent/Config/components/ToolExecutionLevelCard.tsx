import InlineHelp from "@/components/InlineHelp";
import { SharedModal } from "@/components/interaction/SharedModal";
import { Select, Space } from "antd";
import { useEffect, useState } from "react";
import { request } from "@/api/request";
import type { ThinkingView } from "@/features/thinking/types";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import styles from "../index.module.less";

export type ToolExecutionLevel = "STRICT" | "SMART" | "JEV" | "AUTO" | "OFF";

interface LevelOption {
  value: ToolExecutionLevel;
  label: string;
  description: string;
}

interface ToolExecutionLevelCardProps {
  agentId: string;
  value: ToolExecutionLevel;
  onChange: (level: ToolExecutionLevel) => void;
  disabled?: boolean;
}

export function ToolExecutionLevelCard({
  agentId,
  value: level,
  onChange,
  disabled = false,
}: ToolExecutionLevelCardProps) {
  const { t } = useTranslation();
  const [pending, setPending] = useState<ToolExecutionLevel>();
  useEffect(() => setPending(undefined), [agentId, level]);
  const [availability, setAvailability] = useState<{
    agentId: string;
    configured: boolean | undefined;
  }>();
  const configured =
    availability?.agentId === agentId ? availability.configured : undefined;

  useEffect(() => {
    setAvailability(undefined);
    if (level !== "JEV") return;

    const controller = new AbortController();
    void request<Pick<ThinkingView, "decision_model_configured">>(
      "/chats/thinking-default",
      { headers: { "X-Agent-Id": agentId }, signal: controller.signal },
    )
      .then(({ decision_model_configured }) => {
        if (!controller.signal.aborted) {
          setAvailability({ agentId, configured: decision_model_configured });
        }
      })
      .catch(() => {
        // An unavailable status is not evidence of a missing configuration.
      });
    return () => controller.abort();
  }, [agentId, level]);

  const levelOptions: LevelOption[] = [
    {
      value: "STRICT",
      label: t("agentConfig.toolExecutionLevel.strict"),
      description: t("agentConfig.toolExecutionLevel.strictDesc"),
    },
    {
      value: "SMART",
      label: t("agentConfig.toolExecutionLevel.smart"),
      description: t("agentConfig.toolExecutionLevel.smartDesc"),
    },
    {
      value: "JEV",
      label: t("agentConfig.toolExecutionLevel.jev"),
      description: t("agentConfig.toolExecutionLevel.jevDesc"),
    },
    {
      value: "AUTO",
      label: t("agentConfig.toolExecutionLevel.auto"),
      description: t("agentConfig.toolExecutionLevel.autoDesc"),
    },
    {
      value: "OFF",
      label: t("agentConfig.toolExecutionLevel.off"),
      description: t("agentConfig.toolExecutionLevel.offDesc"),
    },
  ];

  const selected = levelOptions.find((option) => option.value === level);

  return (
    <div className={styles.workspace}>
      <section>
        <h2>{t("runtimeDesign.approval")}</h2>
        <div className={styles.runtimeRows}>
          <div className={styles.workspaceRow} data-setting-block="">
            <div className={styles.workspaceLabel}>
              <span>
                {t("runtimeDesign.policy")}{" "}
                <InlineHelp inline subject={t("runtimeDesign.policy")}>
                  {t("runtimeDesign.fileProtection")}
                </InlineHelp>
              </span>
              <small>{selected?.description}</small>
            </div>
            <Select<ToolExecutionLevel>
              aria-label={t("agentConfig.toolExecutionLevel.title")}
              variant="borderless"
              popupMatchSelectWidth={false}
              value={level}
              disabled={disabled}
              onChange={(next) =>
                next === "OFF" || next === "JEV"
                  ? setPending(next)
                  : onChange(next)
              }
              options={levelOptions}
            />
          </div>
          <SharedModal
            open={!!pending}
            title={levelOptions.find((o) => o.value === pending)?.label}
            onCancel={() => setPending(undefined)}
            okButtonProps={{ danger: pending === "OFF", disabled }}
            onOk={() => {
              if (pending && !disabled) onChange(pending);
              setPending(undefined);
            }}
          >
            <p>
              {pending === "JEV"
                ? t("agentConfig.toolExecutionLevel.decisionModelPrivacy")
                : t("agentConfig.toolExecutionLevel.offDesc")}
            </p>
          </SharedModal>
          {level === "JEV" && (
            <Space
              direction="vertical"
              style={{ width: "100%", marginTop: 16 }}
            >
              <span>
                {t("agentConfig.toolExecutionLevel.decisionModelPrivacy")}
              </span>
              {configured !== undefined && (
                <span>
                  {configured
                    ? t("agentConfig.toolExecutionLevel.decisionModelConnected")
                    : t("agentConfig.toolExecutionLevel.jevRequiresDecision")}
                </span>
              )}
              <Link to="/settings/models">
                {t("agentConfig.toolExecutionLevel.decisionModelConfigure")}
              </Link>
            </Space>
          )}
        </div>
      </section>
    </div>
  );
}
