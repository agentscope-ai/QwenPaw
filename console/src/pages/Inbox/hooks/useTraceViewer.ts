import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { message } from "antd";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import type { PushMessage } from "../types";
import {
  buildContentFallbackTrace,
  buildTraceDisplayItems,
  type TraceDisplayItem,
} from "../utils/traceUtils";

interface TraceData {
  events: Array<{ at: number | null; event: Record<string, unknown> }>;
}

export interface TraceViewerState {
  detailOpen: boolean;
  selectedMessage: PushMessage | null;
  traceLoading: boolean;
  traceFailed: boolean;
  traceEvents: TraceDisplayItem[];
  expandedTraceMap: Record<string, boolean>;
  traceContainerRef: React.RefObject<HTMLDivElement>;
  openMessageDetail: (messageItem: PushMessage) => void;
  closeDetail: (purge?: boolean) => void;
  toggleTracePanel: (key: string, active: boolean) => void;
  copyTraceBlock: (text: string) => Promise<void>;
  handleTraceScroll: (scrollTop: number) => void;
}

export function useTraceViewer(
  markMessageAsRead: (id: string) => Promise<boolean> | undefined,
): TraceViewerState {
  const { t } = useTranslation();
  const [detailOpen, setDetailOpen] = useState(false);
  const [selectedMessage, setSelectedMessage] = useState<PushMessage | null>(
    null,
  );
  const requestVersion = useRef(0);
  const [traceFailed, setTraceFailed] = useState(false);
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
    // A collapsed execution record has no scroll range until first opened.
    let disclosure: HTMLDetailsElement | null = null;
    const restore = () => {
      const container = traceContainerRef.current;
      if (!container) return;
      disclosure = container.closest("details");
      if (disclosure && !disclosure.open) {
        disclosure.addEventListener("toggle", restore, { once: true });
        return;
      }
      container.scrollTop =
        typeof savedScrollTop === "number"
          ? savedScrollTop
          : container.scrollHeight;
    };
    const rafId = window.requestAnimationFrame(restore);
    return () => {
      window.cancelAnimationFrame(rafId);
      disclosure?.removeEventListener("toggle", restore);
    };
  }, [detailOpen, selectedMessage, traceEvents.length, traceLoading]);

  const openMessageDetail = useCallback(
    (messageItem: PushMessage) => {
      const version = ++requestVersion.current;
      setTraceData(null);
      setTraceFailed(false);
      setTraceLoading(false);
      setSelectedMessage(messageItem);
      if (!messageItem.read) {
        void markMessageAsRead(messageItem.id)?.then((ok) => {
          if (ok && version === requestVersion.current)
            setSelectedMessage({ ...messageItem, read: true });
        });
      }
      setDetailOpen(true);

      if (messageItem.metadata?.sourceType === "community") {
        setTraceData(null);
        setTraceLoading(false);
        return;
      }
      const runId =
        typeof messageItem.metadata?.payload?.run_id === "string"
          ? (messageItem.metadata.payload.run_id as string)
          : undefined;
      if (!runId) {
        setTraceData(buildContentFallbackTrace(messageItem));
        return;
      }
      setTraceLoading(true);
      void api
        .getInboxTrace(runId)
        .then((trace) => {
          if (version !== requestVersion.current) return;
          setTraceData({ events: trace.events || [] });
        })
        .catch(() => {
          if (version !== requestVersion.current) return;
          setTraceFailed(true);
          setTraceData(buildContentFallbackTrace(messageItem));
        })
        .finally(() => {
          if (version === requestVersion.current) setTraceLoading(false);
        });
    },
    [markMessageAsRead],
  );

  const closeDetail = useCallback((purge = false) => {
    if (purge === true) {
      setSelectedMessage(null);
      setTraceData(null);
      setExpandedTraceMap({});
      setTraceLoading(false);
      setTraceFailed(false);
    }
    requestVersion.current++;
    setDetailOpen(false);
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
    selectedMessage,
    traceLoading,
    traceFailed,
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
