import { Blocks, SquareTerminal } from "lucide-react";
import React from "react";
import { useTranslation } from "react-i18next";
import { ServiceCard } from "@/components/interaction/ServiceCard";
import type { ACPAgentConfig } from "../../../../api/types";

interface ACPCardProps {
  surfaceId?: string;
  agentKey: string;
  config: ACPAgentConfig;
  isBuiltin: boolean;
  onClick: () => void;
  onToggle: () => Promise<void>;
}

export const ACPCard = React.memo(function ACPCard({
  agentKey,
  surfaceId,
  config,
  isBuiltin,
  onClick,
  onToggle,
}: ACPCardProps) {
  const { t } = useTranslation();
  const Icon = isBuiltin ? SquareTerminal : Blocks;
  const command =
    config.command === agentKey ? "" : config.command || t("acp.notSet");
  const count = config.args?.length;
  const detail = [command, count ? t("acp.args") + " " + count : ""]
    .filter(Boolean)
    .join(" · ");
  return (
    <ServiceCard
      surfaceId={surfaceId}
      name={agentKey}
      enabled={config.enabled}
      onConfigure={onClick}
      onToggle={onToggle}
      compact={{
        icon: <Icon size={21} />,
        source: t(isBuiltin ? "acp.builtin" : "acp.custom"),
      }}
      metadata={detail}
    />
  );
});
