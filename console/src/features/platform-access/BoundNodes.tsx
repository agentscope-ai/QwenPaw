import { useState } from "react";
import { useRequest } from "ahooks";
import { Alert, Button, Popconfirm } from "antd";
import { ChevronDown, ChevronUp, CircleAlert, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../hooks/useAppMessage";
import { platformAccessApi } from "./api";
import styles from "./platformAccess.module.less";

export function BoundNodes({
  currentId,
  busy,
  action,
}: {
  currentId: string | null;
  busy: boolean;
  action: (operation: () => Promise<unknown>) => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const { message } = useAppMessage();
  const [expanded, setExpanded] = useState(false);
  const { data, loading, error, refresh } = useRequest(
    platformAccessApi.nodes,
    {
      onError: () => {}, // Show the retry action inline.
    },
  );
  const full = !currentId && data?.quota.can_bind === false;
  const visible = expanded || full;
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

  return (
    <>
      {error ? (
        <Alert
          type="warning"
          message={t("platformAccess.nodesUnavailable")}
          action={
            <Button type="text" loading={loading} onClick={refresh}>
              {t("common.retry")}
            </Button>
          }
        />
      ) : data ? (
        <section className={styles.bindings}>
          {full && (
            <Alert
              type="warning"
              showIcon
              icon={<CircleAlert size={16} />}
              message={t("platformAccess.quotaReached")}
              description={t("platformAccess.freeSlot")}
            />
          )}
          <div className={styles.bindingHeader}>
            <button
              type="button"
              className={styles.toggle}
              onClick={() => setExpanded(!expanded)}
              disabled={full || !data.nodes.length}
              aria-expanded={visible}
            >
              {t("platformAccess.boundNodes")}
              <strong>
                {data.quota.used} / {data.quota.limit}
              </strong>
              {!full &&
                data.nodes.length > 0 &&
                (expanded ? (
                  <ChevronUp size={16} />
                ) : (
                  <ChevronDown size={16} />
                ))}
            </button>
            <Button
              type="text"
              aria-label={t("common.refresh")}
              icon={<RefreshCw size={15} />}
              loading={loading}
              disabled={busy}
              onClick={refresh}
            />
          </div>
          {visible && data.nodes.length > 0 && (
            <ul className={styles.nodeList}>
              {data.nodes.map((node) => {
                const shortId = node.id.slice(-8);
                return (
                  <li key={node.id}>
                    <div>
                      <strong title={node.name}>{node.name}</strong>
                      <span>
                        {new Date(node.created_at).toLocaleString(
                          i18n.language,
                        )}{" "}
                        · {shortId}
                      </span>
                    </div>
                    {node.id === currentId ? (
                      <span>{t("platformAccess.thisDevice")}</span>
                    ) : (
                      <Popconfirm
                        classNames={{ root: styles.revokeConfirm }}
                        placement="topRight"
                        title={t("platformAccess.revokeConfirm", {
                          name: node.name,
                          id: shortId,
                        })}
                        icon={null}
                        okText={t("platformAccess.disconnect")}
                        okButtonProps={{ danger: true }}
                        cancelText={t("common.cancel")}
                        onConfirm={() => disconnect(node.id)}
                      >
                        <Button
                          type="link"
                          danger
                          disabled={busy || loading}
                          aria-label={`${t("platformAccess.disconnect")} ${
                            node.name
                          } · ${shortId}`}
                        >
                          {t("platformAccess.disconnect")}
                        </Button>
                      </Popconfirm>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      ) : (
        <span className={styles.hint} role="status">
          {t("common.loading")}
        </span>
      )}
      {!currentId && (
        <Button
          type="primary"
          loading={busy}
          disabled={loading || (!error && full)}
          onClick={retry}
          block
        >
          {t("platformAccess.retryBind")}
        </Button>
      )}
    </>
  );
}
