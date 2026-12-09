import type { CSSProperties } from "react";
import { Tag } from "antd";
import { CheckCircle, XCircle } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PluginInfo } from "@/api/modules/plugin";

import { isPluginActive } from "../utils";

export function PluginStatusTag({
  plugin,
  style,
}: {
  plugin: Pick<PluginInfo, "loaded" | "status">;
  style?: CSSProperties;
}) {
  const { t } = useTranslation();
  const failed = plugin.status === "failed";
  const active = isPluginActive(plugin);
  const Icon = active ? CheckCircle : XCircle;
  const label = failed
    ? "statusError"
    : active
    ? "statusLoaded"
    : "statusUnloaded";

  return (
    <Tag
      icon={<Icon size={12} />}
      color={failed ? "error" : active ? "success" : "default"}
      style={{ display: "inline-flex", alignItems: "center", gap: 4, ...style }}
    >
      {t(`pluginManager.${label}`)}
    </Tag>
  );
}
