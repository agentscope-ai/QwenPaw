import React from "react";
import { useTranslation } from "react-i18next";
import { Users as TeamOutlined } from "lucide-react";
import type { ToolCallContent } from "../shared/types";
import { ToolCardShell, DefaultBlock } from "../shared";
import { formatAgentList, stringifyResult } from "../shared/utils";

export interface ListAgentsCardProps {
  content: ToolCallContent;
  isStreaming?: boolean;
}

const ListAgentsCard: React.FC<ListAgentsCardProps> = ({
  content,
  isStreaming,
}) => {
  const { t } = useTranslation();
  const title = t("tool.listAgents");

  const formattedResult = formatAgentList(stringifyResult(content.result), t);

  return (
    <ToolCardShell
      content={content}
      isStreaming={isStreaming}
      icon={<TeamOutlined size="1em" />}
      title={title}
    >
      {formattedResult && (
        <DefaultBlock title="Output" content={formattedResult} />
      )}
    </ToolCardShell>
  );
};

export default ListAgentsCard;
