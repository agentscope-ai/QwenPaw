import React from "react";
import { useTranslation } from "react-i18next";
import { Clock, ListChecks } from "lucide-react";
import type { ToolCallContent } from "../shared/types";
import { ToolCardShell, DefaultBlock } from "../shared";
import { stringifyResult } from "../shared/utils";

export interface AgentTasksCardProps {
  content: ToolCallContent;
  isStreaming?: boolean;
}

const AgentTasksCard: React.FC<AgentTasksCardProps> = ({
  content,
  isStreaming,
}) => {
  const { t } = useTranslation();
  const ids = content.params?.task_ids;
  const Icon = content.name === "wait_agent" ? Clock : ListChecks;
  const title = [
    t(`tools.catalog.${content.name}.name`),
    ...(Array.isArray(ids) ? ids : []),
  ].join(" · ");
  const resultText = stringifyResult(content.result);

  return (
    <ToolCardShell
      content={content}
      isStreaming={isStreaming}
      icon={<Icon size="1em" />}
      title={title}
    >
      {resultText && <DefaultBlock title="Output" content={resultText} />}
    </ToolCardShell>
  );
};

export default AgentTasksCard;
