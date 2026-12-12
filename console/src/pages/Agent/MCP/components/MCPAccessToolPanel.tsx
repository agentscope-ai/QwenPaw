import React, { useState } from "react";
import { Plus as PlusOutlined, Search } from "lucide-react";
import { Button, Empty, Input, Tag } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import type {
  MCPAccessEffect,
  MCPAccessPrincipalOption,
  MCPAccessRule,
  MCPToolAccessOverride,
} from "../../../../api/types";
import type { MCPAccessToolGroup } from "../accessPolicy";
import { toolRuleIdentityKey } from "../accessPolicy";
import styles from "../index.module.less";
import { MCPAccessPolicySegmented } from "./MCPAccessPolicySegmented";
import { MCPAccessRuleRows } from "./MCPAccessRuleRows";

interface MCPAccessToolPanelProps {
  groups: MCPAccessToolGroup[];
  principalOptions: MCPAccessPrincipalOption[];
  channelSourceValues: readonly string[];
  setToolDefaultEffect: (toolName: string, effect: MCPAccessEffect) => void;
  addRule: (toolName: string) => void;
  updateRule: (
    rule: MCPToolAccessOverride,
    patch: Partial<MCPAccessRule>,
  ) => void;
  setRuleEffect: (rule: MCPToolAccessOverride, effect: MCPAccessEffect) => void;
  deleteRule: (rule: MCPToolAccessOverride) => void;
  effectLabel: (effect: MCPAccessEffect) => string;
}

export const MCPAccessToolPanel: React.FC<MCPAccessToolPanelProps> = ({
  groups,
  principalOptions,
  channelSourceValues,
  setToolDefaultEffect,
  addRule,
  updateRule,
  setRuleEffect,
  deleteRule,
  effectLabel,
}) => {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const searchLabel = t("tools.search", "Search tools");
  const normalizedQuery = query.trim().toLowerCase();
  const visibleGroups = groups.filter((group) =>
    group.toolName.toLowerCase().includes(normalizedQuery),
  );

  return (
    <div className={styles.accessToolsPanel}>
      <div className={styles.accessSectionHeader}>
        <div className={styles.accessSectionTitle}>
          {t("mcp.access.toolSection")}
        </div>
      </div>
      <Input
        aria-label={searchLabel}
        placeholder={searchLabel}
        prefix={<Search size={16} aria-hidden />}
        value={query}
        allowClear
        onChange={(event) => setQuery(event.target.value)}
      />
      <div className={styles.accessToolGroups}>
        {visibleGroups.length === 0 && (
          <Empty
            description={t("tools.noSearchResults", "No matching tools")}
          />
        )}
        {visibleGroups.map((group) => (
          <div key={group.toolName} className={styles.accessToolGroup}>
            <div className={styles.accessToolGroupHeader}>
              <div className={styles.accessToolInfo}>
                <div className={styles.accessToolTitle}>
                  <Tag color={group.stale ? "default" : "blue"}>
                    {group.toolName}
                  </Tag>
                  {group.stale && (
                    <Tag color="orange">{t("mcp.access.stale")}</Tag>
                  )}
                </div>
              </div>
              <div className={styles.accessToolDefault}>
                <span className={styles.accessDefaultLabel}>
                  {t("mcp.access.default")}
                </span>
                <MCPAccessPolicySegmented
                  value={group.defaultEffect}
                  onChange={(effect) =>
                    setToolDefaultEffect(group.toolName, effect)
                  }
                  effectLabel={effectLabel}
                />
              </div>
              <Button
                className={styles.accessToolAddButton}
                icon={<PlusOutlined size="1em" />}
                onClick={() => addRule(group.toolName)}
              >
                {t("mcp.access.addRule")}
              </Button>
            </div>

            {(group.description ||
              (group.inputSchema &&
                Object.keys(group.inputSchema).length > 0)) && (
              <details className={styles.toolSchema}>
                <summary>{t("mcp.toolSchema")}</summary>
                {group.description && (
                  <div className={styles.toolSchemaDescription}>
                    {group.description}
                  </div>
                )}
                {group.inputSchema &&
                  Object.keys(group.inputSchema).length > 0 && (
                    <pre className={styles.toolSchemaContent}>
                      {JSON.stringify(group.inputSchema, null, 2)}
                    </pre>
                  )}
              </details>
            )}

            <MCPAccessRuleRows
              rules={group.rules}
              principalOptions={principalOptions}
              channelSourceValues={channelSourceValues}
              getKey={toolRuleIdentityKey}
              updateRule={updateRule}
              setRuleEffect={setRuleEffect}
              deleteRule={deleteRule}
              emptyText={t("mcp.access.noRules")}
              effectLabel={effectLabel}
            />
          </div>
        ))}
      </div>
    </div>
  );
};
