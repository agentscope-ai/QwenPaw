import { PendingPanel } from "./PendingPanel";
import {
  AccessRecords,
  AccessConfirm,
} from "@/components/interaction/AccessRecords";
import {
  tabLabel,
  useAccessTitle,
} from "@/components/interaction/accessHeading";
import { SharedModal } from "@/components/interaction/SharedModal";
import styles from "../index.module.less";
import { SettingsDrawer as Drawer } from "@/components/interaction/SettingsDrawer";
import {
  useState,
  useMemo,
  useEffect,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";
import { Tabs, Button, Input, Select, Space, Typography } from "antd";
import { Plus as PlusOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import type React from "react";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import {
  accessControlApi,
  type ACLData,
  type ACLUserEntry,
} from "../../../../api/modules/accessControl";
import { getChannelLabel, type ChannelKey } from "./constants";
import { useSettingsSearchSurface } from "@/pages/SettingsCenter/SettingsSearchRequest";

export interface AccessControlDrawerProps {
  initialPending?: boolean;
  open: boolean;
  ownerAgentId: string | null;
  canMutate: (ownerAgentId: string) => boolean;
  onStale: () => void;
  onClose: () => void;
}

const identifyUser = (row: ACLUserEntry) => row.userId;

function toEntries(
  map: Record<string, { remark: string; username: string }> | undefined,
): ACLUserEntry[] {
  if (!map) return [];
  return Object.entries(map).map(([userId, info]) => ({
    userId,
    remark: info?.remark ?? "",
    username: info?.username ?? "",
  }));
}

export function AccessControlDrawer({
  open,
  ownerAgentId,
  canMutate,
  onStale,
  onClose,
  initialPending = false,
}: AccessControlDrawerProps) {
  const { t } = useTranslation();
  const [pending, setPending] = useState(initialPending);
  const [pendingCount, count] = useState<number>();
  const [pendingBusy, busy] = useState(false);
  const searchRequest = useSettingsSearchSurface("channels", open);
  const { message } = useAppMessage();
  const [allACLs, setAllACLs] = useState<Record<string, ACLData>>({});
  const [selectedChannel, setSelectedChannel] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [newUserId, setNewUserId] = useState("");
  const [newUsername, setNewUsername] = useState("");
  const [newRemark, setNewRemark] = useState("");
  const [activeTab, setActiveTab] = useState<"whitelist" | "blacklist">(
    "whitelist",
  );
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);
  const [sheet, setSheet] = useState<HTMLElement | null>(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [addLoading, setAddLoading] = useState(false);
  const [batchLoading, setBatchLoading] = useState(false);
  const [removingUserIds, setRemovingUserIds] = useState<Set<string>>(
    () => new Set(),
  );
  const loadVersionRef = useRef(0);
  const actionSequenceRef = useRef(0);
  const actionTokensRef = useRef(new Map<string, number>());

  const ensureCanMutate = useCallback(() => {
    if (ownerAgentId && canMutate(ownerAgentId)) return true;
    onStale();
    return false;
  }, [canMutate, onStale, ownerAgentId]);

  useLayoutEffect(() => {
    loadVersionRef.current += 1;
    actionTokensRef.current.clear();
    setAllACLs({});
    setSelectedChannel(null);
    setSelectedRowKeys([]);
    setNewUserId("");
    setNewUsername("");
    setNewRemark("");
    setActiveTab("whitelist");
    setPending(initialPending);
    count(undefined);
    busy(false);
    setAddModalOpen(false);
    setAddLoading(false);
    setLoadFailed(false);
    setLoading(false);
    setBatchLoading(false);
    setRemovingUserIds(new Set());
  }, [open, ownerAgentId, initialPending]);

  useEffect(() => {
    if (open && searchRequest?.surface === "channel-acl") {
      setPending(false);
      setSelectedRowKeys([]);
      setActiveTab(
        searchRequest.tabId === "blacklist" ? "blacklist" : "whitelist",
      );
    }
  }, [open, searchRequest]);

  const beginAction = (key: string) => {
    if (!ensureCanMutate() || actionTokensRef.current.has(key)) return null;
    const token = ++actionSequenceRef.current;
    actionTokensRef.current.set(key, token);
    return { key, token, ownerAgentId };
  };

  const ownsAction = (action: {
    key: string;
    token: number;
    ownerAgentId: string | null;
  }) =>
    action.ownerAgentId !== null &&
    action.ownerAgentId === ownerAgentId &&
    actionTokensRef.current.get(action.key) === action.token &&
    canMutate(action.ownerAgentId);

  const finishAction = (action: {
    key: string;
    token: number;
    ownerAgentId: string | null;
  }) => {
    if (!ownsAction(action)) return false;
    actionTokensRef.current.delete(action.key);
    return true;
  };

  const fetchACLs = useCallback(async () => {
    if (!ownerAgentId || !canMutate(ownerAgentId)) return;
    const loadVersion = ++loadVersionRef.current;
    setLoading(true);
    try {
      const data = await accessControlApi.getAclAll();
      if (loadVersion !== loadVersionRef.current || !canMutate(ownerAgentId))
        return;
      setLoadFailed(false);
      setAllACLs(data);
      setSelectedRowKeys([]);
      const keys = Object.keys(data);
      if (keys.length === 0) {
        setSelectedChannel(null);
      } else if (!selectedChannel || !keys.includes(selectedChannel)) {
        setSelectedChannel(
          searchRequest?.surface === "channel-acl" ? null : keys[0],
        );
      }
    } catch {
      if (loadVersion === loadVersionRef.current && canMutate(ownerAgentId)) {
        setLoadFailed(true);
        setSelectedRowKeys([]);
      }
    } finally {
      if (loadVersion === loadVersionRef.current) setLoading(false);
    }
  }, [canMutate, ownerAgentId, selectedChannel, searchRequest?.surface]);

  useEffect(() => {
    if (open && !pending) fetchACLs();
  }, [open, pending, fetchACLs]);

  const channelKeys = Object.keys(allACLs);
  const currentACL = selectedChannel ? allACLs[selectedChannel] : null;
  const handleAdd = async () => {
    if (!selectedChannel || !newUserId.trim()) return false;
    const channel = selectedChannel;
    const tab = activeTab;
    const actionOwner = beginAction(`add:${channel}:${tab}`);
    if (!actionOwner) return false;
    setAddLoading(true);
    const addApi =
      tab === "whitelist"
        ? accessControlApi.addAclWhitelist
        : accessControlApi.addAclBlacklist;
    try {
      await addApi([
        {
          channel,
          user_id: newUserId.trim(),
          remark: newRemark.trim(),
          username: newUsername.trim(),
        },
      ]);
      if (!ownsAction(actionOwner)) return false;
      message.success(t("channels.userAdded"));
      setNewUserId("");
      setNewUsername("");
      setNewRemark("");
      await fetchACLs();
      return ownsAction(actionOwner);
    } catch {
      if (ownsAction(actionOwner)) {
        message.error(t("channels.operationFailed"));
      }
      return false;
    } finally {
      if (finishAction(actionOwner)) setAddLoading(false);
    }
  };

  const handleRemove = async (userId: string) => {
    if (!selectedChannel) return;
    const removeKey = `${selectedChannel}:${userId}`;
    const removeOwner = beginAction(removeKey);
    if (!removeOwner) return;
    setRemovingUserIds((current) => new Set(current).add(removeKey));
    const removeApi =
      activeTab === "whitelist"
        ? accessControlApi.removeAclWhitelist
        : accessControlApi.removeAclBlacklist;
    try {
      await removeApi([{ channel: selectedChannel, user_id: userId }]);
      if (!ownsAction(removeOwner)) return;
      message.success(t("channels.userRemoved"));
      await fetchACLs();
    } catch {
      if (ownsAction(removeOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      if (finishAction(removeOwner)) {
        setRemovingUserIds((current) => {
          const next = new Set(current);
          next.delete(removeKey);
          return next;
        });
      }
    }
  };

  const handleRemarkSave = async (userId: string, remark: string) => {
    if (!selectedChannel) return;
    const channel = selectedChannel;
    const tab = activeTab;
    const actionOwner = beginAction(`remark:${channel}:${tab}:${userId}`);
    if (!actionOwner) return;
    try {
      await accessControlApi.updateAclRemark(channel, userId, remark);
      if (!ownsAction(actionOwner)) return;
      setAllACLs((prev) => {
        const channelData = prev[channel];
        if (!channelData) return prev;
        const list = channelData[tab];
        const existing = list[userId] ?? { remark: "", username: "" };
        return {
          ...prev,
          [channel]: {
            ...channelData,
            [tab]: {
              ...list,
              [userId]: { ...existing, remark },
            },
          },
        };
      });
    } catch {
      if (ownsAction(actionOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      finishAction(actionOwner);
    }
  };

  const handleBatchRemove = async () => {
    if (!selectedChannel || selectedRowKeys.length === 0) return;
    const removeOwner = beginAction(`batch:${selectedChannel}:${activeTab}`);
    if (!removeOwner) return;
    setBatchLoading(true);
    const removeApi =
      activeTab === "whitelist"
        ? accessControlApi.removeAclWhitelist
        : accessControlApi.removeAclBlacklist;
    try {
      await removeApi(
        selectedRowKeys.map((userId) => ({
          channel: selectedChannel,
          user_id: userId as string,
        })),
      );
      if (!ownsAction(removeOwner)) return;
      message.success(
        t("channels.batchSuccess", { count: selectedRowKeys.length }),
      );
      setSelectedRowKeys([]);
      await fetchACLs();
    } catch {
      if (ownsAction(removeOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      if (finishAction(removeOwner)) setBatchLoading(false);
    }
  };

  const entries = currentACL?.[activeTab];
  const listData = useMemo(() => toEntries(entries), [entries]);

  const handleUsernameSave = async (userId: string, username: string) => {
    if (!selectedChannel) return;
    const channel = selectedChannel;
    const tab = activeTab;
    const actionOwner = beginAction(`username:${channel}:${tab}:${userId}`);
    if (!actionOwner) return;
    try {
      await accessControlApi.updateUsername(channel, userId, username);
      if (!ownsAction(actionOwner)) return;
      setAllACLs((prev) => {
        const channelData = prev[channel];
        if (!channelData) return prev;
        const list = channelData[tab];
        const existing = list[userId] ?? { remark: "", username: "" };
        return {
          ...prev,
          [channel]: {
            ...channelData,
            [tab]: {
              ...list,
              [userId]: { ...existing, username },
            },
          },
        };
      });
    } catch {
      if (ownsAction(actionOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      finishAction(actionOwner);
    }
  };

  const locked =
    batchLoading || removingUserIds.size > 0 || addLoading || pendingBusy;
  const removal = t(
    activeTab === "whitelist"
      ? "confirmation.removeFromAllowlist"
      : "confirmation.removeFromBlocklist",
  );
  const remove = (id?: string) => (
    <AccessConfirm
      title={removal}
      description={selectedChannel + " · " + (id ?? selectedRowKeys.join("、"))}
      okText={removal}
      okButtonProps={{ danger: true }}
      disabled={locked}
      onConfirm={() => (id ? handleRemove(id) : handleBatchRemove())}
    >
      <Button
        type="text"
        danger={!id}
        disabled={locked}
        loading={
          id ? removingUserIds.has(selectedChannel + ":" + id) : batchLoading
        }
      >
        {t("channels.batchRemove")}
      </Button>
    </AccessConfirm>
  );
  const { title, slot } = useAccessTitle(t("channels.manageAccessControl"));
  return (
    <Drawer
      width={924}
      title={title}
      open={open}
      onClose={onClose}
      destroyOnHidden
    >
      <div data-settings-target={pending ? undefined : "channels." + activeTab}>
        <Tabs
          activeKey={pending ? "pending" : activeTab}
          onChange={(k) => {
            if (locked) return;
            setPending(k === "pending");
            if (k !== "pending") setActiveTab(k as "whitelist" | "blacklist");
            setSelectedRowKeys([]);
          }}
          items={[
            {
              key: "pending",
              label: tabLabel(t("channels.pendingApprovals"), pendingCount),
            },
            ...(["whitelist", "blacklist"] as const).map((k) => ({
              key: k,
              label: tabLabel(
                t("channels." + k),
                !pending && !loadFailed && currentACL
                  ? Object.keys(currentACL[k] || {}).length
                  : undefined,
              ),
            })),
          ]}
        />
        {pending ? (
          <PendingPanel
            slot={slot}
            open={open}
            ownerAgentId={ownerAgentId}
            onStale={onStale}
            canMutate={canMutate}
            count={count}
            busy={busy}
          />
        ) : loadFailed ? (
          <div role="alert" className={styles.loadError}>
            <span>{t("channels.loadFailed")}</span>
            <Button loading={loading} onClick={() => void fetchACLs()}>
              {t("common.retry")}
            </Button>
          </div>
        ) : (
          <>
            {!selectedChannel && searchRequest?.surface === "channel-acl" && (
              <p role="status">
                {t(
                  "settingsCenter.searchSelectChannel",
                  "Choose a channel to locate this setting.",
                )}
              </p>
            )}
            <AccessRecords
              slot={slot}
              key={activeTab + selectedChannel}
              rows={listData}
              identify={identifyUser}
              selection={selectedRowKeys}
              setSelection={setSelectedRowKeys}
              busy={locked}
              loading={loading}
              empty={t(
                activeTab === "whitelist"
                  ? "channels.noWhitelistUsers"
                  : "channels.noBlacklistUsers",
              )}
              describe={(r) => ({
                name: r.username,
                id: r.userId,
                source: selectedChannel
                  ? getChannelLabel(selectedChannel as ChannelKey, t)
                  : "",
                remark: r.remark,
                onName: (v) => handleUsernameSave(r.userId, v),
                onRemark: (v) => handleRemarkSave(r.userId, v),
              })}
              filter={
                <Select
                  value={selectedChannel}
                  onChange={(value) => {
                    setSelectedChannel(value);
                    setSelectedRowKeys([]);
                  }}
                  aria-label={t("channels.filterByChannel")}
                  disabled={!channelKeys.length || locked}
                  placeholder={t("channels.filterByChannel")}
                  options={channelKeys.map((key) => ({
                    label: getChannelLabel(key as ChannelKey, t),
                    value: key,
                  }))}
                />
              }
              add={
                <Button
                  type="primary"
                  icon={<PlusOutlined size="1em" />}
                  disabled={!selectedChannel || locked}
                  onClick={(event) => {
                    setSheet(
                      event.currentTarget.closest<HTMLElement>(
                        "[data-vaul-drawer]",
                      ),
                    );
                    setAddModalOpen(true);
                  }}
                >
                  {t("channels.addUser")}
                </Button>
              }
              actions={(r) => remove(r.userId)}
              batch={remove()}
            />
          </>
        )}
        <SharedModal
          getContainer={sheet ?? undefined}
          title={[
            t("channels.addUser"),
            selectedChannel &&
              getChannelLabel(selectedChannel as ChannelKey, t),
            t("channels." + activeTab),
          ].join(" · ")}
          open={addModalOpen}
          onCancel={() => {
            setAddModalOpen(false);
            setNewUserId("");
            setNewUsername("");
            setNewRemark("");
          }}
          onOk={async () => {
            if (await handleAdd()) setAddModalOpen(false);
          }}
          confirmLoading={addLoading}
          okButtonProps={{ disabled: addLoading || !newUserId.trim() }}
          destroyOnHidden
        >
          <Space direction="vertical" style={{ width: "100%" }} size={16}>
            <div>
              <Typography.Text
                strong
                style={{ display: "block", marginBottom: 6 }}
              >
                {t("channels.userId")}
              </Typography.Text>
              <Input
                aria-label={t("channels.userId")}
                placeholder={t("channels.addUserPlaceholder")}
                value={newUserId}
                onChange={(e) => setNewUserId(e.target.value)}
              />
            </div>
            <div>
              <Typography.Text
                strong
                style={{ display: "block", marginBottom: 6 }}
              >
                {t("channels.username")}
              </Typography.Text>
              <Input
                aria-label={t("channels.username")}
                placeholder={t("channels.usernamePlaceholder")}
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
              />
            </div>
            <div>
              <Typography.Text
                strong
                style={{ display: "block", marginBottom: 6 }}
              >
                {t("channels.remark")}
              </Typography.Text>
              <Input
                aria-label={t("channels.remark")}
                placeholder={t("channels.remarkPlaceholder")}
                value={newRemark}
                onChange={(e) => setNewRemark(e.target.value)}
              />
            </div>
          </Space>
        </SharedModal>
      </div>
    </Drawer>
  );
}
