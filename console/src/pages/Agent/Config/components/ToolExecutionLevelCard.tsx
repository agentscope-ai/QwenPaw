import { Card, Space } from "antd";
import { useEffect, useState } from "react";
import { request } from "@/api/request";
import type { ThinkingView } from "@/features/thinking/types";
import { Link } from "react-router-dom";
import { Shield, ShieldCheck, ShieldQuestion, ShieldOff } from "lucide-react";
import InlineHelp from "@/components/InlineHelp";
import { PolicySelector } from "@/components/interaction/PolicySelector";
import { useTranslation } from "react-i18next";
import styles from "../index.module.less";

export type ToolExecutionLevel = "STRICT" | "SMART" | "JEV" | "AUTO" | "OFF";

interface LevelOption {
  value: ToolExecutionLevel;
  label: string;
  icon: React.ReactNode;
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
      icon: <ShieldCheck size={18} />,
      description: t("agentConfig.toolExecutionLevel.strictDesc"),
    },
    {
      value: "SMART",
      label: t("agentConfig.toolExecutionLevel.smart"),
      icon: <ShieldQuestion size={18} />,
      description: t("agentConfig.toolExecutionLevel.smartDesc"),
    },
    {
      value: "JEV",
      label: t("agentConfig.toolExecutionLevel.jev"),
      icon: <ShieldQuestion size={18} />,
      description: t("agentConfig.toolExecutionLevel.jevDesc"),
    },
    {
      value: "AUTO",
      label: t("agentConfig.toolExecutionLevel.auto"),
      icon: <Shield size={18} />,
      description: t("agentConfig.toolExecutionLevel.autoDesc"),
    },
    {
      value: "OFF",
      label: t("agentConfig.toolExecutionLevel.off"),
      icon: <ShieldOff size={18} />,
      description: t("agentConfig.toolExecutionLevel.offDesc"),
    },
  ];

  const selected = levelOptions.find((option) => option.value === level);

  return (
    <Card
      className={styles.formCard}
      title={
        <Space>
          <Shield size={18} />
          {t("agentConfig.toolExecutionLevel.title")}
          <InlineHelp>
            <Space direction="vertical" size={8}>
              <span>{t("agentConfig.toolExecutionLevel.alertMessage")}</span>
              <span>
                <strong>{selected?.label}：</strong>
                {selected?.description}
              </span>
            </Space>
          </InlineHelp>
        </Space>
      }
    >
      <PolicySelector
        value={level}
        onChange={onChange}
        disabled={disabled}
        label={t("agentConfig.toolExecutionLevel.title")}
        options={levelOptions}
        showDescription={false}
      />
      {level === "JEV" && (
        <Space direction="vertical" style={{ width: "100%", marginTop: 16 }}>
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
    </Card>
  );
}
