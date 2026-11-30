import { Alert, Button, Empty, Input, Select, Skeleton } from "antd";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { knowledgeSpacesApi } from "../../api/modules/knowledge";
import KnowledgeUserPicker, {
  type KnowledgeUserChoice,
} from "./KnowledgeUserPicker";
import { useKnowledgeData } from "./knowledgeNavigation";
import styles from "./index.module.less";

export default function KnowledgeManagerRecovery() {
  const { t } = useTranslation();
  const [revision, setRevision] = useState(0);
  const [spaceId, setSpaceId] = useState<string>();
  const [user, setUser] = useState<KnowledgeUserChoice | null>(null);
  const [reason, setReason] = useState("");
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const orphaned = useKnowledgeData(
    "orphaned",
    revision,
    knowledgeSpacesApi.orphaned,
  );
  const spaces = orphaned?.data?.items;
  const recover = async () => {
    if (!spaceId || !user || !reason.trim()) return;
    setFailed(false);
    setBusy(true);
    try {
      await knowledgeSpacesApi.recoverManager(
        spaceId,
        user.user_id,
        reason.trim(),
      );
      setSpaceId(undefined);
      setUser(null);
      setReason("");
      setRevision((value) => value + 1);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  const hasError = failed || Boolean(orphaned?.error);
  return (
    <>
      <p>{t("knowledge.recovery.hint")}</p>
      {hasError && (
        <Alert showIcon type="error" message={t("knowledge.actionFailed")} />
      )}
      {spaces?.length ? (
        <form
          className={styles.form}
          onSubmit={(event) => {
            event.preventDefault();
            void recover();
          }}
        >
          <Select<string>
            className={styles.userPicker}
            placeholder={t("knowledge.recovery.space")}
            aria-label={t("knowledge.recovery.space")}
            options={spaces.map((item) => ({
              value: item.id,
              label: item.name,
            }))}
            value={spaceId}
            onChange={setSpaceId}
            disabled={busy}
          />
          <KnowledgeUserPicker
            selected={user}
            disabled={busy}
            onSelect={setUser}
          />
          <Input.TextArea
            placeholder={t("knowledge.recovery.reason")}
            aria-label={t("knowledge.recovery.reason")}
            value={reason}
            maxLength={500}
            disabled={busy}
            onChange={(event) => setReason(event.target.value)}
          />
          <Button
            htmlType="submit"
            type="primary"
            loading={busy}
            disabled={!spaceId || !user || !reason.trim()}
          >
            {t("knowledge.recovery.assign")}
          </Button>
        </form>
      ) : spaces ? (
        <Empty description={t("knowledge.recovery.empty")} />
      ) : (
        !hasError && <Skeleton active />
      )}
    </>
  );
}
