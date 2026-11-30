import { Tag } from "antd";
import type { ReactNode } from "react";
import styles from "./KnowledgeSourceTag.module.less";

const sourceColors: Record<string, string> = {
  uploaded: "blue",
  generated: "purple",
  chat_upload: "cyan",
};

export default function KnowledgeSourceTag({
  sourceKind,
  sourceType,
  children,
}: {
  sourceKind?: string;
  sourceType?: string;
  children: ReactNode;
}) {
  const source =
    sourceKind === "generated"
      ? "generated"
      : sourceType === "chat_upload"
      ? "chat_upload"
      : sourceKind ?? "unknown";

  return (
    <Tag
      className={styles.sourceTag}
      color={sourceColors[source]}
      data-source={source}
    >
      {children}
    </Tag>
  );
}
