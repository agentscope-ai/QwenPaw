import { ChatGPTCredentialField } from "./ChatGPTCredentialField";
import { ProviderCredentialField } from "./ProviderCredentialField";
import { ProviderCardStatus } from "./ProviderCardStatus";
import { InteractiveCard } from "@/components/interaction/InteractiveCard";
import { ChevronRight } from "lucide-react";
import { ProviderCloseButton } from "./ProviderCloseButton";
import React, { useState } from "react";
import { Modal } from "@agentscope-ai/design";
import type { ProviderInfo } from "../../../../../api/types";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import { getIsConfigured } from "../../utils";
import styles from "../../index.module.less";
import HubProviderUsage from "./HubProviderUsage";
import { ProviderIcon } from "../ProviderIconComponent";
import { OAuthConfirmModal } from "../../../../Chat/ModelSelector/OAuthConfirmModal";

interface RemoteProviderCardProps {
  provider: ProviderInfo;
  onSaved: () => void;
  onOpenConfig: (provider: ProviderInfo) => void;
  onOpenModels: (provider: ProviderInfo) => void;
  onOpenRealtimeVoice: (provider: ProviderInfo) => void;
}

export const RemoteProviderCard = React.memo(function RemoteProviderCard({
  provider,
  onSaved,
  onOpenConfig,
  onOpenModels,
  onOpenRealtimeVoice,
}: RemoteProviderCardProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [oauthModalOpen, setOauthModalOpen] = useState(false);

  const providerName =
    provider.id === "openai-chatgpt"
      ? t("models.providerVariants.chatgpt")
      : provider.name;
  const isManaged = provider.id === "hub-managed";
  const needsOAuth =
    provider.supports_oauth && !provider.api_key && !provider.oauth_connected;

  const handleDeleteProvider = (e: React.MouseEvent) => {
    e.stopPropagation();
    Modal.confirm({
      className: styles.modelConfirmModal,
      title: t("models.deleteProvider"),
      content: t("models.deleteProviderConfirm", { name: provider.name }),
      okText: t("confirmation.deleteProvider"),
      okButtonProps: { danger: true },
      autoFocusButton: "cancel",
      cancelText: t("models.cancel"),
      onOk: async () => {
        try {
          await api.deleteCustomProvider(provider.id);
          message.success(t("models.providerDeleted", { name: provider.name }));
          onSaved();
        } catch (error) {
          const errMsg =
            error instanceof Error
              ? error.message
              : t("models.providerDeleteFailed");
          message.error(errMsg);
        }
      },
    });
  };

  const totalCount = new Set(
    [...provider.models, ...provider.extra_models].map((model) => model.id),
  ).size;
  const isConfigured = getIsConfigured(provider);

  const providerTag = isManaged ? (
    <span className={styles.customTag}>
      {t("hub.governance.provider.organization")}
    </span>
  ) : provider.is_custom ? (
    <span className={styles.customTag}>{t("models.custom")}</span>
  ) : null;

  return (
    <InteractiveCard
      layoutId={`provider:${provider.id}`}
      className={styles.groupCardGlass}
      tilt={2}
    >
      {!isManaged && (
        <ProviderCloseButton
          ids={[provider.id]}
          providerName={providerName}
          onSaved={onSaved}
          onConfigure={() => onOpenConfig(provider)}
        />
      )}
      {/* Header - same layout as GroupCard */}
      <div className={styles.groupCardHeader}>
        <ProviderIcon providerId={provider.id} size={36} decorative />
        <span className={styles.groupCardName}>{providerName}</span>
      </div>
      <ProviderCardStatus
        configured={isConfigured}
        disabled={provider.enabled === false}
        free={provider.is_free_tier}
      >
        {providerTag}
      </ProviderCardStatus>

      {/* Content - same layout as GroupCard */}
      <div className={styles.groupCardContent}>
        {!isManaged && (
          <>
            <div className={styles.groupCardField}>
              <span className={styles.groupCardFieldLabel}>
                {t("models.baseURL")}
              </span>
              <div className={styles.groupCardMono}>
                {provider.base_url || "—"}
              </div>
            </div>
            {provider.realtime_voice && (
              <div className={styles.groupCardField}>
                <span className={styles.groupCardFieldLabel}>
                  {t("realtimeVoice.settings")}
                </span>
                <span className={styles.groupCardFieldValue}>
                  {t("models.modelsCount", {
                    count: provider.realtime_models.length,
                  })}
                </span>
              </div>
            )}

            {provider.id === "openai-chatgpt" ? (
              <ChatGPTCredentialField
                provider={provider}
                onConfigure={() => onOpenConfig(provider)}
              />
            ) : (
              <ProviderCredentialField
                key={provider.id}
                provider={provider}
                onSaved={onSaved}
              />
            )}
          </>
        )}
        <button
          type="button"
          className={styles.selectedModelsLink}
          data-settings-target="models.manageModels"
          onClick={() => onOpenModels(provider)}
        >
          <span>
            {t(
              provider.model_count == null
                ? "models.pool.enabledCount"
                : "models.pool.modelCount",
              {
                count: totalCount,
                total: provider.model_count ?? "—",
              },
            )}
          </span>
          <ChevronRight size={16} />
        </button>
        {isManaged && <HubProviderUsage />}
      </div>

      {/* Actions - same layout as GroupCard */}
      <div className={styles.groupCardActions}>
        {needsOAuth && (
          <button
            className={styles.groupCardActBtn}
            onClick={() => setOauthModalOpen(true)}
          >
            {t("models.connect")}
          </button>
        )}
        {provider.realtime_voice && (
          <button
            className={styles.groupCardActBtn}
            onClick={() => onOpenRealtimeVoice(provider)}
          >
            {t("realtimeVoice.settings")}
          </button>
        )}
        {!isManaged && provider.is_custom && (
          <button
            className={`${styles.groupCardActBtn} ${styles.groupCardActBtnDanger}`}
            onClick={handleDeleteProvider}
          >
            {t("common.delete")}
          </button>
        )}
      </div>

      <OAuthConfirmModal
        open={oauthModalOpen}
        className={styles.modelManageModal}
        providerId={provider.id}
        providerName={providerName}
        onSuccess={() => {
          setOauthModalOpen(false);
          onSaved();
        }}
        onCancel={() => setOauthModalOpen(false)}
      />
    </InteractiveCard>
  );
});
