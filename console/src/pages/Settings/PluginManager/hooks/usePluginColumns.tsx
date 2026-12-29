import layout from "@/components/extensions/ExtensionLayout.module.less";
import type { ReactNode } from "react";

import { useTranslation } from "react-i18next";
import { Package } from "lucide-react";
import type { PluginInfo } from "@/api/modules/plugin";
import { PluginStatusTag } from "../components/PluginStatusTag";

interface UsePluginColumnsOptions {
  renderActivation: (record: PluginInfo) => ReactNode;
  isDuplicate: (record: PluginInfo) => boolean;
  renderMeta: (record: PluginInfo) => ReactNode;
}

export function usePluginColumns({
  renderActivation,
  renderMeta,
  isDuplicate,
}: UsePluginColumnsOptions) {
  const { t } = useTranslation();
  return [
    {
      title: t("pluginManager.pluginName"),
      width: "26%",
      key: "name",
      render: (_: unknown, x: PluginInfo) => (
        <div className={layout.rowName}>
          <Package size={17} />
          <span>
            {x.name}
            {isDuplicate(x) && <small>{x.id}</small>}
          </span>
        </div>
      ),
    },
    {
      title: t("pluginManager.pluginDescription"),
      key: "desc",
      render: (_: unknown, x: PluginInfo) => (
        <span className={layout.rowDesc}>
          {x.description || t("market.noDescription")}
        </span>
      ),
    },
    {
      title: t("pluginManager.versionStatus"),
      key: "state",
      width: "max(20cqi, 110px)",
      render: (_: unknown, x: PluginInfo) =>
        x.status === "failed" || x.enabled !== x.loaded ? (
          <PluginStatusTag
            plugin={x}
            style={{
              maxWidth: "100%",
              marginInlineEnd: 0,
              whiteSpace: "normal",
              textWrap: "balance",
            }}
          />
        ) : (
          <span className={layout.rowV}>{renderMeta(x)}</span>
        ),
    },
    {
      title: t("common.actions"),
      key: "actions",
      align: "right" as const,
      width: "clamp(158px, 24cqi, 216px)",
      render: (_: unknown, x: PluginInfo) => (
        <div className={layout.rowEnd}>{renderActivation(x)}</div>
      ),
    },
  ];
}
