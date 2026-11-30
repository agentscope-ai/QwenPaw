import {
  Alert,
  Button,
  Empty,
  Input,
  List,
  Modal,
  Select,
  Skeleton,
  Space,
  Tag,
} from "antd";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeAccessRequest,
  type KnowledgeSpace,
} from "../../api/modules/knowledge";
import { formatKnowledgeDate, useKnowledgeData } from "./knowledgeNavigation";
import styles from "./index.module.less";

interface Props {
  space: KnowledgeSpace;
  review?: boolean;
  onClose: () => void;
  onChanged: () => void;
}

export default function KnowledgeRequestDialog({
  space,
  review,
  onClose,
  onChanged,
}: Props) {
  const { t, i18n } = useTranslation();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const [role, setRole] = useState<"viewer" | "contributor">("viewer");
  const load = useCallback(
    (signal: AbortSignal) =>
      knowledgeSpacesApi.accessRequests(space.id, signal),
    [space.id],
  );
  const requests = useKnowledgeData(review ? space.id : null, revision, load);
  const change = async (action: () => Promise<unknown>, close = false) => {
    setBusy(true);
    setFailed(false);
    try {
      await action();
      onChanged();
      if (close) onClose();
      else setRevision((value) => value + 1);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      open
      title={t(
        review ? "knowledge.requests.review" : "knowledge.requests.apply",
      )}
      onCancel={onClose}
      footer={review ? null : undefined}
      okText={t("knowledge.requests.send")}
      cancelText={t("common.cancel")}
      confirmLoading={busy}
      closable={!busy}
      maskClosable={!busy}
      onOk={() =>
        void change(
          () => knowledgeSpacesApi.submitAccess(space.id, reason.trim()),
          true,
        )
      }
    >
      {(failed || Boolean(requests?.error)) && (
        <Alert showIcon type="error" message={t("knowledge.actionFailed")} />
      )}
      {!review ? (
        <div className={styles.notice}>
          <p>{t("knowledge.requests.applyHint", { name: space.name })}</p>
          <Input.TextArea
            aria-label={t("knowledge.requests.reason")}
            placeholder={t("knowledge.requests.reason")}
            autoSize={{ minRows: 3, maxRows: 6 }}
            maxLength={500}
            value={reason}
            disabled={busy}
            onChange={(event) => setReason(event.target.value)}
          />
        </div>
      ) : !requests?.data ? (
        !requests?.error && <Skeleton active />
      ) : (
        <>
          <Select<"viewer" | "contributor">
            aria-label={t("knowledge.role")}
            value={role}
            disabled={busy}
            options={[
              { value: "viewer", label: t("knowledge.space.roles.viewer") },
              {
                value: "contributor",
                label: t("knowledge.space.roles.contributor"),
              },
            ]}
            onChange={setRole}
          />
          <List<KnowledgeAccessRequest>
            rowKey="id"
            dataSource={requests.data.items}
            locale={{
              emptyText: <Empty description={t("knowledge.requests.empty")} />,
            }}
            renderItem={(item) => (
              <List.Item>
                <div>
                  <strong>
                    {item.display_name || t("knowledge.space.unnamedPrincipal")}
                  </strong>
                  <p className={styles.muted}>
                    {formatKnowledgeDate(item.created_at, i18n.language)}
                  </p>
                  {item.reason && <p>{item.reason}</p>}
                </div>
                {item.status === "pending" ? (
                  <Space>
                    <Button
                      size="small"
                      disabled={busy}
                      onClick={() =>
                        void change(() =>
                          knowledgeSpacesApi.decideAccess(
                            space.id,
                            item.id,
                            false,
                            role,
                          ),
                        )
                      }
                    >
                      {t("knowledge.requests.reject")}
                    </Button>
                    <Button
                      size="small"
                      type="primary"
                      disabled={busy}
                      onClick={() =>
                        void change(() =>
                          knowledgeSpacesApi.decideAccess(
                            space.id,
                            item.id,
                            true,
                            role,
                          ),
                        )
                      }
                    >
                      {t("knowledge.requests.approve")}
                    </Button>
                  </Space>
                ) : (
                  <Tag>
                    {t(`knowledge.requests.status.${item.status}`, {
                      defaultValue: "—",
                    })}
                  </Tag>
                )}
              </List.Item>
            )}
          />
        </>
      )}
    </Modal>
  );
}
