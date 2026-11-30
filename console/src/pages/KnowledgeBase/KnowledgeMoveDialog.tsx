import { Alert, Checkbox, Modal, Select, Space } from "antd";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeFolder,
  type KnowledgeMoveImpact,
  type KnowledgeMoveTarget,
  type KnowledgeSpace,
} from "../../api/modules/knowledge";

interface Props {
  source: KnowledgeMoveTarget;
  name: string;
  spaces: KnowledgeSpace[];
  onClose: () => void;
  onMoved: (target: KnowledgeMoveTarget) => void;
}

export function knowledgeFolderTrail<
  T extends { id: string; parent_id: string | null },
>(folders: T[], id: string | null) {
  const nodes = new Map(folders.map((folder) => [folder.id, folder]));
  const trail: T[] = [];
  const checked = new Set<string>();
  while (id && !checked.has(id)) {
    const entry = nodes.get(id);
    if (!entry) break;
    trail.unshift(entry);
    checked.add(id);
    id = entry.parent_id;
  }
  return trail;
}

export default function KnowledgeMoveDialog({
  source,
  name,
  spaces,
  onClose,
  onMoved,
}: Props) {
  const { t } = useTranslation();
  const [spaceId, setSpaceId] = useState(source.space_id);
  const [folderId, setFolderId] = useState<string | null>(source.folder_id);
  const [folders, setFolders] = useState<KnowledgeFolder[] | null>(null);
  const [impact, setImpact] = useState<KnowledgeMoveImpact | null>(null);
  const [approved, setApproved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const target = { ...source, space_id: spaceId, folder_id: folderId };
  const rootAllowed = spaces.find((space) => space.id === spaceId)?.can_manage;
  const targetAllowed =
    folderId === null
      ? rootAllowed
      : folders?.some((folder) => folder.id === folderId && folder.can_manage);

  useEffect(() => {
    const controller = new AbortController();
    setFolders(null);
    void knowledgeSpacesApi
      .folders(spaceId, controller.signal)
      .then(({ items }) => {
        if (!controller.signal.aborted) setFolders(items);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [spaceId]);

  const resetReview = () => {
    setImpact(null);
    setApproved(false);
    setFailed(false);
  };
  const submit = async () => {
    setBusy(true);
    setFailed(false);
    try {
      if (!impact) {
        setImpact(await knowledgeSpacesApi.previewMove(target));
      } else {
        await knowledgeSpacesApi.move(target, impact.revision, approved);
        onMoved(target);
      }
    } catch {
      setFailed(true);
      setImpact(null);
      setApproved(false);
    } finally {
      setBusy(false);
    }
  };

  const destinations = (folders ?? []).filter(
    (folder) =>
      folder.can_manage &&
      !(
        source.kind === "folder" &&
        source.space_id === spaceId &&
        knowledgeFolderTrail(folders ?? [], folder.id).some(
          (node) => node.id === source.id,
        )
      ),
  );
  const unchanged =
    source.space_id === spaceId && source.folder_id === folderId;
  return (
    <Modal
      open
      title={t("knowledge.move.title", { name })}
      confirmLoading={busy}
      closable={!busy}
      maskClosable={!busy}
      okText={t(impact ? "knowledge.move.confirm" : "knowledge.move.preview")}
      cancelText={t("common.cancel")}
      okButtonProps={{
        disabled:
          unchanged || !targetAllowed || (impact?.expansion && !approved),
      }}
      onCancel={onClose}
      onOk={() => void submit()}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <Select
          style={{ width: "100%" }}
          aria-label={t("knowledge.move.targetSpace")}
          value={spaceId}
          disabled={busy || source.kind === "folder"}
          options={spaces
            .filter((space) => space.can_manage)
            .map((space) => ({
              value: space.id,
              label: space.name,
            }))}
          onChange={(value) => {
            resetReview();
            setSpaceId(value);
            setFolderId(null);
          }}
        />
        <Select
          style={{ width: "100%" }}
          aria-label={t("knowledge.move.targetFolder")}
          value={folderId ?? ""}
          disabled={busy}
          loading={folders === null && !failed}
          options={[
            {
              value: "",
              label: t("knowledge.space.root"),
              disabled: !rootAllowed,
            },
            ...destinations.map((folder) => ({
              value: folder.id,
              label: knowledgeFolderTrail(folders ?? [], folder.id)
                .map((node) => node.name)
                .join(" / "),
            })),
          ]}
          onChange={(value) => {
            resetReview();
            setFolderId(value || null);
          }}
        />
        {failed && (
          <Alert showIcon type="error" message={t("knowledge.move.failed")} />
        )}
        {impact && (
          <>
            <Alert
              showIcon
              type={impact.expansion ? "warning" : "info"}
              message={t(
                impact.expansion
                  ? "knowledge.move.expanded"
                  : "knowledge.move.noExpansion",
              )}
              description={impact.impact
                .filter(({ added, removed }) => added || removed)
                .map((entry) => (
                  <div key={entry.action}>
                    {t("knowledge.move.change", {
                      action: t(`knowledge.move.actions.${entry.action}`, {
                        defaultValue: entry.action,
                      }),
                      added: entry.added,
                      removed: entry.removed,
                    })}
                  </div>
                ))}
            />
            {impact.expansion && (
              <Checkbox
                checked={approved}
                onChange={(event) => setApproved(event.target.checked)}
              >
                {t("knowledge.space.approveExpansion")}
              </Checkbox>
            )}
          </>
        )}
      </Space>
    </Modal>
  );
}
