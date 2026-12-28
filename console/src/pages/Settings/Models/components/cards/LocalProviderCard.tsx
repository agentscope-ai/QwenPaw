import ui from "../../Directory.module.less";
import React from "react";
import type { ProviderInfo } from "../../../../../api/types";
import { useTranslation } from "react-i18next";

import { ProviderIcon } from "../ProviderIconComponent";

interface LocalProviderCardProps {
  provider: ProviderInfo;
  onOpenModels: (provider: ProviderInfo) => void;
}

export const LocalProviderCard = React.memo(function LocalProviderCard({
  provider,
  onOpenModels,
}: LocalProviderCardProps) {
  const { t } = useTranslation();

  const totalCount = provider.models.length + provider.extra_models.length;
  const statusReady = totalCount > 0;

  return (
    <div className={ui.row}>
      <div className={ui.identity}>
        <ProviderIcon providerId={provider.id} size={32} decorative />
        <div>
          <b>{provider.name}</b>
          <small>
            {t("models.localEmbedded")} ·{" "}
            {statusReady
              ? t("models.modelsCount", { count: totalCount })
              : t("models.localDownloadFirst")}
          </small>
        </div>
      </div>
      <div className={ui.actions}>
        <button
          data-settings-target="models.manageModels"
          onClick={() => onOpenModels(provider)}
        >
          {t("models.manageModels")}
        </button>
      </div>
    </div>
  );
});
