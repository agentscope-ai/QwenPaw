import { syncModels } from "../../syncModels";
import { Dropdown } from "antd";
import { Boxes, SlidersHorizontal, Ellipsis } from "lucide-react";
import ui from "../../Directory.module.less";
import { providerApi } from "@/api/modules/provider";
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
  brand?: string;
  version?: React.ReactNode;
  siblings?: ProviderInfo[];
  provider: ProviderInfo;
  onSaved: () => void;
  onOpenConfig: (provider: ProviderInfo) => void;
  onOpenModels: (provider: ProviderInfo) => void;
}

export const RemoteProviderCard = React.memo(function RemoteProviderCard({
  provider,
  brand,
  version,
  siblings,
  onSaved,
  onOpenConfig,
  onOpenModels,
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

  const handleDeleteProvider = () => {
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

  const [retryId, setRetryId] = useState<string>();
  const manage = React.useRef<HTMLButtonElement>(null);
  const syncing = provider.models_syncing || retryId === provider.id;
  const retry = async (button: HTMLButtonElement) => {
    if (syncing) return;
    setRetryId(provider.id);
    try {
      const result = await syncModels(provider.id);
      if (!result.success) {
        message.error(
          t(
            result.error_kind === "unsupported"
              ? "models.pool.unsupported"
              : "models.autoDiscoverModelsFailed",
          ),
        );
        return;
      }
      if (document.activeElement === button)
        manage.current?.focus({ preventScroll: true });
      await onSaved();
      message.success(
        t("models.pool.discovered", { count: result.discovered_count }),
      );
    } catch {
      message.error(t("models.autoDiscoverModelsFailed"));
    } finally {
      setRetryId((id) => (id === provider.id ? undefined : id));
    }
  };

  const [usage, setUsage] = useState(false);
  const disable = (targets: ProviderInfo[]) => {
    const name = targets.map((p) => p.name).join(" · ");
    Modal.confirm({
      title: t("models.disableProvider"),
      className: styles.modelConfirmModal,
      content: (
        <>
          {name}
          <p>{t("models.disableImpact")}</p>
        </>
      ),
      okText: t("models.disableBtn"),
      autoFocusButton: "cancel",
      cancelText: t("models.cancel"),
      okButtonProps: { danger: true },
      onOk: async () => {
        const results = await Promise.allSettled(
          targets.map((p) =>
            providerApi.configureProvider(p.id, { enabled: false }),
          ),
        );
        const failures = targets.filter(
          (_, i) => results[i].status === "rejected",
        );
        if (failures.length)
          message.error(
            t("models.failedAction") +
              " · " +
              failures.map((p) => p.name).join(", "),
          );
        onSaved();
      },
    });
  };
  const enabled = (siblings || []).filter((p) => p.enabled !== false);
  const items = [
    ...(needsOAuth
      ? [
          {
            key: "oauth",
            label: t("models.connect"),
            onClick: () => setOauthModalOpen(true),
          },
        ]
      : []),
    ...(provider.enabled !== false
      ? [
          {
            key: "disable",
            label: t("models.disableBtn") + " · " + providerName,
            onClick: () => disable([provider]),
            danger: true,
          },
        ]
      : []),
    ...(enabled.length > 1 ||
    (enabled.length === 1 && enabled[0].id !== provider.id)
      ? [
          {
            key: "group",
            label: t("models.disableVersions", { count: enabled.length }),
            danger: true,
            onClick: () => disable(enabled),
          },
        ]
      : []),
    ...(provider.is_custom
      ? [
          {
            key: "delete",
            label: t("common.delete"),
            danger: true,
            onClick: handleDeleteProvider,
          },
        ]
      : []),
  ];
  return (
    <div className={ui.row} role="group" aria-label={providerName}>
      <div className={ui.identity}>
        <ProviderIcon providerId={provider.id} size={32} decorative />
        <div>
          <b>{brand || providerName}</b>
          <small>
            {isManaged
              ? t("hub.governance.provider.organization") + " · "
              : provider.is_custom
              ? t("models.custom") + " · "
              : ""}
            {provider.enabled === false ? (
              t("models.cardStatus.disabled")
            ) : !isConfigured && !isManaged ? (
              t("models.cardStatus.unconfigured")
            ) : provider.models_last_sync_error ? (
              <span className={ui.syncIssue}>
                <span role="status">{t("models.syncIssue")}</span>
                {!isManaged && provider.support_model_discovery && (
                  <button
                    type="button"
                    aria-busy={!!syncing}
                    aria-disabled={!!syncing}
                    aria-label={
                      t("common.retry") +
                      " · " +
                      t("models.autoDiscoverModels") +
                      " · " +
                      providerName
                    }
                    onClick={(event) => void retry(event.currentTarget)}
                  >
                    {t(syncing ? "common.loading" : "common.retry")}
                  </button>
                )}
              </span>
            ) : (
              t("models.modelsCount", { count: totalCount })
            )}
            {provider.is_free_tier ? " · FREE" : ""}
          </small>
        </div>
      </div>
      {version}
      <div className={ui.actions}>
        {isManaged && (
          <button onClick={() => setUsage(true)}>{t("models.orgUsage")}</button>
        )}
        <button
          type="button"
          ref={manage}
          data-settings-target="models.manageModels"
          onClick={() => onOpenModels(provider)}
        >
          <Boxes size={15} />
          {t("models.manageModels")}
        </button>
        {!isManaged && (
          <>
            <button type="button" onClick={() => onOpenConfig(provider)}>
              <SlidersHorizontal size={14} />
              {t("models.configureAction")}
            </button>
            {items.length > 0 && (
              <Dropdown trigger={["click"]} menu={{ items }}>
                <button
                  type="button"
                  aria-label={t("models.moreActions") + " · " + providerName}
                >
                  <Ellipsis size={18} />
                </button>
              </Dropdown>
            )}
          </>
        )}
      </div>
      {isManaged && (
        <Modal
          title={t("models.orgUsage")}
          open={usage}
          onCancel={() => setUsage(false)}
          footer={null}
          destroyOnHidden
        >
          <HubProviderUsage />
        </Modal>
      )}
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
    </div>
  );
});
