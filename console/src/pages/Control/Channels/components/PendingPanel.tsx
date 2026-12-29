import styles from "../index.module.less";

import {
  useState,
  useEffect,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { Button, Select } from "antd";
import {
  AccessRecords,
  Decisions,
} from "@/components/interaction/AccessRecords";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import {
  accessControlApi,
  type PendingEntry,
} from "../../../../api/modules/accessControl";
import { getChannelLabel, type ChannelKey } from "./constants";

type PendingAction = "approve" | "deny" | "dismiss";

const ACTION_API_MAP: Record<
  PendingAction,
  typeof accessControlApi.approveAclPending
> = {
  approve: accessControlApi.approveAclPending,
  deny: accessControlApi.denyAclPending,
  dismiss: accessControlApi.dismissAclPending,
};

const ACTION_SUCCESS_KEY: Record<PendingAction, string> = {
  approve: "channels.approveSuccess",
  deny: "channels.denySuccess",
  dismiss: "channels.dismissSuccess",
};

interface PendingApprovalsDrawerProps {
  open: boolean;
  ownerAgentId: string | null;
  canMutate: (ownerAgentId: string) => boolean;
  onStale: () => void;
  slot: HTMLElement | null;
  count: (n: number) => void;
  busy: (value: boolean) => void;
}

export function PendingPanel({
  open,
  ownerAgentId,
  canMutate,
  onStale,
  slot,
  count,
  busy,
}: PendingApprovalsDrawerProps) {
  const { t } = useTranslation();

  const { message } = useAppMessage();
  const [pending, setPending] = useState<PendingEntry[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [actionLoadingKeys, setActionLoadingKeys] = useState<Set<string>>(
    () => new Set(),
  );
  const [batchLoading, setBatchLoading] = useState(false);
  const [selectedRowKeys, setSelectedRowKeys] = useState<string[]>([]);
  const [selectedChannels, setSelectedChannels] = useState<string[]>([]);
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
    setPending([]);
    setSelectedRowKeys([]);
    setSelectedChannels([]);
    setLoadFailed(false);
    setLoading(false);
    setActionLoadingKeys(new Set());
    setBatchLoading(false);
  }, [open, ownerAgentId]);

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

  const fetchPending = useCallback(async () => {
    if (!ownerAgentId || !canMutate(ownerAgentId)) return;
    const loadVersion = ++loadVersionRef.current;
    setLoading(true);
    try {
      const data = await accessControlApi.getAclAllPending();
      if (loadVersion !== loadVersionRef.current || !canMutate(ownerAgentId))
        return;
      setLoadFailed(false);
      setPending(data);
      count(data.length);
      setSelectedRowKeys((keys) =>
        keys.filter((k) => data.some((r) => r.channel + ":" + r.user_id === k)),
      );
    } catch {
      if (loadVersion === loadVersionRef.current && canMutate(ownerAgentId)) {
        setLoadFailed(true);
        setSelectedRowKeys([]);
      }
    } finally {
      if (loadVersion === loadVersionRef.current) setLoading(false);
    }
  }, [canMutate, ownerAgentId, count]);

  useEffect(() => {
    if (open) {
      fetchPending();
      setSelectedRowKeys([]);
    }
  }, [open, fetchPending]);

  const availableChannels = useMemo(() => {
    const channelSet = new Set(pending.map((entry) => entry.channel));
    return Array.from(channelSet);
  }, [pending]);

  const filteredPending = useMemo(() => {
    if (selectedChannels.length === 0) return pending;
    return pending.filter((entry) => selectedChannels.includes(entry.channel));
  }, [pending, selectedChannels]);

  const selectedEntries = useMemo(
    () =>
      selectedRowKeys.map((key) => {
        const [channel, ...rest] = key.split(":");
        return { channel, user_id: rest.join(":") };
      }),
    [selectedRowKeys],
  );

  const handleRemarkSave = async (entry: PendingEntry, remark: string) => {
    if (!ensureCanMutate()) return;
    try {
      await accessControlApi.updatePendingRemark(
        entry.channel,
        entry.user_id,
        remark,
      );
      if (!ensureCanMutate()) return;
      setPending((prev) =>
        prev.map((p) =>
          p.channel === entry.channel && p.user_id === entry.user_id
            ? { ...p, remark }
            : p,
        ),
      );
    } catch {
      if (ensureCanMutate()) message.error(t("channels.operationFailed"));
    }
  };

  const handleUsernameSave = async (entry: PendingEntry, username: string) => {
    if (!ensureCanMutate()) return;
    try {
      await accessControlApi.updateUsername(
        entry.channel,
        entry.user_id,
        username,
      );
      if (!ensureCanMutate()) return;
      setPending((prev) =>
        prev.map((p) =>
          p.channel === entry.channel && p.user_id === entry.user_id
            ? { ...p, username }
            : p,
        ),
      );
    } catch {
      if (ensureCanMutate()) message.error(t("channels.operationFailed"));
    }
  };

  const handleAction = async (entry: PendingEntry, action: PendingAction) => {
    const key = `${entry.channel}:${entry.user_id}`;
    if (actionTokensRef.current.has("batch")) return;
    const actionOwner = beginAction(key);
    if (!actionOwner) return;
    setActionLoadingKeys((current) => new Set(current).add(key));
    try {
      await ACTION_API_MAP[action]([
        { channel: entry.channel, user_id: entry.user_id },
      ]);
      if (!ownsAction(actionOwner)) return;
      message.success(t(ACTION_SUCCESS_KEY[action]));
      await fetchPending();
    } catch {
      if (ownsAction(actionOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      if (finishAction(actionOwner)) {
        setActionLoadingKeys((current) => {
          const next = new Set(current);
          next.delete(key);
          return next;
        });
      }
    }
  };

  const handleBatchAction = async (action: PendingAction) => {
    if (actionTokensRef.current.size || !selectedEntries.length) return;
    const actionOwner = beginAction("batch");
    if (!actionOwner) return;
    setBatchLoading(true);
    try {
      await ACTION_API_MAP[action](selectedEntries);
      if (!ownsAction(actionOwner)) return;
      message.success(
        t("channels.batchSuccess", { count: selectedEntries.length }),
      );
      setSelectedRowKeys([]);
      await fetchPending();
    } catch {
      if (ownsAction(actionOwner)) {
        message.error(t("channels.operationFailed"));
      }
    } finally {
      if (finishAction(actionOwner)) setBatchLoading(false);
    }
  };

  useEffect(() => {
    busy(batchLoading || actionLoadingKeys.size > 0);
  }, [batchLoading, actionLoadingKeys, busy]);
  if (loadFailed)
    return (
      <div role="alert" className={styles.loadError}>
        <span>{t("channels.loadFailed")}</span>
        <Button loading={loading} onClick={() => void fetchPending()}>
          {t("common.retry")}
        </Button>
      </div>
    );
  const key = (r: PendingEntry) => r.channel + ":" + r.user_id;
  const locked = batchLoading || actionLoadingKeys.size > 0;
  return (
    <AccessRecords
      slot={slot}
      rows={filteredPending}
      identify={key}
      loading={loading}
      empty={t("channels.noPendingApprovals")}
      describe={(r) => ({
        name: r.username,
        source: getChannelLabel(r.channel as ChannelKey, t),
        id: r.user_id,
        preview: r.first_message,
        remark: r.remark,
        timestamp: r.timestamp,
        onName: (v) => handleUsernameSave(r, v),
        onRemark: (v) => handleRemarkSave(r, v),
      })}
      actions={(r) => (
        <Decisions
          run={(a) => handleAction(r, a)}
          guard={ensureCanMutate}
          busy={batchLoading || actionLoadingKeys.has(key(r))}
          target={r.channel + " · " + r.user_id}
        />
      )}
      selection={selectedRowKeys}
      setSelection={setSelectedRowKeys}
      busy={locked}
      filter={
        <Select
          mode="multiple"
          maxTagCount="responsive"
          allowClear
          disabled={locked}
          placeholder={t("channels.filterByChannel")}
          value={selectedChannels}
          onChange={(values) => {
            setSelectedChannels(values);
            setSelectedRowKeys([]);
          }}
          aria-label={t("channels.filterByChannel")}
          options={availableChannels.map((ch) => ({
            label: getChannelLabel(ch as ChannelKey, t),
            value: ch,
          }))}
        />
      }
      batch={
        <Decisions
          run={handleBatchAction}
          count={selectedRowKeys.length}
          busy={locked}
          target={selectedRowKeys.join(" · ")}
        />
      }
    />
  );
}
