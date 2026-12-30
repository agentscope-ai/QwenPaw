import { useLayoutEffect, useMemo, useRef } from "react";
import type { HistoryRecord } from "../domain/history";
import {
  projectConversationRows,
  type ConversationRow,
} from "../domain/conversationRows";

export function useConversationRows(
  records: readonly HistoryRecord[],
  hasNewer = false,
) {
  const committed = useRef<readonly ConversationRow[]>([]);
  const rows = useMemo(
    () => projectConversationRows(records, committed.current, hasNewer),
    [records, hasNewer],
  );
  useLayoutEffect(() => {
    committed.current = rows;
  }, [rows]);
  return rows;
}
