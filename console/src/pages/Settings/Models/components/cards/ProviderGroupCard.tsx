import React from "react";
import { useTranslation } from "react-i18next";
import { Dropdown } from "antd";
import { ChevronDown } from "lucide-react";
import { RemoteProviderCard } from "./RemoteProviderCard";
import ui from "../../Directory.module.less";
import type { ProviderInfo } from "../../../../../api/types";
import type { ProviderGroup } from "../../utils";
import { getIsConfigured } from "../../utils";
interface ProviderGroupCardProps {
  group: ProviderGroup;
  selectedId?: string;
  query?: string;
  onSelect?: (id: string) => void;
  onSaved: () => void;
  onOpenConfig: (provider: ProviderInfo) => void;
  onOpenModels: (provider: ProviderInfo) => void;
}

import { matchesConnection, variantLabel } from "../../utils";
export const ProviderGroupCard = React.memo(function ProviderGroupCard({
  group,
  selectedId,
  query,
  onSelect,
  onSaved,
  onOpenConfig,
  onOpenModels,
}: ProviderGroupCardProps) {
  const { t } = useTranslation();
  const openaiOrder = ["openai", "openai-response", "openai-chatgpt"];
  const providers =
    group.groupKey === "openai"
      ? [...group.providers].sort(
          (a, b) => openaiOrder.indexOf(a.id) - openaiOrder.indexOf(b.id),
        )
      : group.providers;
  const [localId, choose] = React.useState<string>();
  const term = (query || "").trim().toLowerCase();
  const matches = providers.filter((p) => matchesConnection(p, term, t));
  const provider =
    matches.find((p) => p.id === (selectedId ?? localId)) ||
    matches.find(getIsConfigured) ||
    matches[0] ||
    providers[0];
  const label = (p: ProviderInfo) => variantLabel(p, t);
  return (
    <RemoteProviderCard
      key={provider.id}
      provider={provider}
      brand={group.groupName}
      siblings={providers}
      onOpenConfig={onOpenConfig}
      onOpenModels={onOpenModels}
      onSaved={onSaved}
      version={
        <Dropdown
          trigger={["click"]}
          menu={{
            selectedKeys: [provider.id],
            selectable: true,
            onClick: ({ key }) => (onSelect || choose)(key),
            items: providers.map((p) => ({
              key: p.id,
              label: (
                <div className={ui.option}>
                  {label(p)}
                  <small>
                    {t(
                      p.enabled === false
                        ? "models.cardStatus.disabled"
                        : getIsConfigured(p)
                        ? "models.cardStatus.configured"
                        : "models.cardStatus.unconfigured",
                    )}
                  </small>
                </div>
              ),
            })),
          }}
        >
          <button
            type="button"
            className={ui.version}
            aria-label={
              t("models.selectVariant", { name: group.groupName }) +
              " · " +
              label(provider)
            }
          >
            {label(provider)} <ChevronDown size={14} />
          </button>
        </Dropdown>
      }
    />
  );
});
