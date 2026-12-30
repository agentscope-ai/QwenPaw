import { useState } from "react";
import { useRequest } from "ahooks";
import { Alert, Button, Tooltip } from "antd";
import { ChevronDown, CircleAlert, Monitor, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../hooks/useAppMessage";
import { platformAccessApi } from "./api";
import styles from "./platformAccess.module.less";

function Presence({ online, pending }: { online?: boolean; pending: boolean }) {
  const { t } = useTranslation();
  const label =
    online === undefined
      ? pending
        ? "common.loading"
        : "platformAccess.unknownStatus"
      : online
      ? "platformAccess.online"
      : "platformAccess.offline";
  return (
    <span className={styles.presence} data-online={online}>
      {t(label)}
    </span>
  );
}

export function BoundNodes({
  currentId,
  pendingId,
  busy,
  action,
}: {
  currentId: string | null;
  pendingId?: string | null;
  busy: boolean;
  action: (operation: () => Promise<unknown>) => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const { message, modal } = useAppMessage();
  const [expanded, setExpanded] = useState(false);
  const { data, loading, error, refresh } = useRequest(
    platformAccessApi.nodes,
    {
      onError: () => {}, // Show the retry action inline.
    },
  );
  // Retrying a local save needs no additional Platform slot.
  const thisDeviceId = currentId ?? pendingId;
  const full = !thisDeviceId && data?.quota.can_bind === false;
  const visible = (!currentId || expanded) && !!data?.nodes.length;
  const presence = useRequest(platformAccessApi.nodeStatus, {
    ready: visible,
    refreshDeps: [data],
    pollingInterval: visible ? 30000 : 0,
    pollingWhenHidden: false,
    onError: () => {}, // Presence is optional for managing a binding.
  });

  const disconnect = (id: string) =>
    action(async () => {
      try {
        await platformAccessApi.revokeNode(id);
      } catch {
        message.error({ key: id, content: t("platformAccess.revokeFailed") });
        return;
      }
      message.success({ key: id, content: t("platformAccess.revoked") });
      refresh();
    });
  const retry = () =>
    action(async () => {
      try {
        await platformAccessApi.bind();
      } catch (err) {
        refresh();
        throw err;
      }
    });

  const title = (
    <>
      {t("platformAccess.boundNodes")}
      {data && (
        <span className={styles.count}>
          {data.quota.used} / {data.quota.limit}
        </span>
      )}
    </>
  );

  return (
    <>
      <section className={styles.bindings} aria-busy={loading}>
        <div className={styles.bindingHeader}>
          {currentId && data?.nodes.length ? (
            <button
              type="button"
              className={styles.toggle}
              onClick={() => setExpanded(!expanded)}
              aria-expanded={expanded}
            >
              {title}
              <ChevronDown size={16} aria-hidden />
            </button>
          ) : (
            <h3>{title}</h3>
          )}
          <Tooltip title={t("common.refresh")} trigger={["hover", "focus"]}>
            <Button
              className={styles.refresh}
              type="text"
              aria-label={t("common.refresh")}
              icon={<RefreshCw size={16} />}
              loading={loading}
              disabled={busy}
              onClick={refresh}
            />
          </Tooltip>
        </div>
        {error && (
          <Alert
            type="warning"
            message={t("platformAccess.nodesUnavailable")}
          />
        )}
        {!data && loading && (
          <span className={styles.hint} role="status">
            {t("common.loading")}
          </span>
        )}
        {visible && (
          <ul className={styles.nodeList}>
            {data.nodes.map((node) => {
              const shortId = node.id.slice(-8);
              const date = new Date(node.created_at);
              return (
                <li key={node.id}>
                  <Monitor
                    size={20}
                    strokeWidth={1.75}
                    aria-hidden
                    className={styles.monitor}
                  />
                  <div className={styles.nodeDetails}>
                    <div className={styles.nodeTitle}>
                      <strong title={node.name}>{node.name}</strong>
                      <Presence
                        online={
                          presence.error ? undefined : presence.data?.[node.id]
                        }
                        pending={presence.loading}
                      />
                    </div>
                    <div className={styles.nodeMeta}>
                      <time
                        dateTime={node.created_at}
                        title={date.toLocaleString(i18n.language)}
                      >
                        {t("platformAccess.boundAt", {
                          date: date.toLocaleDateString(i18n.language),
                        })}
                      </time>
                      <code>ID {shortId}</code>
                    </div>
                  </div>
                  {node.id === thisDeviceId ? (
                    <span className={styles.current}>
                      {t("platformAccess.thisDevice")}
                    </span>
                  ) : (
                    <Button
                      className={styles.revoke}
                      disabled={busy || loading || !!error}
                      aria-label={`${t("platformAccess.disconnect")} ${
                        node.name
                      } · ${shortId}`}
                      onClick={() =>
                        modal.confirm({
                          className: styles.revokeConfirm,
                          centered: true,
                          icon: null,
                          title: t("platformAccess.revokeConfirm", {
                            name: node.name,
                            id: shortId,
                          }),
                          content: t("platformAccess.revokeImpact"),
                          okText: t("platformAccess.disconnect"),
                          okButtonProps: { danger: true },
                          autoFocusButton: "cancel",
                          cancelText: t("common.cancel"),
                          onOk: () => disconnect(node.id),
                        })
                      }
                    >
                      {t("platformAccess.disconnect")}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {full && !error && (
          <p className={styles.limit} role="status">
            <CircleAlert size={16} aria-hidden />
            {t("platformAccess.freeSlot")}
          </p>
        )}
      </section>
      {!currentId && !full && (data || error) && (
        <Button
          type="primary"
          loading={busy}
          disabled={loading}
          onClick={retry}
          block
        >
          {t("platformAccess.retryBind")}
        </Button>
      )}
    </>
  );
}
