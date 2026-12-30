import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { message } from "antd";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import { assertInboxTraceIdentity } from "../../../features/conversation/domain/inboxTrace";
import { DEFAULT_AGENT_ID } from "../../../utils/agentDisplayName";
import type { PushMessage } from "../types";
import {
  buildContentFallbackTrace,
  buildTraceDisplayItems,
  type TraceDisplayItem,
} from "../utils/traceUtils";

interface TraceData {
  events: Array<{ at: number; event: Record<string, unknown> }>;
}

export interface TraceViewerState {
  detailOpen: boolean;
  detailSignal?: AbortSignal;
  selectedMessage: PushMessage | null;
  traceLoading: boolean;
  traceEvents: TraceDisplayItem[];
  expandedTraceMap: Record<string, boolean>;
  traceContainerRef: React.RefObject<HTMLDivElement>;
  openMessageDetail: (messageItem: PushMessage) => void;
  closeDetail: () => void;
  toggleTracePanel: (key: string, active: boolean) => void;
  copyTraceBlock: (text: string) => Promise<void>;
  handleTraceScroll: (scrollTop: number) => void;
}

export function useTraceViewer(
  markMessageAsRead: (id: string) => void,
): TraceViewerState {
  const { t } = useTranslation();
  const visit = useRef<AbortController>();
  const [detailSignal, setDetailSignal] = useState<AbortSignal>();
  const detailOpen = !!detailSignal;
  useLayoutEffect(() => () => visit.current?.abort(), []);
  const [selectedMessage, setSelectedMessage] = useState<PushMessage | null>(
    null,
  );
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceData, setTraceData] = useState<TraceData | null>(null);
  const [expandedTraceMap, setExpandedTraceMap] = useState<
    Record<string, boolean>
  >({});
  const traceContainerRef = useRef<HTMLDivElement>(null);
  const traceScrollTopByMessageRef = useRef<Record<string, number>>({});

  const traceEvents = useMemo<TraceDisplayItem[]>(() => {
    if (!traceData?.events?.length) return [];
    return buildTraceDisplayItems(traceData.events);
  }, [traceData]);

  // Reset expanded state when trace data or modal open state changes
  useEffect(() => {
    setExpandedTraceMap({});
  }, [traceData, detailOpen]);

  // Auto-scroll to bottom (or saved position) when trace loads
  useEffect(() => {
    if (
      !detailOpen ||
      traceLoading ||
      traceEvents.length <= 0 ||
      !selectedMessage
    ) {
      return;
    }
    const messageId = selectedMessage.id;
    const savedScrollTop = traceScrollTopByMessageRef.current[messageId];
    const rafId = window.requestAnimationFrame(() => {
      const container = traceContainerRef.current;
      if (!container) return;
      container.scrollTop =
        typeof savedScrollTop === "number"
          ? savedScrollTop
          : container.scrollHeight;
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [detailOpen, selectedMessage, traceEvents.length, traceLoading]);

  const openMessageDetail = useCallback(
    (messageItem: PushMessage) => {
      if (!messageItem.read) {
        markMessageAsRead(messageItem.id);
      }
      setSelectedMessage(
        messageItem.read ? messageItem : { ...messageItem, read: true },
      );
      visit.current?.abort();
      visit.current = new AbortController();
      const { signal } = visit.current;
      setDetailSignal(signal);

      if (messageItem.metadata?.sourceType === "community") {
        setTraceData(null);
        setTraceLoading(false);
        return;
      }
      const runId =
        typeof messageItem.metadata?.payload?.run_id === "string"
          ? (messageItem.metadata.payload.run_id as string)
          : undefined;
      if (!runId?.trim()) {
        setTraceLoading(false);
        setTraceData(buildContentFallbackTrace(messageItem));
        return;
      }
      setTraceData(null);
      setTraceLoading(true);
      const agentId = messageItem.metadata?.agentId || DEFAULT_AGENT_ID;
      void api
        .getInboxTrace(runId, { agentId, signal })
        .then((trace) => {
          if (signal.aborted) return;
          assertInboxTraceIdentity({ runId, agentId }, trace);
          if (
            !Array.isArray(trace.events) ||
            trace.events.some(
              (row) =>
                !row?.event ||
                typeof row.event !== "object" ||
                Array.isArray(row.event),
            )
          )
            throw new Error("Invalid inbox trace events");
          setTraceData({ events: trace.events });
        })
        .catch(() => {
          if (signal.aborted) return;
          setTraceData(buildContentFallbackTrace(messageItem));
        })
        .finally(() => {
          if (!signal.aborted) setTraceLoading(false);
        });
    },
    [markMessageAsRead],
  );

  const closeDetail = useCallback(() => {
    visit.current?.abort();
    setDetailSignal(undefined);
    setTraceLoading(false);
  }, []);

  const toggleTracePanel = useCallback((key: string, active: boolean) => {
    setExpandedTraceMap((prev) => ({ ...prev, [key]: active }));
  }, []);

  const copyTraceBlock = useCallback(
    async (text: string) => {
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        message.success(t("common.copied"));
      } catch {
        message.error(t("common.copyFailed"));
      }
    },
    [t],
  );

  const handleTraceScroll = useCallback(
    (scrollTop: number) => {
      if (!selectedMessage) return;
      traceScrollTopByMessageRef.current[selectedMessage.id] = scrollTop;
    },
    [selectedMessage],
  );

  return {
    detailOpen,
    detailSignal,
    selectedMessage,
    traceLoading,
    traceEvents,
    expandedTraceMap,
    traceContainerRef,
    openMessageDetail,
    closeDetail,
    toggleTracePanel,
    copyTraceBlock,
    handleTraceScroll,
  };
}
