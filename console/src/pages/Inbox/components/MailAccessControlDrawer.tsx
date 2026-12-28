import { MCPFeatureStatus } from "@/components/MCPFeatureStatus";
import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { Button, Space, Typography, Select, Tabs, Input } from "antd";
import { SettingsDrawer as Drawer } from "@/components/interaction/SettingsDrawer";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import {
  AccessRecords,
  AccessConfirm,
  Decisions,
} from "@/components/interaction/AccessRecords";
import {
  tabLabel,
  useAccessTitle,
} from "@/components/interaction/accessHeading";
import { Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../hooks/useAppMessage";
import {
  mailAccessControlApi,
  type MailACLData,
  type MailACLUserEntry,
  type MailPendingEntry,
  type MailUserInfo,
} from "../../../api/modules/mailAccessControl";

const { Text } = Typography;

type PendingAction = "approve" | "deny" | "dismiss";

const ACTION_API_MAP: Record<
  PendingAction,
  typeof mailAccessControlApi.approveMailPending
> = {
  approve: mailAccessControlApi.approveMailPending,
  deny: mailAccessControlApi.denyMailPending,
  dismiss: mailAccessControlApi.dismissMailPending,
};

function toMailEntries(
  agentId: string,
  map: Record<string, MailUserInfo> | undefined,
): MailACLUserEntry[] {
  if (!map) return [];
  return Object.entries(map).map(([address, info]) => ({
    agent_id: agentId,
    address,
    display_name: info?.display_name ?? "",
    remark: info?.remark ?? "",
  }));
}

/**
 * Parse a human-readable sender name out of the raw display name.
 * Returns "-" when the name is empty or identical to the email address.
 */
function parseSenderName(displayName: string, address: string): string {
  if (!displayName) return "-";
  // Extract the part before <...> as the nickname
  const match = displayName.match(/^(.*?)</);
  let nick = (match ? match[1] : displayName).trim();
  // Strip wrapping quotes
  nick = nick.replace(/^["']+|["']+$/g, "").trim();
  if (!nick) return "-";
  // Nickname identical to the email address -> show "-"
  if (nick.toLowerCase() === address.toLowerCase()) return "-";
  return nick;
}

/**
 * Validate a sender address: either a normal email (user@domain.com)
 * or a domain wildcard (*@domain.com).
 */
function isValidSenderAddress(address: string): boolean {
  const email = /^[^\s@*]+@[^\s@]+\.[^\s@]+$/;
  const wildcard = /^\*@[^\s@*]+\.[^\s@]+$/;
  return email.test(address) || wildcard.test(address);
}

interface MailAccessControlDrawerProps {
  open: boolean;
  onClose: () => void;
}

export function MailAccessControlDrawer({
  open,
  onClose,
}: MailAccessControlDrawerProps) {
  return open ? <MailPanel onClose={onClose} open={open} /> : null;
}
function MailPanel({ open, onClose }: MailAccessControlDrawerProps) {
  const { t } = useTranslation();
  const { title, slot } = useAccessTitle(t("inbox.mailAccessControl"));
  const [pendingTab, setPendingTab] = useState(true);
  const [readErrors, setErrors] = useState({
    pending: false,
    lists: false,
    agents: false,
  });
  const [sheet, setSheet] = useState<HTMLElement | null>(null);
  const [adding, setAdding] = useState(false);
  const [target, setTarget] = useState<string>();
  const mutation = useRef(false);
  const run = async (fn: () => Promise<void>) => {
    if (mutation.current) return;
    mutation.current = true;
    try {
      await fn();
    } finally {
      mutation.current = false;
    }
  };

  const { message } = useAppMessage();
  const [mcpRecovery, setMcpRecovery] = useState<string[]>([]);
  const recoverMCP = (error: unknown, agentIds: string[]) => {
    if (
      error instanceof Error &&
      error.message.includes("mcp_plugin_unavailable")
    ) {
      setMcpRecovery([...new Set(agentIds)]);
    }
  };

  // --- Pending section state ---
  const [pending, setPending] = useState<MailPendingEntry[]>([]);
  const [pendingLoading, setPendingLoading] = useState(false);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [batchLoading, setBatchLoading] = useState(false);
  const [selectedPendingKeys, setSelectedPendingKeys] = useState<string[]>([]);
  const [selectedAgents, setSelectedAgents] = useState<string[]>([]);

  // --- List section state ---
  const [allACLs, setAllACLs] = useState<Record<string, MailACLData>>({});
  const [listLoading, setListLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<"whitelist" | "blacklist">(
    "whitelist",
  );
  const [selectedAgent, setSelectedAgent] = useState<string | undefined>(
    undefined,
  );
  const [selectedListKeys, setSelectedListKeys] = useState<string[]>([]);
  const [listBatchLoading, setListBatchLoading] = useState(false);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [newAddress, setNewAddress] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newRemark, setNewRemark] = useState("");
  const [mailAgents, setMailAgents] = useState<string[]>([]);

  // --- Fetch pending ---
  const fetchPending = useCallback(async () => {
    setPendingLoading(true);
    try {
      const data = await mailAccessControlApi.getMailPendingAll();
      setPending(data);
      setErrors((e) => ({ ...e, pending: false }));
      setSelectedPendingKeys([]);
    } catch {
      setErrors((e) => ({ ...e, pending: true }));
    } finally {
      setPendingLoading(false);
    }
  }, []);

  // --- Fetch lists ---
  const fetchLists = useCallback(async () => {
    setListLoading(true);
    try {
      const data = await mailAccessControlApi.getMailAclAll();
      setAllACLs(data || {});
      setErrors((e) => ({ ...e, lists: false }));
      setSelectedListKeys([]);
    } catch {
      setErrors((e) => ({ ...e, lists: true }));
    } finally {
      setListLoading(false);
    }
  }, []);

  // --- Fetch mail-enabled agents ---
  const fetchMailAgents = useCallback(async () => {
    try {
      const data = await mailAccessControlApi.getMailAgents();
      setMailAgents(data?.agents || []);
      setErrors((e) => ({ ...e, agents: false }));
    } catch {
      setErrors((e) => ({ ...e, agents: true }));
    }
  }, []);

  useEffect(() => {
    if (open) {
      fetchPending();
      fetchLists();
      fetchMailAgents();
      setSelectedPendingKeys([]);
      setSelectedListKeys([]);
    }
  }, [open, fetchPending, fetchLists, fetchMailAgents]);

  // --- Pending helpers ---
  const availableAgents = Array.from(
    new Set([
      ...mailAgents,
      ...Object.keys(allACLs),
      ...pending.map((r) => r.agent_id),
    ]),
  );

  const filteredPending = useMemo(() => {
    if (selectedAgents.length === 0) return pending;
    return pending.filter((entry) => selectedAgents.includes(entry.agent_id));
  }, [pending, selectedAgents]);

  const selectedPendingEntries = useMemo(
    () =>
      selectedPendingKeys.map((key) => {
        const [agent_id, ...rest] = key.split(":");
        return { agent_id, address: rest.join(":") };
      }),
    [selectedPendingKeys],
  );

  const handlePendingRemarkSave = async (
    entry: MailPendingEntry,
    remark: string,
  ) => {
    try {
      await mailAccessControlApi.updateMailPendingRemark(
        entry.agent_id,
        entry.sender_address,
        remark,
      );
      setPending((prev) =>
        prev.map((p) =>
          p.agent_id === entry.agent_id &&
          p.sender_address === entry.sender_address
            ? { ...p, remark }
            : p,
        ),
      );
    } catch {
      message.error(t("common.operationFailed"));
    }
  };

  const handlePendingAction = async (
    entry: MailPendingEntry,
    action: PendingAction,
  ) => {
    const key = `${entry.agent_id}:${entry.sender_address}`;
    setActionLoading(key);
    try {
      await ACTION_API_MAP[action]([
        { agent_id: entry.agent_id, address: entry.sender_address },
      ]);
      message.success(t(`inbox.${action}`));
      await fetchPending();
      await fetchLists();
    } catch (error) {
      recoverMCP(error, [entry.agent_id]);
      message.error(t("common.operationFailed"));
    } finally {
      setActionLoading(null);
    }
  };

  const handleBatchPendingAction = async (action: PendingAction) => {
    setBatchLoading(true);
    try {
      await ACTION_API_MAP[action](selectedPendingEntries);
      message.success(
        t(`inbox.batch${action.charAt(0).toUpperCase() + action.slice(1)}`),
      );
      setSelectedPendingKeys([]);
      await fetchPending();
      await fetchLists();
    } catch (error) {
      recoverMCP(
        error,
        selectedPendingEntries.map((entry) => entry.agent_id),
      );
      message.error(t("common.operationFailed"));
    } finally {
      setBatchLoading(false);
    }
  };

  // --- List helpers ---
  const listData: MailACLUserEntry[] = useMemo(() => {
    if (!selectedAgent) {
      // No agent selected: merge all agents' data, each entry keeps its own agent_id
      const merged: MailACLUserEntry[] = [];
      Object.entries(allACLs).forEach(([agentId, acl]) => {
        const map = activeTab === "whitelist" ? acl.whitelist : acl.blacklist;
        merged.push(...toMailEntries(agentId, map));
      });
      return merged;
    }
    const acl = allACLs[selectedAgent];
    if (!acl) return [];
    const map = activeTab === "whitelist" ? acl.whitelist : acl.blacklist;
    return toMailEntries(selectedAgent, map);
  }, [activeTab, selectedAgent, allACLs]);

  const handleRemoveFromList = async (record: MailACLUserEntry) => {
    const removeApi =
      activeTab === "whitelist"
        ? mailAccessControlApi.removeMailWhitelist
        : mailAccessControlApi.removeMailBlacklist;
    try {
      setListBatchLoading(true);
      await removeApi([{ agent_id: record.agent_id, address: record.address }]);
      message.success(t("inbox.removeSuccess"));
      await fetchLists();
    } catch {
      message.error(t("common.operationFailed"));
    }
    setListBatchLoading(false);
  };

  const handleBatchRemove = async () => {
    if (selectedListKeys.length === 0) return;
    setListBatchLoading(true);
    const removeApi =
      activeTab === "whitelist"
        ? mailAccessControlApi.removeMailWhitelist
        : mailAccessControlApi.removeMailBlacklist;
    try {
      await removeApi(
        selectedListKeys.map((key) => {
          const [agent_id, ...rest] = key.split(":");
          return { agent_id, address: rest.join(":") };
        }),
      );
      message.success(t("inbox.removeSuccess"));
      setSelectedListKeys([]);
      await fetchLists();
    } catch {
      message.error(t("common.operationFailed"));
    } finally {
      setListBatchLoading(false);
    }
  };

  const handleAddToList = async () => {
    if (!newAddress.trim()) return;
    if (!isValidSenderAddress(newAddress.trim())) {
      message.error(t("inbox.invalidAddress"));
      return;
    }
    const addApi =
      activeTab === "whitelist"
        ? mailAccessControlApi.addMailWhitelist
        : mailAccessControlApi.addMailBlacklist;
    setAdding(true);
    try {
      await addApi([
        {
          agent_id: target || "",
          address: newAddress.trim(),
          remark: newRemark.trim() || undefined,
          display_name: newDisplayName.trim() || undefined,
        },
      ]);
      message.success(
        target ? t("inbox.addSender") : t("inbox.addedToAllAgents"),
      );
      setNewAddress("");
      setNewDisplayName("");
      setNewRemark("");
      setAddModalOpen(false);
      await fetchLists();
    } catch {
      message.error(t("common.operationFailed"));
    } finally {
      setAdding(false);
    }
  };

  const locked = !!actionLoading || batchLoading || listBatchLoading || adding;
  const failure = pendingTab ? readErrors.pending : readErrors.lists;
  const listKey = (r: MailACLUserEntry) => r.agent_id + ":" + r.address;
  const pendingKey = (r: MailPendingEntry) =>
    r.agent_id + ":" + r.sender_address;
  const removal = t(
    activeTab === "whitelist"
      ? "confirmation.removeFromAllowlist"
      : "confirmation.removeFromBlocklist",
  );
  const remove = (r?: MailACLUserEntry) => (
    <AccessConfirm
      title={removal}
      description={r ? listKey(r) : selectedListKeys.join(" · ")}
      okText={removal}
      okButtonProps={{ danger: true }}
      disabled={locked}
      onConfirm={() =>
        run(() => (r ? handleRemoveFromList(r) : handleBatchRemove()))
      }
    >
      <Button type="text" danger={!r} disabled={locked}>
        {t(r ? "communityReport.remove" : "inbox.batchRemove")}
      </Button>
    </AccessConfirm>
  );
  const saveRemark = async (r: MailACLUserEntry, v: string) => {
    try {
      await mailAccessControlApi.updateMailRemark(r.agent_id, r.address, v);
      await fetchLists();
    } catch {
      message.error(t("common.operationFailed"));
    }
  };
  const options = availableAgents.map((value) => ({ value, label: value }));
  const totals = (k: "whitelist" | "blacklist") =>
    Object.entries(allACLs).reduce(
      (n, [id, l]) =>
        n +
        (!selectedAgent || selectedAgent === id
          ? Object.keys(l[k] || {}).length
          : 0),
      0,
    );
  return (
    <Drawer
      width={924}
      title={title}
      open={open}
      onClose={onClose}
      destroyOnHidden
    >
      {mcpRecovery.map((id) => (
        <MCPFeatureStatus key={id} agentId={id} active={open} />
      ))}
      <Tabs
        activeKey={pendingTab ? "pending" : activeTab}
        onChange={(key) => {
          if (locked) return;
          setPendingTab(key === "pending");
          if (key !== "pending") setActiveTab(key as "whitelist" | "blacklist");
          setSelectedListKeys([]);
          setSelectedPendingKeys([]);
        }}
        items={[
          {
            key: "pending",
            label: tabLabel(
              t("channels.pendingApprovals"),
              readErrors.pending || pendingLoading
                ? undefined
                : filteredPending.length,
            ),
          },
          ...(["whitelist", "blacklist"] as const).map((k) => ({
            key: k,
            label: tabLabel(
              t("inbox." + k),
              readErrors.lists || listLoading ? undefined : totals(k),
            ),
          })),
        ]}
      />
      {(failure || readErrors.agents) && (
        <div role="alert">
          {t("channels.loadFailed")}{" "}
          <Button
            onClick={() => {
              if (readErrors.agents) fetchMailAgents();
              if (failure) (pendingTab ? fetchPending : fetchLists)();
            }}
          >
            {t("common.retry")}
          </Button>
        </div>
      )}
      {!failure &&
        (pendingTab ? (
          <AccessRecords
            slot={slot}
            key="pending"
            mail
            rows={filteredPending}
            identify={pendingKey}
            selection={selectedPendingKeys}
            setSelection={setSelectedPendingKeys}
            loading={pendingLoading}
            busy={locked}
            filter={
              <Select
                mode="multiple"
                allowClear
                maxTagCount="responsive"
                disabled={locked}
                aria-label={t("inbox.filterByAgent")}
                placeholder={t("inbox.filterByAgent")}
                options={options}
                value={selectedAgents}
                onChange={(v) => {
                  setSelectedAgents(v);
                  setSelectedPendingKeys([]);
                }}
              />
            }
            describe={(r) => ({
              name: parseSenderName(r.display_name, r.sender_address),
              id: r.sender_address,
              source: r.agent_id,
              remark: r.remark,
              timestamp: r.timestamp,
              subject: r.subject,
              preview: r.body_preview,
              onRemark: (v) => handlePendingRemarkSave(r, v),
            })}
            actions={(r) => (
              <Decisions
                mail
                busy={locked}
                target={pendingKey(r)}
                run={(a) => run(() => handlePendingAction(r, a))}
              />
            )}
            batch={
              <Decisions
                mail
                count={selectedPendingKeys.length}
                busy={locked}
                target={selectedPendingKeys.join(" · ")}
                run={(a) => run(() => handleBatchPendingAction(a))}
              />
            }
          />
        ) : (
          <AccessRecords
            slot={slot}
            key={activeTab}
            mail
            rows={listData}
            identify={listKey}
            selection={selectedListKeys}
            setSelection={setSelectedListKeys}
            loading={listLoading}
            busy={locked}
            filter={
              <Select
                allowClear
                aria-label={t("inbox.selectAgent")}
                disabled={locked}
                value={selectedAgent}
                placeholder={t("inbox.allAgents")}
                options={options}
                onChange={(v) => {
                  setSelectedAgent(v);
                  setSelectedListKeys([]);
                }}
              />
            }
            add={
              <Button
                type="primary"
                disabled={locked || readErrors.agents}
                icon={<Plus size={16} />}
                onClick={(e) => {
                  setTarget(selectedAgent);
                  setSheet(
                    e.currentTarget.closest<HTMLElement>("[data-vaul-drawer]"),
                  );
                  setAddModalOpen(true);
                }}
              >
                {t("inbox.addSender")}
              </Button>
            }
            describe={(r) => ({
              name: parseSenderName(r.display_name, r.address),
              id: r.address,
              source: r.agent_id,
              remark: r.remark,
              onRemark: (v) => saveRemark(r, v),
            })}
            actions={(r) => remove(r)}
            batch={remove()}
          />
        ))}
      <Modal
        getContainer={sheet ?? undefined}
        title={t("inbox.addSender") + " · " + t("inbox." + activeTab)}
        open={addModalOpen}
        onCancel={() => {
          if (adding) return;
          setAddModalOpen(false);
          setNewAddress("");
          setNewDisplayName("");
          setNewRemark("");
        }}
        confirmLoading={adding}
        onOk={() => run(handleAddToList)}
        okButtonProps={{ disabled: !newAddress.trim() }}
        destroyOnHidden
      >
        <Space direction="vertical" style={{ width: "100%" }} size={16}>
          <label>
            {t("inbox.selectAgent")}
            <Select
              aria-label={t("inbox.selectAgent")}
              style={{ width: "100%" }}
              disabled={adding}
              value={target || ""}
              onChange={setTarget}
              options={[
                { label: t("inbox.allAgents"), value: "" },
                ...mailAgents.map((value) => ({ label: value, value })),
              ]}
            />
          </label>
          <div>
            <Text strong style={{ display: "block", marginBottom: 6 }}>
              {t("inbox.senderAddress")}
              <Text type="danger">{t("inbox.required")}</Text>
            </Text>
            <Input
              disabled={adding}
              placeholder="user@domain.com / *@domain.com"
              value={newAddress}
              onChange={(e) => setNewAddress(e.target.value)}
            />
            <Text
              type="secondary"
              style={{ fontSize: "var(--app-font-caption)" }}
            >
              {t("inbox.domainWildcardHint")}
            </Text>
          </div>
          <div>
            <Text strong style={{ display: "block", marginBottom: 6 }}>
              {t("inbox.displayName")}
              <Text type="secondary">{t("inbox.optional")}</Text>
            </Text>
            <Input
              disabled={adding}
              placeholder={t("inbox.displayName")}
              value={newDisplayName}
              onChange={(e) => setNewDisplayName(e.target.value)}
            />
          </div>
          <div>
            <Text strong style={{ display: "block", marginBottom: 6 }}>
              {t("inbox.remark")}
              <Text type="secondary">{t("inbox.optional")}</Text>
            </Text>
            <Input
              disabled={adding}
              placeholder={t("inbox.remark")}
              value={newRemark}
              onChange={(e) => setNewRemark(e.target.value)}
            />
          </div>
        </Space>
      </Modal>
    </Drawer>
  );
}
