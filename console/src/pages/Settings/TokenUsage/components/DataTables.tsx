import { Tabs, type TableProps } from "antd";
import type { ReactNode } from "react";
import { Card, Table } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";

import { cacheHitRate, formatPercent } from "../../../../utils/cacheUsage";
import styles from "../index.module.less";

interface TokenRow {
  prompt_tokens: number;
  completion_tokens: number;
  cache_read_tokens: number;
  cache_eligible_input_tokens: number;
  call_count: number;
}

interface ByModelData extends TokenRow {
  key: string;
  model: string;
}

interface ByDateData extends TokenRow {
  key: string;
  date: string;
}

interface ByAgentData extends TokenRow {
  key: string;
  agent: string;
}

interface DataTablesProps {
  byModelData: ByModelData[];
  byDateData: ByDateData[];
  byAgentData: ByAgentData[];
}

function tokenStatColumns<T extends TokenRow>(
  formatCompact: (v: number) => string,
  titles: {
    prompt: string;
    completion: string;
    total: string;
    cacheRead: string;
    cacheHitRate: string;
    calls: string;
  },
) {
  return [
    {
      title: titles.prompt,
      dataIndex: "prompt_tokens",
      key: "prompt_tokens",
      render: (v: number) => formatCompact(v),
      sorter: (a: T, b: T) => a.prompt_tokens - b.prompt_tokens,
    },
    {
      title: titles.cacheRead,
      dataIndex: "cache_read_tokens",
      key: "cache_read_tokens",
      render: (v: number) => formatCompact(v),
      sorter: (a: T, b: T) => a.cache_read_tokens - b.cache_read_tokens,
    },
    {
      title: titles.cacheHitRate,
      key: "cache_hit_rate",
      render: (_: unknown, record: T) =>
        formatPercent(
          cacheHitRate(
            record.cache_read_tokens,
            record.cache_eligible_input_tokens,
          ),
        ),
      sorter: (a: T, b: T) =>
        (cacheHitRate(a.cache_read_tokens, a.cache_eligible_input_tokens) ??
          -1) -
        (cacheHitRate(b.cache_read_tokens, b.cache_eligible_input_tokens) ??
          -1),
    },
    {
      title: titles.completion,
      dataIndex: "completion_tokens",
      key: "completion_tokens",
      render: (v: number) => formatCompact(v),
      sorter: (a: T, b: T) => a.completion_tokens - b.completion_tokens,
    },
    {
      title: titles.total,
      key: "total_tokens",
      render: (_: unknown, record: T) =>
        formatCompact(record.prompt_tokens + record.completion_tokens),
      sorter: (a: T, b: T) =>
        a.prompt_tokens +
        a.completion_tokens -
        (b.prompt_tokens + b.completion_tokens),
    },
    {
      title: titles.calls,
      dataIndex: "call_count",
      key: "call_count",
      render: (v: number) => formatCompact(v),
      sorter: (a: T, b: T) => a.call_count - b.call_count,
    },
  ];
}

export function DataTables({
  byModelData,
  byDateData,
  byAgentData,
}: DataTablesProps) {
  const { t, i18n } = useTranslation();
  const formatCompact = new Intl.NumberFormat(i18n.language, {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format;
  const tokenTitles = {
    prompt: t("tokenUsage.promptTokens"),
    completion: t("tokenUsage.completionTokens"),
    total: t("tokenUsage.totalTokens"),
    cacheRead: t("tokenUsage.cacheRead"),
    cacheHitRate: t("tokenUsage.cacheHitRate"),
    calls: t("tokenUsage.totalCalls"),
  };

  const dimensions = [
    {
      key: "model",
      label: t("tokenUsage.byModel"),
      title: t("tokenUsage.model"),
      rows: byModelData,
    },
    {
      key: "date",
      label: t("tokenUsage.byDate"),
      title: t("tokenUsage.date"),
      rows: byDateData,
    },
    {
      key: "agent",
      label: t("tokenUsage.byAgent"),
      title: t("tokenUsage.agent"),
      rows: byAgentData,
    },
  ];

  return (
    <Tabs
      className={styles.details}
      items={dimensions
        .filter(({ rows }) => rows.length)
        .map(({ key, label, title, rows }) => ({
          key,
          label,
          children: (
            <Table<ByModelData | ByDateData | ByAgentData>
              columns={[
                {
                  title,
                  fixed: "left",
                  dataIndex: key,
                  key,
                  render: (value: string) => (
                    <span className={styles.identifier}>
                      {key === "model" && value.includes(":") ? (
                        <>
                          {value.slice(0, value.indexOf(":") + 1)}
                          <wbr />
                          {value.slice(value.indexOf(":") + 1)}
                        </>
                      ) : (
                        value
                      )}
                    </span>
                  ),
                },
                ...tokenStatColumns<TokenRow>(formatCompact, tokenTitles).map(
                  (column) => ({
                    ...column,
                    align: "right" as const,
                  }),
                ),
              ]}
              dataSource={rows}
              pagination={{
                pageSize: 10,
                hideOnSinglePage: true,
                showSizeChanger: false,
                showLessItems: true,
              }}
              size="small"
              scroll={{ x: "max-content" }}
            />
          ),
        }))}
    />
  );
}

export function UsageTable<T extends { key: string }>({
  title,
  rows,
  columns,
}: {
  title: ReactNode;
  rows: T[];
  columns: TableProps<T>["columns"];
}) {
  return (
    <Card className={`${styles.tableCard} mobile-scroll-x`} title={title}>
      <Table
        columns={columns}
        dataSource={rows}
        pagination={{ pageSize: 10 }}
        size="small"
        scroll={{ x: "max-content" }}
      />
    </Card>
  );
}
